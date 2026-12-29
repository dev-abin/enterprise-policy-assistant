"""Check what is logged, and that log messages never contain user or policy text."""

import io
import logging
from types import SimpleNamespace

import httpx
import pytest
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import (
    InMemoryLogRecordExporter,
    SimpleLogRecordProcessor,
)
from test_telemetry import (  # noqa: F401
    ACCEPT,
    CLARIFY,
    DRAFT,
    QUESTION,
    SEARCH,
    WRITE,
    exporter,
    mock_ollama,
    reply,
    workflow,
)

from policy_qa import logs


@pytest.fixture
def sent(monkeypatch):
    """Attach the real handler to a store in memory, and detach it afterwards."""
    memory = InMemoryLogRecordExporter()
    provider = LoggerProvider(shutdown_on_exit=False)
    provider.add_log_record_processor(SimpleLogRecordProcessor(memory))
    logger = logging.getLogger("policy_qa")
    monkeypatch.setattr(logger, "handlers", [])
    level = logger.level
    logs.attach(provider)
    yield lambda: [r.log_record for r in memory.get_finished_logs()]
    logger.setLevel(level)


def test_question_is_logged_with_its_run_and_trace(sent, exporter, workflow):  # noqa: F811
    run, responses = workflow
    responses.extend([SEARCH, CLARIFY, SEARCH, WRITE, DRAFT, ACCEPT])
    run.start(QUESTION)
    run.resume("Travel")
    messages = sent()
    assert [m.body for m in messages] == ["Question paused", "Question answered"]
    assert {m.attributes["policy.run_id"] for m in messages} == {run.id}
    traces = [
        s.context.trace_id for s in exporter.get_finished_spans() if s.parent is None
    ]
    assert [m.trace_id for m in messages] == traces


def test_failures_are_logged_without_any_text(sent, exporter, workflow):  # noqa: F811
    run, responses = workflow
    invalid = reply(answer="secret draft", source_ids=["invented/id"], abstain=False)
    responses.extend([SEARCH, WRITE, invalid, httpx.ConnectError("secret host")])
    with pytest.raises((ConnectionError, httpx.ConnectError)) as failure:
        run.start(QUESTION)
    logging.getLogger("policy_qa.ui").error("Failed", exc_info=failure.value)
    repair, failed, page = sent()
    assert repair.severity_text == "WARNING"
    assert repair.body.startswith("Invalid writer output in attempt 1: ")
    assert failed.severity_text == "ERROR"
    assert failed.body == f"Question failed: {failure.type.__name__}"
    assert page.attributes == {"error.type": failure.type.__name__}
    everything = str([(m.body, m.attributes) for m in sent()])
    for text in ("secret", "30 days", "calendar", "invented/id"):
        assert text not in everything


@pytest.mark.parametrize("other_output", [False, True])
def test_warnings_appear_once_in_the_program_output(sent, monkeypatch, other_output):
    output = io.StringIO()
    console, _loki = logging.getLogger("policy_qa").handlers
    console.setStream(output)
    others = [logging.StreamHandler(output)] if other_output else []
    monkeypatch.setattr(logging.getLogger(), "handlers", others)
    logging.getLogger("policy_qa.cache").warning("Cache unavailable: %s", "Timeout")
    assert output.getvalue() == "Cache unavailable: Timeout\n"
    assert [m.body for m in sent()] == ["Cache unavailable: Timeout"]


def test_logs_are_off_by_default(monkeypatch):
    monkeypatch.setattr(
        logs, "load_settings", lambda: SimpleNamespace(logs_enabled=False)
    )
    monkeypatch.setattr(
        logs, "OTLPLogExporter", lambda **kwargs: pytest.fail("unexpected exporter")
    )
    logs.ensure_logging("policy_app")
