import base64
import contextlib
import io
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
import http.client
import struct
import unittest
from urllib.parse import urlencode

from provisioner.ubuntu.callback import CallbackReceiver, MAX_BODY, MAX_CONNECTIONS
from provisioner.ubuntu.session import Session, normalize_host_key


def key(byte=1):
    blob = struct.pack(">I", 11) + b"ssh-ed25519" + struct.pack(">I", 32) + bytes([byte]) * 32
    return "ssh-ed25519 " + base64.b64encode(blob).decode("ascii")


class SessionTests(unittest.TestCase):
    def test_unique_sessions(self):
        a, b = Session("w2"), Session("w2")
        self.assertNotEqual(a.instance_id, b.instance_id)
        self.assertNotEqual(a.token, b.token)
        self.assertNotIn(a.token, repr(a))

    def test_hostname(self):
        for name in ("", "W2", "w2.local", "w2-", "../w2", "x" * 64):
            with self.subTest(name=name), self.assertRaises(ValueError):
                Session(name)

    def test_hostname_boundaries(self):
        for name in ("a", "a" * 63, "a-1"):
            self.assertEqual(Session(name).hostname, name)

    def test_key_wire_boundaries(self):
        prefix = struct.pack(">I", 11) + b"ssh-ed25519" + struct.pack(">I", 32)
        for size in (31, 33):
            value = "ssh-ed25519 " + base64.b64encode(prefix + bytes(size)).decode("ascii")
            with self.assertRaises(ValueError):
                normalize_host_key(value)

    def test_key_format(self):
        self.assertEqual(normalize_host_key(key() + " root@w2"), key())
        for value in ("ssh-rsa AAAA", "ssh-ed25519 AAAA", key() + "\nother", "ssh-ed25519 !"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalize_host_key(value)


class CallbackTests(unittest.TestCase):
    def setUp(self):
        self.session = Session("w2")
        self.receiver = CallbackReceiver(self.session)
        self.receiver.__enter__()
        self.addCleanup(self.receiver.close)
        self.fields = {"hostname": "w2", "instance_id": self.session.instance_id,
                       "pub_key_ed25519": key()}

    def request(self, fields=None, path=None, method="POST", raw=None,
                content_type="application/x-www-form-urlencoded"):
        body = urlencode(self.fields if fields is None else fields) if raw is None else raw
        with_connection = http.client.HTTPConnection(*self.receiver.address, timeout=2)
        try:
            with_connection.request(method, path or self.session.callback_path, body,
                                    {"Content-Type": content_type})
            response = with_connection.getresponse()
            response.read()
            return response.status
        finally:
            with_connection.close()

    def test_valid_and_duplicate(self):
        self.assertEqual(self.request(), 200)
        self.assertEqual(self.receiver.wait(0).host_key, key())
        self.assertEqual(self.request(fields={**self.fields, "pub_key_ed25519": key() + " comment"}), 200)
        self.assertEqual(self.request(fields={**self.fields, "pub_key_ed25519": key(2)}), 409)
        self.assertEqual(self.receiver.wait(0).host_key, key())

    def test_wrong_path(self):
        self.assertEqual(self.request(path="/bootstrap/wrong"), 404)
        with self.assertRaises(TimeoutError):
            self.receiver.wait(0)

    def test_invalid_fields(self):
        for fields in ({**self.fields, "hostname": "w3"},
                       {**self.fields, "instance_id": "old"},
                       {**self.fields, "pub_key_ed25519": "ssh-ed25519 AAAA"},
                       {**self.fields, "unexpected": "x"},
                       {"hostname": "w2"}):
            with self.subTest(fields=fields):
                self.assertEqual(self.request(fields=fields), 400)
        self.assertEqual(self.request(raw=urlencode(self.fields) + "&hostname=w2"), 400)
        with self.assertRaises(TimeoutError):
            self.receiver.wait(0)

    def test_http_validation(self):
        self.assertEqual(self.request(method="GET"), 405)
        self.assertEqual(self.request(content_type="application/json"), 415)
        self.assertEqual(self.request(raw="x" * (MAX_BODY + 1)), 413)

    def test_timeout_then_valid(self):
        with self.assertRaises(TimeoutError):
            self.receiver.wait(0.01)
        self.assertEqual(self.request(), 200)
        self.assertEqual(self.receiver.wait(0).hostname, "w2")

    def test_concurrent_notifications(self):
        candidates = [
            self.fields,
            {**self.fields, "pub_key_ed25519": key(2)},
            {**self.fields, "hostname": "w3"},
            {**self.fields, "instance_id": "old"},
        ]
        barrier = threading.Barrier(len(candidates))

        def send(fields):
            barrier.wait(timeout=3)
            return self.request(fields=fields)

        with ThreadPoolExecutor(max_workers=len(candidates)) as pool:
            statuses = list(pool.map(send, candidates))
        self.assertEqual(sorted(statuses[:2]), [200, 409])
        self.assertEqual(statuses[2:], [400, 400])
        winner = candidates[statuses[:2].index(200)]
        self.assertEqual(self.receiver.wait(0).host_key, winner["pub_key_ed25519"])

    def test_concurrent_identical_notifications(self):
        barrier = threading.Barrier(4)

        def send(_):
            barrier.wait(timeout=3)
            return self.request()

        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(list(pool.map(send, range(4))), [200] * 4)

    def test_log_redaction(self):
        output = io.StringIO()
        with contextlib.redirect_stderr(output), contextlib.redirect_stdout(output):
            self.assertEqual(self.request(), 200)
            self.assertEqual(self.request(fields={**self.fields, "pub_key_ed25519": key(2)}), 409)
            self.assertEqual(self.request(path=self.session.callback_path + "/bad"), 404)
            self.assertEqual(self.request(method="PUT"), 501)
        for value in (self.session.token, key(), key(2)):
            self.assertNotIn(value, output.getvalue())
        self.assertNotIn(key(), repr(self.receiver.wait(0)))

    def test_body_boundary(self):
        body = urlencode(self.fields)
        body += "+" * (MAX_BODY - len(body))
        self.assertEqual(len(body), MAX_BODY)
        self.assertEqual(self.request(raw=body), 200)
        self.assertEqual(self.request(raw=body + "+"), 413)

    def test_bind_and_port_conflict(self):
        self.assertEqual(self.receiver.address[0], "127.0.0.1")
        with self.assertRaises(OSError):
            CallbackReceiver(Session("w3"), *self.receiver.address)
        with CallbackReceiver(Session("w3"), host="localhost") as other:
            self.assertEqual(other.address[0], "127.0.0.1")

    def test_connection_slot_limit(self):
        # Exercise the actual admission gate without timing-sensitive floods.
        slots = self.receiver.server._slots
        for _ in range(MAX_CONNECTIONS):
            self.assertTrue(slots.acquire(blocking=False))
        try:
            with self.assertRaises((OSError, http.client.HTTPException)):
                self.request()
        finally:
            for _ in range(MAX_CONNECTIONS):
                slots.release()
        self.assertEqual(self.request(), 200)

    def test_close_wakes_waiter(self):
        state = self.receiver.state
        started = threading.Event()

        def wait():
            started.set()
            return state.wait(5)

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(wait)
            self.assertTrue(started.wait(1))
            self.receiver.close()
            with self.assertRaises(RuntimeError):
                future.result(timeout=1)
        with self.assertRaises(RuntimeError):
            state.accept(self.fields)

    def test_invalid_timeout(self):
        for timeout in (-1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                self.receiver.wait(timeout)

    def test_close(self):
        address = self.receiver.address
        self.receiver.close()
        self.receiver.close()
        self.assertFalse(self.receiver.thread.is_alive())
        with self.assertRaises(RuntimeError):
            self.receiver.wait(0)
        with socket.socket() as sock:
            sock.settimeout(1)
            self.assertNotEqual(sock.connect_ex(address), 0)


if __name__ == "__main__":
    unittest.main()
