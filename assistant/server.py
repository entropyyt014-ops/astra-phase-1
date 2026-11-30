"""Single-user loopback app and bounded HTTP interface."""

import argparse
import hmac
import json
import logging
import os
import re
import secrets
import signal
import socket
import threading
import unicodedata
from http import HTTPStatus
from http.client import LineTooLong
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from .db import Conflict, Database
from .jobs import Worker
from .model_nvidia import DEFAULT_MODEL, MODELS, ModelError, probe
from .public_reader import SOURCES, ReaderError, approve_source
from .settings import AUTHORITY, HOST, ORIGIN, PORT, WEB_ROOT, data_directory, lock_data_directory, provider_key

LOG = logging.getLogger("astra")
COOKIE = "astra_session"
PAGE_SIZE = 50
MAX_BODY = 8_192
MAX_QUESTION = 1_200
MAX_CONNECTIONS = 12
IDLE_TIMEOUT = 4
CONNECTION_DEADLINE = 15
REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{8,80}\Z")
JOB_PATH = re.compile(r"/api/jobs/([A-Za-z0-9_-]{1,80})(?:/(cancel|retry))?\Z")
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'self' data:; font-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


class ApiError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code


class Sessions:
    def __init__(self):
        self.bootstrap = secrets.token_urlsafe(32)
        self.session = secrets.token_urlsafe(32)
        self.csrf = secrets.token_urlsafe(32)
        self.lock = threading.Lock()

    def consume_bootstrap(self, token):
        with self.lock:
            if self.bootstrap is None or not token_matches(token, self.bootstrap):
                raise ApiError(403, "invalid_bootstrap", "Open the access link printed by Astra in Termux.")
            self.bootstrap = None


def token_matches(candidate, expected):
    return isinstance(candidate, str) and candidate.isascii() and hmac.compare_digest(candidate, expected)


class LimitedHeaders:
    """Apply the aggregate limit before the stdlib parses headers."""

    def __init__(self, raw):
        self.raw = raw
        self.remaining = 16_384

    def readline(self, limit=-1):
        allowed = min(self.remaining + 1, 4_097)
        if limit >= 0:
            allowed = min(allowed, limit)
        line = self.raw.readline(allowed)
        self.remaining -= len(line)
        if self.remaining < 0 or len(line) > 4_096:
            raise LineTooLong("request headers")
        return line

    def read(self, size):
        return self.raw.read(size)

    def close(self):
        self.raw.close()


