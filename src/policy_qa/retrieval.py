"""Local Chroma retrieval using CPU MiniLM ONNX embeddings."""

import hashlib
import re
import time
from pathlib import Path

import chromadb
from chromadb.config import Settings
from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2

from . import metrics, telemetry
from .cache import retrieval_key
from .schemas import Evidence

EVERYONE = "everyone"
ROOT = Path(__file__).resolve().parents[2]
EMBEDDING_MODEL = ONNXMiniLM_L6_V2.MODEL_NAME


def load_groups(name, raw):
    """Read which groups may open a policy from the line above its first section."""
    line = re.search(r"(?m)^Groups:(.*)$", raw.split("\n## ", 1)[0])
    groups = {g.strip() for g in line.group(1).split(",") if g.strip()} if line else ()
    if not groups:
        # Refuse to start: a forgotten line must not make a policy public.
        raise ValueError(f"{name} needs a line such as 'Groups: {EVERYONE}'")
    return frozenset(groups)


def load_sections(root):
    """Read the policy sections, each document's groups, and a content fingerprint."""
    documents, groups = {}, {}
    content = b""
    for path in sorted((root / "data/policies").glob("*.txt")):
        raw = path.read_text(encoding="utf-8")
        content += path.name.encode() + raw.encode()
        groups[path.stem] = load_groups(path.name, raw)
        for section in re.split(r"(?m)^## ", raw)[1:]:
            heading, body = section.split("\n", 1)
            section_id, title = heading.split(" | ", 1)
            chunk_id = f"{path.stem}/{section_id}"
            documents[chunk_id] = Evidence(
                chunk_id=chunk_id,
                document_id=path.stem,
                section_id=section_id,
                text=title + "\n" + body.strip(),
            )
    if not documents:
        raise ValueError("No policy sections found. Run scripts/generate_data.py")
    return documents, groups, hashlib.sha256(content).hexdigest()


def load_embedding_model(root):
    """Prepare the CPU embedding model, which downloads on first use."""
    # Keep downloaded models and index inside the project, not a global cache.
    ONNXMiniLM_L6_V2.DOWNLOAD_PATH = root / ".runtime/embeddings"
    return ONNXMiniLM_L6_V2(preferred_providers=["CPUExecutionProvider"])


def open_index(root, documents, corpus_hash, embedding):
    """Open the saved index for this corpus, adding the sections if incomplete."""
    client = chromadb.PersistentClient(
        path=str(root / ".runtime/chroma"),
        settings=Settings(anonymized_telemetry=False),
    )
    collection = client.get_or_create_collection(
        "policies-" + corpus_hash[:16],
        embedding_function=embedding,
        metadata={"hnsw:space": "cosine"},
    )
    if collection.count() != len(documents):
        docs = list(documents.values())
        collection.upsert(
            ids=[d.chunk_id for d in docs],
            documents=[d.text for d in docs],
            metadatas=[
                {"document_id": d.document_id, "section_id": d.section_id} for d in docs
            ],
        )
    return collection


def check_section_lengths(documents, embedding):
    """Reject sections longer than the embedding model can read."""
    # Tokenizer limits the input to 256. Validate with a non-truncating copy.
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(
        str(embedding.DOWNLOAD_PATH / "onnx/tokenizer.json")
    )
    tokenizer.no_truncation()
    for doc in documents.values():
        if len(tokenizer.encode(doc.text).ids) > 256:
            raise ValueError(
                f"Section exceeds MiniLM's 256-token limit: {doc.chunk_id}"
            )


class PolicyIndex:
    """Index every policy section in Chroma.

    It cannot be searched directly. Use `readable_by` to get the part that a user
    may read, so that no search can forget the permission check.
    """

    def __init__(self, root=ROOT, cache=None):
        """Load policy sections, prepare their vector index, and check token limits."""
        self.root = Path(root)
        self.cache = cache
        self.documents, self.groups, self.corpus_hash = load_sections(self.root)
        embedding = load_embedding_model(self.root)
        self.collection = open_index(
            self.root, self.documents, self.corpus_hash, embedding
        )
        check_section_lengths(self.documents, embedding)

    def readable_by(self, groups):
        """Return the policies that a member of these groups may read."""
        return ReadablePolicies(self, groups)

    def _search_index(self, query, k, document_ids):
        """Embed the query and return the closest sections of these documents."""
        result = self.collection.query(
            query_texts=[query],
            n_results=k,
            where={"document_id": {"$in": document_ids}},
        )
        return result["ids"][0]


class ReadablePolicies:
    """Search only the policies that one user may read.

    The agents and the workflow receive this instead of the whole index, so
    restricted text cannot reach the model or the answer.
    """

    def __init__(self, index, groups):
        """Keep the sections of documents that share a group with the user."""
        groups = {EVERYONE, *groups}
        self._index = index
        self.corpus_hash = index.corpus_hash
        self.document_ids = sorted(
            name for name, allowed in index.groups.items() if allowed & groups
        )
        self.documents = {
            chunk_id: section
            for chunk_id, section in index.documents.items()
            if section.document_id in self.document_ids
        }
        # Part of every cache key, so results are shared only by users who may
        # read exactly the same documents.
        self.access = hashlib.sha256("\n".join(self.document_ids).encode()).hexdigest()[
            :16
        ]

    def search(self, query: str, k=3):
        """Find the policy sections most similar to the query, using the cache first."""
        started = time.perf_counter()
        cache = self._index.cache
        outcome, ids = "off", None
        if cache:
            key = retrieval_key(
                query, k, self.corpus_hash, self.access, EMBEDDING_MODEL
            )
            outcome, ids = cache.get(key)
        if ids is None:
            ids = self._find(query, min(k, len(self.documents)))
            if outcome == "miss":
                cache.set(key, ids)
        metrics.RETRIEVAL.labels(outcome).observe(time.perf_counter() - started)
        telemetry.set_attribute("policy.cache", outcome)
        # A section that the user may not read is missing here and raises an error.
        return [self.documents[chunk_id].model_dump() for chunk_id in ids]

    def _find(self, query, k):
        return self._index._search_index(query, k, self.document_ids) if k else []
