import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import stat
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from assistant.db import Conflict, Database, MAX_ACTIVE_JOBS
from assistant.jobs import Worker
from assistant.model_nvidia import DEFAULT_MODEL, ModelError


QUESTION = "What changed about free threading in Python 3.14?"
SOURCE_ID = "python-314"
SOURCE_URL = "https://docs.python.org/3/whatsnew/3.14.html"
TERMINAL = {"succeeded", "failed", "canceled"}


class JobTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "private" / "jobs.sqlite3"
        self.db = Database(self.path)

    def enqueue(self, request_id="request-1", question=QUESTION):
        return self.db.enqueue(request_id, question, DEFAULT_MODEL, SOURCE_ID, SOURCE_URL)

    def start_worker(self, api_key=None):
        worker = Worker(self.db, self.db.mode, api_key)
        worker.start()
        self.addCleanup(worker.stop)
        return worker

    def settled(self, job_id):
        deadline = monotonic() + 4
        while monotonic() < deadline:
            job = self.db.get_job(job_id)
            if job["state"] in TERMINAL:
                return job
            sleep(0.01)
        self.fail("The local worker did not leave the job in a terminal state.")

    def test_schema_migrates_on_start_and_data_files_are_private(self):
        original = self.enqueue()
        reopened = Database(self.path)
        self.assertEqual(reopened.get_job(original["id"]), original)
        self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        with reopened._connect() as connection, connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(connection.execute("PRAGMA secure_delete").fetchone()[0], 1)
            self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            connection.execute("UPDATE jobs SET stage = 'queued'")
            for suffix in ("-wal", "-shm"):
                sidecar = Path(os.fspath(self.path) + suffix)
                self.assertEqual(stat.S_IMODE(sidecar.stat().st_mode), 0o600)
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("UPDATE jobs SET retry_of = 'nonexistent'")

    def test_future_schema_fails_without_resetting_history(self):
        original = self.enqueue()
        with self.db._connect() as connection:
            connection.execute("PRAGMA user_version = 999")
        with self.assertRaisesRegex(RuntimeError, "requires a newer app"):
            Database(self.path)
        self.assertEqual(self.db.get_job(original["id"]), original)

    def test_repeated_ids_are_atomic_and_reject_a_changed_payload(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            receipts = list(pool.map(self.enqueue, ["request-1"] * 16))
        self.assertTrue(all(job == receipts[0] for job in receipts))
        self.assertEqual(len(self.db.list_jobs()), 1)
        with self.assertRaises(Conflict) as caught:
            self.enqueue(question="A different question.")
        self.assertEqual(caught.exception.code, "request_id_conflict")

    def test_queue_limit_preserves_idempotence_and_fifo_claim(self):
        receipts = [self.enqueue(f"request-{index}") for index in range(MAX_ACTIVE_JOBS)]
        self.assertEqual(self.enqueue("request-0"), receipts[0])
        with self.assertRaises(Conflict) as caught:
            self.enqueue("overflow")
        self.assertEqual(caught.exception.code, "queue_full")
        with ThreadPoolExecutor(max_workers=4) as pool:
            claims = list(pool.map(lambda _: self.db.claim_next(), range(4)))
        self.assertEqual([claim["id"] for claim in claims if claim], [receipts[0]["id"]])
        self.db.cancel(receipts[0]["id"])
        self.assertEqual(self.db.claim_next()["id"], receipts[1]["id"])

    def test_cancel_is_terminal_and_retries_are_linked(self):
        active = self.enqueue()
        self.db.claim_next()
        evidence = {"id": "S1", "excerpt": "Source evidence"}
        self.db.record_evidence(active["id"], evidence)
        canceled = self.db.cancel(active["id"])
        self.assertEqual(canceled["state"], "canceled")
        self.assertEqual(canceled["stage"], "canceled")
        self.assertEqual(canceled["evidence"], evidence)
        self.assertIsNotNone(canceled["finished_at"])
        self.assertFalse(self.db.finish(active["id"], answer="Late provider answer"))
        self.assertFalse(self.db.record_evidence(active["id"], {"id": "S2"}))
        self.assertEqual(self.db.cancel(active["id"]), canceled)
        retried = self.db.retry(active["id"], "retry-id")
        self.assertNotEqual(retried["id"], active["id"])
        self.assertEqual(retried["retry_of"], active["id"])
        self.assertEqual(retried["attempt"], 2)
        self.assertEqual(retried["state"], "queued")
        self.assertEqual(self.db.retry(active["id"], "retry-id"), retried)
        self.assertIsNone(self.db.retry("missing", "retry-id"))
        with self.assertRaises(Conflict):
            self.db.retry(retried["id"], "not-terminal")

    def test_startup_marks_abandoned_jobs_interrupted_and_keeps_history(self):
        canceled = self.enqueue("canceled")
        self.db.cancel(canceled["id"])
        succeeded = self.enqueue("complete")
        self.db.claim_next()
        self.db.finish(succeeded["id"], answer="A saved answer")
        running = self.enqueue("started")
        self.db.claim_next()
        self.db.record_evidence(running["id"], {"id": "S1", "excerpt": "Saved evidence"})
        queued = self.enqueue("queued")
        self.db = Database(self.path)
        worker = self.start_worker()
        for abandoned in (running, queued):
            recovered = self.db.get_job(abandoned["id"])
            self.assertEqual(recovered["state"], "failed")
            self.assertEqual(recovered["stage"], "interrupted")
            self.assertEqual(recovered["error"]["code"], "interrupted")
        self.assertEqual(self.db.get_job(running["id"])["evidence"]["id"], "S1")
        self.assertEqual(self.db.get_job(canceled["id"])["state"], "canceled")
        self.assertEqual(self.db.get_job(succeeded["id"])["answer"], "A saved answer")
        retry = self.db.retry(queued["id"], "retry")
        worker.wake()
        self.assertEqual(self.settled(retry["id"])["state"], "succeeded")

    def test_no_implicit_conversion_from_fixture_to_live(self):
        job = self.enqueue()
        self.db.cancel(job["id"])
        self.db = Database(self.path, mode="live")
        self.assertEqual(self.db.get_job(job["id"])["mode"], "fixture")
        with self.assertRaises(Conflict) as caught:
            self.db.retry(job["id"], "retry")
        self.assertEqual(caught.exception.code, "cannot_retry")
        with self.assertRaises(Conflict):
            self.enqueue()

    def test_fixture_does_not_fetch_or_call_the_model(self):
        with patch("assistant.jobs.read_source") as read_source, patch("assistant.jobs.complete") as complete:
            worker = self.start_worker()
            receipt = self.enqueue()
            self.assertEqual(receipt["state"], "queued")
            worker.wake()
            job = self.settled(receipt["id"])
            self.assertEqual(job["state"], "succeeded")
            self.assertEqual(job["mode"], "fixture")
            self.assertIn("synthetic", job["answer"])
            self.assertIn("[S1]", job["answer"])
            self.assertTrue(job["evidence"]["synthetic"])
            self.assertIsNone(job["evidence"]["url"])
            self.assertIsNone(job["evidence"]["status"])
            self.assertIsNone(job["model_elapsed_ms"])
            self.assertGreaterEqual(job["elapsed_ms"], 0)
            read_source.assert_not_called()
            complete.assert_not_called()

    def test_cancel_during_public_fetch_keeps_model_unsent(self):
        self.db = Database(self.path, mode="live")
        fetched = Event()
        unblock = Event()
        self.addCleanup(unblock.set)

        def reader(_url, _question):
            fetched.set()
            unblock.wait(4)
            return {"id": "S1", "url": SOURCE_URL, "status": 200, "excerpt": "Sample evidence"}

        with patch("assistant.jobs.read_source", side_effect=reader), patch("assistant.jobs.complete") as complete:
            worker = self.start_worker("synthetic-key")
            receipt = self.enqueue()
            worker.wake()
            try:
                self.assertTrue(fetched.wait(4))
                canceled = self.db.cancel(receipt["id"])
            finally:
                unblock.set()
                worker.stop()
            self.assertEqual(self.db.get_job(receipt["id"]), canceled)
            complete.assert_not_called()

    def test_live_model_failure_keeps_evidence_and_retry_metadata(self):
        self.db = Database(self.path, mode="live")
        evidence = {"id": "S1", "url": SOURCE_URL, "status": 200, "excerpt": "Sample evidence"}
        error = ModelError("provider_quota", "Rate limit reached.", status=429, retry_after=15)
        with patch("assistant.jobs.read_source", return_value=evidence) as reader:
            with patch("assistant.jobs.complete", side_effect=error) as complete:
                worker = self.start_worker("synthetic-key")
                receipt = self.enqueue()
                worker.wake()
                job = self.settled(receipt["id"])
                reader.assert_called_once_with(SOURCE_URL, QUESTION)
                complete.assert_called_once()
        self.assertEqual(job["state"], "failed")
        self.assertEqual(job["evidence"], evidence)
        self.assertEqual(job["error"]["retry_after"], 15)
        self.assertEqual(job["error"]["status"], 429)
        self.assertIsNone(job["answer"])
        self.assertGreaterEqual(job["model_elapsed_ms"], 0)

    def test_credential_in_fetched_source_is_not_saved_or_sent(self):
        self.db = Database(self.path, mode="live")
        key = "synthetic-private-credential"
        evidence = {"id": "S1", "url": SOURCE_URL, "status": 200, "excerpt": key}
        with patch("assistant.jobs.read_source", return_value=evidence):
            with patch("assistant.jobs.complete") as complete:
                worker = self.start_worker(key)
                receipt = self.enqueue()
                worker.wake()
                job = self.settled(receipt["id"])
                complete.assert_not_called()
        self.assertEqual(job["error"]["code"], "private_input")
        self.assertIsNone(job["evidence"])
        self.assertNotIn(key, repr(job))

    def test_history_pagination_snapshot_and_confirmable_deletion(self):
        older = self.enqueue("older")
        newer = self.enqueue("newer")
        with self.assertRaises(Conflict) as caught:
            self.db.delete_history()
        self.assertEqual(caught.exception.code, "active_jobs")
        self.db.cancel(older["id"])
        self.db.cancel(newer["id"])
        self.assertEqual(self.db.list_jobs(limit=1, offset=1)[0]["id"], older["id"])
        rows = self.db.export_jobs()
        self.addCleanup(rows.close)
        self.assertEqual(next(rows)["id"], newer["id"])
        latest = self.db.retry(newer["id"], "latest")
        self.db.cancel(latest["id"])
        self.assertEqual([job["id"] for job in rows], [older["id"]])
        self.assertEqual(self.db.delete_history(), 3)
        self.assertEqual(Database(self.path).list_jobs(), [])


if __name__ == "__main__":
    unittest.main()
