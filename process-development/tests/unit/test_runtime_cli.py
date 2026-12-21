import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

from kit.runtime import cli
from kit.runtime.dispatch import Refused


from launched import past_interpreter  # noqa: E402


class Stdin:
    def __init__(self, data, tty=False):
        self.buffer = io.BytesIO(data)
        self.tty = tty

    def isatty(self):
        return self.tty


class Capture(io.StringIO):
    buffer = io.BytesIO()


def run(argv, stdin=b"", binding=None, **patches):
    """Runs cli.main with the project binding replaced; returns (code, stdout, stderr)."""
    binding = binding or dict(root="/proj", slug="proj", branch="main", project={})
    out, err = Capture(), io.StringIO()
    with contextlib.ExitStack() as stack:
        stack.enter_context(patch.object(cli, "project_binding", return_value=binding))
        for name, value in patches.items():
            stack.enter_context(patch.object(cli, name, value))
        stack.enter_context(patch.object(sys, "stdin", Stdin(stdin)))
        stack.enter_context(contextlib.redirect_stdout(out))
        stack.enter_context(contextlib.redirect_stderr(err))
        try:
            code = cli.main(argv)
        except SystemExit as exit_:
            code = exit_.code
    return code, out.getvalue(), err.getvalue()


class BrokerTransportTests(unittest.TestCase):
    def test_agent_socket_is_truncated_below_the_unix_socket_limit_and_broker_requests_pass_the_operation(self):
        with patch.object(cli, "broker_config", return_value=Path("/x/" + "n" * 40 + ".json")), \
                patch.object(Path, "home", return_value=Path("/home/u")):
            self.assertEqual(cli.agent_socket("slug"), Path("/home/u/.process/channels/" + "n" * 24))
        reply = Mock(returncode=0, stdout=b'{"a": 1}', stderr=b"")
        with patch.object(cli, "broker_config", return_value=Path("/c/b.json")), \
                patch.object(cli.subprocess, "run", return_value=reply) as runner:
            self.assertEqual(cli.broker_request("slug", "state", b"raw", flags=["--x", "1"], timeout=9), {"a": 1})
        command = runner.call_args.args[0]
        command = past_interpreter(command)
        self.assertEqual(command[0].name, "process-broker")
        self.assertEqual(command[1:], ["state", "--config", Path("/c/b.json"), "--x", "1"])
        self.assertEqual((runner.call_args.kwargs["input"], runner.call_args.kwargs["timeout"]), (b"raw", 9))
        for stderr, message in ((b" bad thing \n", "bad thing"), (b"", "broker refused request"), (b"\xff", "�")):
            reply = Mock(returncode=3, stdout=b"", stderr=stderr)
            with self.subTest(stderr=stderr), patch.object(cli, "broker_config", return_value=Path("/c/b.json")), \
                    patch.object(cli.subprocess, "run", return_value=reply):
                with self.assertRaisesRegex(Refused, message):
                    cli.broker_request("slug", "state")


