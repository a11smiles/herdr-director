"""Task #759 (project glory): a conformance finding about issue texts, answered by a developer who could change no code.

Three leads in a row were told "dispatch-verified-correction" and sat idle for 15 minutes each, because the correction was
recorded as answered (the dispatch of it is answered with the settled turn, no worker) and the review refused the head as
already judged. Nothing in the process could perform the step it named."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import copy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime.dispatch import Refused
from kit.runtime import answered_correction, convergence, lead_calls, seat_yield, workflow
from kit.runtime.stop_rulings import reopen as reopen_hold
from kit.runtime.task_recovery import assignment

HEAD, PLAN = "4aa152c7128a587fbbc69e1db8252c8c33e2d9b8", "p" * 64


def live(stage="conformance", **task):
    """The shape of #759 when its third lead sat idle: the rejection is answered on the unchanged head."""
    actions = dict(
        dev1=dict(id="dev1", issue=759, stage="development", status="settled", disposition="approved", head=HEAD,
                  inputHead=HEAD, ordinal=4, settledAt=100, cause="correction/x", epoch=1),
        dev2=dict(id="dev2", issue=759, stage="development", status="settled", disposition="approved", head=HEAD,
                  inputHead=HEAD, ordinal=5, settledAt=200, cause="correction/y", epoch=1, reviewReceipt="conf1"),
        conf1=dict(id="conf1", issue=759, stage="conformance", status="settled", disposition="revision-required", ordinal=4,
                   inputHead=HEAD, plan=PLAN, finding="f1", settledAt=150, epoch=1),
        lead=dict(id="lead", issue=759, stage="issue-team", status="acknowledged", epoch=1, terminal="t2", acknowledgedAt=10))
    own = dict(stage="development", resume="conformance", receipt="r", ask=False, at=300, defect=True,
               reason="development and the conformance review did not converge after 2 Governor cases")
    base = dict(stage=stage, artifact="dev2", approvedPlan=PLAN, candidatePlan=PLAN, criteria=["AC1"], active=None, resolved=[],
                reviewStop=dict(stage="conformance", receipt="conf1", finding="f1"), correctionReceipts=dict(conf1="dev2"),
                governorBinding=dict(at=250, stage="conformance", receipt="stop1", kind="stop"), slotEpoch=1,
                **(dict(ownerDecision=own, spentStage=dict(stage="development", back="conformance", receipt="conf1",
                                                           unchanged=True)) if stage == "owner-decision" else {}))
    base.update(task)
    return dict(project="r", epoch=1, owner=dict(machine="m", terminal="d"), actions=actions, issueTeams={"759": "lead"},
                stages={"759/development": ["dev1", "dev2"], "759/conformance": ["conf1"]}, tasks={"759": base})


class AnsweredCorrectionTests(unittest.TestCase):
    def test_a_correction_answered_on_the_unchanged_head_is_no_step_a_lead_is_told_to_dispatch(self):
        state = live()
        self.assertEqual(assignment(state, "759", state["tasks"]["759"])["next"], "await-governor-receipt")
        said = answered_correction.held_step(state, state["tasks"]["759"], state["tasks"]["759"]["reviewStop"], None)
        self.assertIn("answered with that settled turn", said)
        self.assertIn("Nothing is owed by you", said)
        with self.subTest("a correction nobody answered is still the step"):
            fresh = live()
            fresh["tasks"]["759"]["correctionReceipts"] = {}
            self.assertIsNone(answered_correction.held_step(fresh, fresh["tasks"]["759"], fresh["tasks"]["759"]["reviewStop"], None))
        with self.subTest("a Governor ruling that the code must change keeps the dispatch the ruling asks for"):
            ruled = live()
            ruled["tasks"]["759"]["disputeCase"] = dict(state="change", receipt="conf1")
            self.assertIsNone(answered_correction.held_step(ruled, ruled["tasks"]["759"], ruled["tasks"]["759"]["reviewStop"], ruled["tasks"]["759"]["disputeCase"]))

    def test_a_park_on_such_a_step_is_lifted_once_and_the_review_judges_the_head_again(self):
        state = live("owner-decision")
        task = state["tasks"]["759"]
        store = SimpleNamespace(read=lambda: (0, state), append=lambda tip, new: None)
        self.assertFalse(reopen_hold(store, 1, "759", 400, False), "a rejection about no text is the Governor's, never lifted")
        task.update(textCorrection=dict(receipt="conf1", status="settled", textDigest="d" * 64), textDigest="d" * 64)
        self.assertTrue(reopen_hold(store, 1, "759", 400, False))
        task = state["tasks"]["759"]
        self.assertEqual((task["stage"], task["ownerReopened"], task["answeredLift"], "ownerDecision" in task),
                         ("conformance", ["conf1"], "conf1", False))
        self.assertEqual(task["reviewPermit"], dict(receipt="conf1", candidate=HEAD))
        self.assertIsNone(workflow.held_receipt(state, 759, "conformance", task), "the head is no longer closed to review")
        self.assertEqual(assignment(state, "759", task)["next"], "dispatch")
        self.assertIsNone(convergence.unchanged_loop(state, 759, task), "the same head answered twice does not park it again")
        with self.subTest("the same rejection is lifted once, so the cycle is bounded"):
            task.update(stage="owner-decision", ownerDecision=live("owner-decision")["tasks"]["759"]["ownerDecision"])
            self.assertIsNone(answered_correction.lift(state, 759, task, 500))

    def test_a_park_that_is_not_this_defect_is_left_alone(self):
        state = live("owner-decision")
        task = state["tasks"]["759"]
        task["ownerDecision"]["productQuestion"] = True
        self.assertIsNone(answered_correction.lift(state, 759, task, 400))
        task["ownerDecision"].pop("productQuestion")
        task.update(textCorrection=dict(receipt="conf1", status="settled"))
        task["correctionReceipts"] = {}
        self.assertIsNone(answered_correction.lift(state, 759, task, 400), "a correction nobody answered is not this stop")


class LeadCallTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.area = Path(scratch.name)
        (self.area / "outbox").mkdir()

    def test_a_refused_call_and_a_call_answered_with_no_turn_are_recorded_and_a_turn_is_not_one(self):
        lead_calls.record(self.area, dict(operation="dispatch-role", role="developer"), error=Refused("stage has a recorded stop"),
                          clock=lambda: 500)
        row = lead_calls.unanswered(self.area, 400)
        self.assertEqual((row["refused"], row["answer"], row["role"]), (True, "stage has a recorded stop", "developer"))
        self.assertIsNone(lead_calls.unanswered(self.area, 501), "a call before the step was told is not an answer to it")
        lead_calls.record(self.area, dict(operation="dispatch-role", role="developer"), result=dict(next="await-x"), clock=lambda: 600)
        self.assertEqual(lead_calls.unanswered(self.area, 0)["answer"], "await-x")
        lead_calls.record(self.area, dict(operation="dispatch-role", role="developer"), result=dict(id="turn1"), clock=lambda: 700)
        self.assertIsNone(lead_calls.unanswered(self.area, 0))

    def test_a_lead_whose_call_the_process_refused_is_never_replaced_and_one_that_did_not_call_is(self):
        STEP = "dispatch-verified-correction: dispatch development"
        NOW = 100_000
        info = dict(state="live", address="t2", status=dict(state="idle"), status_ms=(NOW - 100) * 1000)
        results = {}
        for name in ("refused", "silent"):
            state = live()
            state["tasks"]["759"]["slotEpoch"] = 1
            state["actions"]["lead"]["idleReminders"] = dict(step=__import__("hashlib").sha256(STEP.encode()).hexdigest()[:16],
                                                             first=NOW - 3000, at=NOW - 3000)
            for key in list(state["actions"]):
                if state["actions"][key].get("settledAt"):
                    state["actions"][key]["settledAt"] = 1
            store = SimpleNamespace(read=lambda s=state: (0, copy.deepcopy(s)), append=lambda tip, new, s=state: s.update(new))
            channel = SimpleNamespace(cfg=dict(worktree="/w"), enabled=lambda: True, store=store)
            scratch = tempfile.TemporaryDirectory()
            self.addCleanup(scratch.cleanup)
            area = Path(scratch.name)
            (area / "outbox").mkdir()
            if name == "refused":
                lead_calls.record(area, dict(operation="dispatch-role", role="developer"), error=Refused("answered with a settled turn"),
                                  clock=lambda: NOW - 2000)
            with patch.object(seat_yield, "idle_step", return_value=STEP), patch("kit.runtime.issue_team.owed_step", return_value=STEP), \
                    patch("kit.runtime.herdr.worker_launch_parent", return_value=None):
                done = seat_yield.yield_idle_seat(channel, area, state, state["actions"]["lead"], clock=lambda: NOW,
                                                  observe=lambda *a: info, close=lambda *a: None, out=lambda text: None)
            results[name] = (done, state["tasks"]["759"].get("idleReplacements"), state["tasks"]["759"]["seatYields"][-1]["kind"]
                             if done else None)
        self.assertEqual(results["silent"], (True, dict(conformance=1), "owed"), "a lead that never called is replaced as before")
        self.assertEqual(results["refused"][0], True)
        self.assertIsNone(results["refused"][1], "no replacement is spent on a step the process refused")
        self.assertEqual(results["refused"][2], "refused")


if __name__ == "__main__":
    unittest.main()
