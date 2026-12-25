"""Process-local Prometheus metrics. Never label metrics with user content or IDs."""

from threading import Lock

from prometheus_client import (
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    start_http_server,
)

from .config import load_settings

REGISTRY = CollectorRegistry()
BUCKETS = (0.1, 0.5, 1, 2.5, 5, 10, 15, 30, 60, 120, 180, 300, 600)
QUESTIONS = Counter(
    "policy_questions_started",
    "Valid questions started after initialization",
    registry=REGISTRY,
)
COMPLETED = Counter(
    "policy_questions_completed",
    "Terminal workflow outcomes",
    ["outcome"],
    registry=REGISTRY,
)
PROCESSING = Histogram(
    "policy_question_processing_seconds",
    "Completed question processing, excluding human waiting and initialization",
    ["outcome"],
    buckets=BUCKETS,
    registry=REGISTRY,
)
INVOCATIONS = Counter(
    "policy_invocations",
    "Graph start/resume invocations",
    ["outcome"],
    registry=REGISTRY,
)
DURATION = Histogram(
    "policy_invocation_duration_seconds",
    "Graph invocation duration, including errors and pauses",
    buckets=BUCKETS,
    registry=REGISTRY,
)
ACTIVE = Gauge(
    "policy_active_invocations",
    "Graph invocations currently executing, excluding paused questions",
    registry=REGISTRY,
)
CLARIFICATIONS = Counter(
    "policy_clarifications",
    "Invocations paused for human clarification",
    registry=REGISTRY,
)
MODEL_CALLS = Counter(
    "policy_model_calls",
    "Model attempts including output repairs",
    ["role", "outcome"],
    registry=REGISTRY,
)
MODEL_DURATION = Histogram(
    "policy_model_call_duration_seconds",
    "Model attempt duration including output validation",
    ["role"],
    buckets=BUCKETS,
    registry=REGISTRY,
)
REPAIRS = Counter(
    "policy_output_repairs",
    "Additional model attempts scheduled after invalid output",
    ["role"],
    registry=REGISTRY,
)

for outcome in ("answered", "abstained", "cancelled", "error"):
    COMPLETED.labels(outcome)
    PROCESSING.labels(outcome)
    INVOCATIONS.labels(outcome)
INVOCATIONS.labels("paused")
for role in ("researcher", "writer", "verifier"):
    REPAIRS.labels(role)
    MODEL_DURATION.labels(role)
    for outcome in ("success", "invalid", "error"):
        MODEL_CALLS.labels(role, outcome)

_lock = Lock()
_server = None
_address = None


def ensure_metrics_server(port=None):
    """Start once per process across Streamlit reruns; fail visibly on port conflicts."""
    global _server, _address
    settings = load_settings()
    if port is None and not settings.metrics_enabled:
        return
    address = ("127.0.0.1", port if port is not None else settings.metrics_port)
    with _lock:
        if _server is not None:
            if address != _address:
                raise RuntimeError("Metrics address changed; restart the process")
            return
        _server = start_http_server(address[1], addr=address[0], registry=REGISTRY)
        _address = address
