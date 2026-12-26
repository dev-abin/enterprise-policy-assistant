"""Keep uploaded policies and their progress in a SQLite file.

This file is the record of what was uploaded. The Celery queue only holds the
number of each upload, so a lost or repeated job can always be corrected from here.
"""

import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

import numpy as np
from pydantic import BaseModel

from .config import load_settings
from .retrieval import EVERYONE, InvalidPolicy, load_groups

# Members of this group may upload, but only for groups they belong to.
EDITORS = "editors"
MAX_BYTES = 200_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS uploads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    text TEXT NOT NULL,
    uploaded_by TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'waiting',
    error TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    finished_at TEXT,
    vectors BLOB
)
"""


class Upload(BaseModel):
    """The progress of one uploaded policy, as shown to the person who sent it."""

    id: int
    name: str
    status: Literal["waiting", "processing", "done", "failed"]
    error: str | None = None
    created_at: datetime
    finished_at: datetime | None = None


FIELDS = ", ".join(Upload.model_fields)


def now(seconds_ago=0):
    return (datetime.now(UTC) - timedelta(seconds=seconds_ago)).isoformat()


class Uploads:
    """Record uploads and hand finished ones to the search index."""

    def __init__(self, path):
        """Open the file, creating it on first use."""
        self.path = Path(path)
        self._run(SCHEMA)

    def _run(self, statement, values=()):
        """Run one statement in its own transaction and return any rows."""
        # A connection for each statement works from any thread or process.
        with closing(sqlite3.connect(self.path, timeout=5)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                return connection.execute(statement, values).fetchall()

    def add(self, name, text, user_name):
        """Record a new upload that is waiting for a worker."""
        rows = self._run(
            "INSERT INTO uploads (name, text, uploaded_by, created_at, updated_at)"
            f" VALUES (?, ?, ?, ?, ?) RETURNING {FIELDS}",
            (name, text, user_name, now(), now()),
        )
        return Upload(**rows[0])

    def remove(self, upload_id):
        """Forget an upload that could not be queued."""
        self._run("DELETE FROM uploads WHERE id = ?", (upload_id,))

    def sent_by(self, user_name):
        """Return this person's uploads, newest first."""
        rows = self._run(
            f"SELECT {FIELDS} FROM uploads WHERE uploaded_by = ?"
            " ORDER BY id DESC LIMIT 20",
            (user_name,),
        )
        return [Upload(**row) for row in rows]

    def latest_text(self, name):
        """Return the newest text for this name that has not failed, or None."""
        rows = self._run(
            "SELECT text FROM uploads WHERE name = ? AND status != 'failed'"
            " ORDER BY id DESC LIMIT 1",
            (name,),
        )
        return rows[0]["text"] if rows else None

    def start(self, upload_id):
        """Mark an upload as processing and return it, or None if it is finished."""
        rows = self._run(
            "UPDATE uploads SET status = 'processing', attempts = attempts + 1,"
            " updated_at = ? WHERE id = ? AND status IN ('waiting', 'processing')"
            " RETURNING name, text, attempts, created_at",
            (now(), upload_id),
        )
        return rows[0] if rows else None

    def wait(self, upload_id):
        """Mark an upload as waiting for another attempt."""
        self._run(
            "UPDATE uploads SET status = 'waiting', updated_at = ?"
            " WHERE id = ? AND status = 'processing'",
            (now(), upload_id),
        )

    def publish(self, upload_id, vectors):
        """Save the search vectors and make the policy available, in one step."""
        self._run(
            "UPDATE uploads SET status = 'done', vectors = ?, finished_at = ?"
            " WHERE id = ? AND status = 'processing'",
            (np.asarray(vectors, dtype=np.float32).tobytes(), now(), upload_id),
        )

    def fail(self, upload_id, reason):
        """Give up on an upload and keep the reason for the person who sent it."""
        self._run(
            "UPDATE uploads SET status = 'failed', error = ?, finished_at = ?"
            " WHERE id = ? AND status = 'processing'",
            (reason, now(), upload_id),
        )

    def reopen(self, upload_id):
        """Let a failed upload be processed again. Returns False if it has not failed."""
        rows = self._run(
            "UPDATE uploads SET status = 'waiting', attempts = 0, error = NULL,"
            " finished_at = NULL, updated_at = ? WHERE id = ? AND status = 'failed'"
            " RETURNING id",
            (now(), upload_id),
        )
        return bool(rows)

    def unfinished(self):
        """Return the numbers of all uploads that still need a worker."""
        rows = self._run(
            "SELECT id FROM uploads WHERE status IN ('waiting', 'processing')"
            " ORDER BY id"
        )
        return [row["id"] for row in rows]

    def take_idle(self, seconds):
        """Return unfinished uploads without progress for this long, once per period.

        Marking them in the same step stops two workers from returning the same one.
        """
        rows = self._run(
            "UPDATE uploads SET updated_at = ?"
            " WHERE status IN ('waiting', 'processing') AND updated_at < ?"
            " RETURNING id",
            (now(), now(seconds)),
        )
        return sorted(row["id"] for row in rows)

    def revision(self):
        """Return a number that grows whenever a policy becomes available."""
        rows = self._run("SELECT COUNT(*) AS n FROM uploads WHERE status = 'done'")
        return rows[0]["n"]

    def published(self):
        """Return name, text, and vectors of the newest finished upload per name.

        The newest is the one sent last, even if an older one finished later.
        """
        rows = self._run(
            "SELECT name, text, vectors FROM uploads WHERE id IN"
            " (SELECT MAX(id) FROM uploads WHERE status = 'done' GROUP BY name)"
        )
        return [
            (
                row["name"],
                row["text"],
                np.frombuffer(row["vectors"], dtype=np.float32).reshape(-1, 384),
            )
            for row in rows
        ]


def open_uploads():
    """Open the uploads file if uploads are enabled, otherwise return None."""
    settings = load_settings()
    return Uploads(settings.uploads_file) if settings.uploads_enabled else None


def check_upload(user, filename, data, bundled, uploads):
    """Return the policy name and text if this user may upload this file.

    Everything slow is left to the worker. Raises PermissionError or InvalidPolicy.
    """
    if EDITORS not in user.groups:
        raise PermissionError("Only editors can upload policies")
    name = re.sub(r"\.(txt|md)$", "", filename or "")
    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name) or len(name) > 50:
        raise InvalidPolicy(
            "Name the file with lowercase letters, digits, and hyphens,"
            " such as travel-policy.txt"
        )
    if len(data) > MAX_BYTES:
        raise InvalidPolicy(f"The file is larger than {MAX_BYTES // 1000} KB")
    try:
        text = data.decode("utf-8-sig").replace("\r\n", "\n")
    except UnicodeDecodeError:
        raise InvalidPolicy("The file is not UTF-8 text") from None
    own = {EVERYONE, *user.groups}
    if not load_groups(name, text) <= own:
        raise PermissionError("You can only upload for groups that you belong to")
    earlier = uploads.latest_text(name)
    if earlier is not None:
        groups = load_groups(name, earlier)
    else:
        groups = bundled[name].groups if name in bundled else own
    if not groups & own:
        raise PermissionError("This name is not available")
    return name, text
