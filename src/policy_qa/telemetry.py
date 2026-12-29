"""OpenTelemetry spans for single requests. Never record user or policy text."""

from contextlib import contextmanager
from threading import Lock

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Link, Status, StatusCode

from .config import load_settings
from .logs import ensure_logging

_lock = Lock()
_provider = None
# Records nothing until tracing is enabled.
_tracer = trace.NoOpTracer()


def ensure_telemetry(service_name):
    """Start sending traces and logs, each only if it is enabled."""
    ensure_tracing(service_name)
    ensure_logging(service_name)


def ensure_tracing(service_name):
    """Start sending spans to Tempo once per process, if tracing is enabled."""
    global _provider, _tracer
    settings = load_settings()
    if not settings.tracing_enabled:
        return
    with _lock:
        if _provider is not None:
            return
        _provider = TracerProvider(
            resource=Resource.create({"service.name": service_name})
        )
        # Spans are sent from a background thread, so Tempo cannot slow a question.
        _provider.add_span_processor(
            BatchSpanProcessor(
                OTLPSpanExporter(
                    endpoint=settings.tracing_endpoint, insecure=True, timeout=5
                )
            )
        )
        _tracer = _provider.get_tracer("policy_qa")


@contextmanager
def span(name, attributes=None, link=None):
    """Time one step as a child of the current span."""
    with _tracer.start_as_current_span(
        name,
        attributes=attributes,
        links=[Link(link)] if link else None,
        record_exception=False,
        set_status_on_exception=False,
    ) as current:
        try:
            yield current
        except Exception as error:
            mark_error(current, error)
            raise


def mark_error(current, error):
    """Mark a span as failed by error type; messages can contain user text."""
    current.set_attribute("error.type", type(error).__name__)
    current.set_status(Status(StatusCode.ERROR, type(error).__name__))


def set_attribute(name, value):
    """Describe the current span from code that did not open it."""
    trace.get_current_span().set_attribute(name, value)


def add_event(name):
    """Mark a moment on the current span."""
    trace.get_current_span().add_event(name)