class DirectorPacketTests(unittest.TestCase):
    def packet(self, **over):
        request = dict(operation="start", project="proj", terminal="t1")
        request.update(over)
        return json.dumps(dict(request=request, signature="s")).encode()

    def test_a_terminal_reads_only_its_own_owner_private_authorisation(self):
        with tempfile.TemporaryDirectory() as scratch:
            config = Path(scratch) / "broker.json"
            directory = config.with_suffix(".starts")
            directory.mkdir()
            name = hashlib.sha256(b"addr1").hexdigest() + ".json"
            target = directory / name
            for label, raw, mode, message in (
                    ("valid", self.packet(), 0o600, None),
                    ("open", self.packet(), 0o660, "owner-private regular file"),
                    ("large", b" " * 131073, 0o600, "too large"),
                    ("operation", self.packet(operation="resume"), 0o600, "must match requested operation"),
                    ("project", self.packet(project="other"), 0o600, "must match requested operation"),
                    ("terminal", self.packet(terminal="t2"), 0o600, "another terminal")):
                with self.subTest(label):
                    target.unlink(missing_ok=True)
                    target.write_bytes(raw)
                    target.chmod(mode)
                    with patch.dict(os.environ, HC_TERMINAL_ID="t1"), patch.object(cli, "address", return_value="addr1"), \
                            patch.object(cli, "broker_config", return_value=config):
                        if message is None:
                            self.assertEqual(cli.director_packet("proj", "start"), raw)
                        else:
                            with self.assertRaisesRegex(Refused, message):
                                cli.director_packet("proj", "start")
            target.unlink()
            os.symlink(config, target)
            with patch.dict(os.environ, HC_TERMINAL_ID="t1"), patch.object(cli, "address", return_value="addr1"), \
                    patch.object(cli, "broker_config", return_value=config):
                with self.assertRaises(OSError):
                    cli.director_packet("proj", "start")

    def test_without_a_terminal_signed_input_is_read_from_a_non_interactive_stdin(self):
        environ = {k: v for k, v in os.environ.items() if k != "HC_TERMINAL_ID"}
        with patch.dict(os.environ, environ, clear=True):
            with patch.object(sys, "stdin", Stdin(b"", tty=True)), self.assertRaisesRegex(Refused, "registered Herdr terminal"):
                cli.director_packet("proj", "start")
            raw = self.packet()
            with patch.object(sys, "stdin", Stdin(raw)):
                self.assertEqual(cli.director_packet("proj", "start"), raw)
            with patch.object(sys, "stdin", Stdin(self.packet(project="other"))), self.assertRaisesRegex(Refused, "must match"):
                cli.director_packet("proj", "start")
            with patch.object(sys, "stdin", Stdin(b" " * 131073)), self.assertRaisesRegex(Refused, "too large"):
                cli.director_packet("proj", "start")


