"""A review referred to the owner moves forward by itself and withdraws its own unanswered Alert."""
import json
from unittest.mock import Mock, patch

from kit.runtime import alerts
from kit.runtime.adjudication import forward_owner_routes, forward_reason, return_forwarded_scope
from kit.runtime.alerts import advance_question
from kit.runtime.journal import Conflict
from test_alert_question_lifecycle import AlertHarness

OPTIONS = ("review-corrected-candidate", "return-for-correction")


class OwnerRouteForwardTests(AlertHarness):
    def park(self, stage="plan", corrected="new", **extra):
        task = dict(stage=stage, reviewStop=dict(stage=stage, receipt="r1", finding="f"), reviewRoute="owner",
                    reviewRouteReason="needs judgment", adjudicatedCandidate=corrected, candidatePlan=corrected,
                    artifact="dev", **extra)
        self.store.state.update(tasks={"7": task}, actions={"r1": dict(plan="old", inputHead="old"), "dev": dict(head=corrected)})
        return task

    def test_parked_owner_route_receives_the_forward_permit_only_for_a_measured_corrected_candidate(self):
        self.park()
        self.queue("review/plan/r1/new", options=OPTIONS)
        self.assertEqual(forward_owner_routes(self.cfg, self.store), [7])
        task = self.store.state["tasks"]["7"]
        self.assertEqual((task["reviewRoute"], task["reviewPermit"], task["adjudicatedCandidate"]),
                         ("review-corrected-candidate", dict(candidate="new", receipt="r1"), "new"))
        self.assertEqual(task["reviewRouteReason"], forward_reason("needs judgment"))
        tip = self.store.tip
        self.assertEqual(forward_owner_routes(self.cfg, self.store), [])
        self.assertEqual(self.store.tip, tip)
        # a plan with no recorded question moves too; a head needs its measured referral
        self.store.state["questions"].clear()
        self.park()
        self.assertEqual(forward_owner_routes(self.cfg, self.store), [7])
        self.park(stage="conformance")
        self.assertEqual(forward_owner_routes(self.cfg, self.store), [])
        self.queue("review/conformance/r1/new", options=("return-for-correction",))
        self.assertEqual(forward_owner_routes(self.cfg, self.store), [])
        self.store.state["questions"].clear()
        self.queue("review/conformance/r1/new", options=OPTIONS)
        self.assertEqual(forward_owner_routes(self.cfg, self.store), [7])
        self.assertEqual(self.store.state["tasks"]["7"]["reviewPermit"], dict(candidate="new", receipt="r1"))
        for label, change in (("no corrected candidate", dict(corrected="old")), ("other stage", dict(stage="plan")),
                              ("another route", dict(reviewRoute="return-for-correction")),
                              ("stale adjudication", dict(adjudicatedCandidate="older")),
                              ("already permitted", dict(reviewPermit=dict(candidate="new", receipt="r1")))):
            with self.subTest(label):
                task = self.park(**{k: v for k, v in change.items() if k in {"stage", "corrected"}})
                task.update({k: v for k, v in change.items() if k not in {"stage", "corrected"}})
                if label == "other stage":
                    task["stage"] = "development"
                before = json.dumps(task, sort_keys=True)
                self.assertEqual(forward_owner_routes(self.cfg, self.store), [])
                self.assertEqual(json.dumps(self.store.state["tasks"]["7"], sort_keys=True), before)
        self.store.state["owner"]["machine"] = "other"
        self.park()
        self.assertEqual(forward_owner_routes(self.cfg, self.store), [])

    def test_a_busy_journal_is_retried_then_reported(self):
        self.park()
        with patch.object(self.store, "append", side_effect=[Conflict("busy"), None]) as append:
            self.assertEqual(forward_owner_routes(self.cfg, self.store), [7])
        self.assertEqual(append.call_count, 2)
        self.park()
        with patch.object(self.store, "append", side_effect=Conflict("busy")), self.assertRaises(Conflict):
            forward_owner_routes(self.cfg, self.store)

    def test_an_unanswered_alert_is_withdrawn_once_its_review_moved_forward(self):
        for state, terminal in (("pending", None), ("reserved", None), ("open", "t5")):
            with self.subTest(state):
                self.store.state["questions"] = {}
                self.park()
                key = self.queue("review/plan/r1/new", options=OPTIONS)
                self.row(key).update(state=state, parent="director", machine="m")
                if terminal:
                    self.row(key)["terminal"] = terminal
                run = self.runner({"get --json": Mock(stdout=json.dumps(dict(state="live")))})
                with patch.object(alerts, "find_launch", return_value=terminal):
                    if state != "pending":
                        self.assertEqual(advance_question(self.cfg, self.store, key, run)["state"], state)
                    forward_owner_routes(self.cfg, self.store)
                    row = advance_question(self.cfg, self.store, key, run)
                self.assertEqual((row["state"], row["released"]), ("superseded", True))
                removed = [call[:3] for call in run.calls if call[:2] in (["hc", "kill"], ["hc", "rm"])]
                self.assertEqual(removed, [["hc", "kill", terminal], ["hc", "rm", terminal]] if terminal else [])


