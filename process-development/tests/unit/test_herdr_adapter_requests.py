"""herdr-adapter and director-guards driven in-process with a scripted Director broker."""
import argparse
import contextlib
import importlib
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

KIT = Path(settings.__file__).resolve().parents[1]
RECEIPT = "b" * 64


class Broker:
    """Answers each Director operation from a table of values or exceptions or callables, and records the calls."""

    def __init__(self, **answers):
        self.answers, self.calls = answers, []

    def __call__(self, operation, *arguments):
        self.calls.append((operation, *arguments))
        answer = self.answers[operation]
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, list) and operation == "session":
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        return answer(*arguments) if callable(answer) else answer


class AdapterBase(unittest.TestCase):
    script = None

    def load(self, run_name="loaded", argv=(), broker=None, environment=None):
        with patch.object(sys, "path", [str(KIT), *sys.path]), patch.dict(sys.modules), \
                patch.dict(os.environ, environment or {}), patch.object(sys, "argv", ["adapter", *argv]):
            client = importlib.import_module("runtime.director_client")
            with patch.object(client, "request", broker or Broker()):
                return runpy.run_path(str(KIT / self.script), run_name=run_name)

    def run_main(self, argv, broker=None, environment=None):
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                self.load("__main__", argv, broker, environment)
            except SystemExit as stop:
                code = stop.code
        return code, out.getvalue(), err.getvalue()


class HerdrAdapterRequestTests(AdapterBase):
    script = "adapters/herdr/herdr-adapter.py"

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        (self.root / ".process").mkdir()
        (self.root / ".process/project.json").write_text(json.dumps({"repository": {"slug": "org/repo"}}))
        self.brief = self.root / "brief"
        self.brief.write_text("Implement the written criterion.")
        self.adapter = self.load()
        self.Refused = self.adapter["Refused"]

    def args(self, *argv):
        return self.adapter["parser"]().parse_args(list(argv))

    def run_op(self, broker, *argv, **options):
        return self.adapter["execute"](self.args(*argv), broker, **options)

    def test_documents_are_read_only_when_small_regular_text_files(self):
        document = self.adapter["document"]
        self.assertEqual(document(str(self.brief)), "Implement the written criterion.")
        big, binary, link, fifo = (self.root / name for name in ("big", "binary", "link", "fifo"))
        big.write_bytes(b"x" * (self.adapter["LIMIT"] + 1))
        binary.write_bytes(b"a\0b")
        link.symlink_to(self.brief)
        os.mkfifo(fifo)
        for path in (big, binary, fifo):
            with self.subTest(path=path.name), self.assertRaises(self.Refused):
                document(str(path))
        for path in (link, self.root):
            with self.subTest(path=path.name), self.assertRaises(OSError):
                document(str(path))
        with self.assertRaises(FileNotFoundError):
            document(str(self.root / "missing"))

    def test_start_dispatches_only_a_named_issue_for_the_owning_project_and_session(self):
        base = ["start", "--repo", str(self.root), "--name", "issue-7-example-task", "--session", "t1",
                "--agent", "claude", "--prompt-file", str(self.brief)]
        resume = {"brief": {"project": "org/repo", "owner": {"terminal": "t1"}}}
        broker = Broker(resume=resume, dispatch={"id": RECEIPT, "terminal": "t2", "status": "launched"})
        self.assertEqual(self.run_op(broker, *base), {"paneId": RECEIPT, "panelId": "t2", "delivery": "launched"})
        self.assertEqual(broker.calls, [("resume",), ("dispatch", 7)])
        self.assertEqual(self.run_op(Broker(resume=resume, dispatch={"id": RECEIPT, "status": "queued"}),
                                     *base[:6], "org/repo", *base[7:])["panelId"], None)
        empty = self.root / "empty"
        empty.write_text(" \n")
        refusals = (
            (base[:-1] + [str(empty)], Broker(), "empty task brief"),
            ([*base[:4], "issue-0-x", *base[5:]], Broker(), "invalid issue branch name"),
            ([*base[:4], "issue-7", *base[5:]], Broker(), "invalid issue branch name"),
            ([*base[:6], "t9", *base[7:]], Broker(resume=resume), "different project or Director"),
            (base, Broker(resume={"brief": {"project": "other/x", "owner": {"terminal": "t1"}}}),
             "different project or Director"),
            (["schedule", "--session", "t1", "--name", "n", "--cron", "* * * * *", "--agent", "a",
              "--prompt-file", str(self.brief)], Broker(), "automation schedule"),
        )
        for argv, refused_broker, message in refusals:
            with self.subTest(message=message, argv=argv[:5]), self.assertRaisesRegex(self.Refused, message):
                self.run_op(refused_broker, *argv)
            self.assertNotIn("dispatch", [call[0] for call in refused_broker.calls])

    def test_receipt_commands_report_wait_for_and_close_only_the_owned_terminal(self):
        live = {"herdr": "live", "delivery": "settled", "terminal": "t2", "issue": 7}
        reserved = {"herdr": "absent", "delivery": "reserved", "terminal": "", "issue": 7}
        finished = {"herdr": "finished", "delivery": "settled", "terminal": "t2", "issue": 7}
        with self.assertRaisesRegex(self.Refused, "action receipt is required"):
            self.run_op(Broker(), "alive", "--pane", "nope")
        self.assertEqual(self.run_op(Broker(session=[live]), "alive", "--pane", RECEIPT),
                         {"paneId": RECEIPT, "alive": True})
        self.assertEqual(self.run_op(Broker(session=[finished]), "alive", "--pane", RECEIPT)["alive"], False)
        waits = []
        broker = Broker(session=[live, reserved, finished])
        status = self.root / "status"
        self.assertEqual(self.run_op(broker, "wait", "--pane", RECEIPT, "--as", "director",
                                     "--status-file", str(status), sleep=waits.append),
                         {"event": finished, "status": None})
        self.assertEqual((waits, len(broker.calls)), ([2, 2], 3))
        status.write_text("done")
        self.assertEqual(self.run_op(Broker(session=[finished]), "wait", "--pane", RECEIPT, "--as", "x",
                                     "--status-file", str(status))["status"], "done")
        self.assertEqual(self.run_op(Broker(session=[finished]), "wait", "--pane", RECEIPT, "--as", "x")["status"], None)
        tab = Broker(session=[finished], **{"dispatch-role": {"id": RECEIPT, "terminal": "t5", "status": "launched"}})
        self.assertEqual(self.run_op(tab, "tab", "--pane", RECEIPT, "--role", "qa", "--prompt-file", str(self.brief)),
                         {"paneId": RECEIPT, "tabId": "t5", "panelId": "t5", "delivery": "launched"})
        self.assertEqual(tab.calls[-1], ("dispatch-role", 7, "qa"))
        archive = {"archive-session": {"terminal": "t2"}}
        for mode, closed in (("close", "archived"), ("close-tab", "tab")):
            done = self.run_op(Broker(session=[finished], **archive), mode, "--pane", RECEIPT, "--panel", "t2")
            self.assertEqual(done, {"paneId": RECEIPT, "panelId": "t2", "closed": closed})
        for panel, session, reply, message in (
                ("bad panel", finished, archive, "invalid Herdr terminal address"),
                ("t3", finished, archive, "does not belong to this receipt"),
                ("t2", finished, {"archive-session": {"terminal": "t8"}}, "archive receipt belongs to a different"),
                ("t4", dict(finished, terminal=""), {"archive-session": {"terminal": "t9"}}, "different terminal")):
            with self.subTest(panel=panel), self.assertRaisesRegex(self.Refused, message):
                self.run_op(Broker(session=[session], **reply), "close", "--pane", RECEIPT, "--panel", panel)

    def test_the_command_line_prints_a_result_or_exits_3_and_checks_the_adapter_selector(self):
        code, out, err = self.run_main(["alive", "--pane", RECEIPT],
                                       Broker(session=[{"herdr": "live"}]))
        self.assertEqual((code, json.loads(out), err), (0, {"paneId": RECEIPT, "alive": True}, ""))
        for argv, broker in ((["alive", "--pane", "x"], Broker()), (["alive", "--pane", RECEIPT], Broker(session=[{}])),
                             (["alive", "--pane", RECEIPT], Broker(session=OSError("no mailbox")))):
            code, out, err = self.run_main(argv, broker)
            self.assertEqual((code, out), (3, ""))
            self.assertTrue(err.startswith("herdr-adapter: "))
        settings_file = self.root / "settings.json"
        selector = ["--check-selector", "alive", "--pane", RECEIPT]
        environment = {"DIRECTOR_SETTINGS": str(settings_file)}
        broker = Broker(session=[{"herdr": "live"}])
        self.assertEqual(self.run_main(selector, broker, environment)[0], 0)
        for text, accepted in (('{"adapter": "herdr"}', True), ("{}", True), ('{"adapter": "other"}', False),
                               ("[]", False), ("{", False)):
            settings_file.write_text(text)
            code, out, err = self.run_main(selector, Broker(session=[{"herdr": "live"}]), environment)
            self.assertEqual(code, 0 if accepted else 2, text)
            if not accepted:
                self.assertTrue(err.startswith("director-adapter: "))
        self.assertEqual(self.run_main(selector, Broker(session=[{"herdr": "live"}]), {"DIRECTOR_SETTINGS": ""})[0], 0)