class MainBrokerOperationTests(unittest.TestCase):
    def forwarded(self, argv, stdin=b"", reply=None, binding=None):
        broker = Mock(return_value=reply if reply is not None else {"ok": True})
        code, out, err = run(argv, stdin, binding=binding, broker_request=broker)
        return code, out, err, broker

    def test_operations_are_forwarded_to_the_project_broker_with_their_flags_and_timeouts(self):
        for argv, stdin, operation, flags, timeout in (
                (["review-onboarding", "--project", ".", "--pr", "3", "--head", "h"], b"", "review-onboarding",
                 ["--pr", "3", "--head", "h"], 2400),
                (["review-task-pr", "--project", ".", "--issue", "4", "--pr", "3", "--head", "h", "--base", "b"], b"",
                 "review-task-pr", ["--issue", "4", "--pr", "3", "--head", "h", "--base", "b"], 2400),
                (["link-task", "--project", ".", "--requirement", "1", "--task", "2"], b"", "link-task",
                 ["--parent", "1", "--issue", "2"], 360),
                (["prepare-iteration", "--project", ".", "--iteration", "it"], b"", "prepare-iteration",
                 ["--iteration", "it"], 3600),
                (["prepare-iteration", "--project", ".", "--iteration", "it", "--task", "5"], b"", "prepare-iteration",
                 ["--iteration", "it", "--issue", "5"], 3600),
                (["job-tick", "--project", ".", "--job", "progress", "--since-ms", "10"], b"", "inventory-due",
                 ["--job", "progress", "--since-ms", "10"], 360),
                (["job-tick", "--project", ".", "--job", "train-build", "--now"], b"", "inventory-due",
                 ["--job", "train-build", "--now"], 360),
                (["job-tick", "--project", ".", "--job", "train-build", "--slot", "p/train-build/x"], b"", "inventory-due",
                 ["--job", "train-build", "--slot", "p/train-build/x"], 360),
                (["create-task", "--project", ".", "--requirement", "9"], b"{}", "create-task", ["--parent", "9"], 360),
                (["create-debt", "--project", "."], b"{}", "create-debt", [], 360),
                (["create-question", "--project", "."], b"{}", "create-question", [], 360),
                (["create-requirement", "--project", "."], b"{}", "create-requirement", [], 360)):
            with self.subTest(argv[0], argv=argv):
                code, out, err, broker = self.forwarded(argv, stdin)
                self.assertEqual((code, json.loads(out), err), (0, {"ok": True}, ""))
                self.assertEqual(broker.call_args.args[:2], ("proj", operation))
                self.assertEqual((broker.call_args.kwargs["flags"], broker.call_args.kwargs["timeout"]), (flags, timeout))
                if stdin:
                    self.assertEqual(broker.call_args.args[2], stdin)
        for argv, stdin, message in (
                (["job-tick", "--project", ".", "--job", "progress", "--since-ms", "-1"], b"", "invalid scheduler checkpoint"),
                (["create-task", "--project", ".", "--requirement", "9"], b" " * 524289, "input too large"),
                (["record-direction", "--project", "."], b" " * 32769, "owner direction too large"),
                (["consume-review-permit", "--project", "."], b" " * 32769, "owner direction too large"),
                (["native-review", "--project", "."], b" " * 1048577, "native review input too large"),
                (["native-review", "--project", "."], b'{"subject":1,"extra":2}', "invalid native review operation")):
            with self.subTest(argv[0], message=message):
                code, out, err, broker = self.forwarded(argv, stdin)
                self.assertEqual((code, out), (3, ""))
                self.assertIn(message, err)
                broker.assert_not_called()
        code, out, err, broker = self.forwarded(["record-direction", "--project", "."], b'{"x":1}')
        self.assertEqual(broker.call_args.args[1:3], ("record-direction", b'{"x":1}'))
        code, out, err, broker = self.forwarded(["native-review", "--project", "."], b'{"subject":"s","receipt":"r"}')
        sent = json.loads(broker.call_args.args[2])
        self.assertEqual(sent, dict(subject="s", receipt="r", root="/proj"))
        self.assertEqual(broker.call_args.kwargs["timeout"], 300)

    def test_readiness_and_assessment_gates_return_nonzero_until_coverage_is_verified(self):
        for argv, reply, expected in (
                (["task-ready", "--project", ".", "--issue", "4"], {"ready": True}, 0),
                (["task-ready", "--project", ".", "--issue", "4", "--for-start"], {"ready": False}, 1),
                (["assess-requirement", "--project", ".", "--requirement", "6"], {"ready": False}, 0),
                (["assess-requirement", "--project", ".", "--requirement", "6", "--check"], {"ready": False}, 1),
                (["assess-requirement", "--project", ".", "--requirement", "6", "--check"], {"ready": True}, 0)):
            with self.subTest(argv=argv, reply=reply):
                code, out, err, broker = self.forwarded(argv, reply=reply)
                self.assertEqual((code, json.loads(out)), (expected, reply))
                self.assertEqual(broker.call_args.kwargs["timeout"], 600)
                self.assertEqual("--for-start" in broker.call_args.kwargs["flags"], "--for-start" in argv)

    def test_requirement_size_checks_consult_the_current_assessment_when_coverage_is_required(self):
        binding = dict(root="/p", slug="proj", branch="m", project=dict(tracker=dict(requirementCoverage=True)))
        measured = lambda **over: dict(dict(ready=True, overLimit=False, otherIteration=False, placementDecision=None), **over)
        cases = [
            (["--check", "ready"], measured(), dict(requirement=2, ready=True), 0, True),
            (["--check", "ready"], measured(), dict(requirement=2, ready=False), 1, True),
            (["--check", "ready"], measured(), dict(requirement=9, ready=True), 3, True),
            (["--check", "ready"], measured(), dict(requirement=2, ready="yes"), 3, True),
            (["--check", "link"], measured(overLimit=True), None, 1, False),
            (["--check", "link"], measured(), None, 0, False),
            (["--check", "link"], measured(otherIteration=True), None, 1, False),
            ([], measured(overLimit=True), None, 0, False),
        ]
        for extra, size, assessment, expected, consulted in cases:
            with self.subTest(extra=extra, size=size, assessment=assessment):
                sizer = Mock(return_value=size)
                broker = Mock(return_value=assessment)
                code, out, err = run(["requirement-size", "--project", ".", "--requirement", "2", "--adding", "new", *extra],
                                     binding=binding, requirement_size=sizer, broker_request=broker)
                self.assertEqual(code, expected)
                self.assertEqual(broker.called, consulted)
                sizer.assert_called_once_with(binding, 2, adding="new")
        sizer = Mock(return_value=measured())
        run(["requirement-size", "--project", ".", "--requirement", "2", "--adding", "11"], requirement_size=sizer)
        sizer.assert_called_once_with(dict(root="/proj", slug="proj", branch="main", project={}), 2, adding=11)


