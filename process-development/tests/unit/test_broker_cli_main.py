import contextlib
import hashlib
import io
import json
import sys
import unittest
from unittest.mock import MagicMock, Mock, patch

from kit.runtime import broker_cli
from kit.runtime.dispatch import BudgetExhausted, Refused
from kit.runtime.reviews import ReviewStopped


def setUpModule():
    """Every BrokerRuntime binds the journal the hosted-validator screening reads: leave no test's journal behind."""
    from kit.runtime import hosted_validator
    global _JOURNAL
    _JOURNAL = hosted_validator.JOURNAL


def tearDownModule():
    from kit.runtime import hosted_validator
    hosted_validator.JOURNAL = _JOURNAL


class Stdin:
    def __init__(self, data):
        self.buffer = io.BytesIO(data)


def make_cfg(**extra):
    cfg = dict(project="p", machine="m", cache="/c", remote="/r", witness="/w/head", allowedSigners=[],
               worktree="/wt", targets={}, dispatchEnabled=True)
    cfg.update(extra)
    return cfg


class Harness:
    """Runs broker_cli.main with the journal, authority and configuration boundaries replaced."""

    def __init__(self, cfg=None, state=None):
        self.cfg = cfg or make_cfg()
        self.store = Mock()
        self.store.read.return_value = (3, state if state is not None else {"epoch": 1})
        self.trust = Mock()
        self.machine = self.store  # MachineJournal is replaced by the same recording store

    def live(self):
        """Keeps the configuration boundary patched while callbacks created by main are exercised."""
        return patch.object(broker_cli, "configuration", side_effect=lambda path: self.cfg)

    @contextlib.contextmanager
    def patched(self, stdin=b"", extra=()):
        out, err = io.StringIO(), io.StringIO()
        stack = contextlib.ExitStack()
        with stack:
            stack.enter_context(patch.object(broker_cli, "configuration", side_effect=lambda path: self.cfg))
            stack.enter_context(patch.object(broker_cli, "Authority", return_value=self.trust))
            stack.enter_context(patch.object(broker_cli, "Journal"))
            stack.enter_context(patch.object(broker_cli, "ObservedHead"))
            stack.enter_context(patch.object(broker_cli, "SignedJournal", return_value=self.store))
            stack.enter_context(patch.object(broker_cli, "MachineJournal", return_value=self.machine))
            for item in extra:
                stack.enter_context(item)
            stack.enter_context(patch.object(sys, "stdin", Stdin(stdin)))
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            yield out, err

    def run(self, argv, stdin=b"", extra=()):
        with self.patched(stdin, extra) as (out, err):
            try:
                code = broker_cli.main(argv + ["--config", "broker.json"])
            except SystemExit as exit_:
                code = exit_.code
        return code, out.getvalue(), err.getvalue()

    def runtime(self, argv, extra=()):
        """The BrokerRuntime main would build for the operation, with the boundaries still replaced."""
        with self.patched(b"", extra):
            args = broker_cli._parse(argv + ["--config", "broker.json"])[1]
            return broker_cli.BrokerRuntime(args), args

    def operate(self, argv, stdin=b"", extra=()):
        """Runs only the operation's handler; its printed output stays in self.printed."""
        with self.patched(stdin, extra) as (out, err):
            args = broker_cli._parse(argv + ["--config", "broker.json"])[1]
            try:
                return broker_cli.HANDLERS[args.operation](broker_cli.BrokerRuntime(args), args)
            finally:
                self.printed = out.getvalue()


class MainArgumentTests(unittest.TestCase):
    def test_option_combinations_that_do_not_belong_to_the_operation_exit_with_a_usage_error(self):
        cases = [
            (["state", "--base", "x"], "--base belongs"),
            (["state", "--iteration", "1"], "prepare-iteration requires"),
            (["prepare-iteration"], "prepare-iteration requires"),
            (["state", "--for-start"], "--for-start belongs"),
            (["import-merge", "--issue", "1", "--pr", "2"], "import-merge requires"),
            (["review-task-pr", "--issue", "1", "--pr", "2", "--head", "h"], "review-task-pr requires"),
            (["review-onboarding", "--issue", "1", "--pr", "2", "--head", "h"], "review-onboarding requires"),
            (["link-task", "--issue", "1"], "link-task requires"),
            (["prepare-iteration", "--iteration", "i", "--pr", "2"], "accepts a positive Task"),
            (["prepare-iteration", "--iteration", "i", "--issue", "0"], "accepts a positive Task"),
            (["assess-requirement"], "requires a positive --issue"),
            (["task-ready", "--issue", "0"], "requires a positive --issue"),
            (["state", "--issue", "4"], "belong to import-merge"),
            (["apply", "--parent", "4"], "--parent belongs"),
            (["create-task"], "create-task requires a parent"),
            (["state", "--job", "progress"], "job selection belongs"),
            (["apply", "--since-ms", "5"], "job selection belongs"),
        ]
        for argv, message in cases:
            with self.subTest(argv=argv):
                err = io.StringIO()
                with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as raised:
                    broker_cli._parse(argv + ["--config", "broker.json"])
                self.assertEqual(raised.exception.code, 2)
                self.assertIn(message, err.getvalue())

    def test_operational_failures_map_to_distinct_exit_codes(self):
        for error, expected, text in ((BudgetExhausted("budget gone"), 5, "budget gone"),
                                      (ReviewStopped("stopped"), 5, "stopped"),
                                      (Refused("no"), 3, "no"), (ValueError("bad"), 3, "bad"),
                                      (KeyError("k"), 3, "'k'"), (OSError("io"), 3, "io")):
            with self.subTest(error=type(error).__name__):
                harness = Harness()
                harness.store.read.side_effect = error
                code, out, err = harness.run(["state"])
                self.assertEqual((code, out, err), (expected, "", text + "\n"))
        with self.assertRaises(ZeroDivisionError):
            harness = Harness()
            harness.store.read.side_effect = ZeroDivisionError
            harness.run(["state"])


