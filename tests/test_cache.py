"""Check cached retrieval. Tests using the redis fixture need a real server."""

import os
import shutil
import time
import uuid

import pytest
from redis import ConnectionError as RedisConnectionError
from redis import Redis

from policy_qa import cache as cache_module
from policy_qa import metrics
from policy_qa.cache import Cache, open_cache
from policy_qa.config import Settings
from policy_qa.retrieval import ROOT, PolicyIndex, load_sections

QUERY = "secret travel question"


class FakeRedis:
    """Keep entries in a dictionary and remember their expiry times."""

    def __init__(self, down=False):
        self.values, self.expiry, self.down = {}, {}, down

    def get(self, key):
        if self.down:
            raise RedisConnectionError("secret address")
        return self.values.get(key)

    def set(self, key, value, ex):
        self.values[key], self.expiry[key] = value, ex


class Index(PolicyIndex):
    """Replace the vector search with a counted, fixed result."""

    def __init__(self, root, cache=None):
        self.documents, self.groups, self.corpus_hash = load_sections(root)
        self.cache, self.searches = cache, 0

    def _search_index(self, query, k, document_ids):
        self.searches += 1
        readable = [c for c in self.documents if c.split("/")[0] in document_ids]
        return readable[:k]

    def search(self, query, k=3):
        return self.readable_by([]).search(query, k)


def count(outcome):
    return metrics.REGISTRY.get_sample_value(
        "policy_retrieval_duration_seconds_count", {"cache": outcome}
    )


@pytest.fixture
def redis():
    url = os.environ.get("POLICY_TEST_REDIS_URL")
    if not url:
        pytest.skip("Set POLICY_TEST_REDIS_URL to run against a Redis server")
    return Redis.from_url(url)


def test_repeated_query_is_answered_from_the_cache():
    index = Index(ROOT, Cache(FakeRedis(), 60))
    misses, hits = count("miss"), count("hit")
    first = index.search(QUERY)
    assert index.search(QUERY) == first
    assert index.searches == 1
    assert (count("miss"), count("hit")) == (misses + 1, hits + 1)


def test_different_query_or_result_count_is_a_separate_entry():
    index = Index(ROOT, Cache(FakeRedis(), 60))
    index.search(QUERY, k=3)
    assert len(index.search(QUERY, k=2)) == 2
    index.search("another question", k=3)
    assert index.searches == 3


def test_policy_change_is_never_answered_from_old_entries(tmp_path):
    shutil.copytree(ROOT / "data/policies", tmp_path / "data/policies")
    client = FakeRedis()
    old = Index(tmp_path, Cache(client, 60))
    old.search(QUERY, k=100)
    policy = tmp_path / "data/policies/expenses.txt"
    text = policy.read_text(encoding="utf-8")
    assert "30 calendar days" in text
    policy.write_text(text.replace("30 calendar", "45 calendar"), encoding="utf-8")
    new = Index(tmp_path, Cache(client, 60))
    result = new.search(QUERY, k=100)
    assert new.searches == 1
    assert "45 calendar days" in "".join(section["text"] for section in result)


def test_outage_falls_back_to_searching(caplog):
    index = Index(ROOT, Cache(FakeRedis(down=True), 60))
    errors = count("error")
    assert len(index.search(QUERY)) == 3
    assert index.searches == 1
    assert count("error") == errors + 1
    assert "unavailable" in caplog.text
    assert "secret" not in caplog.text


def test_unreadable_entry_falls_back_to_searching():
    client = FakeRedis()
    index = Index(ROOT, Cache(client, 60))
    client.get = lambda key: b"not JSON"
    assert len(index.search(QUERY)) == 3


def test_entries_expire_and_contain_no_question_or_policy_text():
    client = FakeRedis()
    Index(ROOT, Cache(client, 60)).search(QUERY)
    assert list(client.expiry.values()) == [60]
    stored = str(client.values)
    assert "secret" not in stored
    assert "calendar days" not in stored


def test_cache_is_off_by_default(monkeypatch):
    monkeypatch.setattr(cache_module, "load_settings", lambda: Settings())
    assert open_cache() is None


def test_redis_expires_entries(redis):
    cache = Cache(redis, 1)
    key = f"policy:test:{uuid.uuid4().hex}"
    assert cache.get(key) == ("miss", None)
    cache.set(key, ["expenses/travel-deadline"])
    assert cache.get(key) == ("hit", ["expenses/travel-deadline"])
    time.sleep(1.1)
    assert cache.get(key) == ("miss", None)


def test_unreachable_redis_is_given_up_quickly(monkeypatch):
    settings = Settings(
        POLICY_CACHE_ENABLED=True, POLICY_REDIS_URL="redis://127.0.0.1:1/0"
    )
    monkeypatch.setattr(cache_module, "load_settings", lambda: settings)
    started = time.perf_counter()
    assert open_cache().get("key") == ("error", None)
    assert time.perf_counter() - started < 1
