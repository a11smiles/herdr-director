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


class HostedTurnRecordTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.grant = self.root / "grant"
        self.grant.mkdir()
        self.turns = self.root / "state" / "hosted-turns"
        self.turns.parent.mkdir(mode=0o700)

    def lines(self):
        return [json.loads(line) for file in sorted(self.turns.glob("*.jsonl")) for line in file.read_text().splitlines()]

    def test_a_turn_records_its_project_task_stage_role_and_folder_when_it_starts(self):
        (self.grant / "assignment.json").write_text(json.dumps(dict(project="o/one", issue=456, stage="development", cause="act-1")))
        cwd = self.root / "slot-1" / "session"
        cwd.mkdir(parents=True)
        turn = hosted_worker.begin_turn(self.turns, self.grant, ["--label", "x", "--env=PROCESS_ROLE=csharp-api-developer"], "claude", cwd)
        hosted_worker.note_turn(self.turns, turn, "session", session="s-1")
        hosted_worker.note_turn(self.turns, turn, "end")
        start, session, end = self.lines()
        self.assertEqual((start["event"], start["project"], start["issue"], start["stage"], start["role"], start["cwd"], start["action"]),
                         ("start", "o/one", 456, "development", "csharp-api-developer", str(cwd), "act-1"))
        self.assertEqual((session["session"], end["event"], {line["turn"] for line in self.lines()}), ("s-1", "end", {turn}))
        self.assertEqual(oct(next(self.turns.glob("*.jsonl")).stat().st_mode & 0o777), "0o600")

    def test_a_record_that_cannot_be_made_or_written_never_stops_the_turn(self):
        self.assertIsNone(hosted_worker.begin_turn(None, self.grant, [], "claude", self.root))
        self.assertIsNone(hosted_worker.begin_turn(self.turns, self.grant, [], "claude", self.root))
        (self.grant / "assignment.json").write_text(json.dumps(dict(project="not a slug", issue=1)))
        self.assertIsNone(hosted_worker.begin_turn(self.turns, self.grant, [], "claude", self.root))
        self.turns.write_text("a file where the folder belongs")
        (self.grant / "assignment.json").write_text(json.dumps(dict(project="o/one", issue=1)))
        with patch.object(hosted_worker.sys, "stderr") as stderr:
            turn = hosted_worker.begin_turn(self.turns, self.grant, [], "claude", self.root)
            hosted_worker.note_turn(self.turns, turn, "end")
        self.assertIn("Hosted turn not recorded:", "".join(call.args[0] for call in stderr.write.call_args_list))

    def test_nothing_is_recorded_outside_an_installed_kit(self):
        self.assertIsNone(hosted_worker.turn_records())
        self.assertEqual(hosted_worker.turn_records(self.root / "state"), self.turns)


if __name__ == "__main__":
    unittest.main()
