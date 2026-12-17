"""director-start's broker routing: mailbox lookup, retirement of a finished Director, launch confirmation and the CLI."""
import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

SOURCE = Path(__file__).resolve().parents[2]
PROGRAM = SOURCE / "director/bin/director-start"


class RouteBase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        (self.root / ".process").symlink_to(SOURCE / ".process", target_is_directory=True)
        self.ns = runpy.run_path(str(PROGRAM))
        self.route = self.ns["route"]
        self.cfg = {"worktree": str(self.root), "machine": "local", "project": "org/test"}
        self.enter(patch.object(sys, "path", [str(SOURCE / ".process"), *sys.path]))
        self.enter(patch.object(Path, "home", return_value=self.root))
        self.enter(patch("runtime.config.project_binding", return_value={"slug": "org/test", "root": str(self.root)}))
        self.enter(patch("runtime.config.broker_config", return_value=self.root / "broker.json"))
        self.enter(patch("runtime.config.private_configuration", return_value=self.cfg))
        self.caller = {"state": "live", "address": "t2", "cwd": str(self.root), "labels": {}}
        self.replies = []
        self.calls = []

        def command(argv, **kwargs):
            self.calls.append((argv, kwargs))
            return json.dumps(self.replies.pop(0))
        self.enter(patch.dict(self.route.__globals__, command=command))

    def enter(self, context):
        value = context.start()
        self.addCleanup(context.stop)
        return value

    def launch_replies(self, terminal="t3", **launch):
        record = dict({"terminal": terminal, "id": "receipt"}, **launch)
        return [self.caller, {"state": {"owner": None}, "revision": 4},
                {"machine": "local", "state": "owned", "terminal": terminal},
                {"state": {"directorLaunch": record}},
                dict(self.caller, address=terminal, labels={"process.director": "receipt"})]


class MailboxTests(RouteBase):
    def test_only_the_session_that_owns_the_launched_director_receives_its_mailbox(self):
        launch = {"terminal": "t2", "state": "launched", "caller": "who", "id": "receipt"}
        state = {"state": {"owner": {"terminal": "t2", "machine": "local"}, "directorLaunch": launch}}
        self.caller["labels"] = {"process.director": "receipt"}
        with patch("runtime.director.caller_identity", return_value="who"), \
                patch("runtime.director_channel.mailbox", return_value=self.root / "box"):
            self.replies = [self.caller, state]
            self.assertEqual(self.route(self.root, "t2", mailbox_only=True), str(self.root / "box"))
            for change in ({"state": "pending"}, {"caller": ""}, {"terminal": "t9"}):
                with self.subTest(change=change):
                    self.replies = [self.caller, {"state": dict(state["state"], directorLaunch=dict(launch, **change))}]
                    with self.assertRaisesRegex(ValueError, "does not own the project Director"):
                        self.route(self.root, "t2", mailbox_only=True)
            self.replies = [dict(self.caller, labels={}), state]
            with self.assertRaisesRegex(ValueError, "does not own"):
                self.route(self.root, "t2", mailbox_only=True)


