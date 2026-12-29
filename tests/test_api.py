"""Check the HTTP API and its limits with fake agents and real concurrency."""

import asyncio
import json
import threading
from types import SimpleNamespace

import httpx
import pytest
from test_cache import FakeRedis
from test_graph import EVIDENCE, Agents

from policy_qa import api, metrics, service
from policy_qa.auth import Tokens
from policy_qa.cache import Cache
from policy_qa.config import Settings
from policy_qa.schemas import Evidence

SECRET = "a-secret-that-is-only-used-in-tests"


class SlowAgents(Agents):
    """Hold every question at the first agent until released, and count them."""

    def __init__(self, **options):
        super().__init__(**options)
        self.release = threading.Event()
        self.release.set()
        self.lock, self.active, self.peak = threading.Lock(), 0, 0
        self.fail = False

    def research(self, state):
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            assert self.release.wait(10)
            if self.fail:
                raise ConnectionError("secret address")
            return super().research(state)
        finally:
            with self.lock:
                self.active -= 1


@pytest.fixture
def server(monkeypatch, tmp_path):
    """Return a function that runs a test against the API with chosen settings."""
    agents = SlowAgents()
    policies = SimpleNamespace(
        corpus_hash="policies",
        access="everyone",
        versions=["one"],
        documents={e["chunk_id"]: Evidence(**e) for e in EVIDENCE},
    )
    index = SimpleNamespace(readable_by=lambda groups: policies)
    users = tmp_path / "users.json"
    users.write_text(json.dumps({"maya": {"password_hash": "", "groups": []}}))
    llm = SimpleNamespace(model="fake", digest="one", settings=Settings())
    monkeypatch.setattr(service, "ROOT", tmp_path)
    monkeypatch.setattr(service, "Agents", lambda *args: agents)
    monkeypatch.setattr(api, "ensure_telemetry", lambda name: None)
    monkeypatch.setattr(api, "PolicyIndex", lambda cache, uploads: index)
    monkeypatch.setattr(api, "open_uploads", lambda: None)
    monkeypatch.setattr(api, "Ollama", lambda: llm)

    accounts = {"POLICY_AUTH_SECRET": SECRET, "POLICY_USERS_FILE": users}
    headers = {"Authorization": f"Bearer {Tokens(SECRET, 5).create('maya')}"}

    def run(test, cache=None, **settings):
        monkeypatch.setattr(api, "open_cache", lambda: cache)
        monkeypatch.setattr(
            api, "load_settings", lambda: Settings(**accounts, **settings)
        )

        async def main():
            transport = httpx.ASGITransport(app=api.app, raise_app_exceptions=False)
            async with (
                api.lifespan(api.app),
                httpx.AsyncClient(
                    transport=transport, base_url="http://api", headers=headers
                ) as client,
            ):
                try:
                    await test(client)
                finally:
                    agents.release.set()

        asyncio.run(main())

    run.agents, run.runs = agents, tmp_path / "results/traces"
    return run


def ask(client, question="When is my travel claim due?"):
    return client.post("/questions", json={"question": question})


async def until(condition):
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.005)


def rejected(reason):
    return metrics.REGISTRY.get_sample_value(
        "policy_api_rejected_total", {"reason": reason}
    )


def test_answer_includes_its_sources(server):
    async def check(client):
        response = await ask(client)
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "answered"
        assert body["answer"] == "Within 30 calendar days."
        assert body["sources"] == EVIDENCE

    server(check)


def test_clarification_is_continued_with_one_reply(server):
    server.agents.clarify = True

    async def check(client):
        paused = (await ask(client)).json()
        assert paused["status"] == "needs_clarification"
        assert paused["clarification"]["options"] == ["Travel", "Medical"]
        url = f"/questions/{paused['run_id']}/reply"
        blank = await client.post(url, json={"action": "correct", "text": " "})
        assert blank.status_code == 422
        answer = await client.post(url, json={"action": "correct", "text": "Travel"})
        assert answer.json()["status"] == "answered"
        again = await client.post(url, json={"action": "correct", "text": "Medical"})
        assert again.status_code == 404

    server(check)


def test_clarification_can_be_cancelled(server):
    server.agents.clarify = True

    async def check(client):
        run_id = (await ask(client)).json()["run_id"]
        response = await client.post(
            f"/questions/{run_id}/reply", json={"action": "cancel"}
        )
        assert response.json()["status"] == "cancelled"

    server(check)


