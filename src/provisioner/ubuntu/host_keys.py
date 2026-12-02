"""Temporary and persistent trust stores for provisioned workers."""
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .session import normalize_host_key

_HOST = re.compile(r"[a-z][a-z0-9-]{0,62}")


def worker_host(hostname):
    if not _HOST.fullmatch(hostname) or hostname.endswith("-"):
        raise ValueError("invalid worker hostname")
    return hostname + ".local"


@contextmanager
def temporary_known_hosts(hostname, host_key):
    """Pin only the callback key, without modifying existing trust."""
    line = f"{worker_host(hostname)} {normalize_host_key(host_key)}\n"
    with tempfile.TemporaryDirectory(prefix="bootstrap-") as directory:
        path = Path(directory) / "known_hosts"
        with path.open("x", encoding="ascii") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(line)
        yield path


def register_host_key(path, hostname, host_key):
    """Replace only this host in the dedicated, plain-text managed store.

    The bootstrap orchestrator serializes installations. This is not a
    general-purpose editor for a user's arbitrary SSH known_hosts file.
    """
    path = Path(path)
    host = worker_host(hostname)
    key = normalize_host_key(host_key)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError("managed known_hosts must not be a symlink")
    try:
        lines = path.read_text(encoding="ascii").splitlines()
    except FileNotFoundError:
        lines = []
    kept = []
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            kept.append(line)
            continue
        parts = line.split(maxsplit=1)
        if len(parts) != 2 or not parts[0].endswith(".local"):
            raise ValueError("unsupported managed known_hosts entry")
        name = parts[0][:-6]
        if worker_host(name) != parts[0]:
            raise ValueError("unsupported managed known_hosts entry")
        normalize_host_key(parts[1])
        if parts[0] != host:
            kept.append(line)
    kept.append(f"{host} {key}")
    # Write in the same directory; a failed write leaves the old file intact.
    fd, tmp = tempfile.mkstemp(prefix=".known_hosts-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as stream:
            stream.write("\n".join(kept) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
