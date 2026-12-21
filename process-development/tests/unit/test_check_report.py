"""A failed hosted check that needs no code change ends by itself: reported, run again, filed as a fault of main or CI."""
import json
from unittest.mock import Mock

from kit.runtime import check_report as cr, comment_rounds, gate_findings
from kit.runtime.plans import save_bytes
from kit.runtime.workflow import finish_stage
from test_comment_rounds import BINDING, HEAD, CommentRoundFixture

SAID = {"validate": {"job": "validate (156337188652)", "step": "Install dependencies", "class": "environmental",
                     "log": "npm ERR! network request to registry failed, reason: socket hang up"}}


class CheckReportFixture(CommentRoundFixture):
    def settled(self, action, head=HEAD):
        """The broker's own settlement check of a developer result, with the real developer-head rule."""
        from types import SimpleNamespace
        from kit.runtime.broker import Broker
        broker = Mock(verify_head=Mock(), premise_config=self.cfg)
        broker._verify_developer_head = lambda *args: Broker._verify_developer_head(broker, *args)
        shape = SimpleNamespace(plan_approval=False, reviewing=False, dev_result=True, assessment_required=False, risk_verdict=False)
        Broker._verify_settlement(broker, self.state, action, dict(head=head), shape)
        return broker.verify_head

    def packet_of(self, **fields):
        return save_bytes(self.storage, json.dumps(dict(dict(gate="delivery-gates", issue=1, pr=7, head=HEAD, failed=["checks"],
                                                             owners={"checks": "development"}), **fields)).encode())

    def open_turn(self, digest, **fields):
        self.task.update(stage="development", active="now", correction=digest, gateCorrection=dict(head=HEAD, digest=digest))
        action = self.turn("now", gateEvidence=digest, **fields)
        action.update(status="acknowledged", disposition=None, inputHead=HEAD)
        return action

    def noted(self, digest, said):
        action = self.open_turn(digest)
        cr.note_report(self.cfg, self.store, self.state, action, dict(target="approved", head=HEAD), read=lambda cfg, key: said)
        return self.state["actions"]["now"]


class AdmissionTests(CheckReportFixture):
    def test_the_live_shape_is_admitted_and_settles_on_the_unchanged_head_into_the_completion_check(self):
        digest = self.packet_of()
        action = self.noted(digest, SAID)
        self.assertEqual(action["checkReport"], [dict(check="validate", job="validate (156337188652)", step="Install dependencies",
                                                      log=SAID["validate"]["log"], **{"class": "environmental"})])
        self.settled(action).assert_called_once()
        finish_stage(self.state, 1, "now", self.state["epoch"], "approved")
        held = self.task["checkReported"]
        self.assertEqual((self.task["stage"], self.task["correction"], "gateCorrection" in self.task, held["head"], held["reruns"]),
                         ("verify-task-completion", None, False, HEAD, 0))

    def test_a_result_that_names_less_than_every_failed_check_or_a_comment_finding_is_refused(self):
        from kit.runtime.governor import Refused
        for name, said in (("no log line", {"validate": dict(SAID["validate"], log="")}),
                           ("no class", {"validate": dict(SAID["validate"], **{"class": "flaky"})}), ("nothing", None)):
            with self.subTest(name):
                self.assertNotIn("checkReport", self.noted(self.packet_of(), said))
                self.state["stages"]["1/development"].remove("now")
        with self.subTest("a correction for review comments still needs a commit or a reasoned answer"):
            self.state["stages"]["1/development"].remove("now") if "now" in self.state["stages"]["1/development"] else None
            action = self.noted(self.packet("Rename it."), SAID)
            self.assertNotIn("checkReport", action)
            with self.assertRaisesRegex(Refused, "write answers.json as"):
                self.settled(action)
        with self.subTest("the refusal of a check correction names the route that exists"):
            said = comment_rounds.gate_owed(self.cfg, self.open_turn(self.packet_of()))["said"]
            self.assertIn("checks.json", said)
            self.assertIn("make no commit", said)

    def test_the_outbox_file_is_read_and_a_check_packet_lists_its_failed_names(self):
        (self.root / "now" / "outbox").mkdir(parents=True)
        (self.root / "now" / "outbox" / cr.FILE).write_text(json.dumps(SAID))
        self.assertEqual(cr.written(self.cfg, "now", area=lambda cfg, key: self.root / key), SAID)
        self.assertIsNone(cr.written(self.cfg, "gone", area=lambda cfg, key: self.root / key))
        self.assertEqual(cr.names(dict(gate="checks", checks=[dict(name="verify")])), ["verify"])
        self.assertEqual(cr.names(dict(gate="checks", checks=[dict(name="verify")], threads=[dict(number=1)])), None)
        self.assertEqual(cr.valid(SAID, ["verify"]), None)


