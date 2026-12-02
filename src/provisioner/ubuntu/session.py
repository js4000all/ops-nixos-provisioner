"""In-memory identity and notification state for one installation."""
import base64
import binascii
import hmac
import math
import re
import secrets
import struct
import threading
import uuid
from dataclasses import dataclass, field


def normalize_host_key(value: str) -> str:
    """Accept an OpenSSH Ed25519 public key, optionally with a comment.

    Validate the SSH wire format, not just the base64 alphabet.
    This is format validation, not authentication of the sender.
    """
    if any(c in value for c in "\r\n\x00"):
        raise ValueError("invalid host key")
    parts = value.split()
    if len(parts) < 2 or parts[0] != "ssh-ed25519":
        raise ValueError("expected an Ed25519 host public key")
    try:
        blob = base64.b64decode(parts[1], validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("invalid host key encoding") from None
    prefix = struct.pack(">I", 11) + b"ssh-ed25519" + struct.pack(">I", 32)
    if len(blob) != len(prefix) + 32 or not blob.startswith(prefix):
        raise ValueError("invalid Ed25519 key blob")
    return "ssh-ed25519 " + base64.b64encode(blob).decode("ascii")


@dataclass(frozen=True)
class Notification:
    hostname: str
    instance_id: str
    host_key: str = field(repr=False)


@dataclass(frozen=True)
class Session:
    hostname: str
    session_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    token: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)

    def __post_init__(self):
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,62}", self.hostname) or self.hostname.endswith("-"):
            raise ValueError("invalid hostname")

    @property
    def instance_id(self):
        return f"ubuntu-{self.hostname}-{self.session_id}"

    @property
    def callback_path(self):
        return f"/bootstrap/{self.token}"

    def matches_path(self, path):
        return hmac.compare_digest(path.encode("utf-8"), self.callback_path.encode("ascii"))


class NotificationState:
    """Thread-safe first-notification wins; identical retries are harmless."""

    def __init__(self, session):
        self.session = session
        self._condition = threading.Condition()
        self._notification = None
        self._closed = False

    def accept(self, fields):
        if fields["hostname"] != self.session.hostname or fields["instance_id"] != self.session.instance_id:
            raise ValueError("session identity mismatch")
        notification = Notification(fields["hostname"], fields["instance_id"],
                                    normalize_host_key(fields["pub_key_ed25519"]))
        with self._condition:
            if self._closed:
                raise RuntimeError("receiver closed")
            if self._notification is not None and notification != self._notification:
                raise FileExistsError("conflicting notification")
            self._notification = notification
            self._condition.notify_all()

    def wait(self, timeout):
        if not math.isfinite(timeout) or timeout < 0:
            raise ValueError("timeout must be finite and nonnegative")
        with self._condition:
            self._condition.wait_for(lambda: self._notification is not None or self._closed, timeout)
            if self._notification is not None:
                return self._notification
            if self._closed:
                raise RuntimeError("receiver closed")
            raise TimeoutError("bootstrap callback timed out")

    def close(self):
        with self._condition:
            self._closed = True
            self._condition.notify_all()