class MainOperationTests(unittest.TestCase):
    def test_the_hourly_build_collection_reads_the_journal_the_promotion_screening_reads(self):
        from kit.runtime import hosted_validator, job_cli, promotion
        from kit.runtime.train_candidates import train_inventory
        self.assertIs(job_cli.collect_due.__defaults__[0], train_inventory)
        self.assertIs(promotion.promotion_screen.__kwdefaults__["queue"], train_inventory)
        with patch.object(hosted_validator, "JOURNAL", None):
            h = Harness()
            h.runtime(["inventory-due", "--job", "train-build"])
            self.assertIs(hosted_validator.JOURNAL, h.machine)

    def test_read_and_creation_operations_forward_their_inputs_and_return_the_result(self):
        binding = dict(slug="p", project={})
        def stdin(**value):
            return json.dumps(value).encode()
        with patch.object(broker_cli, "project_binding", return_value=binding):
            h = Harness()
            self.assertEqual(h.operate(["state"]), dict(revision=3, state={"epoch": 1}))

            for name, argv, target, data, args_check in (
                    ("prepare-iteration", ["prepare-iteration", "--iteration", "it", "--issue", "7"],
                     "kit.runtime.preparation.preparation_reviews", b"", lambda m: self.assertEqual(
                         (m.call_args.args[1:3], m.call_args.args[3], m.call_args.kwargs), (
                             (h.machine, binding), "it", dict(task=7)))),
                    ("assess", ["assess-requirement", "--issue", "9"], "kit.runtime.analyst.assess", b"",
                     lambda m: self.assertEqual(m.call_args.args[3], 9)),
                    ("task_review", ["task-ready", "--issue", "9"], "kit.runtime.analyst.task_review", b"",
                     lambda m: self.assertEqual(m.call_args.args[3], 9)),
                    ("onboarding", ["review-onboarding", "--pr", "5", "--head", "abc"],
                     "kit.runtime.onboarding_security.review", b"",
                     lambda m: self.assertEqual((m.call_args.args[2:], m.call_args.kwargs),
                                                ((5, "abc"), dict(issue=None, expected_base=None)))),
                    ("task-pr", ["review-task-pr", "--issue", "2", "--pr", "5", "--head", "abc", "--base", "main"],
                     "kit.runtime.onboarding_security.review", b"",
                     lambda m: self.assertEqual(m.call_args.kwargs, dict(issue=2, expected_base="main"))),
                    ("direction", ["record-direction"], "kit.runtime.directions.record_direction",
                     stdin(text="go"), lambda m: self.assertEqual(m.call_args.args[2], dict(text="go"))),
                    ("permit", ["consume-review-permit"], "kit.runtime.native_review_permits.consume",
                     stdin(subject="s", phase="plan", used=2),
                     lambda m: self.assertEqual((m.call_args.args[1:4], m.call_args.args[-1]),
                                                (("m", "p", "s"), 2))),
                    ("receive", ["receive-worker", "--action", "a1"], "kit.runtime.broker_cli.receive", b"",
                     lambda m: self.assertEqual(m.call_args.args[2], "a1")),
                    ("import", ["import-merge", "--issue", "2", "--pr", "5", "--head", "abc"],
                     "kit.runtime.broker_cli.import_landed_task", b"",
                     lambda m: self.assertEqual(m.call_args.args[1:], ("m", binding, 2, 5, "abc"))),
                    ("link", ["link-task", "--issue", "2", "--parent", "1"], "kit.runtime.broker_cli.link_task", b"",
                     lambda m: self.assertEqual(m.call_args.args[2:4], (binding, 1))),
                    ("task", ["create-task", "--parent", "1"], "kit.runtime.broker_cli.create_task",
                     stdin(title="t"), lambda m: self.assertEqual(m.call_args.args[3:5], (1, dict(title="t")))),
                    ("debt", ["create-debt"], "kit.runtime.broker_cli.open_debt_requirement",
                     stdin(finding="f", proposal="q"), lambda m: self.assertEqual(m.call_args.args[3:5], ("f", "q"))),
                    ("question", ["create-question"], "kit.runtime.broker_cli.open_question",
                     stdin(question="f", proposal="q"), lambda m: self.assertEqual(m.call_args.args[3:5], ("f", "q"))),
                    ("requirement", ["create-requirement"], "kit.runtime.feature_filing.open_planned_requirement",
                     stdin(finding="f", proposal="q"), lambda m: self.assertEqual(m.call_args.args[3:5], ("f", "q"))),
                    ("reconcile", ["reconcile", "--action", "a1"], "kit.runtime.broker_cli.reconcile_launch", b"",
                     lambda m: self.assertEqual(m.call_args.args[1:3], ("a1", "m"))),
                    ("challenge", ["commission-challenge"], "kit.runtime.broker_cli.challenge", b"",
                     lambda m: self.assertEqual(m.call_args.args[1:], ("p", "m"))),
                    ("due", ["inventory-due", "--job", "progress", "--since-ms", "2000"],
                     "kit.runtime.broker_cli.collect_due", b"",
                     lambda m: self.assertEqual((m.call_args.kwargs["job_name"], m.call_args.kwargs["since"].timestamp()),
                                                ("progress", 2.0))),
                    ("now", ["inventory-due", "--job", "progress", "--now"], "kit.runtime.broker_cli.collect_now", b"",
                     lambda m: self.assertEqual(m.call_args.args[3], "progress")),
                    ("slot", ["inventory-due", "--job", "progress", "--slot", "p/progress/x"],
                     "kit.runtime.broker_cli.slot_rows", b"",
                     lambda m: self.assertEqual(m.call_args.args[2:], ("progress", "p/progress/x"))),
                    ("due-all", ["inventory-due"], "kit.runtime.broker_cli.collect_due", b"",
                     lambda m: self.assertIsNone(m.call_args.kwargs["since"])),
                    ):
                with self.subTest(name):
                    with patch(target, return_value={"result": name}) as mocked:
                        h = Harness()
                        result = h.operate(argv, data)
                    self.assertEqual((result, h.printed), ({"result": name}, ""))
                    args_check(mocked)

    def test_task_readiness_for_start_reports_a_placement_refusal_instead_of_failing(self):
        binding = dict(slug="p", project={})
        with patch.object(broker_cli, "project_binding", return_value=binding), \
                patch.object(broker_cli, "check_iteration", side_effect=Refused("wrong iteration")), \
                patch("kit.runtime.analyst.task_review") as review:
            h = Harness()
            self.assertIs(h.operate(["task-ready", "--issue", "4", "--for-start"]), broker_cli._PRINTED)
        review.assert_not_called()
        self.assertEqual(json.loads(h.printed), dict(issue=4, ready=False, next="correct-task-placement",
                                               gaps=[dict(issue=4, reason="wrong iteration")]))
        with patch.object(broker_cli, "project_binding", return_value=binding), \
                patch.object(broker_cli, "check_iteration") as check, \
                patch("kit.runtime.analyst.task_review", return_value={"ready": True}):
            result = Harness().operate(["task-ready", "--issue", "4", "--for-start"])
        check.assert_called_once_with(binding, 4)
        self.assertEqual(result, {"ready": True})

    def test_stdin_operations_refuse_oversized_or_unrecognised_requests(self):
        big = lambda n: b" " * n
        binding = dict(slug="p", project={})
        cases = [
            (["native-review"], big(1048577), "native review input too large"),
            (["native-review"], b'{"root":1}', "invalid native review operation"),
            (["native-governor"], big(1048577), "native Governor request too large"),
            (["consume-review-permit"], big(4097), "review exception request too large"),
            (["record-direction"], big(32769), "owner direction too large"),
            (["create-debt"], big(524289), "Task creation input too large"),
            (["apply"], big(131073), "request too large"),
            (["apply"], b'{"request":[],"signature":"s"}', "invalid broker request"),
            (["apply"], b'{"request":{"operation":"start","machine":"other"},"signature":"s"}',
             "belongs to another machine"),
            (["commission-enroll"], json.dumps(dict(challenge=dict(project="p", machine="x"))).encode(),
             "belongs to another broker"),
            (["reconcile"], b"", "requires an action ID"),
        ]
        for argv, data, message in cases:
            with self.subTest(argv=argv, message=message), patch.object(broker_cli, "project_binding", return_value=binding):
                h = Harness()
                with self.assertRaisesRegex(Refused, message):
                    h.operate(argv, data)
                self.assertEqual(h.printed, "")

    def test_native_review_dispatches_a_plan_packet_or_a_receipt_readback(self):
        packets = (dict(root="r", subject="s", receipt="x"), dict(root="r", subject="s", plan="y"))
        with patch("kit.runtime.native_review_worker.review", return_value={"kind": "plan"}) as review, \
                patch("kit.runtime.native_review_worker.result", return_value={"kind": "receipt"}) as read:
            self.assertEqual(Harness().operate(["native-review"], json.dumps(packets[0]).encode()), {"kind": "receipt"})
            self.assertEqual(read.call_args.args[2:], ("x", "s"))
            self.assertEqual(Harness().operate(["native-review"], json.dumps(packets[1]).encode()), {"kind": "plan"})
            self.assertEqual(review.call_args.args[2], packets[1])

    def test_native_governor_decision_receives_the_packet_and_dispatch_gate(self):
        h = Harness()
        with patch("kit.runtime.native_governor.decide_native", return_value={"ok": 1}) as decide:
            self.assertEqual(h.operate(["native-governor"], b'{"case": 1}'), {"ok": 1})
        self.assertEqual(decide.call_args.args[3], {"case": 1})
        self.assertIs(decide.call_args.args[2], h.trust)
        with h.live():
            self.assertTrue(decide.call_args.args[4]())
            h.cfg["dispatchEnabled"] = False
            self.assertFalse(decide.call_args.args[4]())


