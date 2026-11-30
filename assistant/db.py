"""Local job history and atomic SQLite state transitions."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

from .settings import open_private_file


MAX_ACTIVE_JOBS = 8
_MILLISECOND = timedelta(milliseconds=1)

MIGRATIONS = (
    (
        """
        CREATE TABLE jobs (
            sequence INTEGER PRIMARY KEY,
            id TEXT NOT NULL UNIQUE,
            request_id TEXT NOT NULL UNIQUE,
            mode TEXT NOT NULL CHECK (mode IN ('fixture', 'live')),
            question TEXT NOT NULL CHECK (length(question) BETWEEN 1 AND 1200),
            selected_model TEXT NOT NULL,
            source_id TEXT NOT NULL,
            source_url TEXT NOT NULL,
            state TEXT NOT NULL CHECK (state IN ('queued', 'running', 'succeeded', 'failed', 'canceled')),
            stage TEXT NOT NULL,
            created_at TEXT NOT NULL,
            started_at TEXT,
            updated_at TEXT NOT NULL,
            finished_at TEXT,
            attempt INTEGER NOT NULL CHECK (attempt >= 1),
            retry_of TEXT REFERENCES jobs(id),
            answer TEXT,
            evidence TEXT,
            error TEXT,
            model_elapsed_ms INTEGER
        )
        """,
        "CREATE INDEX jobs_state_sequence ON jobs(state, sequence)",
    ),
)


class Conflict(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _decode(row):
    if row is None:
        return None
    job = dict(row)
    del job["sequence"]
    for name in ("evidence", "error"):
        if job[name] is not None:
            job[name] = json.loads(job[name])
    job["elapsed_ms"] = None
    if job["started_at"] is not None:
        start = datetime.fromisoformat(job["started_at"])
        end = datetime.fromisoformat(job["finished_at"] or utc_now())
        job["elapsed_ms"] = max(0, (end - start) // _MILLISECOND)
    return job


class Database:
    def __init__(self, path, mode="fixture"):
        if mode not in ("fixture", "live"):
            raise ValueError("Unknown job mode.")
        self.path = Path(path)
        self.mode = mode
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.close(open_private_file(self.path, create=True))

        with self._connect() as connection, connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("BEGIN IMMEDIATE")
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if not 0 <= version <= len(MIGRATIONS):
                raise RuntimeError("This database schema requires a newer app.")
            for number, statements in enumerate(MIGRATIONS[version:], start=version + 1):
                for statement in statements:
                    connection.execute(statement)
                connection.execute(f"PRAGMA user_version = {number}")

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=3.0)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA secure_delete = ON")
            yield connection
        finally:
            connection.close()

    def _enqueue(
        self, connection, request_id, question, selected_model, source_id, source_url,
        *, attempt=1, retry_of=None,
    ):
        payload = (self.mode, question, selected_model, source_id, source_url, retry_of)
        existing = connection.execute(
            "SELECT * FROM jobs WHERE request_id = ?", (request_id,)
        ).fetchone()
        if existing is not None:
            fields = ("mode", "question", "selected_model", "source_id", "source_url", "retry_of")
            if tuple(existing[field] for field in fields) != payload:
                raise Conflict("request_id_conflict", "This request ID already has a different job.")
            return _decode(existing)

        active = connection.execute(
            "SELECT count(*) FROM jobs WHERE state IN ('queued', 'running')"
        ).fetchone()[0]
        if active >= MAX_ACTIVE_JOBS:
            raise Conflict("queue_full", "The job queue is full. Wait for a job or cancel one.")

        job_id = uuid4().hex
        now = utc_now()
        connection.execute(
            """
            INSERT INTO jobs (
                id, request_id, mode, question, selected_model, source_id, source_url,
                retry_of, attempt, state, stage, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', 'queued', ?, ?)
            """,
            (job_id, request_id, *payload, attempt, now, now),
        )
        return _decode(connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())

    def enqueue(self, request_id, question, selected_model, source_id, source_url):
        with self._connect() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            return self._enqueue(connection, request_id, question, selected_model, source_id, source_url)

    def list_jobs(self, limit=None, offset=0):
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM jobs ORDER BY sequence DESC LIMIT ? OFFSET ?",
                (-1 if limit is None else limit, offset),
            )
            return [_decode(row) for row in rows]

    def export_jobs(self):
        with self._connect() as connection:
            # Keep the complete export on one read snapshot as new jobs arrive.
            connection.execute("BEGIN")
            for row in connection.execute("SELECT * FROM jobs ORDER BY sequence DESC"):
                yield _decode(row)

    def get_job(self, job_id):
        with self._connect() as connection:
            return _decode(connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())

    def cancel(self, job_id):
        now = utc_now()
        with self._connect() as connection, connection:
            connection.execute(
                """
                UPDATE jobs
                SET state = 'canceled', stage = 'canceled', updated_at = ?, finished_at = ?
                WHERE id = ? AND state IN ('queued', 'running')
                """,
                (now, now, job_id),
            )
            return _decode(connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())

    def retry(self, job_id, request_id):
        with self._connect() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            original = connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if original is None:
                return None
            if original["state"] not in ("failed", "canceled") or original["mode"] != self.mode:
                raise Conflict("cannot_retry", "Only failed or canceled jobs from this mode can be retried.")
            return self._enqueue(
                connection, request_id, original["question"], original["selected_model"],
                original["source_id"], original["source_url"],
                attempt=original["attempt"] + 1, retry_of=job_id,
            )

    def delete_history(self):
        with self._connect() as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                active = connection.execute(
                    "SELECT 1 FROM jobs WHERE state IN ('queued', 'running') LIMIT 1"
                ).fetchone()
                if active is not None:
                    raise Conflict("active_jobs", "Cancel active jobs before deleting history.")
                deleted = connection.execute("DELETE FROM jobs").rowcount
            connection.execute("PRAGMA busy_timeout = 0")
            try:
                connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            except sqlite3.OperationalError:
                # Deletion has committed. Another connection may still hold the WAL.
                pass
            return deleted

    def recover_orphaned_jobs(self):
        now = utc_now()
        error = json.dumps({
            "code": "interrupted",
            "message": "The local service stopped before this job finished. Retry to run it again.",
        })
        with self._connect() as connection, connection:
            return connection.execute(
                """
                UPDATE jobs
                SET state = 'failed', stage = 'interrupted', error = ?, updated_at = ?, finished_at = ?
                WHERE state IN ('queued', 'running')
                """,
                (error, now, now),
            ).rowcount

    def claim_next(self):
        with self._connect() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT id FROM jobs
                WHERE state = 'queued' AND mode = ?
                  AND NOT EXISTS (SELECT 1 FROM jobs WHERE state = 'running')
                ORDER BY sequence LIMIT 1
                """,
                (self.mode,),
            ).fetchone()
            if row is None:
                return None
            now = utc_now()
            job_id = row["id"]
            connection.execute(
                """
                UPDATE jobs SET state = 'running', stage = 'fetching', started_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (now, now, job_id),
            )
            return _decode(connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())

    def is_running(self, job_id):
        with self._connect() as connection:
            return connection.execute(
                "SELECT 1 FROM jobs WHERE id = ? AND state = 'running'", (job_id,)
            ).fetchone() is not None

    def record_evidence(self, job_id, evidence):
        with self._connect() as connection, connection:
            return connection.execute(
                """
                UPDATE jobs SET evidence = ?, stage = 'answering', updated_at = ?
                WHERE id = ? AND state = 'running'
                """,
                (json.dumps(evidence), utc_now(), job_id),
            ).rowcount == 1

    def finish(self, job_id, *, answer=None, error=None, model_elapsed_ms=None):
        if (answer is None) == (error is None):
            raise ValueError("A finished job needs an answer or an error.")
        now = utc_now()
        state = "succeeded" if error is None else "failed"
        stage = "complete" if error is None else "failed"
        with self._connect() as connection, connection:
            return connection.execute(
                """
                UPDATE jobs
                SET state = ?, stage = ?, answer = ?, error = ?, model_elapsed_ms = ?,
                    updated_at = ?, finished_at = ?
                WHERE id = ? AND state = 'running'
                """,
                (
                    state, stage, answer, json.dumps(error) if error is not None else None,
                    model_elapsed_ms, now, now, job_id,
                ),
            ).rowcount == 1