class LoopbackServer(ThreadingHTTPServer):
    request_queue_size = MAX_CONNECTIONS
    daemon_threads = True

    def __init__(self, address, database, worker, mode, *, api_key=None):
        if address[0] != HOST:
            raise ValueError("Only 127.0.0.1 is supported.")
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self.database = database
        self.worker = worker
        self.mode = mode
        self.api_key = api_key
        self.sessions = Sessions()
        super().__init__(address, Handler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        LOG.warning("Loopback connection ended with an internal error.")


class Handler(BaseHTTPRequestHandler):
    server_version = "Astra"
    sys_version = ""

    def setup(self):
        self.request.settimeout(IDLE_TIMEOUT)
        super().setup()
        self.rfile = LimitedHeaders(self.rfile)
        self.deadline = threading.Timer(CONNECTION_DEADLINE, self.close_at_deadline)
        self.deadline.daemon = True
        self.deadline.start()

    def close_at_deadline(self):
        try:
            self.request.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def finish(self):
        try:
            super().finish()
        finally:
            self.deadline.cancel()

    def log_message(self, format, *args):
        # The HTTP request may contain a user-controlled path or credential.
        return

    def log_error(self, format, *args):
        return

    def handle_expect_100(self):
        self.send_error(417)
        return False

    def send_error(self, code, message=None, explain=None):
        self.send_json(code, {"error": {"code": "http_error", "message": HTTPStatus(code).phrase}})

    def send_payload(self, status, mime, payload=None, **headers):
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Permissions-Policy", "microphone=(), camera=(), geolocation=()")
        self.send_header("Connection", "close")
        if payload is not None:
            self.send_header("Content-Length", str(len(payload)))
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        if payload is not None and self.command != "HEAD":
            self.wfile.write(payload)

    def send_json(self, status, obj, **headers):
        self.send_payload(status, "application/json; charset=utf-8", json_bytes(obj), **headers)

    def header(self, name):
        values = self.headers.get_all(name, [])
        return values[0] if len(values) == 1 else None

    def check_host(self):
        if self.header("Host") != AUTHORITY:
            raise ApiError(403, "invalid_host", "Use Astra’s exact loopback address.")

    def check_origin(self, *, mutation=False):
        origins = self.headers.get_all("Origin", [])
        if (origins or mutation) and origins != [ORIGIN]:
            raise ApiError(403, "invalid_origin", "The request must originate from the Astra tab.")
        if self.header("Sec-Fetch-Site") in {"cross-site", "same-site"}:
            raise ApiError(403, "invalid_origin", "The request must originate from the Astra tab.")

    def authorize(self, *, mutation=False):
        cookie = SimpleCookie()
        try:
            cookie.load(self.header("Cookie") or "")
        except CookieError:
            pass
        session = cookie.get(COOKIE)
        if not session or not token_matches(session.value, self.server.sessions.session):
            raise ApiError(401, "session_required", "Open the access link printed by Astra in Termux.")
        if mutation and not token_matches(self.header("X-CSRF-Token"), self.server.sessions.csrf):
            raise ApiError(403, "invalid_csrf", "Refresh the Astra tab and try again.")

    def body(self):
        if (self.headers.get_all("Transfer-Encoding") or self.headers.get_all("Expect")
                or self.headers.get_all("Content-Encoding")):
            raise ApiError(400, "unsupported_body", "Send an uncompressed JSON body with a content length.")
        if self.header("Content-Type") not in {"application/json", "application/json; charset=utf-8"}:
            raise ApiError(415, "invalid_content_type", "Use application/json.")
        raw = self.header("Content-Length") or ""
        if not re.fullmatch(r"[0-9]{1,10}", raw):
            raise ApiError(400, "invalid_length", "A valid content length is required.")
        size = int(raw)
        if size > MAX_BODY:
            raise ApiError(413, "body_too_large", "The request exceeds the local size limit.")
        try:
            content = self.rfile.read(size)
            if len(content) != size:
                raise ValueError
            body = json.loads(content.decode("utf-8"), parse_constant=reject_constant, object_pairs_hook=unique_pairs)
        except (ValueError, RecursionError):
            raise ApiError(400, "invalid_json", "Send a valid JSON object.") from None
        if not isinstance(body, dict):
            raise ApiError(400, "invalid_json", "Send a valid JSON object.")
        return body

    def dispatch(self, mutation=False):
        try:
            self.check_host()
            target = urlsplit(self.path)
            if target.scheme or target.netloc or target.fragment:
                raise ApiError(400, "invalid_target", "Use a local app path.")
            if mutation or target.path.startswith("/api/"):
                self.check_origin(mutation=mutation)
            if mutation:
                self.mutate(target.path, target.query)
            else:
                self.read_route(target.path, target.query)
        except (ApiError, Conflict, ReaderError) as error:
            if isinstance(error, ApiError):
                status = error.status
            elif isinstance(error, Conflict):
                status = 409
            else:
                status = 400
            self.send_json(status, {"error": {"code": error.code, "message": str(error)}})
        except OSError:
            self.close_connection = True
        except Exception:
            LOG.error("A local request failed internally.")
            self.send_json(500, {"error": {"code": "internal_error", "message": "The local operation failed."}})

    def do_GET(self):
        self.dispatch()

    def do_POST(self):
        self.dispatch(mutation=True)

    def do_OPTIONS(self):
        self.send_error(405)

    def session_info(self):
        return {
            "csrf": self.server.sessions.csrf,
            "mode": self.server.mode,
            "models": MODELS,
            "default_model": DEFAULT_MODEL,
            "sources": SOURCES,
        }

    def read_route(self, path, query):
        if path == "/healthz" and not query:
            self.send_json(200, {"ok": True})
            return
        if path in ASSETS and not query:
            name, mime = ASSETS[path]
            self.send_payload(200, mime, (WEB_ROOT / name).read_bytes())
            return
        if not path.startswith("/api/"):
            raise ApiError(404, "not_found", "That route is unavailable.")
        self.authorize()
        database = self.server.database
        if path == "/api/jobs":
            if query and not re.fullmatch(r"offset=[0-9]{1,8}", query):
                raise ApiError(400, "invalid_offset", "Use a numeric history offset.")
            offset = int(query[7:]) if query else 0
            jobs = database.list_jobs(limit=PAGE_SIZE + 1, offset=offset)
            self.send_json(200, {"jobs": jobs[:PAGE_SIZE], "has_more": len(jobs) > PAGE_SIZE})
            return
        if query:
            raise ApiError(400, "invalid_target", "That route takes no query parameters.")
        if path == "/api/session":
            self.send_json(200, self.session_info())
        elif path == "/api/history/export":
            self.export_history()
        else:
            job_path = JOB_PATH.fullmatch(path)
            if job_path and job_path[2] is None:
                self.send_json(200, {"job": require_job(database.get_job(job_path[1]))})
            else:
                raise ApiError(404, "not_found", "That route is unavailable.")

    def export_history(self):
        self.send_payload(
            200, "application/json; charset=utf-8",
            Content_Disposition='attachment; filename="astra-history.json"',
        )
        self.wfile.write(b'{"format":1,"jobs":[')
        rows = self.server.database.export_jobs()
        try:
            for index, job in enumerate(rows):
                if index:
                    self.wfile.write(b",")
                self.wfile.write(json_bytes(job))
            self.wfile.write(b"]}\n")
        finally:
            rows.close()

    def mutate(self, path, query):
        if query:
            raise ApiError(400, "invalid_target", "That route takes no query parameters.")
        if path == "/api/session":
            body = self.body()
            self.server.sessions.consume_bootstrap(body.get("token"))
            cookie = f"{COOKIE}={self.server.sessions.session}; Path=/; HttpOnly; SameSite=Strict"
            self.send_json(200, self.session_info(), Set_Cookie=cookie)
            return
        self.authorize(mutation=True)
        body = self.body()
        self.reject_provider_credential(body)
        database = self.server.database
        if path == "/api/source/approve":
            self.send_json(200, {"url": confirmed_source(body)})
        elif path == "/api/jobs":
            self.require_live_consent(body)
            question = clean_question(body.get("question"))
            self.reject_provider_credential({"question": question})
            model = body.get("selected_model")
            if not isinstance(model, str) or model not in MODELS:
                raise ApiError(400, "invalid_model", "Choose one of the listed models.")
            job = database.enqueue(request_id(body), question, model, body.get("source_id"), confirmed_source(body))
            self.server.worker.wake()
            self.send_json(202, {"job": job})
        elif path == "/api/history/delete":
            if body.get("confirm") is not True:
                raise ApiError(400, "confirmation_required", "Confirm that local history should be deleted.")
            self.send_json(200, {"deleted": database.delete_history()})
        else:
            job_path = JOB_PATH.fullmatch(path)
            if job_path and job_path[2] == "cancel":
                self.send_json(200, {"job": require_job(database.cancel(job_path[1]))})
            elif job_path and job_path[2] == "retry":
                self.require_live_consent(body)
                job = require_job(database.retry(job_path[1], request_id(body)))
                self.server.worker.wake()
                self.send_json(202, {"job": job})
            else:
                raise ApiError(404, "not_found", "That route is unavailable.")

    def reject_provider_credential(self, body):
        key = self.server.api_key
        fields = ("question", "request_id", "source_id", "source_url")
        if key and any(isinstance(body.get(field), str) and key in body[field] for field in fields):
            raise ApiError(400, "private_input", "Remove the provider credential from this request.")

    def require_live_consent(self, body):
        if self.server.mode == "live":
            if body.get("private") or body.get("live_consent") is not True:
                raise ApiError(400, "live_consent_required", "Review what will be sent to NVIDIA and confirm.")


def json_bytes(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode("utf-8")


def reject_constant(value):
    raise ValueError("non-finite JSON value")


def unique_pairs(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON field")
    return obj


def require_job(job):
    if job is None:
        raise ApiError(404, "job_not_found", "This job is unavailable in local history.")
    return job


def request_id(body):
    value = body.get("request_id")
    if not isinstance(value, str) or not REQUEST_ID.fullmatch(value):
        raise ApiError(400, "invalid_request_id", "A valid request ID is required.")
    return value


def clean_question(value):
    if not isinstance(value, str) or len(value) > MAX_QUESTION:
        raise ApiError(400, "invalid_question", f"Enter a question of at most {MAX_QUESTION} characters.")
    text = "".join(
        char if char in "\n\t" or unicodedata.category(char) not in {"Cc", "Cs"} else " "
        for char in unicodedata.normalize("NFC", value)
    ).strip()
    if not text:
        raise ApiError(400, "invalid_question", "Enter a question.")
    return text


def confirmed_source(body):
    source_id, url = body.get("source_id"), body.get("source_url")
    if not isinstance(source_id, str) or not isinstance(url, str) or not url or len(url) > 512:
        raise ApiError(400, "source_confirmation_required", "Choose and confirm an exact source URL.")
    return approve_source(source_id, url)


def interrupt(_signum, _frame):
    raise KeyboardInterrupt


def main(argv=None):
    parser = argparse.ArgumentParser(description="Astra, a local Android tablet assistant.")
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--fixture", action="store_true")
    modes.add_argument("--live", action="store_true")
    modes.add_argument("--probe", choices=tuple(MODELS), metavar="MODEL")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    os.umask(0o077)
    try:
        key = provider_key() if args.live or args.probe else None
    except ValueError as error:
        parser.exit(2, str(error) + "\n")
    if args.probe:
        try:
            result = probe(args.probe, key)
        except ModelError as error:
            print(json_bytes({"model": args.probe, "outcome": error.code, "message": str(error),
                              "elapsed_ms": getattr(error, "elapsed_ms", None),
                              "retry_after": error.retry_after}).decode("ascii"))
            return 2
        print(json_bytes(result).decode("ascii"))
        return 0
    if args.live and key is None:
        parser.exit(2, "NVIDIA_API_KEY is missing. Use --fixture or set the key locally for --live.\n")
    mode = "live" if args.live else "fixture"
    signal.signal(signal.SIGTERM, interrupt)
    try:
        with lock_data_directory(data_directory()) as path:
            database = Database(path, mode=mode)
            worker = Worker(database, mode, key)
            with LoopbackServer((HOST, PORT), database, worker, mode, api_key=key) as server:
                worker.start()
                try:
                    print(f"Astra is running in {mode.upper()} mode at {ORIGIN}", flush=True)
                    if mode == "live":
                        print("For each confirmed live job, the reviewed question and public excerpt go to NVIDIA.", flush=True)
                    print(f"Open this one-time access link on this device:\n{ORIGIN}/#token={server.sessions.bootstrap}", flush=True)
                    server.serve_forever()
                finally:
                    worker.stop()
    except KeyboardInterrupt:
        return 0
    except OSError:
        LOG.error("Astra could not open its private data directory or bind 127.0.0.1:8765. Run scripts/doctor.sh.")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
