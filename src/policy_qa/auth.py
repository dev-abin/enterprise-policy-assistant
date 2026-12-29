"""Check who is asking: user accounts, passwords, and sign-in tokens.

What a user may read is decided in retrieval.py.
"""

import json
import logging
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import bcrypt
import jwt
from pydantic import BaseModel, ConfigDict

from . import metrics

logger = logging.getLogger(__name__)

MIN_SECRET_LENGTH = 32
MIN_PASSWORD_LENGTH = 12
# bcrypt cannot use more than this.
MAX_PASSWORD_BYTES = 72
ALGORITHM = "HS256"
# Checked when the user does not exist, so that both cases take equally long.
UNKNOWN_USER_HASH = bcrypt.hashpw(os.urandom(16).hex().encode(), bcrypt.gensalt())


class User(BaseModel):
    """A person who has signed in, and the groups they belong to."""

    model_config = ConfigDict(frozen=True)

    name: str
    groups: tuple[str, ...] = ()


class Users:
    """Read and change the accounts in a JSON file.

    The file is read each time, so a removed user or group takes effect at once.
    """

    def __init__(self, path):
        """Use this file, which does not have to exist yet."""
        self.path = Path(path)

    def _load(self):
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}

    def _save(self, accounts):
        # Replace the file in one step, so that readers never see half of it.
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(accounts, indent=2) + "\n", encoding="utf-8")
        temporary.replace(self.path)

    def find(self, name):
        """Return the user with their current groups, or None."""
        account = self._load().get(name)
        return User(name=name, groups=account["groups"]) if account else None

    def all(self):
        """Return every user."""
        return [User(name=n, groups=a["groups"]) for n, a in self._load().items()]

    def check_password(self, name, password):
        """Return the user if the password is correct, otherwise None."""
        account = self._load().get(name)
        stored = account["password_hash"].encode() if account else UNKNOWN_USER_HASH
        given = password.encode()
        correct = bcrypt.checkpw(given[:MAX_PASSWORD_BYTES], stored)
        if not account or not correct or len(given) > MAX_PASSWORD_BYTES:
            metrics.AUTH_REFUSED.labels("password").inc()
            # Not the name: people sometimes type their password into that field.
            logger.warning("Sign-in refused: password")
            return None
        return User(name=name, groups=account["groups"])

    def add(self, name, password, groups=()):
        """Create a user, or replace the password and groups of an existing one."""
        if not name.strip():
            raise ValueError("Enter a user name")
        if len(password) < MIN_PASSWORD_LENGTH:
            raise ValueError(f"Use at least {MIN_PASSWORD_LENGTH} characters")
        if len(password.encode()) > MAX_PASSWORD_BYTES:
            raise ValueError(f"Use at most {MAX_PASSWORD_BYTES} bytes")
        hashed = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
        account = {"password_hash": hashed, "groups": sorted(set(groups))}
        self._save({**self._load(), name: account})

    def set_groups(self, name, groups):
        """Change a user's groups and return whether they exist."""
        accounts = self._load()
        if name not in accounts:
            return False
        accounts[name]["groups"] = sorted(set(groups))
        self._save(accounts)
        return True

    def remove(self, name):
        """Delete a user and return whether they existed."""
        accounts = self._load()
        existed = accounts.pop(name, None) is not None
        if existed:
            self._save(accounts)
        return existed


class Tokens:
    """Create and check signed tokens that stand in for a password."""

    def __init__(self, secret, minutes):
        """Refuse a missing or short secret, because tokens could then be forged."""
        if len(secret) < MIN_SECRET_LENGTH:
            raise ValueError(
                f"Set POLICY_AUTH_SECRET to at least {MIN_SECRET_LENGTH} random characters"
            )
        self._secret, self.minutes = secret, minutes

    def create(self, name):
        """Return a token for this user that expires.

        Groups are left out: a token is only signed, not encrypted, and its
        contents would be out of date when a group changes.
        """
        now = datetime.now(UTC)
        claims = {"sub": name, "iat": now, "exp": now + timedelta(minutes=self.minutes)}
        return jwt.encode(claims, self._secret, algorithm=ALGORITHM)

    def read(self, token):
        """Return the user name in a valid token, otherwise None."""
        try:
            claims = jwt.decode(
                token,
                self._secret,
                algorithms=[ALGORITHM],
                options={"require": ["exp", "sub"]},
            )
        except jwt.InvalidTokenError:
            return None
        return claims["sub"]