@pytest.mark.parametrize("question", ["", "   ", "x" * 2001])
def test_invalid_question_is_refused_before_any_work(server, question):
    async def check(client):
        assert (await ask(client, question)).status_code == 422
        assert not server.runs.exists()

    server(check)


def test_requests_beyond_the_queue_are_refused_at_once(server):
    server.agents.release.clear()
    before = rejected("queue_full")

    async def check(client):
        limiter = api.app.state.limiter
        running = asyncio.create_task(ask(client))
        await until(lambda: server.agents.active == 1)
        waiting = asyncio.create_task(ask(client))
        await until(lambda: limiter._waiting == 1)
        # The first question is still running, so these replies did not wait for it.
        refused = await asyncio.gather(*(ask(client) for _ in range(5)))
        assert {r.status_code for r in refused} == {503}
        assert int(refused[0].headers["retry-after"]) > 0
        assert (await client.get("/health")).status_code == 200
        # Refused requests leave no run behind; only the running question has one.
        assert len(list(server.runs.iterdir())) == 1
        server.agents.release.set()
        assert (await running).status_code == 200
        assert (await waiting).status_code == 200
        assert server.agents.peak == 1

    server(check, POLICY_API_MAX_ACTIVE=1, POLICY_API_MAX_WAITING=1)
    assert rejected("queue_full") == before + 5


def test_configured_number_of_questions_run_together(server):
    server.agents.release.clear()

    async def check(client):
        tasks = [asyncio.create_task(ask(client)) for _ in range(5)]
        await until(lambda: server.agents.active == 3)
        server.agents.release.set()
        assert {r.status_code for r in await asyncio.gather(*tasks)} == {200}
        assert server.agents.peak == 3

    server(check, POLICY_API_MAX_ACTIVE=3, POLICY_API_MAX_WAITING=2)


def test_waiting_has_a_time_limit(server):
    server.agents.release.clear()
    before = rejected("wait_timeout")

    async def check(client):
        running = asyncio.create_task(ask(client))
        await until(lambda: server.agents.active == 1)
        assert (await ask(client)).status_code == 503
        server.agents.release.set()
        assert (await running).status_code == 200
        assert (await ask(client)).status_code == 200

    server(check, POLICY_API_WAIT_SECONDS=0.05)
    assert rejected("wait_timeout") == before + 1


def test_stored_answer_does_not_wait_for_the_model(server):
    async def check(client):
        assert (await ask(client)).status_code == 200
        server.agents.release.clear()
        running = asyncio.create_task(ask(client, "Another question"))
        await until(lambda: server.agents.active == 1)
        assert (await ask(client)).json()["status"] == "answered"
        assert (await ask(client, "A third question")).status_code == 503
        server.agents.release.set()
        await running

    server(check, cache=Cache(FakeRedis(), 60), POLICY_API_MAX_WAITING=0)


def test_failed_question_frees_its_slot_and_hides_the_error(server):
    server.agents.fail = True

    async def check(client):
        response = await ask(client)
        assert response.status_code == 500
        assert "secret" not in response.text
        server.agents.fail = False
        assert (await ask(client)).status_code == 200

    server(check, POLICY_API_MAX_WAITING=0)


def test_reply_refused_when_busy_can_be_sent_again(server):
    server.agents.clarify = True

    async def check(client):
        url = f"/questions/{(await ask(client)).json()['run_id']}/reply"
        server.agents.release.clear()
        running = asyncio.create_task(ask(client))
        await until(lambda: server.agents.active == 1)
        body = {"action": "correct", "text": "Travel"}
        assert (await client.post(url, json=body)).status_code == 503
        server.agents.release.set()
        await running
        assert (await client.post(url, json=body)).json()["status"] == "answered"

    server(check, POLICY_API_MAX_WAITING=0)


def test_paused_questions_are_limited(server, monkeypatch):
    monkeypatch.setattr(api, "MAX_PAUSED", 1)
    server.agents.clarify = True

    async def check(client):
        first, second = [(await ask(client)).json()["run_id"] for _ in range(2)]
        assert list(api.app.state.paused) == [second]
        response = await client.post(
            f"/questions/{first}/reply", json={"action": "cancel"}
        )
        assert response.status_code == 404

    server(check)


def test_metrics_are_published(server):
    async def check(client):
        response = await client.get("/metrics")
        assert "policy_api_waiting 0.0" in response.text

    server(check)
