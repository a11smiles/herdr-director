"""Owner Alert lifecycle: launch, supersession, answer application and placement readback."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import alerts
from kit.runtime.alerts import advance_question, queue_question, refresh_placement
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from kit.runtime.plans import read_plan
from test_effects import MemoryStore


class AlertHarness(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.witness = Path(temp.name) / "head"
        self.cfg = dict(project="r", machine="m", witness=str(self.witness), worktree="/project",
                        installedHerdr="/herdr")
        self.store = MemoryStore()
        self.store.state["owner"] = dict(machine="m", terminal="director")
        self.alerts = self.witness.with_suffix(".alerts")

    def packet(self, action, issue=7, options=("a", "b"), evidence="evidence", risk="high"):
        return dict(project="r", issue=issue, action=action, measurement="x", criteria=["Do it."],
                    options=list(options), evidence=evidence, risk=risk, category="implementation")

    def queue(self, action, **kw):
        return queue_question(self.cfg, self.store, 1, self.packet(action, **kw), dict(route="owner"))

    def row(self, key):
        return self.store.state["questions"][key]

    def runner(self, replies):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            for prefix, reply in replies.items():
                if prefix in " ".join(map(str, cmd)):
                    return reply
            return Mock(stdout="", returncode=0)
        run.calls = calls
        return run


class AlertLaunchTests(AlertHarness):
    def test_a_pending_question_is_reserved_launched_and_observed_live(self):
        key = self.queue("implementation-choice")
        live = Mock(stdout=json.dumps(dict(state="live")))
        run = self.runner({"--check-disposition": Mock(returncode=0), "run --bg": Mock(stdout=json.dumps(dict(address="a1"))),
                           "get --json": live})
        with patch.object(alerts, "find_launch", side_effect=[None, "a1", "a1"][1:]), \
                patch.object(alerts, "ask", return_value=["hc", "run", "--bg"]), patch.object(alerts, "launched"):
            row = advance_question(self.cfg, self.store, key, run)
        self.assertEqual((row["state"], row["terminal"]), ("open", "a1"))
        self.assertIn("Implementation decision for #7", " ".join(run.calls[0]))
        # a live Alert that already has its terminal is returned unchanged
        with patch.object(alerts, "find_launch", return_value="a1"):
            self.assertEqual(advance_question(self.cfg, self.store, key, run)["terminal"], "a1")
        # a terminal that changed is refused
        with patch.object(alerts, "find_launch", return_value="other"):
            run = self.runner({"get --json": Mock(stdout=json.dumps(dict(state="live")))})
            with self.assertRaisesRegex(Refused, "terminal changed"):
                advance_question(self.cfg, self.store, key, run)
        # one that ended with a failure is asked again, never refused on every pass
        with patch.object(alerts, "find_launch", return_value="a1"):
            run = self.runner({"get --json": Mock(stdout=json.dumps(dict(state="done", exit_code=1)))})
            self.assertEqual(advance_question(self.cfg, self.store, key, run)["state"], "pending")
            self.assertTrue(any("rm" in c for c in run.calls))
        self.row(key).update(state="open", terminal="a1")
        # an open Alert whose terminal is gone with no answer is owed: it is asked again
        with patch.object(alerts, "find_launch", return_value=None):
            self.assertEqual(advance_question(self.cfg, self.store, key, run)["state"], "pending")

    def test_an_ask_that_keeps_failing_raises_one_alert_at_a_time_and_waits_between_tries(self):
        key = self.queue("implementation-choice")
        launches = []
        failed = Mock(stdout=json.dumps(dict(state="done", exit_code=1)))
        run = self.runner({"--check-disposition": Mock(returncode=0), "run --bg": Mock(stdout=json.dumps(dict(address="a1"))),
                           "get --json": failed})
        def launch(*a, **k):
            launches.append(1)
        now = [1000.0]
        with patch.object(alerts, "ask", return_value=["hc", "run", "--bg"]), patch.object(alerts, "launched", side_effect=launch), \
                patch.object(alerts.time, "time", side_effect=lambda: now[0]), patch.object(alerts, "find_launch") as find:
            for round_ in range(3):
                find.side_effect = [None, "a1", "a1"]  # launched, observed, then its terminal is found ended with exit 1
                for _ in range(6):
                    find.side_effect = (lambda *a: "a1" if self.row(key).get("terminal") or self.row(key)["state"] == "reserved" else None)
                    advance_question(self.cfg, self.store, key, run)
                    now[0] += 5
                self.assertEqual(len(launches), 1, "one Alert, however many passes the backoff covers")
                self.assertIn(self.row(key)["state"], ("pending", "reserved", "open"))
                now[0] += 3700
                launches.clear()

    def test_recorded_dispositions_and_stale_work_supersede_instead_of_launching(self):
        # a recorded project disposition (exit 5) supersedes the question; long evidence points at the archive
        long = self.queue("implementation-choice", evidence="e" * 1300)
        run = self.runner({"--check-disposition": Mock(returncode=5)})
        with patch.object(alerts, "ask", return_value=["hc"]) as ask:
            row = advance_question(self.cfg, self.store, long, run)
        self.assertEqual((row["state"], row["reason"]), ("superseded", "recorded project disposition"))
        self.assertIn("Full evidence and options are in", ask.call_args.args[4])
        self.assertEqual(advance_question(self.cfg, self.store, long, run)["state"], "superseded")
        # stale overdue-review and task-recovery referrals end without any launch
        review = self.queue("overdue-review/r1", issue=8)
        recovery = self.queue("task-recovery/old", issue=9)
        guard = Mock(side_effect=AssertionError("must not launch"))
        with patch.object(alerts, "current_assignment", return_value=False):
            self.assertEqual(advance_question(self.cfg, self.store, review, guard)["state"], "superseded")
        self.store.state["tasks"] = {"9": dict(stage="development")}
        with patch("kit.runtime.task_recovery.assignment", return_value=dict(source="new")):
            self.assertEqual(advance_question(self.cfg, self.store, recovery, guard)["state"], "superseded")
        # ownership by another Director refuses
        self.store.state["owner"] = dict(machine="other", terminal="t")
        with self.assertRaisesRegex(Refused, "current ownership"):
            advance_question(self.cfg, self.store, long, guard)

    def test_an_answered_alert_releases_its_terminal_once_and_queueing_is_bounded(self):
        key = self.queue("implementation-choice")
        self.row(key).update(state="answered", machine="m", parent="director", terminal="a1")
        run = self.runner({})
        with patch.object(alerts, "find_launch", return_value="a1"):
            row = advance_question(self.cfg, self.store, key, run)
        self.assertTrue(row["released"])
        self.assertEqual(run.calls[0][:2], ["hc", "rm"])
        # queue refusals: foreign project, ineligible state, changed packet after referral
        self.assertIsNone(queue_question(self.cfg, self.store, 1, self.packet("implementation-choice"), dict(route="owner"),
                                         eligible=lambda state: False))
        with self.assertRaisesRegex(Refused, "another Director"):
            queue_question(self.cfg, self.store, 1, dict(self.packet("x"), project="z"), dict(route="owner"))
        # a journal that never accepts the append reports busy referral
        busy = Mock(wraps=self.store)
        busy.append.side_effect = Conflict()
        with self.assertRaisesRegex(Conflict, "referral busy"):
            queue_question(self.cfg, busy, 1, self.packet("brand-new"), dict(route="owner"))
        # risk drives the default reason text
        medium = self.queue("fresh", risk="medium", issue=11)
        text = json.loads(read_plan(self.alerts, self.row(medium)["details"]))["reason"]
        self.assertIn("could not decide", text)


class AlertAnswerTests(AlertHarness):
    def answer(self, action, answer, **state):
        key = self.queue(action, issue=state.pop("issue", 7), options=state.pop("options", ("a", "b")))
        self.store.state.update(state)
        self.row(key).update(state="open", parent="director", machine="m", terminal="t")
        (self.alerts).joinpath(key + ".answer").write_text(f"12:34:56 EVENT ANSWER {key[:20]}: {answer}\n")
        run = self.runner({"get --json": Mock(stdout=json.dumps(dict(state="done", exit_code=0)))})
        with patch.object(alerts, "find_launch", return_value="t"):
            return key, advance_question(self.cfg, self.store, key, run)

    def test_uncorrelated_replies_are_refused_and_each_answer_is_applied_to_its_own_task(self):
        key = self.queue("implementation-choice")
        self.row(key).update(state="open", parent="director", machine="m", terminal="t")
        self.alerts.joinpath(key + ".answer").write_text("garbage\n")
        run = self.runner({"get --json": Mock(stdout=json.dumps(dict(state="done", exit_code=0)))})
        with patch.object(alerts, "find_launch", return_value="t"):
            self.assertEqual(advance_question(self.cfg, self.store, key, run)["state"], "pending")
        # coaching stop answers belong to the matching owner-decision job
        job = dict(state="owner-decision", stopEvidence="ev")
        _, row = self.answer("coaching-stop/ev", "a", issue=None, jobs=dict(j=dict(job, question="PENDING")))
        self.assertNotIn("applied", row)
        key = self.queue("coaching-stop/ev2", issue=None)
        self.store.state["jobs"] = dict(j=dict(job, stopEvidence="ev2", question=key))
        self.row(key).update(state="open", parent="director", machine="m", terminal="t")
        self.alerts.joinpath(key + ".answer").write_text(f"12:34:56 EVENT ANSWER {key[:20]}: a\n")
        with patch.object(alerts, "find_launch", return_value="t"):
            row = advance_question(self.cfg, self.store, key, run)
        self.assertEqual((row["applied"], self.store.state["jobs"]["j"]["responsible"]), (True, "product-owner"))
        # recovery answers update the matching recovery row; the second option escalates to the owner
        for option, owner in (("a", None), ("b", "product-owner")):
            with self.subTest(option):
                self.store.state.update(tasks={"9": dict(stage="development")},
                                        taskRecovery={"9": dict(source="src", escalation="e", owner="director")})
                with patch("kit.runtime.task_recovery.assignment", return_value=dict(source="src")):
                    key = self.queue("task-recovery/src", issue=9)
                    self.row(key).update(state="open", parent="director", machine="m", terminal="t")
                    self.alerts.joinpath(key + ".answer").write_text(f"12:34:56 EVENT ANSWER {key[:20]}: {option}\n")
                    with patch.object(alerts, "find_launch", return_value="t"):
                        row = advance_question(self.cfg, self.store, key, run)
                recovery = self.store.state["taskRecovery"]["9"]
                self.assertTrue(row["applied"])
                self.assertEqual(recovery.get("owner"), owner or "director")
                self.assertEqual("escalation" in recovery, owner is not None)

    def test_review_and_delivery_gate_answers_route_the_task_only_for_the_current_candidate(self):
        # an overdue review answered "b" sends the task to scope adjudication
        state = dict(tasks={"7": dict(stage="conformance", reviewStop=dict(receipt="r1", stage="conformance"))},
                     reviewAssignments={"r1": dict(candidate="c1")}, actions={"r1": dict(ordinal=1)})
        with patch.object(alerts, "current_assignment", return_value=True), \
                patch.object(alerts, "candidate", return_value="c1"):
            _, row = self.answer("overdue-review/r1", "b", **state)
        task = self.store.state["tasks"]["7"]
        self.assertEqual((row["applied"], task["stage"], task["scopeReview"]["owner"]), (True, "adjudicate-review-scope", "director"))
        # answered "a" below the ordinal limit returns the task for correction
        self.store.state["tasks"]["7"] = dict(stage="conformance", reviewStop=dict(receipt="r1", stage="conformance"))
        with patch.object(alerts, "current_assignment", return_value=True), \
                patch.object(alerts, "candidate", return_value="c1"):
            self.answer("overdue-review/r1", "a", tasks=self.store.state["tasks"])
        self.assertEqual(self.store.state["tasks"]["7"]["reviewRoute"], "return-for-correction")
        # owner-routed review referral records a permit for the corrected candidate
        self.store.state["tasks"]["7"] = dict(stage="conformance", reviewRoute="owner", reviewRouteReason="x",
                                              reviewStop=dict(receipt="r1", stage="conformance"))
        with patch.object(alerts, "candidate", return_value="c1"):
            _, row = self.answer("review/conformance/r1/c1", "review-corrected-candidate",
                                 options=("review-corrected-candidate", "return-for-correction"),
                                 tasks=self.store.state["tasks"])
        task = self.store.state["tasks"]["7"]
        self.assertEqual((row["applied"], task["reviewPermit"]), (True, dict(candidate="c1", receipt="r1")))
        # delivery gate answers
        for gate, answer, expect in (("scope", "correct-within-approved-scope", "development"),
                                     ("scope", "retain-delivery-hold", "owner-decision")):
            with self.subTest(gate=gate, answer=answer):
                decision = dict(gate=gate, digest="d", head="h", exhausted=[], reason="x")
                tasks = {"7": dict(stage="adjudicate-delivery-gate", gateDecision=decision, publication=dict(head="h"))}
                self.answer("delivery-gate/d", answer, tasks=tasks, options=("correct-within-approved-scope", "retain-delivery-hold"))
                self.assertEqual(self.store.state["tasks"]["7"]["stage"], expect)


class PlacementReadbackTests(AlertHarness):
    def test_placement_referral_ends_only_when_the_direct_parent_constraint_clears(self):
        evidence = json.dumps(dict(placement=dict(parent=7), iteration="i1"))
        key = self.queue("parent-capacity", evidence=evidence)
        binding = dict(slug="r")
        clear = dict(requirement=7, placementDecision=None, overLimit=False, otherIteration=False, iteration="i1")
        for name, result, ended in (("over", dict(clear, overLimit=True), False),
                                    ("iteration", dict(clear, iteration="i2"), False), ("clear", clear, True)):
            with self.subTest(name):
                row = refresh_placement(self.cfg, self.store, key, measure=lambda *a, **k: result, binding=binding)
                self.assertEqual(row["state"] == "superseded", ended)
        self.assertTrue(self.row(key)["released"])
        # a superseded row is returned without another measurement
        self.assertEqual(refresh_placement(self.cfg, self.store, key, measure=Mock(side_effect=AssertionError),
                                           binding=binding)["state"], "superseded")
        # a readback for another project or Requirement refuses
        self.row(key)["state"] = "pending"
        with self.assertRaisesRegex(Refused, "another project"):
            refresh_placement(self.cfg, self.store, key, measure=Mock(), binding=dict(slug="z"))
        # a re-referral after the readback gets a fresh key chained from the earlier one
        self.assertNotEqual(self.queue("parent-capacity", evidence=evidence), key)

    def test_placement_readback_needs_current_ownership_and_survives_only_bounded_write_races(self):
        evidence = json.dumps(dict(placement=dict(parent=7), iteration="i1"))
        key = self.queue("parent-capacity", evidence=evidence)
        clear = dict(requirement=7, placementDecision=None, overLimit=False, otherIteration=False, iteration="i1")
        measure = lambda *a, **k: clear
        binding = dict(slug="r")
        self.store.state["owner"] = dict(machine="other", terminal="director")
        with self.assertRaisesRegex(Refused, "current ownership"):
            refresh_placement(self.cfg, self.store, key, measure=measure, binding=binding)
        self.store.state["owner"] = dict(machine="m", terminal="director")
        append = self.store.append
        raced = []

        def lose_once(base, state):
            if not raced:
                raced.append(base)
                raise Conflict()
            return append(base, state)

        self.store.append = lose_once
        self.assertEqual(refresh_placement(self.cfg, self.store, key, measure=measure, binding=binding)["state"],
                         "superseded")
        self.assertEqual(len(raced), 1)
        self.row(key).update(state="pending", released=False)
        self.store.append = Mock(side_effect=Conflict())
        with self.assertRaisesRegex(Conflict, "changed during recovery"):
            refresh_placement(self.cfg, self.store, key, measure=measure, binding=binding)
        self.assertEqual(self.store.append.call_count, 8)
