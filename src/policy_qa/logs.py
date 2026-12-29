"""Send the app's own log messages to Loki. Never log user or policy text."""

import logging
from threading import Lock

from opentelemetry._logs import SeverityNumber
from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.resources import Resource

from .config import load_settings

SEVERITY = {
    logging.DEBUG: SeverityNumber.DEBUG,
    logging.INFO: SeverityNumber.INFO,
    logging.WARNING: SeverityNumber.WARN,
    logging.ERROR: SeverityNumber.ERROR,
    logging.CRITICAL: SeverityNumber.FATAL,
}

_lock = Lock()
_provider = None


class LokiHandler(logging.Handler):
    """Pass log messages to OpenTelemetry, which adds the ID of the current trace.

    Of an exception, only the type is sent, because its message and stack trace can
    contain user text. Both still appear in the output of the program.
    """

    def __init__(self, provider):
        """Send messages of level INFO and above through this provider."""
        super().__init__(logging.INFO)
        self._provider = provider

    def emit(self, record):
        """Send one message with its level and the fields given by the caller."""
        attributes = dict(getattr(record, "fields", {}))
        if record.exc_info and record.exc_info[0]:
            attributes["error.type"] = record.exc_info[0].__name__
        self._provider.get_logger(record.name).emit(
            timestamp=int(record.created * 1e9),
            severity_number=SEVERITY.get(record.levelno),
            severity_text=record.levelname,
            body=record.getMessage(),
            attributes=attributes,
        )


def attach(provider):
    """Send the messages of this package, and still show warnings in the output."""
    logger = logging.getLogger("policy_qa")
    logger.setLevel(logging.INFO)
    console = logging.StreamHandler()
    console.setLevel(logging.WARNING)
    # Celery shows every message itself. Without it, Python would show none,
    # because it does that only for programs that have no handler at all.
    console.addFilter(lambda record: not logging.getLogger().handlers)
    logger.addHandler(console)
    logger.addHandler(LokiHandler(provider))


def ensure_logging(service_name):
    """Start sending logs to Loki once per process, if this is enabled."""
    global _provider
    settings = load_settings()
    if not settings.logs_enabled:
        return
    with _lock:
        if _provider is not None:
            return
        _provider = LoggerProvider(
            resource=Resource.create({"service.name": service_name})
        )
        # Logs are sent from a background thread, so Loki cannot slow a question.
        _provider.add_log_record_processor(
            BatchLogRecordProcessor(
                OTLPLogExporter(endpoint=settings.logs_endpoint, timeout=5)
            )
        )
        attach(_provider)
