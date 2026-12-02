import json
import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from provisioner.ubuntu.host_keys import register_host_key, temporary_known_hosts
from provisioner.ubuntu.readiness import ReadinessError, Settings, Verifier
from provisioner.ubuntu.session import Notification, Session
from test_bootstrap_callback import key


class HostKeyTests(unittest.TestCase):
    def test_temporary_pin(self):
        with temporary_known_hosts("w2", key()) as path:
            self.assertEqual(path.read_text(), f"w2.local {key()}\n")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertFalse(path.exists())

    def test_register_and_replace(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "known_hosts"
            register_host_key(path, "w1", key())
            register_host_key(path, "w2", key())
            register_host_key(path, "w2", key(2))
            self.assertEqual(path.read_text(), f"w1.local {key()}\nw2.local {key(2)}\n")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_atomic_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "known_hosts"
            register_host_key(path, "w2", key())
            original = path.read_bytes()
            with patch("provisioner.ubuntu.host_keys.os.replace", side_effect=OSError("failure")):
                with self.assertRaises(OSError):
                    register_host_key(path, "w2", key(2))
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_unsupported_store_and_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "known_hosts"
            path.write_text("*.local " + key() + "\n")
            original = path.read_bytes()
            with self.assertRaises(ValueError):
                register_host_key(path, "w2", key(2))
            self.assertEqual(path.read_bytes(), original)
            link = path.parent / "link"
            link.symlink_to(path)
            with self.assertRaises(ValueError):
                register_host_key(link, "w2", key(2))


class VerificationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        base = Path(self.directory.name)
        self.settings = Settings(identity=base / "identity", known_hosts=base / "known_hosts",
                                 ansible_dir=base, timeout=5, interval=1, command_timeout=2)
        self.session = Session("w2")
        self.notification = Notification("w2", self.session.instance_id, key(2))
        register_host_key(self.settings.known_hosts, "w2", key())
        self.original = self.settings.known_hosts.read_bytes()
        self.now = 0
        self.calls = []
        self.responses = {}
        self.verifier = Verifier(self.settings, runner=self.run_command,
                                 clock=lambda: self.now, sleep=self.advance)

    def advance(self, seconds):
        self.now += seconds

    def run_command(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        self.assertGreater(kwargs["timeout"], 0)
        self.assertLessEqual(kwargs["timeout"], self.settings.command_timeout)
        command = argv[-1] if argv[0] == "ssh" else argv[0]
        defaults = {"getent": "192.0.2.1 STREAM w2.local\n",
                    "cloud-init query instance_id": self.session.instance_id + "\n",
                    "cloud-init status": "status: done\n"}
        response = self.responses.get(command)
        if isinstance(response, list):
            response = response.pop(0) if response else None
        if isinstance(response, BaseException):
            raise response
        code, stdout, stderr = response or (0, defaults.get(command, ""), "")
        if argv[0] == "ssh":
            self.assertIn("StrictHostKeyChecking=yes", argv)
            self.assertIn("GlobalKnownHostsFile=/dev/null", argv)
            self.assertIn("ControlPath=none", argv)
            self.assertIn("IdentityAgent=none", argv)
            self.assertIn("HostKeyAlgorithms=ssh-ed25519", argv)
            self.assertIn(str(self.settings.identity), argv)
            option = next(x for x in argv if x.startswith("UserKnownHostsFile="))
            path = Path(shlex.split(option)[0].split("=", 1)[1])
            self.assertEqual(path.read_text(), f"w2.local {key(2)}\n")
            self.assertEqual(self.settings.known_hosts.read_bytes(), self.original)
        if argv[0] == "ansible":
            variables = json.loads(argv[argv.index("-e") + 1])
            options = shlex.split(variables["ansible_ssh_args"])
            self.assertIn("StrictHostKeyChecking=yes", options)
            self.assertIn("ControlPath=none", options)
            self.assertTrue(variables["ansible_host_key_checking"])
            self.assertTrue(variables["ansible_become"])
            self.assertEqual(variables["ansible_ssh_private_key_file"], str(self.settings.identity))
            self.assertEqual(kwargs["cwd"], self.settings.ansible_dir)
            self.assertIn("ansible.builtin.ping", argv)
            self.assertEqual(self.settings.known_hosts.read_bytes(), self.original)
        return subprocess.CompletedProcess(argv, code, stdout, stderr)

    def verify(self):
        return self.verifier.verify_and_register(self.session, self.notification)

    def test_success(self):
        self.assertTrue(self.verify().ready)
        self.assertEqual(self.settings.known_hosts.read_text(), f"w2.local {key(2)}\n")
        self.assertEqual([a[0] if a[0] != "ssh" else a[-1] for a, _ in self.calls],
                         ["getent", "true", "cloud-init query instance_id", "cloud-init status",
                          "python3 -c 'import sys; assert sys.version_info.major == 3'",
                          "sudo -n true", "ansible"])

    def test_retry_until_ready(self):
        self.responses["getent"] = [(2, "", "")]
        self.responses["true"] = [(255, "", "Connection refused")]
        self.responses["cloud-init status"] = [(0, "status: running\n", "")]
        self.assertTrue(self.verify().ready)
        self.assertEqual(self.now, 3)

    def test_command_timeout_retry(self):
        self.responses["true"] = [subprocess.TimeoutExpired("ssh", 2)]
        self.assertTrue(self.verify().ready)

    def test_wrong_session(self):
        self.responses["cloud-init query instance_id"] = (0, "old\n", "")
        with self.assertRaisesRegex(ReadinessError, "instance ID mismatch"):
            self.verify()
        self.assertEqual(self.settings.known_hosts.read_bytes(), self.original)
        self.assertEqual(self.now, 0)

    def test_wrong_notification(self):
        self.notification = Notification("w3", self.session.instance_id, key())
        with self.assertRaises(ReadinessError):
            self.verify()
        self.assertEqual(self.calls, [])

    def test_wrong_host_key(self):
        self.responses["true"] = (255, "", "Host key verification failed.")
        with self.assertRaisesRegex(ReadinessError, "SSH host key"):
            self.verify()
        self.assertEqual(self.settings.known_hosts.read_bytes(), self.original)

    def test_cloud_init_failure(self):
        self.responses["cloud-init status"] = (2, "status: degraded done\n", "")
        with self.assertRaisesRegex(ReadinessError, "cloud-init failure"):
            self.verify()
        self.assertEqual(self.settings.known_hosts.read_bytes(), self.original)

    def test_failed_checks_do_not_register(self):
        for command in ("getent", "true", "cloud-init query instance_id",
                        "python3 -c 'import sys; assert sys.version_info.major == 3'",
                        "sudo -n true", "ansible"):
            with self.subTest(command=command):
                self.now = 0
                self.responses = {command: (1, "", "")}
                with self.assertRaises(TimeoutError):
                    self.verify()
                self.assertEqual(self.now, self.settings.timeout)
                self.assertEqual(self.settings.known_hosts.read_bytes(), self.original)

    def test_invalid_settings(self):
        for value in (0, -1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                Settings(timeout=value)


if __name__ == "__main__":
    unittest.main()