class ForwardedRejectionTests(AlertHarness):
    def test_a_task_sent_to_scope_adjudication_by_a_forward_default_review_returns_to_its_stage(self):
        def stuck(**change):
            task = dict(stage="adjudicate-review-scope", reviewStop=dict(stage="plan", receipt="r3", finding="f"),
                        reviewRouteReason=forward_reason("governor invocation failed"), candidatePlan="new",
                        scopeReview=dict(issue=7, stage="plan", receipt="r3", predecessor="r2", candidate="new", owner="director"))
            task.update(change)
            self.store.state.update(tasks={"7": task}, actions={"r3": dict(
                plan="new", ordinal=3, disposition="revision-required", reviewAuthorization=dict(stop=dict(stage="plan", receipt="r2"), permit={}))})
            return task
        stuck()
        self.assertEqual(forward_owner_routes(self.cfg, self.store), [7])
        task = self.store.state["tasks"]["7"]
        self.assertEqual((task["stage"], task["reviewStop"]["receipt"]), ("plan", "r3"))
        self.assertFalse({"scopeReview", "reviewRoute", "reviewRouteReason", "reviewPermit"} & set(task))
        self.assertEqual(forward_owner_routes(self.cfg, self.store), [])
        # the marked authorization converts without the reason text; an explicit ruling or an accepted assignment stays
        stuck(reviewRouteReason="x")
        self.store.state["actions"]["r3"]["reviewAuthorization"]["forward"] = True
        self.assertEqual(return_forwarded_scope(self.store.state), [7])
        # so does a review that a recorded Governor ruling permitted before permits were marked
        stuck(reviewRouteReason="x", reviewRulings=["review/plan/r2/new"])
        self.assertEqual(return_forwarded_scope(self.store.state), [7])
        stuck(reviewRouteReason="x", reviewRulings=["review/plan/r1/new"])
        self.assertEqual(return_forwarded_scope(self.store.state), [])
        for label, change in (("explicit ruling", dict(reviewRouteReason="the owner chose this")),
                              ("split under way", dict(splitDelivery=dict(targets=[8, 9]))),
                              ("another stop", dict(reviewStop=dict(stage="plan", receipt="r9", finding="f")))):
            with self.subTest(label):
                stuck(**change)
                self.assertEqual(return_forwarded_scope(self.store.state), [])
        task = stuck()
        task["scopeReview"]["acceptedBy"] = dict(terminal="d")
        self.assertEqual(return_forwarded_scope(self.store.state), [])
        stuck()
        self.store.state["actions"]["r3"]["disposition"] = "exhausted"
        self.assertEqual(return_forwarded_scope(self.store.state), [])