class DirectorGuardsRequestTests(AdapterBase):
    script = "adapters/herdr/director_guards.py"

    def test_reports_are_written_privately_and_only_settled_sessions_are_reaped(self):
        with tempfile.TemporaryDirectory() as tmp:
            guards = self.load()
            log, events = Path(tmp) / "log", Path(tmp) / "events"
            sessions = {"a" * 64: {"delivery": "settled", "herdr": "absent"},
                        "b" * 64: {"delivery": "settled", "herdr": "live"},
                        "c" * 64: {"delivery": "reserved", "herdr": "finished"}}
            broker = Broker(resume={"brief": {"pending": 2}}, **{"cleanup-candidates": list(sessions),
                                                                  "reap-session": {"state": "clear"}},
                            session=lambda receipt: sessions[receipt])
            parsed = guards["parser"]().parse_args(["supervise", "--events", str(events), "--reap-log", str(log)])
            output = guards["execute"](parsed, broker)
            self.assertEqual(output, {"watch": {"pending": 2},
                                      "cleanup": [{"receipt": "a" * 64, "result": {"state": "clear"}}]})
            self.assertEqual(json.loads(events.read_text()), {"pending": 2})
            self.assertEqual(log.stat().st_mode & 0o777, 0o600)
            watch = guards["execute"](guards["parser"]().parse_args(["watch", "--once"]), broker)
            self.assertEqual(watch, {"watch": {"pending": 2}})
            self.assertIsNone(guards["append_report"](None, {"x": 1}))
            log.chmod(0o666)
            with self.assertRaisesRegex(ValueError, "owner-private regular file"):
                guards["append_report"](str(log), {"x": 1})
            code, out, err = self.run_main(["sessions"], Broker(sessions={"live": 4}))
            self.assertEqual((code, out, err), (0, "4\n", ""))
            code, out, err = self.run_main(["reap", "--log", str(log)], broker)
            self.assertEqual((code, out), (3, ""))
            self.assertTrue(err.startswith("director-guards: "))


if __name__ == "__main__":
    unittest.main()
