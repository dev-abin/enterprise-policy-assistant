"""Process uploaded policies in the background with Celery and RabbitMQ.

A job can run twice, for example after a crash. That is safe, because a finished
upload is skipped and an unfinished one is processed from the start.
"""

import logging
import threading
import time
from datetime import UTC, datetime
from functools import partial

from amqp.exceptions import AMQPError
from celery import Celery
from celery.exceptions import Reject
from celery.signals import worker_init, worker_ready, worker_shutdown
from celery.worker.consumer import Consumer
from kombu import Queue
from kombu.exceptions import OperationalError

from . import metrics
from .config import load_settings
from .retrieval import (
    ROOT,
    InvalidPolicy,
    embed_policy,
    load_embedding_model,
    parse_policy,
)
from .telemetry import ensure_telemetry
from .uploads import Uploads

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 5
# How often to look for uploads without progress, and when to queue them again.
CHECK_SECONDS = 60
IDLE_SECONDS = 600

JOBS = Queue(
    "documents",
    queue_arguments={
        "x-queue-type": "quorum",
        # Wait 2, 4, 6... seconds before a job is handed out again.
        "x-delayed-retry-type": "failed",
        "x-delayed-retry-min": 2_000,
        "x-delayed-retry-max": 60_000,
        # Rejected jobs move to the queue below.
        "x-dead-letter-exchange": "",
        "x-dead-letter-routing-key": "documents.failed",
    },
)
# Jobs that were given up. They stay here until scripts/retry_failed.py is run.
DEAD_LETTERS = Queue(
    "documents.failed",
    queue_arguments={"x-queue-type": "quorum", "x-delivery-limit": -1},
)


class JobConsumer(Consumer):
    """A Celery consumer without the extra queues for delayed jobs.

    Celery adds 28 of them for this queue type. RabbitMQ delays the jobs here.
    """

    class Blueprint(Consumer.Blueprint):
        default_steps = tuple(
            step
            for step in Consumer.Blueprint.default_steps
            if "delayed_delivery" not in str(step)
        )


app = Celery("policy_worker", broker=load_settings().queue_url)
app.conf.update(
    task_queues=[JOBS],
    task_default_queue=JOBS.name,
    worker_consumer=JobConsumer,
    task_ignore_result=True,
    # Confirm a job after it finishes, not when it starts, and take one at a time,
    # so that a worker does not hold jobs that another one could do.
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    broker_connection_timeout=2,
    # Wait until RabbitMQ has saved a new job.
    broker_transport_options={"confirm_publish": True},
    # RabbitMQ no longer accepts the temporary queues that this needs.
    worker_enable_remote_control=False,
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
            # Every earlier attempt stopped the worker before it could report back.
            uploads.fail(upload_id, "Processing stopped unexpectedly several times")
            outcome = "abandoned"
        else:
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
            outcome = "abandoned"
        else:
            uploads.wait(upload_id)
            outcome = "retried"
    if job["attempts"] == 1:
        metrics.DOCUMENT_WAIT.observe(waited.total_seconds())
    metrics.DOCUMENT_DURATION.observe(time.perf_counter() - started)
    metrics.DOCUMENTS.labels(outcome).inc()
    level = logging.ERROR if outcome == "abandoned" else logging.INFO
    logger.log(level, "Upload %s: %s", upload_id, outcome)
    return outcome


@app.task(name="process_document")
def process_document(upload_id):
    """Process one upload and tell RabbitMQ what to do with the job."""
    outcome = process(_uploads, _embed, upload_id)
    if outcome in ("retried", "abandoned"):
        # Hand the job out again later, or move it to the dead letters.
        raise Reject(outcome, requeue=outcome == "retried")


def enqueue(upload_id):
    """Add a job for the worker. Raises OperationalError if the queue is unavailable."""
    try:
        process_document.apply_async(
            [upload_id],
            # The second attempt replaces a connection that RabbitMQ has closed.
            retry_policy={"max_retries": 1, "interval_start": 0},
            confirm_timeout=2,
        )
    except (AMQPError, OSError) as error:
        raise OperationalError("The queue is unavailable") from error


def retry_dead_letters(uploads):
    """Queue all given-up jobs again and return the numbers of their uploads."""
    retried = []
    with app.connection_for_read() as connection:
        dead_letters = DEAD_LETTERS(connection.default_channel)
        dead_letters.declare()
        while message := dead_letters.get():
            [upload_id] = message.payload[0]
            if uploads.reopen(upload_id):
                enqueue(upload_id)
                retried.append(upload_id)
            # Removed only now, so that an error above does not lose the job.
            message.ack()
    return retried


@worker_init.connect
def prepare(**_):
    """Open the uploads file and load the embedding model before taking jobs."""
    global _uploads, _embed
    settings = load_settings()
    ensure_telemetry("policy_worker")
    _uploads = Uploads(settings.uploads_file)
    _embed = partial(embed_policy, embedding=load_embedding_model(ROOT))
    metrics.DOCUMENTS_UNFINISHED.set_function(lambda: len(_uploads.unfinished()))
    if settings.metrics_enabled:
        metrics.ensure_metrics_server(settings.worker_metrics_port)


@worker_ready.connect
def begin(**_):
    """Create the queue for given-up jobs and start checking for lost ones."""
    with app.connection_for_write() as connection:
        DEAD_LETTERS(connection.default_channel).declare()
    threading.Thread(target=watch, args=(_uploads, _stopping), daemon=True).start()


def watch(uploads, stopping):
    """Queue uploads again if their job is missing.

    RabbitMQ hands out the jobs of a stopped worker by itself. A job can still be
    missing if RabbitMQ lost its data, or if the app stopped before adding the job.
    """
    while True:
        try:
            for upload_id in uploads.take_idle(IDLE_SECONDS):
                enqueue(upload_id)
        except Exception as error:  # noqa: BLE001 - try again at the next check
            logger.warning("Upload check failed: %s", type(error).__name__)
        if stopping.wait(CHECK_SECONDS):
            return


@worker_shutdown.connect
def stop_watching(**_):
    """End the check when the worker stops."""
    _stopping.set()