class MainPacketTests(unittest.TestCase):
    def signed(self, **request):
        return json.dumps(dict(request=request, signature="sig")).encode()

    def test_a_signed_request_is_applied_by_a_broker_built_with_the_project_evidence(self):
        h = Harness(cfg=make_cfg(targets={"development": {}, "qa": {}}))
        with patch.object(broker_cli, "Broker") as broker, \
                patch.object(broker_cli, "destination", side_effect=lambda cfg, store, key: "dest-" + key):
            broker.return_value.apply.return_value = {"applied": True}
            result = h.operate(["apply"], self.signed(operation="start", machine="m"))
        self.assertEqual(result, {"applied": True})
        broker.return_value.apply.assert_called_once_with(dict(operation="start", machine="m"), "sig")
        args, kwargs = broker.call_args
        self.assertEqual(args[3], {"development": "dest-development", "qa": "dest-qa"})
        self.assertEqual((kwargs["machine"], kwargs["review_deadline"]), ("m", 1800))
        self.assertEqual(set(kwargs) >= {"capacity", "archive_plan", "load_finding", "project_admission", "check_iteration",
                                         "check_registration", "archive_handoff", "restore_handoff",
                                         "archive_measurement", "load_measurement", "read_plan_text",
                                         "check_interrupted"}, True)
        self.assertIsNone(kwargs["check_registration"])

    def test_broker_evidence_callbacks_use_the_project_binding_witness_and_archives(self):
        cfg = make_cfg(targets={"development": {}}, automaticSources=True, taskSources={},
                       acknowledgmentDeadlineSeconds=60)
        h = Harness(cfg=cfg, state={"s": 1})
        binding = dict(slug="p", project={"p": 1})
        captured = {}
        def grab(*args, **kwargs):
            captured.update(kwargs, capacity=kwargs["capacity"])
            return MagicMock(apply=Mock(return_value={}))
        rt, _ = h.runtime(["apply"])
        with patch.object(broker_cli, "Broker", side_effect=grab), \
                patch.object(broker_cli, "project_binding", return_value=binding), \
                patch.object(broker_cli, "destination"):
            rt.broker()
        self.assertEqual(captured["review_deadline"], 60)
        with patch.object(broker_cli, "project_binding", return_value=binding), \
                patch.object(broker_cli, "project_admission", return_value={"ok": 1}) as admission, \
                patch.object(broker_cli, "board_action_enabled", return_value=True), \
                patch.object(broker_cli, "prepare_source", return_value="src") as source:
            self.assertEqual(captured["project_admission"]({"epoch": 1}, 5),
                             {"ok": 1, "requiresStart": True, "source": "src"})
            source.assert_called_once_with(cfg, {"epoch": 1}, 5, binding)
            cfg["taskSources"] = {"5": 1}
            admission.return_value = {}
            self.assertEqual(captured["project_admission"]({}, 5), {"requiresStart": True})
        with patch.object(broker_cli, "check_registration_target", return_value="reg") as target, \
                patch.object(broker_cli, "project_binding", return_value=binding):
            self.assertEqual(captured["check_registration"](3, "obs", ["c"]), "reg")
            target.assert_called_once_with(binding, 3, "obs", ["c"])
        with patch.object(broker_cli, "package", return_value="pkg") as package, \
                patch.object(broker_cli, "restore_retirement", return_value="rest") as restore, \
                patch.object(broker_cli, "save_bytes", return_value="digest") as save, \
                patch.object(broker_cli, "read_plan", return_value=b'{"a": 1}') as read, \
                patch.object(broker_cli, "save_plan", return_value="plan") as save_plan, \
                patch.object(broker_cli, "load_review", return_value="rev") as load_review, \
                patch.object(broker_cli, "source_for", return_value=dict(revision="r1")), \
                patch.object(broker_cli, "verify_interrupted_work", return_value="int") as interrupted:
            self.assertEqual(captured["archive_handoff"]({"s": 1}, "tip", "succ"), "pkg")
            package.assert_called_once_with(cfg, {"s": 1}, "tip", "succ")
            self.assertEqual(captured["restore_handoff"]({"s": 1}, "arc"), "rest")
            self.assertEqual(captured["archive_measurement"](b"data"), "digest")
            self.assertEqual(str(save.call_args.args[0]), "/w/head.measurements")
            self.assertEqual(captured["load_measurement"]("dg"), {"a": 1})
            self.assertEqual(captured["read_plan_text"]("dg"), '{"a": 1}')
            self.assertEqual(str(read.call_args.args[0]), "/w/head.plans")
            self.assertEqual(captured["check_interrupted"]({}, 4, "src", "plan"), "int")
            interrupted.assert_called_once_with(cfg, "src", "plan", "r1")
            self.assertEqual(captured["archive_plan"]("text", ["c"]), "plan")
            self.assertEqual(str(save_plan.call_args.args[0]), "/w/head.plans")
            self.assertEqual(captured["load_finding"]("act"), "rev")
            load_review.assert_called_once_with(cfg, "act")
        with h.live(), patch.object(broker_cli, "project_binding", return_value=dict(slug="p", project={})), \
                patch.object(broker_cli, "live_terminals", return_value=["t"]), \
                patch("kit.runtime.settings.shared_settings", return_value={"director": {"settings": {"sessionCap": 3}}}):
            self.assertEqual(captured["capacity"](), (3, ["t"]))
            h.cfg = dict(cfg, dispatchEnabled=False)
            with self.assertRaisesRegex(Refused, "dispatch is paused"):
                captured["capacity"]()
            h.cfg = dict(cfg, machine="elsewhere")
            with self.assertRaisesRegex(Refused, "broker registration changed"):
                captured["capacity"]()
            h.cfg = cfg
        with patch("kit.runtime.analyst.require_task_review") as require, h.live(), \
                patch.object(broker_cli, "check_iteration") as check, \
                patch.object(broker_cli, "project_binding", return_value=binding):
            captured["check_iteration"](8)
            check.assert_called_once_with(binding, 8)
            self.assertEqual(require.call_args.args[3], 8)
            self.assertTrue(require.call_args.args[4]())

    def test_project_capacity_requires_the_registered_project_and_a_positive_integer_cap(self):
        cfg = make_cfg()
        h = Harness(cfg=cfg, state={"s": 1})
        grabbed = []
        def capture(store, home, project, machine, fn):
            grabbed.append(fn)
            return store
        h.runtime(["inventory-due"], extra=[patch.object(broker_cli, "MachineJournal", side_effect=capture)])
        project_capacity = grabbed[0]
        h.store.read.return_value = (3, {"s": 1})
        shared = {"director": {"settings": {"sessionCap": 4}}}
        project = lambda cap: dict(slug="p", project={"director": {"settings": {"sessionCap": cap}}} if cap else {})
        with patch.object(broker_cli, "live_terminals", return_value=["t"]), \
                patch("kit.runtime.settings.shared_settings", return_value=shared):
            with patch.object(broker_cli, "project_binding", return_value=project(2)):
                self.assertEqual(project_capacity(), (2, ["t"]))
            with patch.object(broker_cli, "project_binding", return_value=project(None)):
                self.assertEqual(project_capacity(), (4, ["t"]))
            with patch.object(broker_cli, "project_binding", return_value=dict(slug="other", project={})):
                with self.assertRaisesRegex(Refused, "registration changed"):
                    project_capacity()
            for bad in (0, True, "3"):
                with self.subTest(cap=bad), patch.object(broker_cli, "project_binding",
                                                          return_value=dict(slug="p", project={"director": {"settings": {"sessionCap": bad}}})):
                    with self.assertRaisesRegex(Refused, "invalid project issue cap"):
                        project_capacity()


