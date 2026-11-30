"""One local worker for synthetic or user-approved public-page jobs."""

import json
import logging
from pathlib import Path
import sqlite3
from threading import Event, Thread
from time import monotonic

from .db import utc_now
from .model_nvidia import ModelError, complete
from .public_reader import ReaderError, read_source


LOGGER = logging.getLogger(__name__)
FIXTURE_PATH = Path(__file__).with_name("fixtures") / "python-314.json"


class Worker:
    def __init__(self, db, mode, api_key=None):
        if db.mode != mode:
            raise ValueError("Worker mode must match the job database mode.")
        self.db = db
        self.mode = mode
        self._api_key = api_key
        self._wake = Event()
        self._stopping = Event()
        self._thread = None
        self._fixture = None
        if mode == "fixture":
            self._fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))

    def start(self):
        if self._thread is not None:
            raise RuntimeError("This worker has already started.")
        interrupted = self.db.recover_orphaned_jobs()
        if interrupted:
            LOGGER.info("Marked %d unfinished local jobs interrupted", interrupted)
        self._thread = Thread(target=self._run, name="astra-worker", daemon=True)
        self._thread.start()

    def wake(self):
        self._wake.set()

    def stop(self):
        self._stopping.set()
        self.wake()
        if self._thread is not None:
            self._thread.join(timeout=1.0)

    def _run(self):
        while not self._stopping.is_set():
            self._wake.clear()
            try:
                job = self.db.claim_next()
                if job is not None:
                    self._handle(job)
                    continue
            except sqlite3.Error:
                LOGGER.error("The local job database is unavailable")
            self._wake.wait(1.0)

    def _can_continue(self, job_id):
        return not self._stopping.is_set() and self.db.is_running(job_id)

    def _check_private_text(self, values):
        if self._api_key and any(
            isinstance(value, str) and self._api_key in value for value in values
        ):
            raise ModelError("private_input", "The question or source contains the configured credential.")

    def _record_failure(self, job_id, error, model_elapsed_ms=None):
        if not self._stopping.is_set() and self.db.finish(
            job_id, error=error, model_elapsed_ms=model_elapsed_ms
        ):
            LOGGER.info("Job %s failed (%s)", job_id, error["code"])

    def _handle(self, job):
        job_id = job["id"]
        elapsed = None
        try:
            if not self._can_continue(job_id):
                return
            if self.mode == "fixture":
                LOGGER.info("Job %s entered the synthetic fixture", job_id)
                evidence = {
                    "id": "S1",
                    "url": None,
                    "title": self._fixture["title"],
                    "excerpt": self._fixture["excerpt"],
                    "status": None,
                    "captured_at": utc_now(),
                    "synthetic": True,
                }
                if not self.db.record_evidence(job_id, evidence):
                    return
                answer = self._fixture["answer"]
            else:
                self._check_private_text((job["question"], job["source_url"]))
                LOGGER.info("Job %s fetching approved source %s", job_id, job["source_url"])
                evidence = read_source(job["source_url"], job["question"])
                self._check_private_text(evidence.values())
                LOGGER.info(
                    "Job %s captured source %s with HTTP status %s",
                    job_id, evidence["url"], evidence["status"],
                )
                if self._stopping.is_set() or not self.db.record_evidence(job_id, evidence):
                    return
                if not self._can_continue(job_id):
                    return
                model_start = monotonic()
                try:
                    answer = complete(
                        job["selected_model"], job["question"], evidence, self._api_key,
                        should_send=lambda: self._can_continue(job_id),
                    )
                finally:
                    elapsed = int((monotonic() - model_start) * 1000)

            if not self._stopping.is_set() and self.db.finish(
                job_id, answer=answer, model_elapsed_ms=elapsed
            ):
                LOGGER.info("Job %s succeeded", job_id)
        except (ReaderError, ModelError) as exc:
            error = {"code": exc.code, "message": str(exc)[:300]}
            for name in ("status", "retry_after"):
                value = getattr(exc, name, None)
                if value is not None:
                    error[name] = value
            self._record_failure(job_id, error, elapsed)
        except Exception:
            self._record_failure(job_id, {
                "code": "internal_error",
                "message": "The local worker could not finish this job.",
            }, elapsed)
