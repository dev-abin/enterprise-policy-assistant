"""Measure cache hits, speed, expiry, invalidation, and outages.

With --answers, also ask the development questions twice using the real model.
"""

import argparse
import json
import shutil
import statistics
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from policy_qa import metrics
from policy_qa.cache import Cache
from policy_qa.config import load_settings
from policy_qa.llm import Ollama
from policy_qa.retrieval import PolicyIndex
from policy_qa.service import Run

OUTCOMES = ("hit", "miss", "error", "off")
QUERY = "When must I submit my travel expense claim?"


def connect(url, ttl=60):
    client = Redis.from_url(
        url,
        socket_connect_timeout=0.25,
        socket_timeout=0.25,
        retry=Retry(NoBackoff(), 0),
    )
    return Cache(client, ttl)


def counts():
    name = "policy_retrieval_duration_seconds_count"
    return {
        o: int(metrics.REGISTRY.get_sample_value(name, {"cache": o})) for o in OUTCOMES
    }


def search(index, query=QUERY, k=3):
    """Return the result, its cache outcome, and the time taken in milliseconds."""
    before = counts()
    started = time.perf_counter()
    result = index.readable_by([]).search(query, k)
    elapsed = (time.perf_counter() - started) * 1000
    outcome = next(o for o, n in counts().items() if n > before[o])
    return result, outcome, elapsed


def timings(index, queries, expected):
    values = []
    for query, k in queries:
        _, outcome, elapsed = search(index, query, k)
        assert outcome == expected, outcome
        values.append(elapsed)
    return {
        "searches": len(values),
        "median_ms": round(statistics.median(values), 2),
        "p95_ms": round(statistics.quantiles(values, n=20)[-1], 2),
    }


def answers(index, cache, trace_dir):
    """Ask each question twice and report the time and whether agents ran."""
    llm, policies = Ollama(), index.readable_by([])
    records = [
        json.loads(line)
        for line in (ROOT / "data/dev.jsonl").read_text("utf-8").splitlines()
    ]
    # Load the model first so that the first question is not slowed by it.
    Run(llm, policies, trace_dir=trace_dir).start(records[0]["question"])
    report = [{"question": record["question"]} for record in records]
    finals = {}
    for attempt in ("first", "second"):
        for number, record in enumerate(records):
            run = Run(llm, policies, trace_dir=trace_dir, cache=cache)
            started = time.perf_counter()
            run.start(record["question"])
            elapsed = time.perf_counter() - started
            report[number][attempt] = {
                "seconds": round(elapsed, 3),
                "outcome": "paused" if run.pending else run.state["final"]["status"],
                "model_calls": sum(e["kind"] == "model_call" for e in run.trace.events),
            }
            finals[attempt, number] = run.state.get("final")
    for number, row in enumerate(report):
        first, second = finals["first", number], finals["second", number]
        # A paused question has no answer to compare.
        row["same_answer"] = first == second if first and second else None
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Also save the report as JSON")
    parser.add_argument(
        "--answers", action="store_true", help="Also measure answers; needs Ollama"
    )
    args = parser.parse_args()
    url = load_settings().redis_url
    questions = [
        json.loads(line)["question"]
        for name in ("dev", "eval")
        for line in (ROOT / f"data/{name}.jsonl").read_text("utf-8").splitlines()
    ]
    queries = [(question, k) for k in (1, 2, 3) for question in questions]
    report = {}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        # A unique copy of the policies keeps these entries apart from the app's.
        root = Path(folder)
        shutil.copytree(ROOT / "data/policies", root / "data/policies")
        shutil.copytree(ROOT / ".runtime/embeddings", root / ".runtime/embeddings")
        policy = root / "data/policies/expenses.txt"
        original = policy.read_text("utf-8")
        policy.write_text(f"{uuid.uuid4().hex}\n{original}", "utf-8")

        index = PolicyIndex(root)
        index.readable_by([]).search("warm up")
        report["speed"] = {"off": timings(index, queries, "off")}
        index.cache = connect(url)
        report["speed"]["miss"] = timings(index, queries, "miss")
        report["speed"]["hit"] = timings(index, queries * 3, "hit")

        if args.answers:
            report["answers"] = answers(index, connect(url, ttl=300), root / "traces")

        index.cache = connect(url, ttl=2)
        steps = [search(index, "expiry check")[1], search(index, "expiry check")[1]]
        time.sleep(2.2)
        steps.append(search(index, "expiry check")[1])
        report["expiry"] = {"ttl_seconds": 2, "before_before_after": steps}

        index.cache = connect(url)
        policy.write_text(
            policy.read_text("utf-8").replace("30 calendar", "45 calendar"), "utf-8"
        )
        changed = PolicyIndex(root, connect(url))
        after = [search(changed), search(changed)]
        report["invalidation"] = {
            "outcomes_after_policy_change": [step[1] for step in after],
            "returns_new_text": "45 calendar days" in str(after[1][0]),
            "index_loaded_before_the_change": search(index)[1],
        }

        index.cache = connect("redis://127.0.0.1:1/0")
        result, outcome, elapsed = search(index)
        report["outage"] = {
            "outcome": outcome,
            "sections_returned": len(result),
            "milliseconds": round(elapsed, 1),
        }
    text = json.dumps(report, indent=2)
    print(text)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