class RouteTests(RouteBase):
    def test_a_foreign_terminal_or_checkout_is_refused_before_the_broker_is_asked(self):
        self.replies = [dict(self.caller, state="finished")]
        with self.assertRaisesRegex(ValueError, "live project terminal"):
            self.route(self.root, "t2")
        self.replies = [self.caller]
        self.cfg["worktree"] = str(self.root / "elsewhere")
        with self.assertRaisesRegex(ValueError, "registered checkout"):
            self.route(self.root, "t2")
        self.assertEqual(len(self.calls), 2)

    def test_a_finished_local_director_is_retired_with_a_signed_request_then_the_new_one_is_told_to_start(self):
        replies = self.launch_replies()
        replies[1] = {"state": {"owner": {"terminal": "t1", "machine": "local"}}, "revision": 4}
        replies.insert(2, {})  # the broker's answer to the retirement
        replies.append("")  # hc send
        self.replies = replies
        authority = Mock()
        authority.sign.return_value = "sig"
        self.cfg["allowedSigners"] = str(self.root / "keys/signers")
        with patch("runtime.director.finished_local_director", return_value=True), \
                patch("runtime.authority.Authority", return_value=authority):
            message = self.route(self.root, "t2")
        self.assertEqual(message, "Start delivered to org/test Director (t3).")
        request = authority.sign.call_args.args[0]
        self.assertEqual((request["operation"], request["terminal"], request["revision"]), ("retire", "t1", 4))
        self.assertEqual(authority.sign.call_args.args[1], self.root / "keys/retirement")
        authority.verify.assert_called_once_with(request, "sig", "director-retirement")
        applied = next(c for c in self.calls if "apply" in c[0])
        self.assertEqual(json.loads(applied[1]["input"]), {"request": request, "signature": "sig"})
        self.assertEqual(self.calls[-1][0], ["hc", "send", "t3", "start"])

    def test_a_retirement_that_loses_the_journal_race_is_signed_again_at_the_new_revision(self):
        replies = self.launch_replies()
        replies[1] = {"state": {"owner": {"terminal": "t1", "machine": "local"}}, "revision": 4}
        lost = subprocess.CalledProcessError(3, "process-broker apply")
        replies[2:2] = [lost, {"state": {"owner": {"terminal": "t1", "machine": "local"}}, "revision": 5}, {}]
        replies.append("")  # hc send
        self.replies = replies

        def command(argv, **kwargs):
            self.calls.append((argv, kwargs))
            reply = self.replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return json.dumps(reply)
        authority = Mock()
        authority.sign.return_value = "sig"
        self.cfg["allowedSigners"] = str(self.root / "keys/signers")
        with patch.dict(self.route.__globals__, command=command), \
                patch.dict(self.route.__globals__["time"].__dict__, sleep=lambda _: None), \
                patch("runtime.director.finished_local_director", return_value=True), \
                patch("runtime.authority.Authority", return_value=authority):
            self.assertEqual(self.route(self.root, "t2"), "Start delivered to org/test Director (t3).")
        self.assertEqual([c.args[0]["revision"] for c in authority.sign.call_args_list], [4, 5])
        self.assertEqual(len([c for c in self.calls if "apply" in c[0]]), 2)

    def test_launch_confirmation_failures_and_self_start_are_refused(self):
        replies = self.launch_replies()
        replies[2] = {"machine": "remote", "state": "owned", "terminal": "t3"}
        self.replies = replies
        with self.assertRaisesRegex(ValueError, "could not confirm a local Director"):
            self.route(self.root, "t2")
        replies = self.launch_replies()
        replies[4]["labels"] = {"process.director": "another"}
        self.replies = replies
        with self.assertRaisesRegex(ValueError, "no longer matches the signed project launch"):
            self.route(self.root, "t2")
        self.replies = self.launch_replies(terminal="t2")
        self.replies[4]["address"] = "t2"
        with self.assertRaisesRegex(ValueError, "Use process-director start inside the managed Director"):
            self.route(self.root, "t2")


class MainTests(unittest.TestCase):
    def main(self, argv, stdin="", env=None, route=None, dirs=()):
        ns = runpy.run_path(str(PROGRAM))
        route = route or Mock(return_value="message")
        out, err = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, env if env is not None else {"HC_TERMINAL_ID": "t5"}, clear=env is not None), \
                patch.object(sys, "argv", ["director-start", *argv]), patch.object(sys, "stdin", io.StringIO(stdin)), \
                patch.object(Path, "is_dir", lambda path: str(path) in dirs), patch.dict(ns["main"].__globals__, route=route, submit_start=route), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = ns["main"]()
            except SystemExit as stop:
                code = stop.code
        return code, out.getvalue(), route

    def test_the_plain_command_routes_from_the_working_directory_and_prints_the_result(self):
        code, out, route = self.main([])
        self.assertEqual((code, out), (0, "message\n"))
        route.assert_called_once_with(os.getcwd(), "t5")
        code, out, route = self.main(["--caller-mailbox"])
        self.assertEqual((out, route.call_args.kwargs), ("message\n", {"mailbox_only": True}))
        for argv, env in (([], {}), (["--bogus"], {"HC_TERMINAL_ID": "t5"}), (["--caller-mailbox"], {})):
            with self.subTest(argv=argv, env=env):
                code, out, route = self.main(argv, env=env)
                self.assertIn("ordinary Herdr project terminal", str(code))
                route.assert_not_called()

    def test_the_prompt_hook_stops_the_prompt_with_the_routing_message_only_for_start(self):
        event = json.dumps({"prompt": " START ", "cwd": "/p"})
        code, out, route = self.main(["--claude-prompt"], stdin=event)
        self.assertEqual(json.loads(out), {"continue": False, "stopReason": "message"})
        route.assert_called_once_with("/p", "t5")
        for stdin, env, dirs in ((json.dumps({"prompt": "go", "cwd": "/p"}), None, ()), (event, {}, ()),
                                 (event, None, ("/run/process-grant",))):
            code, out, route = self.main(["--claude-prompt"], stdin=stdin, env=env, dirs=dirs)
            self.assertEqual((code, out), (0, ""))
            route.assert_not_called()

    def test_a_directory_outside_any_project_exits_two_with_the_reason(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder).resolve()
            (home / ".process").symlink_to(SOURCE / ".process", target_is_directory=True)
            work = home / "plain"
            work.mkdir()
            out, err = io.StringIO(), io.StringIO()
            with patch.dict(os.environ, {"HOME": str(home), "HC_TERMINAL_ID": "t5"}), patch.object(sys, "argv", ["director-start"]), \
                    patch.object(sys, "path", list(sys.path)), contextlib.chdir(work), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                with self.assertRaises(SystemExit) as stop:
                    runpy.run_path(str(PROGRAM), run_name="__main__")
            self.assertEqual(stop.exception.code, 2)
            self.assertTrue(err.getvalue().strip())
            self.assertEqual(out.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