class MainDirectorTests(unittest.TestCase):
    def test_open_director_prepares_a_start_grant_only_for_a_local_launched_terminal(self):
        binding = dict(slug="p", project={})
        for name, argv, attach, direct, expect_grant in (
                ("local", ["open-director"], None, dict(state="launched", machine="m", terminal="t1"), True),
                ("attach", ["open-director", "--terminal", "t2"], dict(state="launched", machine="m", terminal="t2"), None, True),
                ("remote", ["open-director"], None, dict(state="launched", machine="x", terminal="t1"), False),
                ("pending", ["open-director"], None, dict(state="reserved", machine="m", terminal="t1"), False),
                ("no-terminal", ["open-director"], None, dict(state="owned", machine="m"), False)):
            with self.subTest(name), patch.object(broker_cli, "project_binding", return_value=binding), \
                    patch.object(broker_cli, "attach_director", return_value=attach) as attached, \
                    patch.object(broker_cli, "open_director", return_value=direct) as opened, \
                    patch.object(broker_cli, "prepare_start") as prepare:
                h = Harness()
                self.assertEqual(h.operate(argv), attach or direct)
                self.assertEqual(attached.called, attach is not None)
                self.assertEqual(opened.called, direct is not None)
                self.assertEqual(prepare.called, expect_grant)
                if expect_grant:
                    self.assertEqual(prepare.call_args.args[3:], (h.trust, (attach or direct)["terminal"]))
        with patch.object(broker_cli, "prepare_start", return_value={"terminal": "t9"}) as prepare:
            result = Harness().operate(["prepare-start", "--terminal", "t9"])
        self.assertEqual(result, {"terminal": "t9"})
        self.assertEqual(prepare.call_args.args[4], "t9")


