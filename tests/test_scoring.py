"""Check the scoring rules and the benchmark questions themselves."""

import json
from collections import Counter

import pytest

from policy_qa.retrieval import ROOT, load_policies
from policy_qa.scoring import (
    contains,
    missing_facts,
    recall,
    reciprocal_rank,
    score_answer,
    unsupported_numbers,
)

RECORDS = [
    json.loads(line)
    for line in (ROOT / "data/benchmark.jsonl").read_text("utf-8").splitlines()
]
SECTIONS = {
    section.chunk_id: section.text
    for policy in load_policies(ROOT).values()
    for section in policy.sections
}


def test_search_scores():
    ranked = ["a", "b", "c", "d"]
    assert recall(["b"], ranked, 1) == 0
    assert recall(["b"], ranked, 3) == 1
    assert recall(["b", "d"], ranked, 3) == 0.5
    assert reciprocal_rank(["b"], ranked) == 0.5
    assert reciprocal_rank(["d", "b"], ranked) == 0.5
    assert reciprocal_rank(["x"], ranked) == 0


@pytest.mark.parametrize(
    "text,wording,expected",
    [
        ("within 3 days", "3 days", True),
        ("within 13 days", "3 days", False),
        ("costs 1,500 euros", "500", False),
        ("up to 50 euros", "50", True),
        ("up to 500 euros", "50", False),
        ("up to 50.", "50", True),
        ("0.30 euros", "0.30", True),
        ("The Line Manager", "line manager", True),
        ("I do not know", "no", False),
        ("must be declined", "decline", False),
    ],
)
def test_wording_is_found_as_whole_words(text, wording, expected):
    assert contains(text, wording) is expected


def test_any_accepted_wording_counts():
    facts = [["1 hour", "one hour"], ["IT service desk"]]
    assert missing_facts("Tell the IT service desk within one hour.", facts) == []
    assert missing_facts("Tell someone within one hour.", facts) == [facts[1]]


def test_numbers_must_come_from_the_sources_or_the_question():
    assert unsupported_numbers("30 days for 7,500 euros", "within 30 days") == ["7,500"]
    assert unsupported_numbers("30 days", "30 days", "7,500") == []


RECORD = {"facts": [["30 days"]], "sources": ["a/b"], "question": "When?"}


def result(answer="Within 30 days.", status="answered", sources=("a/b",), **changes):
    return {
        "final": {"status": status, "answer": answer, "source_ids": list(sources)},
        "evidence": [
            {"chunk_id": "a/b", "text": "within 30 days"},
            {"chunk_id": "a/c", "text": "within 60 days"},
        ],
        "clarified": False,
        **changes,
    }


@pytest.mark.parametrize(
    "record,given,outcome",
    [
        (RECORD, result(), "correct"),
        (RECORD, result("Soon."), "incomplete"),
        (RECORD, result("Within 30 days, or 60 days."), "unsupported_number"),
        (RECORD, result(sources=["a/c"], answer="60 days"), "incomplete"),
        (RECORD, result("30 days", status="abstained"), "not_answered"),
        (RECORD, result(final=None, clarified=True), "still_asking"),
        (RECORD, result(clarified=True), "correct"),
        (RECORD, result("Soon.", clarified=True), "incomplete"),
        ({**RECORD, "reply": "x"}, result(), "did_not_ask"),
        ({**RECORD, "reply": "x"}, result(clarified=True), "correct"),
        ({**RECORD, "sources": ["a/b", "a/c"]}, result(), "missing_citation"),
        ({**RECORD, "abstain": True, "sources": []}, result(), "should_abstain"),
        (
            {**RECORD, "abstain": True, "sources": []},
            result(status="abstained"),
            "correct",
        ),
    ],
)
def test_outcome_of_an_answer(record, given, outcome):
    assert score_answer(record, given)["outcome"] == outcome


@pytest.mark.parametrize(
    "record,clarified,unneeded",
    [
        (RECORD, False, False),
        (RECORD, True, True),
        ({**RECORD, "reply": "x"}, True, False),
    ],
)
def test_unneeded_question_is_noted_separately(record, clarified, unneeded):
    score = score_answer(record, result(clarified=clarified))
    assert score["unneeded_question"] is unneeded
    assert score["outcome"] == "correct"


def test_number_from_the_users_reply_is_supported():
    record = {**RECORD, "if_asked": "It costs 90 euros."}
    given = result("Within 30 days for 90 euros.", clarified=True)
    assert score_answer(record, given)["outcome"] == "correct"


def test_score_shows_whether_the_search_was_the_problem():
    record = {**RECORD, "sources": ["a/x"]}
    assert not score_answer(record, result(status="abstained"))["found_sources"]


@pytest.mark.parametrize("record", RECORDS, ids=lambda r: r["id"])
def test_benchmark_question_is_consistent(record):
    text = " ".join(SECTIONS[source] for source in record["sources"])
    assert bool(record.get("abstain")) == (record["category"] == "missing")
    assert bool(record["sources"]) == (record["category"] != "missing")
    assert ("reply" in record) == (record["category"] == "ambiguous")
    assert not ("reply" in record and "if_asked" in record)
    for accepted in record["facts"]:
        # The reply describes the user's situation and must not give the answer away.
        assert not any(contains(record.get("if_asked", ""), w) for w in accepted)
        assert any(contains(text, wording) for wording in accepted), accepted


def test_benchmark_halves_have_the_same_mix():
    mix = Counter((r["split"], r["category"]) for r in RECORDS)
    for category in {r["category"] for r in RECORDS}:
        assert mix["tune", category] == mix["test", category] > 0
    assert len({r["id"] for r in RECORDS}) == len(RECORDS)
    assert len({r["question"] for r in RECORDS}) == len(RECORDS)


DRAFTS = [
    json.loads(line)
    for line in (ROOT / "data/verifier.jsonl").read_text("utf-8").splitlines()
]


@pytest.mark.parametrize("record", DRAFTS, ids=lambda r: r["id"])
def test_verifier_draft_is_consistent(record):
    draft = record["draft"]
    tuning = {r["question"] for r in RECORDS if r["split"] == "tune"}
    assert record["question"] in tuning
    assert set(draft["source_ids"]) <= set(record["evidence"]) <= set(SECTIONS)
    assert record["accept"] == ("problem" not in record)
    if record["accept"]:
        cited = [SECTIONS[source] for source in draft["source_ids"]]
        assert not unsupported_numbers(draft["answer"], *cited)
