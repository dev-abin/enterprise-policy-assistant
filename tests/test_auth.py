"""Check accounts, passwords, and tokens, including forged ones."""

import base64
import json
import time

import bcrypt
import jwt
import pytest

from policy_qa import auth, metrics
from policy_qa.auth import Tokens, User, Users

SECRET = "a-secret-that-is-only-used-in-tests"
PASSWORD = "correct horse battery"


@pytest.fixture
def users(tmp_path, monkeypatch):
    # The lowest cost keeps the tests fast. Real accounts use the default.
    salt = bcrypt.gensalt
    monkeypatch.setattr(auth.bcrypt, "gensalt", lambda: salt(rounds=4))
    users = Users(tmp_path / "users.json")
    users.add("asha", PASSWORD, ["hr", "hr", "audit"])
    return users


def refused(reason):
    return metrics.REGISTRY.get_sample_value(
        "policy_auth_refused_total", {"reason": reason}
    )


def test_correct_password_returns_the_user_and_groups(users):
    assert users.check_password("asha", PASSWORD) == User(
        name="asha", groups=("audit", "hr")
    )


@pytest.mark.parametrize(
    "name,password",
    [
        ("asha", "wrong"),
        ("asha", ""),
        ("asha", PASSWORD + " "),
        ("ASHA", PASSWORD),
        ("nobody", PASSWORD),
        ("", ""),
        ("asha", "x" * 1000),
        ("asha", "a\x00b"),
    ],
)
def test_wrong_name_or_password_is_refused_and_counted(users, name, password):
    before = refused("password")
    assert users.check_password(name, password) is None
    assert refused("password") == before + 1


def test_unknown_user_takes_as_long_as_a_wrong_password(users, monkeypatch):
    checked = []
    monkeypatch.setattr(auth.bcrypt, "checkpw", lambda *args: checked.append(args))
    users.check_password("asha", "wrong")
    users.check_password("nobody", "wrong")
    assert len(checked) == 2


def test_long_password_is_not_accepted_by_its_first_part(users):
    longest = "p" * auth.MAX_PASSWORD_BYTES
    users.add("ravi", longest)
    assert users.check_password("ravi", longest)
    assert users.check_password("ravi", longest + "extra") is None


def test_password_is_not_stored(users):
    assert PASSWORD not in users.path.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "name,password", [("", PASSWORD), ("x", "short"), ("x", "x" * 73)]
)
def test_unsafe_account_is_not_saved(users, name, password):
    with pytest.raises(ValueError):
        users.add(name, password)
    assert [user.name for user in users.all()] == ["asha"]


def test_removed_user_is_no_longer_found(users):
    assert users.remove("asha")
    assert not users.remove("asha")
    assert users.find("asha") is None
    assert users.check_password("asha", PASSWORD) is None


def test_no_accounts_file_means_nobody_can_sign_in(tmp_path):
    assert Users(tmp_path / "missing.json").check_password("asha", PASSWORD) is None


def test_token_names_its_user_and_shows_no_groups():
    token = Tokens(SECRET, 5).create("asha")
    assert Tokens(SECRET, 5).read(token) == "asha"
    assert set(jwt.decode(token, options={"verify_signature": False})) == {
        "sub",
        "iat",
        "exp",
    }


def encode(part):
    raw = json.dumps(part).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def forged_tokens():
    later = int(time.time()) + 600
    claims = {"sub": "asha", "exp": later}
    header, _, signature = Tokens(SECRET, 5).create("maya").split(".")
    return {
        "empty": "",
        "not a token": "asha",
        "another secret": jwt.encode(claims, "x" * 40, "HS256"),
        "changed user": f"{header}.{encode(claims)}.{signature}",
        "no signature": f"{encode({'alg': 'none', 'typ': 'JWT'})}.{encode(claims)}.",
        "another algorithm": jwt.encode(claims, SECRET * 2, "HS512"),
        "expired": jwt.encode({"sub": "asha", "exp": later - 700}, SECRET, "HS256"),
        "no expiry": jwt.encode({"sub": "asha"}, SECRET, "HS256"),
        "no user": jwt.encode({"exp": later}, SECRET, "HS256"),
    }


@pytest.mark.parametrize("kind", forged_tokens())
def test_forged_or_expired_token_is_refused(kind):
    assert Tokens(SECRET, 5).read(forged_tokens()[kind]) is None


@pytest.mark.parametrize("secret", ["", "short"])
def test_weak_secret_is_reported_without_showing_it(secret):
    with pytest.raises(ValueError, match="POLICY_AUTH_SECRET") as error:
        Tokens(secret, 5)
    assert "short" not in str(error.value)