class MainGovernTests(unittest.TestCase):
    def request(self, **over):
        case = dict(issue=7, action="review/a", evidence='{"m": 1}')
        request = dict(operation="govern", case=case, epoch=2, expires=2**40)
        request.update(over)
        return json.dumps(dict(request=request, signature="sig")).encode()

    def test_invalid_governor_authorisations_are_refused_before_any_decision(self):
        for name, over in (("operation", dict(operation="apply")), ("expired", dict(expires=1)),
                           ("float", dict(expires=2.5e12)), ("extra", dict(extra=1))):
            with self.subTest(name), patch.object(broker_cli, "decide_case") as decide:
                with self.assertRaisesRegex(Refused, "invalid governor evidence authorization"):
                    Harness().operate(["govern"], self.request(**over))
                decide.assert_not_called()

    def test_a_governed_review_is_decided_ruled_delivered_and_queued_with_owner_directions(self):
        h = Harness(cfg=make_cfg(governorScratch="/tmp", governorEvidence="ev", governorSigningKey="k"))
        for directions, outcome in (([dict(id="d1")], "approved"), ([], None)):
            with self.subTest(directions=bool(directions)), \
                    patch.object(broker_cli, "validate_packet") as validate, \
                    patch.object(broker_cli, "effective", return_value=directions), \
                    patch.object(broker_cli, "governor_target", return_value="tgt"), \
                    patch.object(broker_cli, "decide_case", return_value=dict(outcome=outcome, v=1)) as decide, \
                    patch.object(broker_cli, "apply_review_ruling") as ruling, \
                    patch.object(broker_cli, "deliver_branches") as deliver, \
                    patch.object(broker_cli, "queue_question") as queue, \
                    patch.object(broker_cli, "invoke", return_value="invoked") as invoke, \
                    patch.object(broker_cli.tempfile, "TemporaryDirectory") as scratch:
                scratch.return_value.__enter__.return_value = "/scratch"
                result = h.operate(["govern"], self.request())
                self.assertEqual(result, dict(outcome=outcome, v=1))
                h.trust.verify.assert_called_with(json.loads(self.request())["request"], "sig", "process-evidence")
                validate.assert_called_once()
                case = decide.call_args.args[3]
                if directions:
                    evidence = json.loads(case["evidence"])
                    self.assertEqual(evidence, dict(m=1, ownerDirections=directions))
                    self.assertEqual(len(case["measurement"]), 64)
                else:
                    self.assertEqual(case["evidence"], '{"m": 1}')
                self.assertEqual(decide.call_args.kwargs, dict(target="tgt"))
                self.assertEqual(decide.call_args.args[1:3], ("m", 2))
                decide.call_args.args[6](case)
                self.assertEqual(invoke.call_args.args[1:3], ("/scratch", h.trust))
                self.assertEqual(ruling.call_args.kwargs, dict(direction_ids=[d["id"] for d in directions]))
                self.assertEqual(deliver.called, outcome is not None)
                queue.assert_called_once()

    def test_non_json_evidence_is_wrapped_as_a_measurement_and_non_review_actions_skip_rulings(self):
        h = Harness(cfg=make_cfg(governorScratch="/tmp", governorEvidence="ev", governorSigningKey="k"))
        request = json.dumps(dict(request=dict(operation="govern", expires=2**40, epoch=2,
                                               case=dict(issue=1, action="plan/b", evidence="not json")),
                                  signature="s")).encode()
        with patch.object(broker_cli, "validate_packet"), \
                patch.object(broker_cli, "effective", return_value=[dict(id="d")]), \
                patch.object(broker_cli, "governor_target", return_value="t"), \
                patch.object(broker_cli, "decide_case", return_value={}) as decide, \
                patch.object(broker_cli, "apply_review_ruling") as ruling, \
                patch.object(broker_cli, "queue_question"):
            h.operate(["govern"], request)
        self.assertEqual(json.loads(decide.call_args.args[3]["evidence"]),
                         dict(measurement="not json", ownerDirections=[dict(id="d")]))
        ruling.assert_not_called()

    def test_commission_enroll_registers_an_attestation_for_the_matching_broker(self):
        h = Harness()
        packet = dict(challenge=dict(project="p", machine="m"), attestation="att", signature="sg")
        with patch.object(broker_cli, "enroll") as enroll, patch.object(broker_cli, "SignedJournal") as uncommissioned:
            result = h.operate(["commission-enroll"], json.dumps(packet).encode(),
                               extra=[patch.object(broker_cli, "SignedJournal", return_value=h.store)])
        self.assertEqual(result, {"revision": 3})
        self.assertEqual(enroll.call_args.args[1:4], (packet["challenge"], "att", "sg"))
        self.assertTrue(str(enroll.call_args.args[0]).endswith("head.challenges"))


