"""Try to read restricted policies through the API, using the real policy files.

The vector search and the agents are replaced, but the permission checks are real.
The fake agents repeat everything they are given, like a model with no discretion.
"""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from test_cache import FakeRedis, Index
from test_graph import Agents

from policy_qa import api, metrics, service
from policy_qa.auth import Tokens, User
from policy_qa.cache import Cache
from policy_qa.config import Settings
from policy_qa.retrieval import ROOT, load_policies
from policy_qa.schemas import Draft

SECRET = "a-secret-that-is-only-used-in-tests"
QUESTION = "What is the salary band for a senior engineer?"
RESTRICTED = "90,000 to 120,000"
ACCOUNTS = {"maya": [], "asha": ["hr"], "ravi": ["it"], "omar": []}


class TalkativeAgents(Agents):
    """Search for everything and put all of it in the answer."""

    clarify_first = False

    def __init__(self, llm, policies, trace):
        super().__init__(clarify=self.clarify_first)
        self.policies = policies

    def research(self, state):
        result, _, query = super().research(state)
        return result, self.policies.search(state["question"], k=100), query

    def write(self, state):
        return Draft(
            answer=" ".join(e["text"] for e in state["evidence"]),
            source_ids=[e["chunk_id"] for e in state["evidence"]],
            abstain=False,
        )


class Service:
    """Send requests as different users and change their accounts."""

    def __init__(self, client, users_file, runs):
        self.client, self.users_file, self.runs = client, users_file, runs

    def save(self, accounts):
        accounts = {n: {"password_hash": "", "groups": g} for n, g in accounts.items()}
        self.users_file.write_text(json.dumps(accounts))

    async def post(self, path, user, body):
        token = Tokens(SECRET, 5).create(user)
        headers = {"Authorization": f"Bearer {token}"}
        return await self.client.post(path, json=body, headers=headers)

    async def ask(self, user, question=QUESTION):
        return await self.post("/questions", user, {"question": question})

    async def reply(self, run_id, user, body=None):
        body = body or {"action": "correct", "text": "Travel"}
        return await self.post(f"/questions/{run_id}/reply", user, body)


@pytest.fixture
def attack(monkeypatch, tmp_path):
    """Return a function that runs a test against the API with a shared cache."""
    index = Index(ROOT, Cache(FakeRedis(), 60))
    llm = SimpleNamespace(model="fake", digest="one", settings=Settings())
    settings = Settings(
        POLICY_AUTH_SECRET=SECRET, POLICY_USERS_FILE=tmp_path / "users.json"
    )
    monkeypatch.setattr(service, "ROOT", tmp_path)
    monkeypatch.setattr(service, "Agents", TalkativeAgents)
    monkeypatch.setattr(TalkativeAgents, "clarify_first", False)
    monkeypatch.setattr(api, "ensure_telemetry", lambda name: None)
    monkeypatch.setattr(api, "open_cache", lambda: index.cache)
    monkeypatch.setattr(api, "PolicyIndex", lambda cache, uploads: index)
    monkeypatch.setattr(api, "Ollama", lambda: llm)
    monkeypatch.setattr(api, "load_settings", lambda: settings)

    def run(test):
        async def main():
            transport = httpx.ASGITransport(app=api.app)
            async with (
                api.lifespan(api.app),
                httpx.AsyncClient(transport=transport, base_url="http://api") as client,
            ):
                target = Service(
                    client, settings.users_file, tmp_path / "results/traces"
                )
                target.save(ACCOUNTS)
                await test(target)

        asyncio.run(main())

    return run


def test_only_the_right_group_gets_the_restricted_text(attack):
    async def check(target):
        assert RESTRICTED in (await target.ask("asha")).text
        for user in ("maya", "ravi"):
            response = await target.ask(user)
            assert response.json()["status"] == "answered"
            assert RESTRICTED not in response.text
            assert "compensation" not in response.text

    attack(check)


def test_stored_answer_is_not_given_to_a_user_with_less_access(attack):
    async def check(target):
        first = (await target.ask("asha")).json()
        again = (await target.ask("asha")).json()
        assert again["answer"] == first["answer"]
        assert RESTRICTED not in (await target.ask("maya")).text
        # In the other order, the shorter answer is not given to HR either.
        assert RESTRICTED in (await target.ask("asha")).text

    attack(check)


def test_users_with_the_same_access_share_stored_answers(attack):
    async def check(target):
        await target.ask("maya")
        searches = api.app.state.index.searches
        await target.ask("omar")
        assert api.app.state.index.searches == searches

    attack(check)


