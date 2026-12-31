"""Keep search results and accepted answers in Redis.

The cache is optional and may fail at any time without failing a question.
"""

import hashlib
import json
import logging
from pathlib import Path

from redis import Redis, RedisError
from redis.backoff import NoBackoff
from redis.retry import Retry

from . import prompts
from .config import load_settings

logger = logging.getLogger(__name__)

PROMPTS_HASH = hashlib.sha256(Path(prompts.__file__).read_bytes()).hexdigest()
GENERATION_SETTINGS = {
    "context_tokens",
    "output_tokens",
    "temperature",
    "seed",
    "verify_answers",
}


def _hash(text):
    return hashlib.sha256(text.encode()).hexdigest()


def retrieval_key(query, k, corpus_hash, access, embedding_model):
    """Name a search result by everything that can change it.

    A policy edit changes the corpus hash, so old entries stop being found.
    Access identifies the documents that the user may read.
    The query is hashed to keep user text out of Redis key names.
    """
    return (
        f"policy:retrieval:{corpus_hash[:16]}:{access}:{embedding_model}"
        f":k{k}:{_hash(query)}"
    )


def answer_key(question, corpus_hash, access, llm):
    """Name an answer by the question, policies, access, model, settings, and prompts.

    Letter case and extra spaces are ignored. Any other difference in wording is
    a separate entry, because similar questions can have different answers.
    """
    version = json.dumps(
        [
            llm.model,
            llm.digest,
            llm.settings.model_dump(include=GENERATION_SETTINGS),
            PROMPTS_HASH,
        ],
        sort_keys=True,
    )
    normalized = " ".join(question.split()).casefold()
    return (
        f"policy:answer:{corpus_hash[:16]}:{access}:{_hash(version)[:16]}"
        f":{_hash(normalized)}"
    )


class Cache:
    """Store JSON values in Redis until they expire."""

    def __init__(self, client, ttl_seconds):
        """Use an existing Redis client and one expiry time for every entry."""
        self.client, self.ttl_seconds = client, ttl_seconds

    def get(self, key):
        """Return the outcome and any stored value; an outage is not a failure."""
        try:
            value = self.client.get(key)
            return ("miss", None) if value is None else ("hit", json.loads(value))
        except (RedisError, ValueError) as error:
            logger.warning("Cache unavailable: %s", type(error).__name__)
            return "error", None

    def set(self, key, value):
        """Store the value with an expiry time."""
        try:
            self.client.set(key, json.dumps(value), ex=self.ttl_seconds)
        except RedisError as error:
            logger.warning("Cache not updated: %s", type(error).__name__)


def open_cache():
    """Connect to Redis if caching is enabled, otherwise return None."""
    settings = load_settings()
    if not settings.cache_enabled:
        return None
    # Give up quickly without retrying: doing the work again is always possible.
    client = Redis.from_url(
        settings.redis_url,
        socket_connect_timeout=0.25,
        socket_timeout=0.25,
        retry=Retry(NoBackoff(), 0),
    )
    return Cache(client, settings.cache_ttl_seconds)