class MainServeTests(unittest.TestCase):
    def test_serve_runs_every_poller_through_the_agent_channel_and_closes_each_service(self):
        cfg = make_cfg(targets={"development": {}}, agentSocket="/s", acknowledgmentDeadlineSeconds=None,
                       trainEnabled=True, sessionTimersEnabled=True)
        h = Harness(cfg=cfg)
        names = ("Broker", "ReceiptCollector", "PromotionService", "AssemblyService", "DirectorChannel", "DeliveryWatch",
                 "TaskPublication", "DebtService", "ScheduledReview", "ReviewService")
        mocks = {name: patch.object(broker_cli, name) for name in names}
        seen = {}
        def serve(poll):
            poll()
        with contextlib.ExitStack() as stack:
            active = {name: stack.enter_context(p) for name, p in mocks.items()}
            window = stack.enter_context(patch.object(broker_cli, "automation_window", return_value=True))
            stack.enter_context(patch.object(broker_cli, "destination", return_value="d"))
            stack.enter_context(patch("kit.runtime.registration.activate_start_defaults"))
            channel_cls = stack.enter_context(patch.object(broker_cli, "AgentChannel"))
            channel = channel_cls.return_value.__enter__.return_value
            channel.serve_forever.side_effect = lambda: serve(channel_cls.call_args.kwargs["poll"])
            result = h.operate(["serve"])
            self.assertEqual((result, h.printed), (broker_cli._PRINTED, ""))
        h.store.recover.assert_called_once_with()
        self.assertEqual(channel_cls.call_args.args[0], "/s")
        self.assertEqual(active["Broker"].call_args.kwargs["review_deadline"], 1800)
        for name, method in (("ReceiptCollector", "poll"), ("DeliveryWatch", "poll"), ("DirectorChannel", "poll"),
                             ("TaskPublication", "poll"), ("DebtService", "poll"), ("ReviewService", "poll"),
                             ("PromotionService", "poll"), ("AssemblyService", "poll"), ("ScheduledReview", "poll"),
                             ("DeliveryWatch", "close"), ("TaskPublication", "close"), ("DebtService", "close"),
                             ("AssemblyService", "close"), ("DirectorChannel", "close"), ("ReviewService", "close"),
                             ("PromotionService", "close"), ("ScheduledReview", "close")):
            # The process lane is two more TaskPublications, so their polls and closes are counted with the main lane's.
            getattr(active[name].return_value, method).assert_called_with()
            self.assertEqual(getattr(active[name].return_value, method).call_count, 3 if name == "TaskPublication" else 1)

    def test_serve_gates_follow_the_live_configuration_flags(self):
        cfg = make_cfg(targets={}, agentSocket="/s", trainEnabled=True, sessionTimersEnabled=True)
        h = Harness(cfg=cfg)
        built = {}
        def keep(name):
            def build(*args, **kwargs):
                built[name] = (args, kwargs)
                return MagicMock()
            return build
        names = ("Broker", "ReceiptCollector", "PromotionService", "AssemblyService", "DirectorChannel", "DeliveryWatch",
                 "TaskPublication", "DebtService", "ScheduledReview", "ReviewService")
        with contextlib.ExitStack() as stack:
            for name in names:
                stack.enter_context(patch.object(broker_cli, name, side_effect=keep(name)))
            stack.enter_context(patch.object(broker_cli, "automation_window", return_value=True))
            stack.enter_context(patch.object(broker_cli, "AgentChannel"))
            defaults = stack.enter_context(patch("kit.runtime.registration.activate_start_defaults"))
            h.operate(["serve"])
            stack.enter_context(h.live())
            enabled = built["ReceiptCollector"][1]["enabled"]
            self.assertTrue(enabled())
            train_enabled = built["PromotionService"][0][2]
            self.assertTrue(train_enabled())
            session_enabled = built["DebtService"][0][4]
            self.assertTrue(session_enabled())
            self.assertTrue(built["DeliveryWatch"][1]["session_timers"]())
            principal = built["PromotionService"][1]["principal"]
            with patch.object(broker_cli, "launch_principal", return_value="pr") as launch:
                self.assertEqual(principal("slot", "job", "st", "obs"), "pr")
                workers = launch.call_args.args[3]
                self.assertTrue(workers())
            with patch.object(broker_cli, "run_task_security", return_value="sec") as run:
                self.assertEqual(built["TaskPublication"][1]["security"]("b", "s", 1, "st", "f"), "sec")
            with patch.object(broker_cli, "launch_reviewer", return_value="rv") as launch:
                self.assertEqual(built["ScheduledReview"][1]["launch"]("slot", "row", "prep", "cause"), "rv")
            with patch.object(broker_cli, "publish", return_value="pub") as pub:
                self.assertEqual(built["ScheduledReview"][1]["publish"]("slot", "row", "act"), "pub")
                pub.assert_called_once()
            self.assertIs(built["DirectorChannel"][1]["inventory_capacity"].__name__, "project_capacity")
            built["DirectorChannel"][1]["on_start"]({"st": 1})
            self.assertEqual(defaults.call_args.args[2], {"st": 1})
            cfg["dispatchEnabled"] = False
            self.assertFalse(enabled())
            self.assertFalse(session_enabled())
            cfg["trainEnabled"] = False
            self.assertFalse(train_enabled())
            with patch.object(broker_cli, "automation_window", return_value=False):
                cfg["dispatchEnabled"] = True
                self.assertFalse(enabled())


