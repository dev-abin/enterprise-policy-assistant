"""Local Chroma retrieval using CPU MiniLM ONNX embeddings."""

import hashlib
import re
import time
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

import chromadb
from chromadb.config import Settings
from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2

from . import metrics, telemetry
from .cache import retrieval_key
from .schemas import Evidence

EVERYONE = "everyone"
ROOT = Path(__file__).resolve().parents[2]
EMBEDDING_MODEL = ONNXMiniLM_L6_V2.MODEL_NAME


class InvalidPolicy(ValueError):
    """A policy that cannot be used. The message tells its author what to correct."""


@dataclass(frozen=True)
class Policy:
    """One version of a policy, split into sections.

    A change to the text or the groups gives a new version.
    """

    name: str
    version: str
    groups: frozenset[str]
    sections: tuple[Evidence, ...]


def load_groups(name, text):
    """Read which groups may open a policy from the line above its first section."""
    line = re.search(r"(?m)^Groups:(.*)$", text.split("\n## ", 1)[0])
    groups = {g.strip() for g in line.group(1).split(",") if g.strip()} if line else ()
    if not groups:
        # Refuse the policy: a forgotten line must not make it public.
        raise InvalidPolicy(
            f"{name}: add a line such as 'Groups: {EVERYONE}' above the first section"
        )
    return frozenset(groups)


def parse_policy(name, text):
    """Split a policy into its sections, or explain what is wrong with it."""
    groups = load_groups(name, text)
    sections = {}
    for number, section in enumerate(re.split(r"(?m)^## ", text)[1:], start=1):
        heading, _, body = section.partition("\n")
        parts = re.fullmatch(r"([a-z0-9-]+) \| (\S.*)", heading.strip())
        if not parts or not body.strip():
            raise InvalidPolicy(
                f"{name}, section {number}: use a heading such as"
                " '## travel-deadline | Travel claims', followed by text"
            )
        section_id, title = parts.groups()
        if section_id in sections:
            raise InvalidPolicy(f"{name}: two sections are named {section_id}")
        sections[section_id] = Evidence(
            chunk_id=f"{name}/{section_id}",
            document_id=name,
            section_id=section_id,
            text=title + "\n" + body.strip(),
        )
    if not sections:
        raise InvalidPolicy(f"{name}: no sections found. Start each one with '## '")
    version = hashlib.sha256(f"{name}\n{text}".encode()).hexdigest()[:32]
    return Policy(name, version, groups, tuple(sections.values()))


def load_policies(root):
    """Read the policy files that are part of the project."""
    policies = {
        path.stem: parse_policy(path.stem, path.read_text(encoding="utf-8"))
        for path in sorted((root / "data/policies").glob("*.txt"))
    }
    if not policies:
        raise ValueError("No policy sections found. Run scripts/generate_data.py")
    return policies


def load_embedding_model(root):
    """Prepare the CPU embedding model, which downloads on first use."""
    # Keep the downloaded model inside the project, not in a global cache.
    ONNXMiniLM_L6_V2.DOWNLOAD_PATH = root / ".runtime/embeddings"
    return ONNXMiniLM_L6_V2(preferred_providers=["CPUExecutionProvider"])


def embed_policy(policy, embedding):
    """Return one search vector per section. Sections that are too long are refused."""
    vectors = embedding([section.text for section in policy.sections])
    # The model reads only the first 256 tokens. Count with a non-truncating copy.
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(
        str(embedding.DOWNLOAD_PATH / "onnx/tokenizer.json")
    )
    tokenizer.no_truncation()
    for section in policy.sections:
        if len(tokenizer.encode(section.text).ids) > 256:
            raise InvalidPolicy(
                f"{section.chunk_id}: split this section, which is longer than"
                " 256 tokens (about 180 words)"
            )
    return vectors


class Library:
    """The current version of every policy. It is replaced as a whole, not changed."""

    def __init__(self, policies):
        """Fingerprint the policies, so that caches notice any change."""
        self.policies = policies
        content = "\n".join(f"{n} {p.version}" for n, p in sorted(policies.items()))
        self.corpus_hash = hashlib.sha256(content.encode()).hexdigest()


class PolicyIndex:
    """Index every policy section in Chroma.

    It cannot be searched directly. Use `readable_by` to get the part that a user
    may read, so that no search can forget the permission check.
    """

    def __init__(self, root=ROOT, cache=None, uploads=None):
        """Index the project's policies, and any uploaded ones."""
        self.root, self.cache = Path(root), cache
        self._uploads, self._revision, self._lock = uploads, None, Lock()
        self.bundled = load_policies(self.root)
        self._stored = set()
        self._open()
        for policy in self.bundled.values():
            self._store(policy)
        self.refresh()

    def _open(self):
        """Create the index in memory, because several processes cannot share a file."""
        self._embedding = load_embedding_model(self.root)
        client = chromadb.EphemeralClient(Settings(anonymized_telemetry=False))
        self.collection = client.get_or_create_collection(
            "policies",
            embedding_function=self._embedding,
            metadata={"hnsw:space": "cosine"},
        )

    def _store(self, policy, vectors=None):
        """Add one version of a policy. Adding it again changes nothing."""
        if policy.version in self._stored:
            return
        if vectors is None:
            vectors = embed_policy(policy, self._embedding)
        self.collection.upsert(
            ids=[f"{policy.version}/{s.section_id}" for s in policy.sections],
            embeddings=vectors,
            metadatas=[
                {"version": policy.version, "chunk_id": s.chunk_id}
                for s in policy.sections
            ],
        )
        self._stored.add(policy.version)

    def refresh(self):
        """Load policies that a worker has finished since the last question.

        An uploaded policy replaces the project's policy with the same name. Earlier
        versions stay in the index for questions that are already running.
        """
        revision = self._uploads.revision() if self._uploads else 0
        if revision == self._revision:
            return
        with self._lock:
            if revision == self._revision:
                return
            policies = dict(self.bundled)
            for name, text, vectors in self._uploads.published() if revision else ():
                policies[name] = parse_policy(name, text)
                self._store(policies[name], vectors)
            self.library = Library(policies)
            self._revision = revision

    def readable_by(self, groups):
        """Return the current policies that a member of these groups may read."""
        self.refresh()
        return ReadablePolicies(self, self.library, groups)

    def _search_index(self, query, k, versions):
        """Embed the query and return the closest sections of these policy versions."""
        result = self.collection.query(
            query_texts=[query],
            n_results=k,
            where={"version": {"$in": versions}},
            include=["metadatas"],
        )
        return [section["chunk_id"] for section in result["metadatas"][0]]


class ReadablePolicies:
    """Search only the policies that one user may read.

    The agents and the workflow receive this instead of the whole index, so
    restricted text cannot reach the model or the answer. It does not change while
    a question is running, even if a policy is replaced.
    """

    def __init__(self, index, library, groups):
        """Keep the policies that share a group with the user."""
        groups = {EVERYONE, *groups}
        readable = [p for p in library.policies.values() if p.groups & groups]
        self._index = index
        self.corpus_hash = library.corpus_hash
        self.versions = sorted(p.version for p in readable)
        self.documents = {s.chunk_id: s for p in readable for s in p.sections}
        # Part of every cache key, so results are shared only by users who may
        # read exactly the same documents.
        self.access = hashlib.sha256("\n".join(self.versions).encode()).hexdigest()[:16]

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
        return self._index._search_index(query, k, self.versions) if k else []