class MainLocalOperationTests(unittest.TestCase):
    def test_read_only_operations_report_the_binding_or_their_local_inventory(self):
        binding = dict(root="/proj", slug="proj", branch="main", project={}, extra="hidden")
        code, out, _ = run(["inspect", "--project", "."], binding=binding)
        self.assertEqual(json.loads(out), dict(root="/proj", slug="proj", branch="main"))
        with patch("kit.runtime.blockers.blocker_report", return_value={"b": 1}) as blockers, \
                patch("kit.runtime.requirement_context.requirement_context", return_value={"c": 1}) as context:
            self.assertEqual(json.loads(run(["blockers", "--project", ".", "--issue", "3"], binding=binding)[1]), {"b": 1})
            blockers.assert_called_once_with(binding, 3)
            self.assertEqual(json.loads(run(["requirement-context", "--project", ".", "--requirement", "4"],
                                            binding=binding)[1]), {"c": 1})
            context.assert_called_once_with(binding, 4)
        migrated = run(["migration", "--project", ".", "--issue", "8"], binding=binding,
                       inspect_existing_task=Mock(return_value={"m": 1}))
        self.assertEqual(json.loads(migrated[1]), {"m": 1})
        queue = Mock(return_value=["q"])
        code, out, _ = run(["candidates", "--project", ".", "--stream", "a", "--stream", "b"], binding=binding,
                           selection_queue=queue, selected_iteration=Mock(return_value="sel"))
        self.assertEqual(json.loads(out), ["q"])
        self.assertEqual((queue.call_args.args[0], queue.call_args.kwargs), (binding, dict(streams=["a", "b"], selected="sel")))
        registered = Mock(return_value={"r": 1})
        code, out, _ = run(["register", "--project", ".", "--worker-image", "sha256:x", "--enable-on-start"],
                           binding=binding, register=registered)
        self.assertEqual(json.loads(out), {"r": 1})
        self.assertEqual(registered.call_args.kwargs, dict(enable_on_start=True, worker_image="sha256:x"))
        with patch.object(cli, "initialize_project", return_value={"i": 1}) as init:
            code, out, _ = run(["init-project", "--project", "/p", "--repo", "r/x"])
        self.assertEqual(json.loads(out), {"i": 1})
        init.assert_called_once_with(Path("/p"), "r/x")
        with patch.object(cli, "verify_current", return_value={"v": 1}):
            self.assertEqual(json.loads(run(["verify"])[1]), {"v": 1})

    def test_planned_inventory_audit_and_plan_recovery_refuse_incomplete_or_unrecorded_results(self):
        with tempfile.TemporaryDirectory() as scratch:
            ids = Path(scratch) / "ids.json"
            ids.write_text("[1, 2]")
            for complete, expected in ((True, 0), (False, 1)):
                with patch("kit.runtime.planned_inventory.inspect_planned", return_value=dict(complete=complete)) as inspect:
                    code, out, _ = run(["audit-planned", "--project", ".", "--iteration-id", "i", "--search-ids", str(ids)])
                self.assertEqual((code, json.loads(out)), (expected, dict(complete=complete)))
                self.assertEqual(inspect.call_args.args[1:], ("i", [1, 2]))
        state = dict(state=dict(planHistoryDecisions=dict(h1=dict(issue=5, history="h1", decision="x"))))
        for issue, history, expected in ((5, "h1", 0), (6, "h1", 3), (5, "h2", 3)):
            with self.subTest(issue=issue, history=history):
                code, out, err = run(["plan-recovery", "--project", ".", "--issue", str(issue), "--history", history],
                                     broker_request=Mock(return_value=state))
                self.assertEqual(code, expected)
                if expected:
                    self.assertIn("no recorded recovery decision", err)
                else:
                    self.assertEqual(json.loads(out)["decision"], "x")

    def test_status_reports_recovery_from_the_broker_or_from_an_explicit_journal(self):
        broker = Mock(return_value=dict(state=dict(project="proj")))
        recovery = Mock(return_value={"brief": 1})
        code, out, _ = run(["status", "--project", "."], broker_request=broker, recovery_brief=recovery)
        self.assertEqual((code, json.loads(out)), (0, {"brief": 1}))
        recovery.assert_called_once_with(dict(project="proj"))
        for state in (None, dict(project="other")):
            code, out, err = run(["status", "--project", "."], broker_request=Mock(return_value=dict(state=state)),
                                 recovery_brief=recovery)
            self.assertEqual((code, out), (3, ""))
            self.assertIn("no verified state", err)
        code, out, err = run(["status", "--project", ".", "--remote", "r"])
        self.assertEqual(code, 3)
        self.assertIn("requires both remote and cache", err)
        with tempfile.TemporaryDirectory() as scratch:
            for read, expected, message in (((1, dict(project="proj")), dict(project="proj"), None),
                                            ((0, None), dict(project="proj", fresh=1), None),
                                            ((1, dict(project="other")), None, "different project")):
                journal = Mock()
                journal.return_value.read.return_value = read
                fresh = Mock(return_value=dict(project="proj", fresh=1))
                with self.subTest(read=read):
                    code, out, err = run(["status", "--project", ".", "--remote", "r", "--cache", scratch],
                                         Journal=journal, new_state=fresh, recovery_brief=lambda state: state)
                    journal.assert_called_once_with(Path(scratch), "r")
                    if message:
                        self.assertEqual(code, 3)
                        self.assertIn(message, err)
                    else:
                        self.assertEqual(json.loads(out), expected)

    def test_start_resume_and_request_use_the_agent_socket_inside_a_terminal_and_the_broker_otherwise(self):
        packet = json.dumps(dict(request=dict(operation="start", project="proj", terminal="t1"), signature="s")).encode()
        for terminal in ("t1", None):
            environ = {k: v for k, v in os.environ.items() if k != "HC_TERMINAL_ID"}
            if terminal:
                environ["HC_TERMINAL_ID"] = terminal
            with self.subTest(terminal=terminal), patch.dict(os.environ, environ, clear=True):
                submit = Mock(return_value={"via": "socket"})
                broker = Mock(return_value={"via": "broker"})
                code, out, _ = run(["start", "--project", "."], packet, submit=submit, broker_request=broker,
                                   director_packet=Mock(return_value=packet), agent_socket=Mock(return_value="sock"))
                self.assertEqual(json.loads(out), {"via": "socket" if terminal else "broker"})
                if terminal:
                    submit.assert_called_once_with("sock", json.loads(packet))
                else:
                    broker.assert_called_once_with("proj", "apply", packet)
        with tempfile.TemporaryDirectory() as scratch:
            for name, body, message in (("ok", packet, None),
                                        ("other", json.dumps(dict(request=dict(project="x"))).encode(), "another project"),
                                        ("big", b" " * 131073, "request too large")):
                path = Path(scratch) / name
                path.write_bytes(body)
                submit = Mock(return_value={"sent": 1})
                with self.subTest(name):
                    code, out, err = run(["request", "--project", ".", "--input", str(path)], submit=submit,
                                         agent_socket=Mock(return_value="sock"))
                    if message:
                        self.assertEqual(code, 3)
                        self.assertIn(message, err)
                        submit.assert_not_called()
                    else:
                        self.assertEqual(json.loads(out), {"sent": 1})
                        submit.assert_called_once_with("sock", json.loads(packet))

    def test_automation_status_and_native_governor_delegate_to_their_owning_modules(self):
        broker = Mock(return_value=dict(state={"s": 1}))
        with patch("kit.runtime.config.private_configuration", return_value="cfg") as config, \
                patch("kit.runtime.director.automation_window", return_value={"open": True}) as window:
            code, out, _ = run(["automation-status", "--project", "."], broker_request=broker, broker_config=Mock(return_value="bc"))
        self.assertEqual(json.loads(out), {"open": True})
        config.assert_called_once_with("bc")
        window.assert_called_once_with("cfg", {"s": 1})
        with patch("kit.runtime.native_governor.local_decision", return_value={"d": 1}) as decide:
            code, out, _ = run(["native-governor", "decide", "4", "case-a", "--revision", "2"], broker_request=broker)
        self.assertEqual(json.loads(out), {"d": 1})
        namespace = decide.call_args.args[1]
        self.assertEqual((namespace.command, namespace.issue, namespace.case, namespace.revision), ("decide", 4, "case-a", 2))
        self.assertIs(decide.call_args.args[2], broker)


