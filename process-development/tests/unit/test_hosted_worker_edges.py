import json
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import hosted_worker
from kit.runtime.hosted_worker import (await_worker_tool, governed_command, interactive_metrics, provider_command,
                                       restrict_interactive_codex)

IMAGE = "sha256:" + "a" * 64
IDENT = "d" * 64


class HostedWorkerEdgeTests(unittest.TestCase):
    def test_a_workspace_tool_that_fails_its_check_or_never_appears_stops_the_launch(self):
        holder = Mock(poll=Mock(return_value=None))
        broken = subprocess.CompletedProcess([], 2, "", "permission denied")
        with patch.object(hosted_worker.subprocess, "run", return_value=broken), \
                self.assertRaisesRegex(RuntimeError, "failed its startup check"):
            await_worker_tool("docker", IDENT, holder, hosted_worker.time.monotonic() + 3)
        wrong = subprocess.CompletedProcess([], 0, json.dumps(dict(id=2, result=dict(tools=[dict(name="workspace")]))), "")
        with patch.object(hosted_worker.subprocess, "run", return_value=wrong), \
                self.assertRaisesRegex(RuntimeError, "did not advertise"):
            await_worker_tool("docker", IDENT, holder, hosted_worker.time.monotonic() + 3)
        for poll, deadline in ((1, 3), (None, -1)):
            with self.subTest(poll), self.assertRaisesRegex(RuntimeError, "did not become ready"):
                await_worker_tool("docker", IDENT, Mock(poll=Mock(return_value=poll)), hosted_worker.time.monotonic() + deadline)

    def test_a_director_terminal_carries_its_instructions_and_an_unsafe_server_name_is_refused(self):
        cmd = provider_command("codex", "model", "brief", "/usr/bin/docker", IDENT, endpoint="http://127.0.0.1:1/mcp", interactive=True)
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "AGENTS.md").write_text("director rules")
            seen = []
            def listing(argv, **options):
                seen.append(argv)
                return subprocess.CompletedProcess(argv, 0, json.dumps([dict(name="worker", enabled=True),
                                                                        dict(name="off", enabled=False)]))
            flags = restrict_interactive_codex(cmd, tmp, {}, listing, director=True)
            self.assertIn("developer_instructions=" + json.dumps("director rules"), flags)
            self.assertFalse(any("mcp_servers.off" in flag for flag in flags))
            unsafe = lambda argv, **options: subprocess.CompletedProcess(argv, 0, json.dumps([dict(name="bad name", enabled=True)]))
            with self.assertRaisesRegex(RuntimeError, "cannot safely disable"):
                restrict_interactive_codex(cmd, tmp, {}, unsafe)
        with self.assertRaisesRegex(ValueError, "unknown hosted worker harness"):
            provider_command("other", "m", "b", "/usr/bin/docker", IDENT)

    def test_interactive_metrics_stop_when_asked_and_fall_back_to_an_empty_sample_when_collection_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            grant, outbox, home = root / "grant", root / "outbox", root / "home"
            for directory in (grant, outbox, home):
                directory.mkdir()
            cwd = home / "cwd"
            cwd.mkdir()
            stopped = threading.Event()
            stopped.set()
            interactive_metrics(grant, home, "claude", cwd, {}, stopped)
            self.assertEqual(list(grant.iterdir()), [])
            for operation in ("ack", "settle"):
                (outbox / ("coaching-request-" + operation)).touch()
            collected = Mock(stdout=json.dumps(dict(harness="claude", unread=0, sessions=[])))
            with patch.object(hosted_worker.subprocess, "run", return_value=collected):
                interactive_metrics(grant, home, "claude", cwd, {}, threading.Event())
            self.assertEqual(json.loads((grant / "hosted-coaching-ack.json").read_text())["unread"], 0)
            failing = Mock(side_effect=subprocess.CalledProcessError(1, "node"))
            for harness in ("claude", "codex"):
                (grant / "hosted-coaching-ack.json").unlink(missing_ok=True)
                (grant / "hosted-coaching-settle.json").unlink(missing_ok=True)
                with self.subTest(harness), patch.object(hosted_worker.subprocess, "run", failing):
                    interactive_metrics(grant, home, harness, cwd, {"HOME": tmp}, threading.Event())
                self.assertEqual(json.loads((grant / "hosted-coaching-settle.json").read_text()),
                                 dict(harness=harness, unread=1, sessions=[]))

    def test_a_worker_that_is_not_the_registered_disconnected_one_is_not_governed(self):
        spec = dict(harness="claude", hostedWorker=True)
        with tempfile.TemporaryDirectory() as tmp:
            grant = Path(tmp)
            connected = ["docker", "run", IMAGE, "claude", "--", "brief"]
            with self.assertRaisesRegex(ValueError, "disconnected registered worker"):
                governed_command(spec, connected, IMAGE, grant)
            no_kit = ["docker", "run", "--network=none", IMAGE, "claude", "--", "brief"]
            with self.assertRaisesRegex(ValueError, "one read-only process kit"):
                governed_command(spec, no_kit, IMAGE, grant)
            self.assertEqual(governed_command(dict(harness="claude"), no_kit, IMAGE, grant), no_kit)


if __name__ == "__main__":
    unittest.main()
