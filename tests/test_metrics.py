"""Check lifecycle accounting across pauses, failures, and invalid submissions."""

from types import SimpleNamespace

import pytest
from prometheus_client import generate_latest

from policy_qa import metrics, service
from policy_qa.config import Settings


def sample(name, **labels):
    return metrics.REGISTRY.get_sample_value(name, labels) or 0


class Graph:
    def __init__(self, results):
        self.results = iter(results)
        self.values = {}

    def invoke(self, value, config):
        result = next(self.results)
        if isinstance(result, Exception):
            raise result
        self.values = result
        return result

    def get_state(self, config):
        return SimpleNamespace(values=self.values)


def run_with(monkeypatch, tmp_path, results):
    monkeypatch.setattr(service, "build_graph", lambda *args: Graph(results))
    llm = SimpleNamespace(model="fake", digest="fake", settings=Settings())
    return service.Run(llm, SimpleNamespace(corpus_hash="fake"), trace_dir=tmp_path)


@pytest.mark.parametrize("terminal", ["answered", "cancelled"])
def test_pause_resume_counts_one_question_and_excludes_human_wait(
    monkeypatch, tmp_path, terminal
):
    run = run_with(
        monkeypatch,
        tmp_path,
        [
            {"__interrupt__": [SimpleNamespace(value={"question": "Which claim?"})]},
            {"final": {"status": terminal}},
        ],
    )
    before = sample("policy_questions_started_total")
    completed = sample("policy_questions_completed_total", outcome=terminal)
    processing = sample("policy_question_processing_seconds_sum", outcome=terminal)
    pauses = sample("policy_clarifications_total")
    # Simulate 98 seconds waiting between two graph invocations (2s + 3s).
    ticks = iter([0, 2, 100, 103])
    monkeypatch.setattr(service.time, "perf_counter", lambda: next(ticks))
    run.start("When should I claim?")
    assert sample("policy_questions_completed_total", outcome=terminal) == completed
    assert sample("policy_active_invocations") == 0
    run.resume("Travel", cancel=terminal == "cancelled")
    assert sample("policy_questions_started_total") == before + 1
    assert sample("policy_clarifications_total") == pauses + 1
    assert sample("policy_questions_completed_total", outcome=terminal) == completed + 1
    assert (
        sample("policy_question_processing_seconds_sum", outcome=terminal)
        == processing + 5
    )
    assert sample("policy_active_invocations") == 0
    with pytest.raises(ValueError, match="No resumable"):
        run.resume("Again")
    assert sample("policy_questions_completed_total", outcome=terminal) == completed + 1


def test_runtime_error_is_counted_and_active_gauge_recovers(monkeypatch, tmp_path):
    run = run_with(monkeypatch, tmp_path, [ConnectionError("synthetic outage")])
    before = sample("policy_questions_completed_total", outcome="error")
    with pytest.raises(ConnectionError):
        run.start("A valid question")
    assert sample("policy_questions_completed_total", outcome="error") == before + 1
    assert sample("policy_active_invocations") == 0


def test_invalid_question_does_not_enter_workflow_metrics(monkeypatch, tmp_path):
    run = run_with(monkeypatch, tmp_path, [])
    before = sample("policy_questions_started_total")
    with pytest.raises(ValueError):
        run.start("")
    assert sample("policy_questions_started_total") == before
    # The metrics registry contains no content, document IDs, run IDs, or URLs.
    text = generate_latest(metrics.REGISTRY).decode()
    assert "synthetic outage" not in text
    assert run.id not in text


def test_exporter_reuses_listener_and_requires_restart_for_port_change(monkeypatch):
    calls = []
    monkeypatch.setattr(metrics, "_server", None)
    monkeypatch.setattr(metrics, "_address", None)
    monkeypatch.setattr(
        metrics,
        "load_settings",
        lambda: SimpleNamespace(
            metrics_enabled=True, metrics_port=8000, bind_address="127.0.0.1"
        ),
    )
    monkeypatch.setattr(
        metrics,
        "start_http_server",
        lambda *args, **kwargs: calls.append((args, kwargs)) or object(),
    )
    metrics.ensure_metrics_server()
    metrics.ensure_metrics_server()
    assert len(calls) == 1
    assert calls[0][1]["addr"] == "127.0.0.1"
    with pytest.raises(RuntimeError, match="restart"):
        metrics.ensure_metrics_server(8001)


def test_disabled_exporter_does_not_open_socket(monkeypatch):
    monkeypatch.setattr(
        metrics, "load_settings", lambda: SimpleNamespace(metrics_enabled=False)
    )
    monkeypatch.setattr(
        metrics,
        "start_http_server",
        lambda *args, **kwargs: pytest.fail("unexpected listener"),
    )
    metrics.ensure_metrics_server()