class MainIterationContextTests(unittest.TestCase):
    def test_iteration_context_composes_scope_feature_and_task_inspection(self):
        binding = dict(root="/proj", slug="proj", branch="m", project={})
        scope = dict(features=[10], items=[dict(issue=11, kind="Requirement"), dict(issue=10, kind="Feature")])
        with patch("kit.runtime.preparation.iteration_scope", return_value=scope) as iteration:
            code, out, _ = run(["iteration-context", "--project", ".", "--iteration", "it"], binding=binding)
            self.assertEqual((code, json.loads(out)), (0, scope))
            iteration.assert_called_once_with(binding, "it")
            for feature, message in ((11, "has native type Requirement"), (99, "outside the selected iteration")):
                code, out, err = run(["iteration-context", "--project", ".", "--iteration", "it", "--feature", str(feature)],
                                     binding=binding)
                self.assertEqual(code, 3)
                self.assertIn(message, err)
            with patch("kit.runtime.preparation.open_work", return_value=("head", 1)), \
                    patch("kit.runtime.feature_review.feature_packet", return_value={"f": 1}) as packet:
                code, out, _ = run(["iteration-context", "--project", ".", "--iteration", "it", "--feature", "10"],
                                   binding=binding)
            self.assertEqual(json.loads(out), {"f": 1})
            packet.assert_called_once_with(binding, 10, "head")
            code, out, err = run(["iteration-context", "--project", ".", "--iteration", "it", "--assessment", "a.json"],
                                 binding=binding)
            self.assertEqual(code, 3)
            self.assertIn("requires a selected Task", err)
            with patch("kit.runtime.preparation.preparation_task", return_value={"task": 5}) as task:
                code, out, _ = run(["iteration-context", "--project", ".", "--iteration", "it", "--task", "5"], binding=binding)
            self.assertEqual(json.loads(out), {"task": 5})
            task.assert_called_once_with(binding, scope, 5)

    def test_a_task_assessment_is_compared_inside_a_review_checkout_and_reports_landed_sources(self):
        binding = dict(root="/proj", slug="proj", branch="m", project={})
        with tempfile.TemporaryDirectory() as scratch:
            report = Path(scratch) / "report.json"
            report.write_text(json.dumps({"r": 1}))
            checkout = MagicMock()
            checkout.return_value.__enter__.return_value = {"root": "/co"}
            with patch("kit.runtime.preparation.iteration_scope", return_value={"scope": 1}), \
                    patch("kit.runtime.preparation.preparation_task", return_value={"task": 5}), \
                    patch("kit.runtime.pull_review.review_checkout", checkout), \
                    patch("kit.runtime.prior_work.prime_sources") as prime, \
                    patch("kit.runtime.prior_work.compare_task", return_value={"checked": True}) as compare, \
                    patch("kit.runtime.source_owners.landed_source_owners", return_value=iter(["a", "b"])) as owners:
                code, out, _ = run(["iteration-context", "--project", ".", "--iteration", "it", "--task", "5",
                                    "--assessment", str(report)], binding=binding)
        self.assertEqual(json.loads(out), dict(checked=True, landedSources=["a", "b"]))
        prime.assert_called_once_with("/co", {"task": 5})
        compare.assert_called_once_with("/co", {"task": 5}, {"r": 1})
        owners.assert_called_once_with(binding, "/co", {"task": 5}, {"r": 1})


