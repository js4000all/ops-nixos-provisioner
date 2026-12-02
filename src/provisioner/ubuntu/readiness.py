"""Verify a callback's worker using pinned SSH, then commit its host key."""
import json
import math
import os
import shlex
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from .host_keys import register_host_key, temporary_known_hosts, worker_host
from .session import normalize_host_key

REPO_ROOT = Path(__file__).resolve().parents[3]


@dataclass(frozen=True)
class Settings:
    identity: Path = Path("/home/user1/.ssh/id_ed25519_provisioner")
    known_hosts: Path = Path("/home/user1/.ssh/known_hosts_provisioner")
    ansible_dir: Path = REPO_ROOT / "worker/ubuntu/ansible"
    timeout: float = 120
    interval: float = 2
    command_timeout: float = 15

    def __post_init__(self):
        for value in (self.timeout, self.interval, self.command_timeout):
            if not math.isfinite(value) or value <= 0:
                raise ValueError("timeouts and interval must be finite and positive")


@dataclass(frozen=True)
class Result:
    step: str
    ready: bool = False
    fatal: bool = False


class ReadinessError(RuntimeError):
    pass


def _ssh_options(path):
    # -F disables user/system configuration; never reuse an existing SSH
    # connection or trust another host key store during verification.
    filename = str(path).replace("\\", "\\\\").replace('"', '\\"')
    return [
        "-F", "/dev/null",
        "-o", f'UserKnownHostsFile="{filename}"',
        "-o", "GlobalKnownHostsFile=/dev/null",
        "-o", "StrictHostKeyChecking=yes",
        "-o", "HostKeyAlgorithms=ssh-ed25519",
        "-o", "UpdateHostKeys=no",
        "-o", "CheckHostIP=no",
        "-o", "VerifyHostKeyDNS=no",
        "-o", "BatchMode=yes",
        "-o", "IdentitiesOnly=yes",
        "-o", "IdentityAgent=none",
        "-o", "PreferredAuthentications=publickey",
        "-o", "ControlMaster=no",
        "-o", "ControlPath=none",
        "-o", "ConnectTimeout=5",
    ]


class Verifier:
    """Inject command runner and clock for deterministic tests."""

    def __init__(self, settings=None, *, runner=subprocess.run,
                 clock=time.monotonic, sleep=time.sleep):
        self.settings = settings or Settings()
        self.runner = runner
        self.clock = clock
        self.sleep = sleep

    def _run(self, argv, deadline, *, cwd=None, env=None):
        remaining = deadline - self.clock()
        if remaining <= 0:
            raise TimeoutError("readiness deadline exceeded")
        try:
            return self.runner(argv, capture_output=True, text=True,
                               timeout=min(self.settings.command_timeout, remaining),
                               cwd=cwd, env=env)
        except subprocess.TimeoutExpired:
            return None

    def check(self, session, notification, pinned, deadline):
        """One attempt; never edits the persistent store."""
        host = worker_host(session.hostname)
        if (notification.hostname != session.hostname or
                notification.instance_id != session.instance_id):
            return Result("notification identity", fatal=True)
        opts = _ssh_options(pinned)
        ssh = ["ssh", *opts, "-i", str(self.settings.identity), f"user1@{host}"]
        env = {**os.environ, "LC_ALL": "C"}

        result = self._run(["getent", "ahostsv4", host], deadline, env=env)
        if result is None or result.returncode or not result.stdout.strip():
            return Result("name resolution")

        def remote(command):
            return self._run([*ssh, command], deadline, env=env)

        result = remote("true")
        if result is None:
            return Result("SSH")
        if result.returncode:
            # A changed/pin-mismatched key must never be accepted as ready.
            mismatch = ("Host key verification failed" in result.stderr or
                        "REMOTE HOST IDENTIFICATION HAS CHANGED" in result.stderr)
            return Result("SSH host key" if mismatch else "SSH", fatal=mismatch)

        result = remote("cloud-init query instance_id")
        if result is None or result.returncode:
            return Result("instance ID")
        if result.stdout.strip() != session.instance_id:
            return Result("instance ID mismatch", fatal=True)

        result = remote("cloud-init status")
        if result is None:
            return Result("cloud-init")
        status = next((line.partition(":")[2].strip() for line in result.stdout.splitlines()
                       if line.startswith("status:")), "")
        if result.returncode or status in ("error", "disabled", "degraded"):
            return Result("cloud-init failure", fatal=True)
        if status != "done":
            return Result("cloud-init")

        for name, command in (("Python 3", "python3 -c 'import sys; assert sys.version_info.major == 3'"),
                              ("passwordless sudo", "sudo -n true")):
            result = remote(command)
            if result is None or result.returncode:
                return Result(name)

        # Explicit inventory variables outrank ansible.cfg and environment
        # defaults; pass the same pin and disable SSH connection reuse.
        variables = {
            "ansible_connection": "ssh",
            "ansible_user": "user1",
            "ansible_ssh_private_key_file": str(self.settings.identity),
            "ansible_ssh_args": shlex.join(opts),
            "ansible_ssh_common_args": "",
            "ansible_ssh_extra_args": "",
            "ansible_host_key_checking": True,
            "ansible_become": True,
            "ansible_become_method": "sudo",
            "ansible_become_user": "root",
            "ansible_become_flags": "-H -S -n",
        }
        env.update(ANSIBLE_CONFIG=str(self.settings.ansible_dir / "ansible.cfg"),
                   ANSIBLE_HOST_KEY_CHECKING="True")
        result = self._run(["ansible", "-i", host + ",", "all",
                            "-m", "ansible.builtin.ping", "-e", json.dumps(variables)],
                           deadline, cwd=self.settings.ansible_dir, env=env)
        if result is None or result.returncode:
            return Result("Ansible ping")
        return Result("ready", ready=True)

    def verify_and_register(self, session, notification):
        """Poll until ready; register only after all checks succeed."""
        if (notification.hostname != session.hostname or
                notification.instance_id != session.instance_id):
            raise ReadinessError("notification identity mismatch")
        normalize_host_key(notification.host_key)
        deadline = self.clock() + self.settings.timeout
        last = "initialization"
        with temporary_known_hosts(session.hostname, notification.host_key) as pinned:
            while self.clock() < deadline:
                try:
                    result = self.check(session, notification, pinned, deadline)
                except TimeoutError:
                    break
                last = result.step
                if result.fatal:
                    raise ReadinessError(last)
                if result.ready:
                    if self.clock() >= deadline:
                        break
                    register_host_key(self.settings.known_hosts, session.hostname,
                                      notification.host_key)
                    return result
                remaining = deadline - self.clock()
                if remaining > 0:
                    self.sleep(min(self.settings.interval, remaining))
        raise TimeoutError(f"bootstrap readiness timed out: {last}")
