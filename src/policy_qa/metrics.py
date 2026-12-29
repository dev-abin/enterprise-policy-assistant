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
RETRIEVAL = Histogram(
    "policy_retrieval_duration_seconds",
    "Policy search duration by cache outcome",
    ["cache"],
    buckets=(0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
    registry=REGISTRY,
)
ANSWER_CACHE = Counter(
    "policy_answer_cache",
    "Answer cache lookups for new questions",
    ["outcome"],
    registry=REGISTRY,
)
API_WAITING = Gauge(
    "policy_api_waiting",
    "API requests waiting for a free slot",
    registry=REGISTRY,
)
API_WAIT = Histogram(
    "policy_api_wait_seconds",
    "Time that accepted API requests waited for a slot",
    buckets=BUCKETS,
    registry=REGISTRY,
)
API_REJECTED = Counter(
    "policy_api_rejected",
    "API requests turned away because the service was busy",
    ["reason"],
    registry=REGISTRY,
)
AUTH_REFUSED = Counter(
    "policy_auth_refused",
    "Sign-ins with a wrong name or password, and requests with an invalid token",
    ["reason"],
    registry=REGISTRY,
)
DOCUMENTS = Counter(
    "policy_documents_processed",
    "Attempts to process an uploaded policy",
    ["outcome"],
    registry=REGISTRY,
)
DOCUMENT_WAIT = Histogram(
    "policy_document_wait_seconds",
    "Time from an upload until a worker first started on it",
    buckets=BUCKETS,
    registry=REGISTRY,
)
DOCUMENT_DURATION = Histogram(
    "policy_document_processing_seconds",
    "Duration of each attempt to process an uploaded policy",
    registry=REGISTRY,
)
DOCUMENTS_UNFINISHED = Gauge(
    "policy_documents_unfinished",
    "Uploaded policies that are waiting or being processed",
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
for role in ("researcher", "writer", "verifier"):
    REPAIRS.labels(role)
    MODEL_DURATION.labels(role)
    for outcome in ("success", "invalid", "error"):
        MODEL_CALLS.labels(role, outcome)

for outcome in ("hit", "miss", "error", "off"):
    RETRIEVAL.labels(outcome)
for outcome in ("hit", "miss", "error"):
    ANSWER_CACHE.labels(outcome)
for reason in ("queue_full", "wait_timeout"):
    API_REJECTED.labels(reason)

for outcome in ("done", "failed", "retried", "abandoned"):
    DOCUMENTS.labels(outcome)
for reason in ("password", "token"):
    AUTH_REFUSED.labels(reason)

_lock = Lock()
_server = None
_address = None


def ensure_metrics_server(port=None):
    """Start once per process across Streamlit reruns; fail visibly on port conflicts."""
    global _server, _address
    settings = load_settings()
    if port is None and not settings.metrics_enabled:
        return
    address = (
        settings.bind_address,
        port if port is not None else settings.metrics_port,
    )
    with _lock:
        if _server is not None:
            if address != _address:
                raise RuntimeError("Metrics address changed; restart the process")
            return
        _server = start_http_server(address[1], addr=address[0], registry=REGISTRY)
        _address = address
