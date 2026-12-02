import base64
import http.client
import struct
import unittest
from urllib.parse import urlencode

from provisioner.ubuntu.callback import CallbackReceiver, MAX_BODY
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

    def test_close(self):
        address = self.receiver.address
        self.receiver.close()
        self.receiver.close()
        self.assertFalse(self.receiver.thread.is_alive())
        with self.assertRaises(RuntimeError):
            self.receiver.wait(0)
        import socket
        with socket.socket() as sock:
            sock.settimeout(1)
            self.assertNotEqual(sock.connect_ex(address), 0)


if __name__ == "__main__":
    unittest.main()
