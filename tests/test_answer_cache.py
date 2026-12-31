"""Check when a verified answer is reused, using fake agents and a fake Redis."""

import json
from types import SimpleNamespace

import pytest
from test_cache import FakeRedis
from test_graph import EVIDENCE, Agents

from policy_qa import cache as cache_module
from policy_qa import metrics, service
from policy_qa.cache import Cache
from policy_qa.config import Settings
from policy_qa.schemas import Evidence

QUESTION = "When is my secret trip claim due?"


class Workflow:
    """Ask questions with shared agents and cache, one run per question."""

    def __init__(self, monkeypatch, tmp_path):
        self.agents, self.redis = Agents(), FakeRedis()
        self.cache = Cache(self.redis, 60)
        self.llm = SimpleNamespace(model="fake", digest="one", settings=Settings())
        self.index = SimpleNamespace(
            corpus_hash="policies-one",
            access="everyone",
            documents={e["chunk_id"]: Evidence(**e) for e in EVIDENCE},
        )
        self.trace_dir = tmp_path
        monkeypatch.setattr(service, "Agents", lambda *args: self.agents)

    def ask(self, question=QUESTION, **options):
        """Return the finished run and whether any agent worked on it."""
        before = len(self.agents.calls)
        run = service.Run(
            self.llm,
            self.index,
            trace_dir=self.trace_dir,
            **{"cache": self.cache, **options},
        )
        run.start(question)
        return run, len(self.agents.calls) > before


@pytest.fixture
def workflow(monkeypatch, tmp_path):
    return Workflow(monkeypatch, tmp_path)


def count(outcome):
    return metrics.REGISTRY.get_sample_value(
        "policy_answer_cache_total", {"outcome": outcome}
    )


def test_repeated_question_reuses_the_answer_without_agents(workflow):
    misses, hits = count("miss"), count("hit")
    first, _ = workflow.ask()
    second, agents_ran = workflow.ask()
    assert not agents_ran
    assert second.state["final"] == first.state["final"]
    assert second.state["evidence"] == EVIDENCE
    assert (count("miss"), count("hit")) == (misses + 1, hits + 1)


def test_reused_answer_is_logged_with_its_original_run(workflow):
    first, _ = workflow.ask()
    second, _ = workflow.ask()
    # A copy of a copy still leads to the run that has the evidence and review.
    third, _ = workflow.ask()
    for run in (second, third):
        assert [e["kind"] for e in run.trace.events] == [
            "metadata",
            "question",
            "metadata",
            "final",
        ]
        assert run.trace.events[2]["payload"]["original_run_id"] == first.id


def test_case_and_spaces_are_ignored_but_wording_is_not(workflow):
    workflow.ask("When is my travel claim due?")
    assert not workflow.ask("  when is my  TRAVEL claim due?\n")[1]
    assert workflow.ask("When is my medical claim due?")[1]


@pytest.mark.parametrize(
    "change", ["policies", "access", "model", "settings", "verifier", "prompts"]
)
def test_any_change_behind_the_answer_runs_the_agents(workflow, monkeypatch, change):
    workflow.ask()
    if change == "policies":
        workflow.index.corpus_hash = "policies-two"
    elif change == "access":
        workflow.index.access = "hr"
    elif change == "model":
        workflow.llm.digest = "two"
    elif change == "settings":
        workflow.llm.settings = Settings(POLICY_TEMPERATURE=0.5)
    elif change == "verifier":
        workflow.llm.settings = Settings(POLICY_VERIFY_ANSWERS=True)
    else:
        monkeypatch.setattr(cache_module, "PROMPTS_HASH", "edited")
    assert workflow.ask()[1]


def test_rejected_answer_is_not_stored(workflow):
    workflow.llm.settings = Settings(POLICY_VERIFY_ANSWERS=True)
    workflow.agents.verdict = "abstain"
    run, _ = workflow.ask()
    assert run.state["final"]["status"] == "abstained"
    assert not workflow.redis.values


def test_answer_that_needed_a_clarification_is_not_stored(workflow):
    workflow.agents.clarify = True
    run, _ = workflow.ask()
    assert run.pending
    run.resume("Travel")
    assert run.state["final"]["status"] == "answered"
    assert not workflow.redis.values
    assert workflow.ask()[0].pending


def test_outage_runs_the_agents(workflow):
    workflow.redis.down = True
    errors = count("error")
    run, agents_ran = workflow.ask()
    assert agents_ran
    assert run.state["final"]["status"] == "answered"
    assert count("error") == errors + 1


@pytest.mark.parametrize(
    "stored",
    [
        {"unexpected": "format"},
        {
            "run_id": "old",
            "final": {"status": "answered", "answer": "Old", "source_ids": []},
            "evidence_ids": ["removed/section"],
        },
    ],
)
def test_unusable_entry_is_replaced(workflow, stored):
    workflow.ask()
    key = next(iter(workflow.redis.values))
    workflow.redis.values[key] = json.dumps(stored)
    run, agents_ran = workflow.ask()
    assert agents_ran
    assert run.state["final"]["answer"] == "Within 30 calendar days."
    assert not workflow.ask()[1]


def test_entry_expires_and_contains_no_question_or_policy_text(workflow):
    workflow.ask()
    assert list(workflow.redis.expiry.values()) == [60]
    stored = str(workflow.redis.values)
    assert "secret" not in stored
    assert EVIDENCE[0]["text"] not in stored


def test_answers_are_never_reused_without_a_cache(workflow):
    workflow.ask()
    assert workflow.ask(cache=None)[1]
