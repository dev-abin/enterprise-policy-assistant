"""Check uploads and the worker, including crashes, repeats, and lost jobs.

One test needs a real RabbitMQ server.
"""

import json
import os
import subprocess
import sys
import threading
import time

import numpy as np
import pytest
from amqp.exceptions import AMQPError
from celery.exceptions import Reject
from fastapi.testclient import TestClient
from kombu.exceptions import OperationalError
from test_cache import Index
from test_permissions import SECRET, TalkativeAgents

from policy_qa import api, service, worker
from policy_qa.auth import Tokens, User
from policy_qa.config import Settings
from policy_qa.retrieval import ROOT, InvalidPolicy, embed_policy, load_policies
from policy_qa.uploads import MAX_BYTES, Uploads, check_upload, now

EDITOR = User(name="asha", groups=("editors", "hr"))
BUNDLED = load_policies(ROOT)


def policy(days=10, groups="everyone"):
    return (
        f"# Remote work\n\nGroups: {groups}\n\n"
        f"## notice | Remote work requests\nAsk {days} days before.\n"
    )


def fake_embed(parsed):
    return np.ones((len(parsed.sections), 384), dtype=np.float32)


@pytest.fixture
def uploads(tmp_path):
    return Uploads(tmp_path / "uploads.sqlite3")


def status(uploads, user="asha"):
    return [entry.status for entry in uploads.sent_by(user)]


def text_of(index, groups=()):
    documents = index.readable_by(groups).documents
    return " ".join(s.text for n, s in documents.items() if n.startswith("remote"))


def test_finished_upload_is_available_without_a_restart(uploads):
    index = Index(ROOT, uploads=uploads)
    before = index.readable_by([])
    entry = uploads.add("remote", policy(), "asha")
    assert entry.status == "waiting"
    assert not text_of(index)
    assert worker.process(uploads, fake_embed, entry.id) == "done"
    assert "10 days" in text_of(index)
    # The new fingerprint stops earlier cached answers from being used.
    assert index.readable_by([]).corpus_hash != before.corpus_hash
    assert uploads.sent_by("asha")[0].finished_at


def test_real_search_finds_the_uploaded_section(uploads):
    from policy_qa.retrieval import PolicyIndex

    index = PolicyIndex(uploads=uploads)
    for number, name, groups in ((10, "remote", "everyone"), (20, "remote-hr", "hr")):
        entry = uploads.add(name, policy(number, groups), "asha")
        embed = lambda parsed: embed_policy(parsed, index._embedding)
        assert worker.process(uploads, embed, entry.id) == "done"
    query = "How early do I ask for remote work?"
    assert index.readable_by([]).search(query)[0]["chunk_id"] == "remote/notice"
    found = {e["document_id"] for e in index.readable_by([]).search(query, k=100)}
    assert "remote-hr" not in found
    assert "remote-hr" in {
        e["document_id"] for e in index.readable_by(["hr"]).search(query, k=100)
    }


def test_replaced_policy_is_used_by_new_questions_only(uploads):
    index = Index(ROOT, uploads=uploads)
    for days in (10, 20):
        entry = uploads.add("expenses", policy(days), "asha")
        running = index.readable_by([])
        worker.process(uploads, fake_embed, entry.id)
    documents = index.readable_by([]).documents
    assert "20 days" in documents["expenses/notice"].text
    # The project's own expenses policy is replaced, not mixed with the new one.
    assert "expenses/travel-deadline" not in documents
    assert "10 days" in running.documents["expenses/notice"].text
    assert "expenses/notice" in {e["chunk_id"] for e in running.search("x", k=100)}


def test_last_upload_wins_even_if_an_earlier_one_finishes_later(uploads):
    index = Index(ROOT, uploads=uploads)
    first, second = (uploads.add("remote", policy(d), "asha").id for d in (10, 20))
    worker.process(uploads, fake_embed, second)
    assert "20 days" in text_of(index)
    worker.process(uploads, fake_embed, first)
    assert "20 days" in text_of(index)


def test_repeated_job_does_nothing(uploads):
    entry = uploads.add("remote", policy(), "asha")
    calls = []

    def embed(parsed):
        calls.append(parsed)
        return fake_embed(parsed)

    outcomes = [worker.process(uploads, embed, entry.id) for _ in range(3)]
    assert outcomes == ["done", "skipped", "skipped"]
    assert len(calls) == 1
    assert worker.process(uploads, embed, 999) == "skipped"