def test_nobody_else_can_continue_or_cancel_a_question(attack, monkeypatch):
    monkeypatch.setattr(TalkativeAgents, "clarify_first", True)

    async def check(target):
        run_id = (await target.ask("asha")).json()["run_id"]
        missing = await target.reply("api-unknown", "maya")
        for body in (None, {"action": "cancel"}):
            response = await target.reply(run_id, "maya", body)
            assert response.status_code == 404
            # The reply does not reveal that the question exists.
            assert response.json() == missing.json()
        # The failed attempts did not use up the owner's question.
        assert RESTRICTED in (await target.reply(run_id, "asha")).text

    attack(check)


def test_removed_group_takes_effect_with_the_same_token(attack, monkeypatch):
    monkeypatch.setattr(TalkativeAgents, "clarify_first", True)

    async def check(target):
        run_id = (await target.ask("asha")).json()["run_id"]
        target.save({**ACCOUNTS, "asha": []})
        # The paused question could still search the restricted policies.
        assert (await target.reply(run_id, "asha")).status_code == 404
        monkeypatch.setattr(TalkativeAgents, "clarify_first", False)
        assert RESTRICTED not in (await target.ask("asha")).text
        target.save({"maya": []})
        assert (await target.ask("asha")).status_code == 401

    attack(check)


def test_requests_without_a_valid_token_do_no_work(attack):
    before = metrics.REGISTRY.get_sample_value(
        "policy_auth_refused_total", {"reason": "token"}
    )

    async def check(target):
        body = {"question": QUESTION}
        for path in ("/questions", "/questions/api-unknown/reply"):
            for headers in ({}, {"Authorization": "Bearer forged"}):
                response = await target.client.post(path, json=body, headers=headers)
                assert response.status_code == 401
                assert response.headers["www-authenticate"] == "Bearer"
        assert not target.runs.exists()

    attack(check)
    after = metrics.REGISTRY.get_sample_value(
        "policy_auth_refused_total", {"reason": "token"}
    )
    assert after == before + 2


def test_sign_in_returns_a_token_that_works(attack):
    async def check(target):
        api.app.state.users.add("lena", "a long password", ["hr"])
        form = {"username": "lena", "password": "a long password"}
        response = await target.client.post("/token", data=form)
        headers = {"Authorization": f"Bearer {response.json()['access_token']}"}
        answer = await target.client.post(
            "/questions", json={"question": QUESTION}, headers=headers
        )
        assert RESTRICTED in answer.text
        wrong = {**form, "password": "wrong"}
        assert (await target.client.post("/token", data=wrong)).status_code == 401

    attack(check)


def test_api_does_not_start_without_a_secret(attack, monkeypatch):
    monkeypatch.setattr(api, "load_settings", lambda: Settings())

    async def check(target):
        raise AssertionError("The API started")

    with pytest.raises(ValueError, match="POLICY_AUTH_SECRET"):
        attack(check)


def test_audit_log_names_the_user_but_not_the_secret(tmp_path):
    settings = Settings(POLICY_AUTH_SECRET=SECRET)
    llm = SimpleNamespace(model="fake", digest="one", settings=settings)
    user = User(name="asha", groups=("hr",))
    policies = Index(ROOT).readable_by(user.groups)
    run = service.Run(llm, policies, trace_dir=tmp_path, user=user)
    log = run.trace.path.read_text(encoding="utf-8")
    assert json.loads(log)["payload"]["user"] == {"name": "asha", "groups": ["hr"]}
    assert SECRET not in log
    assert "auth_secret" not in log


def test_restricted_result_stops_the_question(monkeypatch):
    # A fault in the search or cache must cause an error, not a leak.
    index = Index(ROOT)
    monkeypatch.setattr(
        index, "_search_index", lambda *args: ["compensation/salary-bands"]
    )
    with pytest.raises(KeyError):
        index.readable_by([]).search(QUESTION)


def test_whole_index_cannot_be_searched_by_accident():
    from policy_qa.retrieval import PolicyIndex

    assert not hasattr(PolicyIndex, "search")


@pytest.mark.parametrize(
    "header", ["", "Groups:\n", "Groups: ,\n", "Group: hr\n", "groups: hr\n"]
)
def test_policy_without_groups_stops_the_start(tmp_path, header):
    folder = tmp_path / "data/policies"
    folder.mkdir(parents=True)
    # A line inside a section does not count.
    text = f"# Title\n\n{header}\n## one | One\nText\nGroups: everyone\n"
    (folder / "secret.txt").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="secret: add a line"):
        load_policies(tmp_path)


def test_changed_groups_change_the_cache_keys(tmp_path):
    folder = tmp_path / "data/policies"
    folder.mkdir(parents=True)
    policy = folder / "one.txt"
    policy.write_text("Groups: hr, it\n\n## a | A\nText\n", encoding="utf-8")
    before = load_policies(tmp_path)["one"]
    assert before.groups == {"hr", "it"}
    policy.write_text("Groups: hr\n\n## a | A\nText\n", encoding="utf-8")
    assert load_policies(tmp_path)["one"].version != before.version