class ServeServicesTests(unittest.TestCase):
    def test_pollers_run_and_close_in_the_fixed_order_and_the_collector_is_never_closed(self):
        h = Harness(cfg=make_cfg(targets={}, agentSocket="/s", trainEnabled=True, sessionTimersEnabled=True))
        rt, _ = h.runtime(["serve"])
        names = ("ReceiptCollector", "PromotionService", "AssemblyService", "DirectorChannel", "DeliveryWatch",
                 "TaskPublication", "DebtService", "ScheduledReview", "ReviewService", "ReleaseWatch", "ContextMeter")
        calls = []
        def service(name):
            instance = MagicMock()
            instance.poll.side_effect = lambda: calls.append(("poll", name))
            instance.close.side_effect = lambda: calls.append(("close", name))
            return Mock(return_value=instance)
        with contextlib.ExitStack() as stack:
            for name in names:
                stack.enter_context(patch.object(broker_cli, name, service(name)))
            stack.enter_context(patch("kit.runtime.registration.activate_start_defaults"))
            # These run on their own threads against a real checkout, desktop and temporary folder, which this fixture has none of.
            threaded = [stack.enter_context(patch(name)) for name in (
                "kit.runtime.owner_stop.OwnerStops", "kit.runtime.tab_names.TabNames", "kit.runtime.temp_cleanup.Sweeper",
                "kit.runtime.worker_tools.WorkerImageWatch")]
            services = broker_cli.ServeServices(rt, Mock())
            services.poll()
            services.close()
        for each in threaded:
            each.return_value.poll.assert_called_once_with()
        self.assertEqual(calls, [("poll", name) for name in (
            "ReleaseWatch", "ReceiptCollector", "DeliveryWatch", "DirectorChannel", "TaskPublication", "TaskPublication", "TaskPublication", "DebtService", "ReviewService",
            "PromotionService", "AssemblyService", "ScheduledReview", "ContextMeter")] + [("close", name) for name in (
            "DeliveryWatch", "TaskPublication", "TaskPublication", "TaskPublication", "DebtService", "AssemblyService", "DirectorChannel", "ReviewService",
            "PromotionService", "ScheduledReview")])


