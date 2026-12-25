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

ROOT = Path(__file__).resolve().parents[2]
EMBEDDING_MODEL = ONNXMiniLM_L6_V2.MODEL_NAME


def load_sections(root):
    """Split the policy files into sections and fingerprint their content."""
    documents = {}
    content = b""
    for path in sorted((root / "data/policies").glob("*.txt")):
        raw = path.read_text(encoding="utf-8")
        content += path.name.encode() + raw.encode()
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
    return documents, hashlib.sha256(content).hexdigest()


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
    """Index policy sections in Chroma and retrieve relevant evidence."""

    def __init__(self, root=ROOT, cache=None):
        """Load policy sections, prepare their vector index, and check token limits."""
        self.root = Path(root)
        self.cache = cache
        self.documents, self.corpus_hash = load_sections(self.root)
        embedding = load_embedding_model(self.root)
        self.collection = open_index(
            self.root, self.documents, self.corpus_hash, embedding
        )
        check_section_lengths(self.documents, embedding)

    def search(self, query: str, k=3):
        """Find the policy sections most similar to the query, using the cache first."""
        started = time.perf_counter()
        outcome, ids = "off", None
        if self.cache:
            key = retrieval_key(query, k, self.corpus_hash, EMBEDDING_MODEL)
            outcome, ids = self.cache.get(key)
        if ids is None:
            ids = self._search_index(query, k)
            if outcome == "miss":
                self.cache.set(key, ids)
        metrics.RETRIEVAL.labels(outcome).observe(time.perf_counter() - started)
        telemetry.set_attribute("policy.cache", outcome)
        return [self.documents[chunk_id].model_dump() for chunk_id in ids]

    def _search_index(self, query, k):
        """Embed the query and return the IDs of the closest sections."""
        result = self.collection.query(
            query_texts=[query], n_results=min(k, len(self.documents))
        )
        return result["ids"][0]