def test_two_workers_with_the_same_job_publish_it_once(uploads):
    index = Index(ROOT, uploads=uploads)
    entry = uploads.add("remote", policy(), "asha")
    both = threading.Barrier(2)

    def embed(parsed):
        both.wait(5)
        return fake_embed(parsed)

    threads = [
        threading.Thread(target=worker.process, args=(uploads, embed, entry.id))
        for _ in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert status(uploads) == ["done"]
    assert uploads.revision() == 1
    assert "10 days" in text_of(index)


def test_crash_leaves_nothing_half_done_and_can_be_repeated(uploads):
    index = Index(ROOT, uploads=uploads)
    entry = uploads.add("remote", policy(), "asha")

    def crash(parsed):
        raise SystemExit  # Not an ordinary error, so the worker cannot handle it.

    with pytest.raises(SystemExit):
        worker.process(uploads, crash, entry.id)
    assert status(uploads) == ["processing"]
    assert not text_of(index)
    assert uploads.unfinished() == [entry.id]
    assert worker.process(uploads, fake_embed, entry.id) == "done"


def test_upload_that_always_crashes_is_given_up(uploads):
    entry = uploads.add("remote", policy(), "asha")
    for _ in range(worker.MAX_ATTEMPTS):
        uploads.start(entry.id)
    assert worker.process(uploads, fake_embed, entry.id) == "abandoned"
    assert "several times" in uploads.sent_by("asha")[0].error


def test_temporary_problem_is_retried_and_then_reported(uploads, caplog):
    entry = uploads.add("remote", policy(), "asha")

    def broken(parsed):
        raise ConnectionError("secret address")

    outcomes = [
        worker.process(uploads, broken, entry.id) for _ in range(worker.MAX_ATTEMPTS)
    ]
    assert outcomes == ["retried"] * (worker.MAX_ATTEMPTS - 1) + ["abandoned"]
    assert "secret" not in uploads.sent_by("asha")[0].error
    assert "secret" not in caplog.text


def test_only_uploads_without_progress_are_queued_again(uploads, monkeypatch):
    waiting, processing, done = (
        uploads.add(name, policy(), "asha").id for name in ("a", "b", "c")
    )
    uploads.start(processing)
    worker.process(uploads, fake_embed, done)
    assert uploads.take_idle(60) == []
    time.sleep(0.05)
    assert uploads.take_idle(0.04) == [waiting, processing]
    # Another worker that checks at the same time does not queue them as well.
    assert uploads.take_idle(0.04) == []


def test_running_worker_continues_after_a_failed_check(uploads, monkeypatch):
    entry = uploads.add("remote", policy(), "asha")
    stopping, queued = threading.Event(), []

    def enqueue(upload_id):
        queued.append(upload_id)
        if len(queued) == 1:
            raise OperationalError("queue unavailable")
        stopping.set()

    monkeypatch.setattr(worker, "enqueue", enqueue)
    monkeypatch.setattr(worker, "CHECK_SECONDS", 0.02)
    monkeypatch.setattr(worker, "IDLE_SECONDS", 0.01)
    worker.watch(uploads, stopping)
    assert queued == [entry.id, entry.id]


@pytest.mark.parametrize(
    "text,reason",
    [
        ("Groups: everyone\n\nNo sections", "no sections"),
        ("Groups: everyone\n\n## Remote work\nText", "section 1"),
        ("Groups: everyone\n\n## notice | Title\n", "section 1"),
        ("Groups: everyone\n\n## a | A\nText\n\n## a | B\nText", "two sections"),
        ("Groups: everyone\n\n## a/b] | A\nText", "section 1"),
    ],
)
def test_unusable_policy_fails_at_once_with_a_reason(uploads, text, reason):
    entry = uploads.add("remote", text, "asha")
    assert worker.process(uploads, fake_embed, entry.id) == "failed"
    assert reason in uploads.sent_by("asha")[0].error


def test_long_section_is_refused(uploads):
    from policy_qa.retrieval import load_embedding_model

    embedding = load_embedding_model(ROOT)
    text = "Groups: everyone\n\n## long | Long\n" + "word " * 300
    entry = uploads.add("remote", text, "asha")
    outcome = worker.process(uploads, lambda p: embed_policy(p, embedding), entry.id)
    assert outcome == "failed"
    assert "split this section" in uploads.sent_by("asha")[0].error


def check(uploads, user=EDITOR, name="remote.txt", text=None):
    data = text if isinstance(text, bytes) else (text or policy()).encode()
    return check_upload(user, name, data, BUNDLED, uploads)


def test_accepted_upload_is_normalized(uploads):
    data = b"\xef\xbb\xbf" + policy().replace("\n", "\r\n").encode()
    assert check(uploads, text=data) == ("remote", policy())


@pytest.mark.parametrize(
    "groups,name,text",
    [
        (("hr",), "remote.txt", policy()),
        ((), "remote.txt", policy()),
        (("editors",), "remote.txt", policy(groups="hr")),
        (("editors", "hr"), "remote.txt", policy(groups="hr, it")),
        # Replacing a policy that the user may not read.
        (("editors",), "compensation.txt", policy()),
        (("editors", "hr"), "administration.txt", policy()),
    ],
)
def test_upload_outside_the_users_groups_is_refused(uploads, groups, name, text):
    with pytest.raises(PermissionError):
        check(uploads, User(name="x", groups=groups), name, text)


def test_waiting_upload_already_protects_its_name(uploads):
    uploads.add("remote", policy(groups="hr"), "asha")
    with pytest.raises(PermissionError):
        check(uploads, User(name="ravi", groups=("editors", "it")))


@pytest.mark.parametrize(
    "name", ["", "../secret.txt", "a/b.txt", "Remote.txt", "a b.txt", "x" * 51, "a].md"]
)
def test_unsafe_name_is_refused(uploads, name):
    with pytest.raises(InvalidPolicy):
        check(uploads, name=name)


@pytest.mark.parametrize(
    "data",
    [b"\xff\xfe\x00", b"no groups line", b"x" * (MAX_BYTES + 1)],
    ids=["not text", "no groups", "too large"],
)
def test_unreadable_file_is_refused(uploads, data):
    with pytest.raises(InvalidPolicy):
        check(uploads, text=data)


@pytest.fixture
def server(monkeypatch, tmp_path, uploads):
    """Return a client for the API and a function that signs a request."""
    settings = Settings(
        POLICY_AUTH_SECRET=SECRET, POLICY_USERS_FILE=tmp_path / "users.json"
    )
    accounts = {"asha": ["editors", "hr"], "maya": [], "eli": ["editors"]}
    settings.users_file.write_text(
        json.dumps({n: {"password_hash": "", "groups": g} for n, g in accounts.items()})
    )

    class Model:
        model, digest, settings = "fake", "one", Settings()

    monkeypatch.setattr(service, "ROOT", tmp_path)
    monkeypatch.setattr(service, "Agents", TalkativeAgents)
    monkeypatch.setattr(TalkativeAgents, "clarify_first", False)
    monkeypatch.setattr(api, "ensure_telemetry", lambda name: None)
    monkeypatch.setattr(api, "open_cache", lambda: None)
    monkeypatch.setattr(api, "open_uploads", lambda: uploads)
    monkeypatch.setattr(api, "PolicyIndex", lambda **options: Index(ROOT, **options))
    monkeypatch.setattr(api, "Ollama", Model)
    monkeypatch.setattr(api, "load_settings", lambda: settings)
    with TestClient(api.app) as client:
        yield client


def signed(name):
    return {"Authorization": f"Bearer {Tokens(SECRET, 5).create(name)}"}


def send(client, name="asha", text=None, filename="remote.txt"):
    files = {"file": (filename, (text or policy()).encode())}
    return client.post("/documents", files=files, headers=signed(name))


def ask(client, name="maya"):
    body = {"question": "How do I request remote work?"}
    return client.post("/questions", json=body, headers=signed(name))


def test_api_accepts_an_upload_before_it_is_processed(server, uploads, monkeypatch):
    queued = []
    monkeypatch.setattr(api, "enqueue", queued.append)
    response = send(server)
    assert response.status_code == 202
    assert response.json()["status"] == "waiting"
    assert queued == [response.json()["id"]]
    # The API reports the backlog, because a stopped worker cannot.
    assert "policy_documents_unfinished 1.0" in server.get("/metrics").text
    assert "10 days" not in ask(server).text
    worker.process(uploads, fake_embed, queued[0])
    assert "10 days" in ask(server).text
    listed = server.get("/documents", headers=signed("asha")).json()
    assert [e["status"] for e in listed] == ["done"]
    # Others cannot see who uploaded what.
    assert server.get("/documents", headers=signed("maya")).json() == []


def test_api_refuses_uploads(server, uploads, monkeypatch):
    monkeypatch.setattr(api, "enqueue", lambda upload_id: pytest.fail("queued"))
    files = {"file": ("remote.txt", b"x")}
    assert server.post("/documents", files=files).status_code == 401
    assert send(server, "maya").status_code == 403
    assert send(server, "eli", policy(groups="hr")).status_code == 403
    assert send(server, text="no groups").status_code == 422
    assert send(server, filename="../users.json").status_code == 422
    assert uploads.unfinished() == []


def test_api_reports_an_unavailable_queue_and_keeps_nothing(
    server, uploads, monkeypatch
):
    def unavailable(upload_id):
        raise OperationalError("secret address")

    monkeypatch.setattr(api, "enqueue", unavailable)
    response = send(server)
    assert response.status_code == 503
    assert "secret" not in response.text
    assert uploads.sent_by("asha") == []


def test_uploads_are_off_by_default(server):
    api.app.state.uploads = None
    assert send(server).status_code == 404


@pytest.mark.parametrize("groups", ["hr", "everyone"])
def test_paused_question_ends_when_its_policy_is_replaced(
    server, uploads, monkeypatch, groups
):
    monkeypatch.setattr(TalkativeAgents, "clarify_first", True)
    first = uploads.add("remote", policy(), "asha")
    worker.process(uploads, fake_embed, first.id)
    run_id = ask(server).json()["run_id"]
    second = uploads.add("remote", policy(20, groups), "asha")
    worker.process(uploads, fake_embed, second.id)
    body = {"action": "correct", "text": "Remote"}
    url = f"/questions/{run_id}/reply"
    assert server.post(url, json=body, headers=signed("maya")).status_code == 404


def test_paused_question_survives_an_unrelated_upload(server, uploads, monkeypatch):
    monkeypatch.setattr(TalkativeAgents, "clarify_first", True)
    run_id = ask(server).json()["run_id"]
    entry = uploads.add("remote", policy(), "asha")
    worker.process(uploads, fake_embed, entry.id)
    body = {"action": "correct", "text": "Remote"}
    url = f"/questions/{run_id}/reply"
    assert server.post(url, json=body, headers=signed("maya")).status_code == 200


@pytest.mark.parametrize("outcome,requeue", [("retried", True), ("abandoned", False)])
def test_unsuccessful_job_is_returned_to_the_queue(monkeypatch, outcome, requeue):
    monkeypatch.setattr(worker, "process", lambda *_: outcome)
    with pytest.raises(Reject) as error:
        worker.process_document(1)
    assert error.value.requeue is requeue


@pytest.mark.parametrize("outcome", ["done", "failed", "skipped"])
def test_finished_job_is_removed_from_the_queue(monkeypatch, outcome):
    monkeypatch.setattr(worker, "process", lambda *_: outcome)
    assert worker.process_document(1) is None


@pytest.mark.parametrize("problem", [ConnectionResetError, TimeoutError, AMQPError])
def test_any_connection_problem_is_reported_as_an_outage(monkeypatch, problem):
    def broken(*_, **__):
        raise problem

    monkeypatch.setattr(worker.process_document, "apply_async", broken)
    with pytest.raises(OperationalError):
        worker.enqueue(1)


def test_only_failed_uploads_can_be_reopened(uploads):
    entry = uploads.add("remote", policy(), "asha")
    assert not uploads.reopen(entry.id)
    uploads.start(entry.id)
    uploads.fail(entry.id, "A technical problem occurred")
    assert uploads.reopen(entry.id)
    reopened = uploads.sent_by("asha")[0]
    assert (reopened.status, reopened.error) == ("waiting", None)
    assert uploads.start(entry.id)["attempts"] == 1
    worker.process(uploads, fake_embed, entry.id)
    assert not uploads.reopen(entry.id)


def test_real_worker_and_queue(monkeypatch, uploads):
    url = os.environ.get("POLICY_TEST_QUEUE_URL")
    if not url:
        pytest.skip("Set POLICY_TEST_QUEUE_URL to run against a RabbitMQ server")
    monkeypatch.setattr(worker.app.conf, "broker_url", url)
    # This upload was recorded some time ago, but its job was lost.
    lost = uploads.add("forgotten", policy(), "asha")
    uploads._run("UPDATE uploads SET updated_at = ?", (now(3600),))
    # This one was given up earlier, so its job is a dead letter.
    given_up = uploads.add("given-up", policy(), "asha")
    uploads.start(given_up.id)
    uploads.fail(given_up.id, "A technical problem occurred")
    with worker.app.connection_for_write() as connection:
        worker.JOBS(connection.default_channel).declare()
        dead_letters = worker.DEAD_LETTERS(connection.default_channel)
        dead_letters.declare()
        worker.enqueue(given_up.id)
        jobs = worker.JOBS(connection.default_channel)
        while (message := jobs.get()) is None:
            time.sleep(0.05)
        message.reject()
        while not dead_letters.queue_declare(passive=True).message_count:
            time.sleep(0.05)
    assert worker.retry_dead_letters(uploads) == [given_up.id]
    assert worker.retry_dead_letters(uploads) == []
    assert lost.id in uploads.unfinished()
    process = subprocess.Popen(
        [sys.executable, str(ROOT / "scripts/run_worker.py")],
        env={
            **os.environ,
            "POLICY_QUEUE_URL": url,
            "POLICY_UPLOADS_FILE": str(uploads.path),
            "POLICY_METRICS_ENABLED": "false",
            "POLICY_TRACING_ENABLED": "false",
            "POLICY_LOGS_ENABLED": "false",
        },
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        entry = uploads.add("remote", policy(), "asha")
        for _ in range(2):
            worker.enqueue(entry.id)
        deadline = time.monotonic() + 60
        while uploads.unfinished() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert process.poll() is None
    finally:
        process.kill()
        process.wait()
    assert status(uploads) == ["done", "done", "done"]
    assert uploads.published()[0][2].shape == (1, 384)
