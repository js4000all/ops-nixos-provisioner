"""Short-lived receiver for cloud-init phone_home form POST requests."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import BoundedSemaphore, Thread
from urllib.parse import parse_qs

from .session import NotificationState

MAX_BODY = 8192
MAX_CONNECTIONS = 8
REQUEST_TIMEOUT = 3
FIELDS = {"hostname", "instance_id", "pub_key_ed25519"}


class _Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(REQUEST_TIMEOUT)
        super().setup()

    def log_message(self, *args):
        # The request path contains the session token.
        pass

    def reply(self, status):
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def do_POST(self):
        state = self.server.state
        if not state.session.matches_path(self.path):
            return self.reply(404)
        if self.headers.get_content_type() != "application/x-www-form-urlencoded":
            return self.reply(415)
        if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1:
            return self.reply(400)
        try:
            length = int(self.headers["Content-Length"])
        except (ValueError, TypeError):
            return self.reply(400)
        if not 0 < length <= MAX_BODY:
            return self.reply(413)
        try:
            raw = self.rfile.read(length)
            if len(raw) != length:
                return self.reply(400)
            fields = parse_qs(raw.decode("ascii"), strict_parsing=True,
                              keep_blank_values=True, max_num_fields=8, errors="strict")
            if set(fields) != FIELDS or any(len(v) != 1 or not v[0] for v in fields.values()):
                return self.reply(400)
            state.accept({k: v[0] for k, v in fields.items()})
        except FileExistsError:
            return self.reply(409)
        except RuntimeError:
            return self.reply(410)
        except (ValueError, UnicodeError, TimeoutError):
            return self.reply(400)
        return self.reply(200)

    def do_GET(self):
        self.reply(405)


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, *args, **kwargs):
        self._slots = BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        # Never create an unbounded number of request threads. A saturated
        # receiver drops new connections; the worker can retry.
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def handle_error(self, request, client_address):
        # Do not dump request data or token-bearing URLs.
        pass


class CallbackReceiver:
    """Single-use context manager; defaults to loopback for local testing."""

    def __init__(self, session, host="127.0.0.1", port=0):
        self.state = NotificationState(session)
        self.server = _Server((host, port), _Handler)
        self.server.state = self.state
        self.thread = Thread(target=self.server.serve_forever,
                             kwargs={"poll_interval": 0.05}, daemon=True)
        self._started = False
        self._closed = False

    @property
    def address(self):
        return self.server.server_address

    def __enter__(self):
        if self._started or self._closed:
            raise RuntimeError("receiver is single-use")
        self.thread.start()
        self._started = True
        return self

    def wait(self, timeout):
        return self.state.wait(timeout)

    def close(self):
        if self._closed:
            return
        self._closed = True
        self.state.close()
        if self._started:
            self.server.shutdown()
            self.thread.join()
        self.server.server_close()

    def __exit__(self, *exc):
        self.close()
