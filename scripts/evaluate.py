"""Score the search, the verifier, or the complete answers."""

import argparse
import hashlib
import json
import logging
import statistics
import sys
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from policy_qa.agents import Agents
from policy_qa.llm import Ollama
from policy_qa.prompts import PROMPT_VERSION
from policy_qa.retrieval import EMBEDDING_MODEL, PolicyIndex
from policy_qa.scoring import recall, reciprocal_rank, score_answer
from policy_qa.service import Run
from policy_qa.traces import Trace

BENCHMARK = ROOT / "data/benchmark.jsonl"
DRAFTS = ROOT / "data/verifier.jsonl"
logger = logging.getLogger(__name__)


def evaluate_search(records, policies):
    """Search with the user's own words, without the model."""
    rows = []
    for record in records:
        if record.get("abstain"):
            continue
        # A reply adds the detail that the question leaves out.
        query = " ".join(filter(None, (record["question"], record.get("reply"))))
        started = time.perf_counter()
        ranked = [e["chunk_id"] for e in policies.search(query, k=10)]
        rows.append(
            {
                "id": record["id"],
                "split": record["split"],
                "category": record["category"],
                "question": query,
                "sources": record["sources"],
                "ranked": ranked,
                **{
                    f"recall@{k}": recall(record["sources"], ranked, k)
                    for k in (1, 3, 5, 10)
                },
                "reciprocal_rank": reciprocal_rank(record["sources"], ranked),
                "milliseconds": round((time.perf_counter() - started) * 1000, 1),
            }
        )
    return rows


def summarize_search(rows):
    """Average the search scores."""
    names = ("recall@1", "recall@3", "recall@5", "recall@10", "reciprocal_rank")
    return {
        "questions": len(rows),
        **{name: round(statistics.mean(r[name] for r in rows), 3) for name in names},
        "median_ms": statistics.median(r["milliseconds"] for r in rows),
    }


def answer(record, policies, llm):
    """Ask one question, reply once if the assistant asks back, and score the result."""
    started = time.perf_counter()
    row = {key: record[key] for key in ("id", "split", "category", "question")}
    try:
        run = Run(llm, policies, prefix="benchmark", actor="simulated_fixture")
        run.start(record["question"])
        clarified = bool(run.pending)
        asked = run.pending["question"] if run.pending else None
        # "if_asked" answers a question that the assistant should not need to ask.
        reply = record.get("reply") or record.get("if_asked")
        if run.pending and reply:
            run.resume(reply)
        row.update(
            clarified=clarified,
            asked=asked,
            final=None if run.pending else run.state["final"],
            evidence=run.state.get("evidence", []),
            queries=[
                e["payload"]["query"]
                for e in run.trace.events
                if e["kind"] == "tool_call"
            ],
        )
        row.update(score_answer(record, row))
        row["evidence"] = [e["chunk_id"] for e in row["evidence"]]
    except Exception as error:
        logger.exception("Question %s failed", record["id"])
        row.update(outcome="error", error=type(error).__name__)
    row["seconds"] = round(time.perf_counter() - started, 1)
    print(f"{row['id']}  {row['outcome']}", file=sys.stderr, flush=True)
    return row


def summarize_answers(rows):
    """Count the outcomes, the unnecessary questions, and the successful searches."""
    answerable = [r for r in rows if r["category"] != "missing"]
    return {
        "questions": len(rows),
        "correct": sum(r["outcome"] == "correct" for r in rows),
        "unneeded_questions": sum(r.get("unneeded_question", False) for r in rows),
        "correct_without_unneeded_question": sum(
            r["outcome"] == "correct" and not r["unneeded_question"] for r in rows
        ),
        "outcomes": dict(Counter(r["outcome"] for r in rows).most_common()),
        "sources_found": f"{sum(r.get('found_sources', False) for r in answerable)}/{len(answerable)}",
        "correct_by_category": {
            name: f"{sum(r['outcome'] == 'correct' for r in group)}/{len(group)}"
            for name in dict.fromkeys(r["category"] for r in rows)
            for group in [[r for r in rows if r["category"] == name]]
        },
        "median_seconds": statistics.median(r["seconds"] for r in rows),
    }


def review(record, policies, llm):
    """Give the verifier one prepared draft, without the other agents."""
    evidence = [
        policies.documents[source].model_dump() for source in record["evidence"]
    ]
    state = {
        "question": record["question"],
        "evidence": evidence,
        "draft": record["draft"],
    }
    run_id = uuid.uuid4().hex
    trace = Trace(ROOT / f"results/traces/verifier-{run_id}.jsonl", run_id)
    verdict = Agents(llm, policies, trace).verify(state)
    # To confirm that there is no answer, the verifier may also choose abstain.
    accepted = verdict.verdict == "accept" or (
        verdict.verdict == "abstain" and record["draft"]["abstain"]
    )
    return {
        "id": record["id"],
        "question": record["question"],
        "answer": record["draft"]["answer"],
        "problem": record.get("problem"),
        "verdict": verdict.verdict,
        "feedback": verdict.feedback,
        "right": accepted == record["accept"],
    }


def summarize_reviews(rows):
    """Count both kinds of mistakes, since avoiding only one of them is easy."""
    good = [r for r in rows if not r["problem"]]
    bad = [r for r in rows if r["problem"]]
    return {
        "good_drafts_accepted": f"{sum(r['right'] for r in good)}/{len(good)}",
        "bad_drafts_rejected": f"{sum(r['right'] for r in bad)}/{len(bad)}",
        "mistakes": [r["id"] for r in rows if not r["right"]],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", choices=["search", "verifier", "answers"])
    parser.add_argument("--split", choices=["tune", "test", "all"], default="tune")
    parser.add_argument(
        "--only", nargs="+", help="Run only the questions with these IDs"
    )
    parser.add_argument(
        "--parallel",
        type=int,
        default=1,
        help="Questions at once. It should match OLLAMA_NUM_PARALLEL",
    )
    args = parser.parse_args()
    fixture = DRAFTS if args.target == "verifier" else BENCHMARK
    lines = fixture.read_text(encoding="utf-8").splitlines()
    records = [
        record
        for record in map(json.loads, lines)
        if args.split in (record.get("split", args.split), "all")
        and (not args.only or record["id"] in args.only)
    ]
    # No caches: every question must be searched and answered again.
    policies = PolicyIndex().readable_by([])
    report = {
        "target": args.target,
        "fixture_sha256": hashlib.sha256("\n".join(lines).encode()).hexdigest(),
        "corpus_hash": policies.corpus_hash,
        "embedding_model": EMBEDDING_MODEL,
    }
    if args.target == "search":
        rows, summarize = evaluate_search(records, policies), summarize_search
    else:
        llm = Ollama()
        report.update(model=llm.model, digest=llm.digest, prompt_version=PROMPT_VERSION)
        if args.target == "answers":
            report["verify_answers"] = llm.settings.verify_answers
        task, summarize = answer, summarize_answers
        if args.target == "verifier":
            task, summarize = review, summarize_reviews
        with ThreadPoolExecutor(args.parallel) as pool:
            rows = list(pool.map(lambda r: task(r, policies, llm), records))
    if args.target == "verifier":
        report["summary"] = summarize(rows)
    else:
        report["summary"] = {
            split: summarize(group)
            for split in ("tune", "test")
            if (group := [r for r in rows if r["split"] == split])
        }
    report["results"] = rows
    stamp = time.strftime("%Y%m%d-%H%M%S")
    output = ROOT / f"results/benchmark-{args.target}-{stamp}.json"
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["summary"], indent=2))
    print(f"Saved {output}")


if __name__ == "__main__":
    main()
