"""Check the shape of request traces without a model or a running Tempo."""

from types import SimpleNamespace

import httpx
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from test_graph import EVIDENCE
from test_llm import mock_ollama  # noqa: F401

from policy_qa import telemetry
from policy_qa.service import Run

QUESTION = "When is my secret trip claim due?"


@pytest.fixture
def exporter(monkeypatch):
    memory = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(memory))
    monkeypatch.setattr(telemetry, "_tracer", provider.get_tracer("test"))
    return memory


@pytest.fixture
def workflow(mock_ollama, tmp_path):  # noqa: F811
    llm, _requests, responses = mock_ollama
    index = SimpleNamespace(corpus_hash="corpus", search=lambda query, k: EVIDENCE)
    return Run(llm, index, trace_dir=tmp_path), responses


def reply(**fields):
    import json

    return {"message": {"role": "assistant", "content": json.dumps(fields)}}


SEARCH = {
    "message": {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "function": {
                    "name": "search_documents",
                    "arguments": {"query": "secret trip", "k": 3},
                }
            }
        ],
    },
    "load_duration": 1_500_000_000,
}
NO_CLARIFICATION = {"interpretation": "", "question": "Not required", "options": []}
WRITE = reply(
    scope_check="travel",
    action="write",
    source_ids=["expenses/travel"],
    gaps=[],
    clarification=NO_CLARIFICATION,
)
CLARIFY = reply(
    scope_check="unclear",
    action="clarify",
    source_ids=[],
    gaps=[],
    clarification={
        "interpretation": "Unclear",
        "question": "Which claim?",
        "options": ["Travel", "Medical"],
    },
)
DRAFT = reply(answer="30 days", source_ids=["expenses/travel"], abstain=False)
ACCEPT = reply(
    scope_check="travel",
    verdict="accept",
    feedback="",
    source_ids=["expenses/travel"],
    clarification=NO_CLARIFICATION,
)


def tree(spans):
    """Return each span as (name, parent name) in start order."""
    names = {s.context.span_id: s.name for s in spans}
    return [
        (s.name, names[s.parent.span_id] if s.parent else None)
        for s in sorted(spans, key=lambda s: s.start_time)
    ]


def test_question_is_one_trace_covering_retrieval_and_every_agent(exporter, workflow):
    run, responses = workflow
    responses.extend([SEARCH, WRITE, DRAFT, ACCEPT])
    run.start(QUESTION)
    spans = exporter.get_finished_spans()
    assert sorted(tree(spans), key=str) == sorted(
        [
            ("question", None),
            ("researcher", "question"),
            ("model_call", "researcher"),
            ("retrieval", "researcher"),
            ("model_call", "researcher"),
            ("writer", "question"),
            ("model_call", "writer"),
            ("verifier", "question"),
            ("model_call", "verifier"),
        ],
        key=str,
    )
    assert len({s.context.trace_id for s in spans}) == 1
    root = next(s for s in spans if s.name == "question")
    assert root.attributes["policy.run_id"] == run.id
    assert root.attributes["policy.outcome"] == "answered"
    first_call = next(s for s in spans if s.name == "model_call")
    assert first_call.attributes["ollama.load_seconds"] == 1.5
    assert first_call.attributes["gen_ai.usage.output_tokens"] == 8


def test_spans_never_contain_question_policy_or_answer_text(exporter, workflow):
    run, responses = workflow
    invalid = reply(answer="secret draft", source_ids=["invented/id"], abstain=False)
    responses.extend([SEARCH, WRITE, invalid, DRAFT, ACCEPT])
    run.start(QUESTION)
    exported = "".join(s.to_json() for s in exporter.get_finished_spans())
    for text in ("secret", "30 days", "calendar", "invented/id"):
        assert text not in exported


def test_resume_is_a_linked_trace_without_the_waiting_time(exporter, workflow):
    run, responses = workflow
    responses.extend([SEARCH, CLARIFY, SEARCH, WRITE, DRAFT, ACCEPT])
    run.start(QUESTION)
    run.resume("Travel")
    spans = {s.name: s for s in exporter.get_finished_spans() if s.parent is None}
    question, resume = spans["question"], spans["resume"]
    assert question.attributes["policy.outcome"] == "paused"
    assert question.status.status_code is not StatusCode.ERROR
    assert resume.attributes["policy.outcome"] == "answered"
    assert resume.context.trace_id != question.context.trace_id
    assert resume.links[0].context.trace_id == question.context.trace_id
    assert resume.attributes["policy.run_id"] == question.attributes["policy.run_id"]


def test_reused_answer_is_one_span_without_agents(exporter, workflow):
    run, _responses = workflow
    entry = {
        "run_id": "earlier",
        "final": {"status": "answered", "answer": "30 days", "source_ids": []},
        "evidence_ids": [],
    }
    run._policies.documents, run._policies.access = {}, "everyone"
    run._cache = SimpleNamespace(get=lambda key: ("hit", entry))
    run.start(QUESTION)
    (span,) = exporter.get_finished_spans()
    assert span.attributes["policy.answer_cache"] == "hit"
    assert span.attributes["policy.outcome"] == "answered"


def test_output_repair_marks_only_the_invalid_attempt(exporter, workflow):
    run, responses = workflow
    invalid = {"message": {"role": "assistant", "content": "not JSON"}}
    responses.extend([SEARCH, WRITE, invalid, DRAFT, ACCEPT])
    run.start(QUESTION)
    spans = exporter.get_finished_spans()
    calls = [s for s in spans if s.attributes.get("policy.role") == "writer"]
    assert [s.attributes["policy.attempt"] for s in calls] == [1, 2]
    assert [s.attributes["policy.outcome"] for s in calls] == ["invalid", "success"]
    assert calls[0].status.status_code is StatusCode.ERROR
    writer = next(s for s in spans if s.name == "writer")
    assert writer.status.status_code is not StatusCode.ERROR


def test_failure_marks_the_failing_step_and_its_parents(exporter, workflow):
    run, responses = workflow
    responses.extend([SEARCH, WRITE, httpx.ConnectError("secret host")])
    with pytest.raises((ConnectionError, httpx.ConnectError)):
        run.start(QUESTION)
    spans = exporter.get_finished_spans()
    failed = [s.name for s in spans if s.status.status_code is StatusCode.ERROR]
    assert failed == ["model_call", "writer", "question"]
    root = next(s for s in spans if s.name == "question")
    assert root.attributes["policy.outcome"] == "error"
    assert "secret" not in "".join(s.to_json() for s in spans)


def test_tracing_is_off_by_default(monkeypatch):
    monkeypatch.setattr(
        telemetry, "load_settings", lambda: SimpleNamespace(tracing_enabled=False)
    )
    monkeypatch.setattr(
        telemetry,
        "OTLPSpanExporter",
        lambda **kwargs: pytest.fail("unexpected exporter"),
    )
    telemetry.ensure_tracing("policy_app")
