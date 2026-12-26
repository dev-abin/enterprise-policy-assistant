"""Process uploaded policies in the background with Celery.

A job can run twice, for example after a crash. That is safe, because a finished
upload is skipped and an unfinished one is processed from the start.
"""

import logging
import threading
import time
from datetime import UTC, datetime
from functools import partial

from celery import Celery
from celery.signals import worker_init, worker_ready, worker_shutdown

from . import metrics
from .config import load_settings
from .retrieval import (
    ROOT,
    InvalidPolicy,
    embed_policy,
    load_embedding_model,
    parse_policy,
)
from .uploads import Uploads

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 5
# How often to look for uploads without progress, and when to queue them again.
CHECK_SECONDS = 60
IDLE_SECONDS = 600

app = Celery("policy_worker", broker=load_settings().queue_url)
app.conf.update(
    task_default_queue="documents",
    task_ignore_result=True,
    # Confirm a job after it finishes, not when it starts, and take one at a time,
    # so that a worker does not hold jobs that another one could do.
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    broker_transport_options={"socket_connect_timeout": 1},
)

# Set when a worker starts. The API and chat page only add jobs.
_uploads = None
_embed = None
_stopping = threading.Event()


def process(uploads, embed, upload_id):
    """Make one upload searchable and return what happened to it."""
    job = uploads.start(upload_id)
    if job is None:
        return "skipped"
    waited = datetime.now(UTC) - datetime.fromisoformat(job["created_at"])
    started = time.perf_counter()
    try:
        if job["attempts"] > MAX_ATTEMPTS:
            raise InvalidPolicy("Processing stopped unexpectedly several times")
        uploads.publish(upload_id, embed(parse_policy(job["name"], job["text"])))
        outcome = "done"
    except InvalidPolicy as error:
        # Trying again cannot help, so tell the person what to correct.
        uploads.fail(upload_id, str(error))
        outcome = "failed"
    except Exception as error:  # noqa: BLE001 - any other problem may be temporary
        # The message could contain policy text, so only its type is logged.
        logger.warning("Upload %s: %s", upload_id, type(error).__name__)
        if job["attempts"] >= MAX_ATTEMPTS:
            uploads.fail(upload_id, "A technical problem occurred. Please upload again")
            outcome = "failed"
        else:
            uploads.wait(upload_id)
            outcome = "retried"
    if job["attempts"] == 1:
        metrics.DOCUMENT_WAIT.observe(waited.total_seconds())
    metrics.DOCUMENT_DURATION.observe(time.perf_counter() - started)
    metrics.DOCUMENTS.labels(outcome).inc()
    return outcome


@app.task(bind=True, name="process_document", max_retries=None)
def process_document(self, upload_id):
    """Process one upload, trying again later after a temporary problem."""
    if process(_uploads, _embed, upload_id) == "retried":
        raise self.retry(countdown=2 ** (self.request.retries + 1))


def enqueue(upload_id):
    """Add a job for the worker. Fails at once if the queue is unavailable."""
    process_document.apply_async([upload_id], retry=False)


@worker_init.connect
def prepare(**_):
    """Open the uploads file and load the embedding model before taking jobs."""
    global _uploads, _embed
    settings = load_settings()
    _uploads = Uploads(settings.uploads_file)
    _embed = partial(embed_policy, embedding=load_embedding_model(ROOT))
    metrics.DOCUMENTS_UNFINISHED.set_function(lambda: len(_uploads.unfinished()))
    if settings.metrics_enabled:
        metrics.ensure_metrics_server(settings.worker_metrics_port)


@worker_ready.connect
def recover(**_):
    """Queue unfinished uploads again, in case a crash or outage lost their jobs."""
    for upload_id in _uploads.unfinished():
        enqueue(upload_id)
    threading.Thread(target=watch, args=(_uploads, _stopping), daemon=True).start()


def watch(uploads, stopping):
    """Queue uploads again if the worker that had them stopped.

    Celery can do this for Redis as well, but not in the mode used on Windows.
    """
    while not stopping.wait(CHECK_SECONDS):
        try:
            for upload_id in uploads.take_idle(IDLE_SECONDS):
                enqueue(upload_id)
        except Exception as error:  # noqa: BLE001 - try again at the next check
            logger.warning("Upload check failed: %s", type(error).__name__)


@worker_shutdown.connect
def stop_watching(**_):
    """End the check when the worker stops."""
    _stopping.set()