class ProcessActsTests(CheckReportFixture):
    def setUp(self):
        super().setUp()
        self.task["checkReported"] = dict(head=HEAD, digest="d", rows=[dict(check="validate", job="j", step="s", log="l",
                                                                            **{"class": "environmental"})], reruns=0, at=0, cycle=0)
        self.rows = [dict(name="validate", run=50, attempt=1, real=False)]
        self.result = dict(failed=["checks"], head=HEAD, evidence="e")
        self.rerun, self.said = Mock(), Mock()

    def act(self, now):
        changes = cr.act(BINDING, self.state, 1, self.task, HEAD, self.task["publication"], self.rows, self.result,
                         rerun=self.rerun, now=now, say=self.said)
        if changes:
            self.task.update(changes)
        return changes

    def test_an_environmental_check_is_run_again_twice_ten_minutes_apart_then_filed_and_the_task_waits_not_parks(self):
        first = self.act(1000)
        self.rerun.assert_called_once_with("o/r", 50)
        self.assertEqual((first["checkReported"]["reruns"], first["completionCheck"]["rerun"]), (1, [50]))
        self.assertEqual(self.act(1100)["completionCheck"]["next"], "await-task-checks")
        self.assertEqual(self.rerun.call_count, 1)
        self.act(1700)
        self.assertEqual(self.rerun.call_count, 2)
        waits = self.act(2400)
        self.assertEqual((self.rerun.call_count, waits["completionCheck"]["next"], waits["completionCheck"]["blockers"]),
                         (2, "await-task-blocker", []))
        self.assertIn("backlog filing", waits["completionCheck"]["waits"])
        self.assertEqual(self.said.call_count, 1)
        self.assertRegex(self.said.call_args.args[0], r"^Check fault: .*validate \(job j, step s, class environmental\): \"l\"")
        self.assertNotIn("stage", waits)

    def test_a_check_outside_the_scope_is_filed_at_once_and_idle_passes_change_nothing_and_say_nothing(self):
        self.task["checkReported"]["rows"][0]["class"] = "outside-scope"
        self.act(1000)
        self.rerun.assert_not_called()
        self.assertEqual(self.said.call_count, 1)
        before = json.dumps(self.task, sort_keys=True)
        for now in range(1100, 1600, 100):
            self.assertEqual(self.act(now), dict(checkReported=self.task["checkReported"], completionCheck=self.task["completionCheck"]))
        self.assertEqual((json.dumps(self.task, sort_keys=True), self.said.call_count, self.rerun.call_count), (before, 1, 0))
        with self.subTest("the finding is filed once and named on the Task; the wait names the Task that fixes it"):
            changed = cr.file_faults(self.cfg, self.store, self.state, lambda: True)
            self.assertTrue(changed)
            self.assertFalse(cr.file_faults(self.cfg, self.store, self.state, lambda: True))
            found = list(self.state["incidentalFindings"].values())
            self.assertEqual((len(found), found[0]["source"].startswith(cr.QUOTE), found[0]["status"]),
                             (1, True, "awaiting-architect"))
            identity = self.task["checkReported"]["finding"]
            self.state["incidentalFindings"][identity].update(status="filed", number=801)
            self.assertEqual(self.act(2000)["answerBlockers"], [801])
            self.state.setdefault("landedTasks", {})["801"] = {}
            self.assertEqual(self.act(2100)["checkReported"]["reruns"], 0)

    def test_a_run_nobody_can_run_again_is_a_fault_and_a_report_for_another_head_is_not_this_one(self):
        from kit.runtime.dispatch import Refused

        class Gone(Refused):
            pass
        self.rerun.side_effect = Gone("cannot be retried")
        changes = cr.act(BINDING, self.state, 1, self.task, HEAD, self.task["publication"], self.rows, self.result,
                         rerun=self.rerun, unretriable=Gone, now=5, say=self.said)
        self.assertEqual(changes["completionCheck"]["next"], "await-task-blocker")
        self.assertIsNone(cr.act(BINDING, self.state, 1, dict(checkReported=dict(head="b" * 40)), HEAD, {}, self.rows, self.result,
                                 rerun=self.rerun, now=5, say=self.said))


class RouteAndLiftTests(CheckReportFixture):
    def test_the_route_acts_on_the_report_before_any_correction_is_made(self):
        self.task["checkReported"] = dict(head=HEAD, digest="d", rows=[dict(check="verify", job="j", step="s", log="l",
                                                                            **{"class": "environmental"})], reruns=0, at=0, cycle=0)
        self.task["artifact"] = "first"
        row = dict(name="verify", conclusion="failure", url="u", run=50, attempt=1, step="s", failing=[], excerpt="", real=False)
        rerun = Mock()
        changes = gate_findings.route(BINDING, self.state, 1, self.storage, dict(failed=["checks"], head=HEAD),
                                      measure=Mock(return_value=[row]), rerun=rerun, files=Mock(return_value=[]), now=100)
        rerun.assert_called_once_with("o/r", 50)
        self.assertNotIn("stage", changes)
        self.assertEqual(changes["checkReported"]["reruns"], 1)

    def test_the_park_for_the_refused_handoff_is_lifted_and_the_task_stands_at_its_completion_check(self):
        said = ("the process refused the handoff of the development worker c057580d001d 3 times (" + cr.REFUSED
                + "; a turn that changes no code writes answers.json) and neither the worker nor its lead could correct it")
        self.task.update(stage="owner-decision", active=None, gateCorrection=dict(head=HEAD, digest="d"), correction="d",
                         completionCheck=dict(failed=["checks"], head=HEAD, next="resolve-task-gates"),
                         ownerDecision=dict(defect=True, stage="development", resume="development", receipt="r", stopped=said))
        from kit.runtime.stop_rulings import reopen
        self.assertTrue(reopen(self.store, self.state["epoch"], "1", 500, False))
        self.assertEqual((self.task["stage"], "gateCorrection" in self.task, "ownerDecision" in self.task, self.task["correction"]),
                         ("verify-task-completion", False, False, None))
        self.assertIsNone(cr.lift(self.state, 1, self.task, 600))