class MainEntryTests(unittest.TestCase):
    def test_installed_entries_run_as_isolated_children_with_signals_forwarded_and_exit_codes_mapped(self):
        release = Path(cli.__file__).resolve().parents[1]
        child = MagicMock()
        child.__enter__.return_value = child
        child.wait.return_value = 7
        with patch.object(cli.subprocess, "Popen", return_value=child) as popen, \
                patch.object(cli.signal, "signal") as handler:
            code, out, _ = run(["entry", "director-state.py", "--flag", "x"])
        self.assertEqual((code, out), (7, ""))
        command = popen.call_args.args[0]
        self.assertEqual(command[:2], [sys.executable, "-IB"])
        self.assertTrue(command[2].endswith("scripts/director-state.py"))
        self.assertEqual(command[3:], ["--flag", "x"])
        installed = [call.args for call in handler.call_args_list]
        self.assertEqual(len(installed), 6)
        forward = installed[0][1]
        forward(15, None)
        child.send_signal.assert_called_once_with(15)
        # a signalled child maps to 128 plus the signal and a non-python entry is run directly
        child.wait.return_value = -9
        with patch.object(cli.subprocess, "Popen", return_value=child) as popen, patch.object(cli.signal, "signal"), \
                patch.object(Path, "resolve", lambda self, strict=False: self), \
                patch.object(Path, "is_file", return_value=True):
            code, _, _ = run(["entry", "director-state"])
        self.assertEqual(code, 137)
        self.assertEqual(popen.call_args.args[0], [str(release / "scripts/director-state")])
        with patch.object(Path, "is_file", return_value=False):
            code, _, err = run(["entry", "director-state"])
        self.assertEqual(code, 3)

    def test_handoff_archives_and_train_bisect_are_delegated_with_their_arguments(self):
        send = Mock()
        receive = Mock()
        run(["handoff-send", "--project-id", "p", "--sha256", "abc"], transmit_handoff=send)
        self.assertEqual(send.call_args.args[1:3], ("p", "abc"))
        run(["handoff-receive", "--project-id", "p", "--sha256", "abc", "--size", "9"], receive_handoff=receive)
        self.assertEqual(receive.call_args.args[1:4], ("p", "abc", 9))
        with patch("kit.runtime.train_bisect.run_with_estimate") as bisect, \
                patch("kit.runtime.train_bisect.registered_search", return_value="found") as search:
            code, _, _ = run(["train-bisect", "--project", "/p", "--record", "r.json", "--rows", "A,B", "--dry-run"])
        self.assertEqual(code, 0)
        self.assertEqual(bisect.call_args.args[:3], (Path("r.json"), ["A", "B"], True))
        self.assertEqual(bisect.call_args.args[3]("rec", ["A"]), "found")
        search.assert_called_once_with(Path("/p"), "rec", ["A"])


if __name__ == "__main__":
    unittest.main()
