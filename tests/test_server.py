import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from assistant.db import Database
from assistant.jobs import Worker
from assistant.model_nvidia import DEFAULT_MODEL, MODELS
from assistant.public_reader import SOURCES
from assistant.server import MAX_BODY, LoopbackServer
from assistant.settings import AUTHORITY, HOST, ORIGIN, ROOT, lock_data_directory


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.storage = tempfile.TemporaryDirectory()
        self.addCleanup(self.storage.cleanup)
        self.database = Database(Path(self.storage.name) / "test.sqlite3", mode="fixture")
        self.worker = Worker(self.database, "fixture", None)
        self.server = LoopbackServer((HOST, 0), self.database, self.worker, "fixture")
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01})
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.token = self.server.sessions.bootstrap
        self.cookie = self.csrf = None

    def stop_server(self):
        self.server.shutdown()
        self.thread.join()
        self.worker.stop()
        self.server.server_close()

    def request(self, method, path, *, data=None, headers=None, authenticated=False):
        connection = http.client.HTTPConnection(HOST, self.port, timeout=3)
        merged = {"Host": AUTHORITY}
        if method == "POST":
            merged.update({"Origin": ORIGIN, "Content-Type": "application/json"})
        if authenticated:
            merged.update({"Cookie": self.cookie, "X-CSRF-Token": self.csrf})
        merged.update(headers or {})
        try:
            connection.request(method, path, body=json.dumps(data) if data is not None else None, headers=merged)
            response = connection.getresponse()
            content = response.read()
            if response.getheader("Content-Type", "").startswith("application/json"):
                content = json.loads(content)
            return response.status, response.headers, content
        finally:
            connection.close()

    def sign_in(self):
        status, headers, body = self.request("POST", "/api/session", data={"token": self.token})
        self.assertEqual(status, 200)
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.assertIn("SameSite=Strict", headers["Set-Cookie"])
        self.cookie = headers["Set-Cookie"].split(";", 1)[0]
        self.csrf = body["csrf"]
        self.assertEqual(body["mode"], "fixture")
        self.assertEqual(set(body["models"]), set(MODELS))

    def payload(self, **overrides):
        return {
            "question": "What changed about free threading in Python 3.14?",
            "request_id": "request-0001",
            "selected_model": DEFAULT_MODEL,
            "source_id": "python-314",
            "source_url": SOURCES["python-314"]["url"],
            **overrides,
        }

    def post(self, path, body):
        return self.request("POST", path, data=body, authenticated=True)

    def test_liveness_and_headers_without_sensitive_data(self):
        status, headers, data = self.request("GET", "/healthz")
        self.assertEqual((status, data), (200, {"ok": True}))
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        self.assertIsNone(headers["Access-Control-Allow-Origin"])
        for path in ("/api/session", "/api/jobs", "/api/history/export"):
            self.assertEqual(self.request("GET", path)[0], 401)
        self.assertEqual(self.request("GET", "/healthz", headers={"Host": "localhost:8765"})[0], 403)

    def test_one_time_bootstrap_and_same_origin_session(self):
        self.assertEqual(self.request("POST", "/api/session", data={"token": "no"})[0], 403)
        self.assertEqual(self.request("POST", "/api/session", data={"token": self.token},
                                      headers={"Origin": "http://other.test"})[0], 403)
        self.sign_in()
        self.assertEqual(self.request("POST", "/api/session", data={"token": self.token})[0], 403)
        self.assertEqual(self.request("GET", "/api/session", authenticated=True)[2]["csrf"], self.csrf)
        self.assertEqual(self.request("GET", "/api/jobs", authenticated=True,
                                      headers={"Sec-Fetch-Site": "cross-site"})[0], 403)

    def test_mutations_require_cookie_csrf_and_exact_origin(self):
        self.sign_in()
        self.assertEqual(self.request("POST", "/api/jobs", data=self.payload())[0], 401)
        for headers in (
            {"X-CSRF-Token": "wrong"},
            {"Origin": "null"},
            {"Origin": "http://localhost:8765"},
            {"Host": "127.0.0.1"},
        ):
            with self.subTest(headers=headers):
                self.assertEqual(self.request("POST", "/api/jobs", data=self.payload(),
                                              authenticated=True, headers=headers)[0], 403)
        self.assertEqual(self.request("GET", "/api/jobs", authenticated=True)[2]["jobs"], [])

    def test_job_receipt_dedupe_run_review_export_and_delete(self):
        self.sign_in()
        self.worker.start()
        status, _, receipt = self.post("/api/jobs", self.payload())
        self.assertEqual(status, 202)
        job_id = receipt["job"]["id"]
        self.assertEqual(self.post("/api/jobs", self.payload())[2]["job"]["id"], job_id)
        self.assertEqual(self.post("/api/jobs", self.payload(question="A different question"))[0], 409)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            job = self.request("GET", f"/api/jobs/{job_id}", authenticated=True)[2]["job"]
            if job["state"] in {"succeeded", "failed"}:
                break
            time.sleep(0.02)
        self.assertEqual(job["state"], "succeeded", job.get("error"))
        self.assertEqual(job["mode"], "fixture")
        self.assertEqual(job["evidence"]["id"], "S1")
        self.assertIn("[S1]", job["answer"])
        self.assertEqual(len(self.request("GET", "/api/jobs", authenticated=True)[2]["jobs"]), 1)
        status, headers, export = self.request("GET", "/api/history/export", authenticated=True)
        self.assertEqual(status, 200)
        self.assertIn("attachment", headers["Content-Disposition"])
        self.assertEqual(export["jobs"][0]["id"], job_id)
        self.assertEqual(self.post("/api/history/delete", {"confirm": False})[0], 400)
        self.assertEqual(self.post("/api/history/delete", {"confirm": True})[2]["deleted"], 1)
        self.assertEqual(self.request("GET", f"/api/jobs/{job_id}", authenticated=True)[0], 404)

    def test_live_gate_and_key_never_in_response(self):
        self.sign_in()
        self.server.mode = "live"
        self.server.api_key = "synthetic-credential-used-only-in-tests"
        status, _, data = self.post("/api/jobs", self.payload())
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "live_consent_required")
        self.assertEqual(self.post("/api/jobs", self.payload(live_consent=True, private=True))[0], 400)
        for fields in (
            {"question": self.server.api_key},
            {"request_id": self.server.api_key},
            {"source_id": "custom",
             "source_url": f"https://docs.python.org/3/library/{self.server.api_key}.html"},
        ):
            status, _, data = self.post("/api/jobs", self.payload(live_consent=True, **fields))
            self.assertEqual(status, 400)
            self.assertEqual(data["error"]["code"], "private_input")
            self.assertNotIn(self.server.api_key, json.dumps(data))
        self.assertEqual(self.database.list_jobs(), [])
        self.assertNotIn(self.server.api_key, json.dumps(self.request("GET", "/api/session", authenticated=True)[2]))

    def test_validation_of_source_model_request_and_size(self):
        self.sign_in()
        inputs = (
            {"source_url": "https://example.test/system"},
            {"source_id": "custom", "source_url": "https://127.0.0.1/"},
            {"source_url": ""},
            {"selected_model": "third-provider/model"},
            {"request_id": "short"},
            {"question": " "},
            {"question": "x" * 1201},
        )
        for overrides in inputs:
            with self.subTest(overrides=list(overrides)):
                self.assertEqual(self.post("/api/jobs", self.payload(**overrides))[0], 400)
        self.assertEqual(self.post("/api/jobs", self.payload(question="x" * MAX_BODY))[0], 413)
        self.assertEqual(self.request("GET", "/api/jobs?offset=-1", authenticated=True)[0], 400)
        self.assertEqual(self.request("GET", "/api/jobs?offset=50", authenticated=True)[2]["jobs"], [])

    def test_request_headers_are_bounded(self):
        with socket.create_connection((HOST, self.port), timeout=3) as connection:
            request = f"GET /healthz HTTP/1.1\r\nHost: {AUTHORITY}\r\nX-Large: " + "x" * 5000 + "\r\n\r\n"
            connection.sendall(request.encode("ascii"))
            self.assertIn(b" 431 ", connection.recv(4096).splitlines()[0])

    def test_cli_live_without_key_fails_closed(self):
        environment = dict(os.environ)
        environment.pop("NVIDIA_API_KEY", None)
        result = subprocess.run([sys.executable, "-m", "assistant.server", "--live"], cwd=ROOT,
                                env=environment, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 2)
        self.assertIn("NVIDIA_API_KEY is missing", result.stderr)
        self.assertNotIn("#token=", result.stdout)


class LocalStorageTests(unittest.TestCase):
    def test_private_directory_file_modes_and_exclusive_lock(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "state"
            with lock_data_directory(path) as database:
                self.assertEqual(path.stat().st_mode & 0o777, 0o700)
                self.assertEqual(database.stat().st_mode & 0o777, 0o600)
                with self.assertRaises(OSError):
                    with lock_data_directory(path):
                        self.fail("A second running process acquired the data lock.")
            with lock_data_directory(path):
                pass

    def test_reject_symlinks_in_data_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary)
            original = path / "unrelated"
            original.write_text("leave intact")
            (path / "astra.sqlite3").symlink_to(original)
            with self.assertRaises(OSError):
                with lock_data_directory(path):
                    self.fail("Opened a symlink instead of a data file.")
            self.assertEqual(original.read_text(), "leave intact")