class HelperTests(unittest.TestCase):
    def test_stdin_json_reads_at_most_the_limit_and_refuses_anything_longer(self):
        for data, limit, expected in ((b'{"a": 1}', 8, {"a": 1}), (b'{"a": 1} ', 8, "too big"), (b"", 4, "bad json")):
            with self.subTest(data=data), patch.object(sys, "stdin", Stdin(data)):
                if expected == "too big":
                    with self.assertRaisesRegex(Refused, "too big"):
                        broker_cli._stdin_json(limit, "too big")
                elif expected == "bad json":
                    with self.assertRaises(ValueError):
                        broker_cli._stdin_json(limit, "too big")
                else:
                    self.assertEqual(broker_cli._stdin_json(limit, "too big"), expected)

    def test_a_governed_case_carries_owner_directions_as_measured_evidence_only_when_there_are_any(self):
        rt = Mock(cfg={}, store=Mock(read=Mock(return_value=(1, {}))))
        directions = [dict(id="d")]
        for evidence, given, expected in (('{"m": 1}', directions, dict(m=1, ownerDirections=directions)),
                                          ("not json", directions, dict(measurement="not json", ownerDirections=directions)),
                                          ("[1]", directions, dict(measurement="[1]", ownerDirections=directions)),
                                          ('{"m": 1}', [], None)):
            with self.subTest(evidence=evidence, directions=bool(given)), patch.object(broker_cli, "validate_packet") as validate, \
                    patch.object(broker_cli, "effective", return_value=given):
                case = dict(issue=1, action="plan/a", evidence=evidence)
                result, found = broker_cli._governed_case(rt, dict(case=case))
                validate.assert_called_once_with(case)
                self.assertEqual(found, given)
                if expected is None:
                    self.assertIs(result, case)
                else:
                    self.assertEqual(json.loads(result["evidence"]), expected)
                    self.assertEqual(result["measurement"], hashlib.sha256(result["evidence"].encode()).hexdigest())


class MainPrintTests(unittest.TestCase):
    def test_a_result_is_printed_with_sorted_keys_and_a_handler_that_printed_itself_adds_nothing(self):
        code, out, err = Harness().run(["state"])
        self.assertEqual((code, err, out), (None, "", '{"revision": 3, "state": {"epoch": 1}}\n'))
        with patch.dict(broker_cli.HANDLERS, {"state": lambda rt, args: broker_cli._PRINTED}):
            code, out, err = Harness().run(["state"])
        self.assertEqual((code, out, err), (None, "", ""))
        with patch.dict(broker_cli.HANDLERS, {"state": lambda rt, args: None}):
            self.assertEqual(Harness().run(["state"])[1], "null\n")


if __name__ == "__main__":
    unittest.main()
