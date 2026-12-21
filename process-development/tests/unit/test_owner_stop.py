"""A Task never strands at owner-decision: a development referral goes on to review, every other stop parks the
Task with its team released, one notice and one Alert, and the owner's answer resumes it."""
import unittest
from unittest.mock import Mock, patch

from kit.runtime import owner_stop
from kit.runtime.alerts import apply_answer, question_is_stale, question_text
from kit.runtime.broker import admitted_stage
from kit.runtime.broker_cli import unverified_note
from kit.runtime.director import occupied_issues
from kit.runtime.dispatch import BudgetExhausted, Refused, acknowledge, new_state
from kit.runtime.director_channel import correction_for_head
from kit.runtime.issue_team import admit_team, team_status
from kit.runtime.owner_stop import HOLD, RESUME, close_lead, describe, forward_or_park, notice, packet, resume
from kit.runtime.probe_evidence import verify_proof
from kit.runtime.reviews import Correction
from kit.runtime.workflow import authorize_correction, authorize_stage, begin_task, carried_review, finish_stage, forward_referral
from test_effects import MemoryStore

HEAD = "e" * 40
PROOF = dict(check="android-mapping-upload", criterion="AC-1", purpose="disposable")


def turn(state, stage, result="approved", issue=31):
    action = authorize_stage(state, issue, stage, 1)
    acknowledge(state, action["id"], 1, "t1")
    finish_stage(state, issue, action["id"], 1, result)
    return action


def delivered(state, issue=31):
    """A Task whose plan is approved and whose development delivered HEAD."""
    begin_task(state, issue, ["AC-1"])
    state["tasks"][str(issue)]["approvedPlan"] = "p" * 64
    turn(state, "plan", issue=issue)
    built = turn(state, "development", issue=issue)
    built["head"] = HEAD
    state["tasks"][str(issue)]["artifact"] = built["id"]
    return state["tasks"][str(issue)]


def referred_correction(state, issue=31, **fields):
    """Conformance rejected HEAD, and the developer referred the correction without a change."""
    review = turn(state, "conformance", "revision-required", issue=issue)
    review.update(inputHead=HEAD, plan="p" * 64)
    fix = Correction("AC-1", HEAD, "a" * 64, "1", "0")
    action = authorize_correction(state, issue, fix, HEAD, {fix.identity()}, 1)
    action.update(inputHead=HEAD, proofAssignment=PROOF, **fields)
    acknowledge(state, action["id"], 1, "t2")
    return action


def with_lead(state, issue=31):
    state.update(owner=dict(machine="m", terminal="t0"), issueTeams={str(issue): "lead"})
    state["actions"]["lead"] = dict(id="lead", epoch=1, issue=issue, stage="issue-team", status="acknowledged", terminal="t5")
    return state["actions"]["lead"]


def review_again(state, cause):
    return admitted_stage(state, 31, "conformance", cause, 1, require_plan=True)


def next_turn(state):
    return authorize_stage(state, 31, "conformance", 1)


def lead_view(channel, state):
    return team_status(channel, state, 31)


def seated(state):
    return occupied_issues(state, set())


def admit(channel, state):
    return admit_team(channel, state, 31, 1)


class ReferralTests(unittest.TestCase):
    def setUp(self):
        self.state = new_state("project")
        self.state["epoch"] = 1
        self.task = delivered(self.state)

    def test_a_development_referral_with_delivered_work_goes_to_review_with_the_check_named(self):
        action = referred_correction(self.state)
        self.state.setdefault("reviewAssignments", {})[action["id"]] = dict(issue=31)
        finish_stage(self.state, 31, action["id"], 1, "referred-to-owner")
        self.assertEqual((self.task["stage"], self.task["correction"], self.task["active"]), ("conformance", None, None))
        self.assertEqual(self.task["unverifiedChecks"],
                         [dict(receipt=action["id"], head=HEAD, check="android-mapping-upload", criterion="AC-1")])
        self.assertEqual(self.task["rechecks"], dict(conformance=action["id"], qa=action["id"]))
        self.assertEqual(self.state["reviewAssignments"], {})
        with self.subTest("the lead is routed to that review, never back to development"):
            self.task["scope_evidence"] = "s"
            carried = carried_review(self.state, 31, self.task)
            self.assertEqual((carried["stage"], carried["head"], carried["receipt"]), ("conformance", HEAD, action["id"]))
            self.assertIsNone(correction_for_head(self.state, 31, self.task))
            channel = Mock(cfg=dict(targets=dict(conformance=dict(role="reviewer"))))
            status = lead_view(channel, self.state)
            self.assertEqual((status["stage"], status["role"], status["nextAction"]["next"], status["nextAction"]["head"]),
                             ("conformance", "reviewer", "dispatch-review-of-delivered-head", HEAD))
            self.assertIn("do not dispatch development", status["nextAction"]["reason"])
            del self.task["scope_evidence"]
        with self.subTest("the same head is reviewed once more and the reviewer is told which check was not shown"):
            again = review_again(self.state, "c1")
            self.assertEqual(again["unverifiedChecks"][0]["check"], "android-mapping-upload")
            self.assertEqual(again["cause"], "recheck/" + action["id"])
            note = unverified_note(again["unverifiedChecks"])
            self.assertIn("the check android-mapping-upload", note)
            self.assertIn("never reject for the missing run alone", note)
            self.assertIn("the check the last review asked for", unverified_note([dict(check="rm -rf $(x)")]))
        with self.subTest("that review of this head is then closed like any other"):
            acknowledge(self.state, again["id"], 1, "t3")
            finish_stage(self.state, 31, again["id"], 1, "revision-required")
            self.assertIsNone(carried_review(self.state, 31, self.task))
            self.assertEqual(correction_for_head(self.state, 31, self.task), again["id"])
            self.task["rechecks"] = {}
            with self.assertRaises(Refused):
                review_again(self.state, "c2")
        with self.subTest("a disputed finding awaiting the Governor's ruling owes the lead no dispatch"):
            self.task.update(scope_evidence="s", disputeCase=dict(state="pending", receipt=again["id"], first="r0", head=HEAD,
                                                                  development=self.task["artifact"], stage="conformance"))
            status = lead_view(Mock(cfg=dict(targets=dict(conformance=dict(role="reviewer")))), self.state)
            self.assertEqual(status["nextAction"]["next"], "await-dispute-ruling")
            del self.task["scope_evidence"], self.task["disputeCase"]
        with self.subTest("a later head is reviewed with the check still named"):
            self.state["actions"][self.task["artifact"]]["head"] = "f" * 40
            self.assertEqual(review_again(self.state, "c3")["unverifiedChecks"][0]["check"], "android-mapping-upload")

    def test_a_rejection_after_the_carried_review_reopens_development_for_its_correction(self):
        action = referred_correction(self.state)
        finish_stage(self.state, 31, action["id"], 1, "referred-to-owner")
        turn(self.state, "conformance")
        turn(self.state, "qa", "revision-required")
        self.assertEqual(self.task["stage"], "qa")
        fix = Correction("AC-1", HEAD, "b" * 64, "the test fails when minification is off", "it passes")
        again = authorize_correction(self.state, 31, fix, HEAD, {fix.identity()}, 1)
        self.assertEqual((again["stage"], again["ordinal"], again["status"]), ("development", 3, "reserved"))
        self.assertEqual(self.task["stage"], "development")
        with self.subTest("a referral that was not carried still closes development"):
            self.setUp()
            action = referred_correction(self.state)
            finish_stage(self.state, 31, action["id"], 1, "referred-to-owner")
            self.task["unverifiedChecks"] = []
            self.task["stage"] = "qa"
            with self.assertRaisesRegex(Refused, "stage is closed"):
                authorize_correction(self.state, 31, fix, HEAD, {fix.identity()}, 1)

    def test_a_referral_with_nothing_delivered_or_on_a_gate_correction_is_not_carried_forward(self):
        for name, change in (("a delivery-gate correction", lambda: self.task.update(gateCorrection=dict(head=HEAD, digest="d"))),
                             ("a head other than the delivered one", lambda: action.update(inputHead="f" * 40)),
                             ("no delivered work", lambda: self.task.pop("artifact"))):
            with self.subTest(name):
                self.setUp()
                action = referred_correction(self.state)
                change()
                action.update(status="settled", disposition="referred-to-owner")
                self.assertFalse(forward_referral(self.state, 31, action))
                self.assertNotIn("unverifiedChecks", self.task)

    def test_a_stopped_review_takes_the_same_head_again_by_the_forward_default(self):
        action = referred_correction(self.state)
        stop = dict(stage="conformance", receipt="r" * 64, finding="f")
        self.task["reviewStop"] = stop
        finish_stage(self.state, 31, action["id"], 1, "referred-to-owner")
        self.assertEqual((self.task["reviewPermit"], self.task["forwardPermit"]),
                         ({"receipt": "r" * 64, "candidate": HEAD}, "r" * 64))

    def test_a_proof_the_worker_cannot_run_is_accepted_with_its_reason_in_place_of_red_and_green(self):
        report = dict(assignment=PROOF, command="./gradlew assembleRelease", unavailable="no JDK or Android SDK in this worker")
        self.assertIsNone(verify_proof(PROOF, report, HEAD, HEAD, "/nowhere"))
        for name, bad in (("another assignment", dict(report, assignment=dict(PROOF, check="x"))),
                          ("no command", dict(report, command=" ")),
                          ("an empty reason", dict(report, unavailable=" "))):
            with self.subTest(name), self.assertRaises(Refused):
                verify_proof(PROOF, bad, HEAD, HEAD, "/nowhere")


class ParkTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.state = self.store.state
        self.task = delivered(self.state)
        self.lead = with_lead(self.state)
        self.binding = dict(slug="o/r", root=".")
        self.post, self.ask = Mock(), Mock(return_value="q" * 64)

    def advance(self):
        result = owner_stop.advance({}, self.store, self.binding, self.store.read()[1], lambda: True, post=self.post,
                                    ask=self.ask, clock=lambda: 100)
        self.state, self.task, self.lead = self.store.state, self.store.state["tasks"]["31"], self.store.state["actions"]["lead"]
        return result

    def exhaust(self, stage="conformance"):
        for _ in range(5):
            last = turn(self.state, stage, "revision-required")
        return last

    def test_a_task_already_stranded_by_a_referral_is_carried_forward_on_the_first_pass_with_its_lead_kept(self):
        action = referred_correction(self.state)
        action.update(status="settled", disposition="referred-to-owner", settledAt=9)
        self.task.update(stage="owner-decision", active=None)
        self.state["reviewAssignments"] = {action["id"]: dict(issue=31)}
        self.assertTrue(self.advance())
        self.assertEqual((self.task["stage"], self.lead["status"]), ("conformance", "acknowledged"))
        self.assertEqual(self.task["unverifiedChecks"][0]["receipt"], action["id"])
        self.assertNotIn("ownerDecision", self.task)
        self.assertEqual(self.state["reviewAssignments"], {})
        self.assertFalse(self.advance())
        self.post.assert_not_called()
        self.ask.assert_not_called()

    def test_a_spent_stage_parks_the_task_releases_its_team_and_asks_nobody(self):
        last = self.exhaust()
        self.assertEqual(self.task["stage"], "owner-decision")
        self.state["reviewAssignments"] = {last["id"]: dict(issue=31)}
        self.assertTrue(self.advance())
        own = self.task["ownerDecision"]
        self.assertEqual({k: own[k] for k in ("stage", "resume", "asked", "stopped", "governor", "ask")},
                         dict(stage="conformance", resume="conformance", asked=last["id"],
                              stopped="the conformance turn budget is used up", governor="stop", ask=False))
        self.assertIn("the Governor decides how it goes on", own["reason"])
        self.assertEqual((self.lead["status"], self.lead["disposition"]), ("settled", "owner-decision"))
        self.assertEqual(self.state["reviewAssignments"], {})
        self.task["slotEpoch"] = 1
        self.assertEqual(seated(self.state), set())
        self.assertFalse(self.advance())
        self.assertEqual((self.post.call_count, self.ask.call_count), (0, 0))
        self.assertTrue(question_is_stale(self.state, dict(issue=31), dict(action="owner-stop/" + last["id"])))
        with self.subTest("no new team is admitted while the Task is parked"):
            channel = Mock(cfg=dict(machine="m"), enabled=lambda: True)
            self.task["scope_evidence"] = "s"
            with self.assertRaisesRegex(Refused, "waits for its owner"):
                admit(channel, self.state)

    def test_a_stop_the_governor_could_not_move_is_told_once_as_a_defect_and_a_failed_notice_is_tried_again(self):
        from kit.runtime import stop_rulings
        last = self.exhaust()
        self.task["governorRulings"] = [dict(stage="stop", case=f"stop/task/{last['id']}/{n}", at=n, choice=stop_rulings.RESUME_TURNS)
                                        for n in range(stop_rulings.RULINGS)]
        self.advance()
        self.assertTrue(self.task["ownerDecision"]["defect"])
        self.post.side_effect = Refused("the Task's comments could not be read")
        with patch("builtins.print"):
            self.assertFalse(self.advance())
            self.post.side_effect = None
            self.assertTrue(self.advance())
            self.assertFalse(self.advance())
        self.assertIn("no answer is needed", self.post.call_args.args[2])
        self.ask.assert_not_called()

    def test_the_alert_is_one_line_names_real_routes_and_ends_when_the_task_moves(self):
        last = self.exhaust()
        own = self.task["ownerDecision"] = describe(self.state, 31, self.task, last, 1)
        case = packet(self.state, 31, self.task, own)
        self.assertEqual((case["action"], case["options"], case["category"]),
                         ("owner-stop/" + last["id"], [RESUME], "implementation"))
        rec = dict(issue=31, details="d" * 64)
        details = dict(case, reason="Task #31 is parked: " + own["reason"])
        title, text = question_text(rec, details, None)
        self.assertEqual(title, "Task #31 is parked and waits for you")
        self.assertNotIn("written criteria", text)
        self.assertNotIn("\n", title + text)
        self.assertIn("Task #31 is parked: the conformance turn budget is used up", text)
        self.assertFalse(question_is_stale(self.state, rec, details))
        self.assertTrue(question_is_stale(self.state, rec, dict(details, action="owner-stop/" + "0" * 64)))
        self.task["stage"] = "conformance"
        self.assertTrue(question_is_stale(self.state, rec, details))

    def test_the_owners_answer_resumes_the_task_with_five_more_turns_and_a_new_team(self):
        last = self.exhaust()
        self.advance()
        details = packet(self.state, 31, self.task, self.task["ownerDecision"])
        with self.subTest("keeping it parked is no answer the process offers"):
            rec = dict(issue=31)
            apply_answer(self.state, rec, "k", details, HOLD)
            self.assertNotIn("applied", rec)
            self.assertEqual(self.task["stage"], "owner-decision")
        rec = dict(issue=31)
        apply_answer(self.state, rec, "k", details, RESUME)
        self.assertTrue(rec["applied"])
        self.assertNotIn("ownerDecision", self.task)
        self.assertEqual((self.task["stage"], self.task["ownerTurns"], self.task["ownerReopened"]),
                         ("conformance", dict(conformance=5), [last["id"]]))
        self.assertEqual(self.lead["disposition"], "interrupted")
        again = next_turn(self.state)
        self.assertEqual(again["ordinal"], 6)
        with self.subTest("an answer for a stop that is gone is ignored"):
            stale = dict(issue=31)
            apply_answer(self.state, stale, "k", details, RESUME)
            self.assertNotIn("applied", stale)

    def test_resume_reopens_a_referred_stage_and_leaves_unspent_stages_alone(self):
        self.task.pop("artifact")
        action = next_turn(self.state)
        acknowledge(self.state, action["id"], 1, "t1")
        finish_stage(self.state, 31, action["id"], 1, "referred-to-owner")
        with self.assertRaises(Refused):
            next_turn(self.state)
        self.task["ownerDecision"] = dict(stage="conformance", resume="conformance", receipt=action["id"])
        resume(self.state, 31, self.task)
        self.assertNotIn("ownerTurns", self.task)
        self.assertEqual(next_turn(self.state)["ordinal"], 2)
        with self.subTest("the added turns are spent like any others"):
            self.setUp()
            self.exhaust()
            self.task["ownerDecision"] = dict(stage="conformance", resume="conformance", receipt="x")
            resume(self.state, 31, self.task)
            self.assertEqual(self.exhaust()["disposition"], "exhausted")
            self.assertEqual(self.task["stage"], "owner-decision")
            with self.assertRaises(Refused):
                next_turn(self.state)

    def test_resume_gives_a_spent_security_review_the_turns_a_ruling_grants(self):
        # Task #366's shape: five security turns, the last exhausted, parked by the refusal of one more.
        keys = self.state["stages"].setdefault("31/security", [])
        for ordinal in range(1, 6):
            last = dict(id=f"s{ordinal}", issue=31, stage="security", ordinal=ordinal, status="settled", epoch=self.state["epoch"],
                        disposition="exhausted" if ordinal == 5 else "revision-required")
            self.state["actions"][last["id"]] = last
            keys.append(last["id"])
        self.task["ownerDecision"] = dict(stage="security", resume="verify-task-completion", receipt=last["id"])
        resume(self.state, 31, self.task)
        self.assertEqual(self.task["ownerTurns"], dict(security=5))

    def test_each_kind_of_stop_is_described_with_its_reason_resume_stage_and_whether_the_owner_is_asked(self):
        row = lambda stage, **fields: dict(dict(id="a" * 64, stage=stage, status="settled", disposition="exhausted"), **fields)
        cases = (
            ("a spent refinement resumes at plan", {}, row("refinement"), ("refinement", "plan", True, "refinement turn budget")),
            ("a reviewer that ended without a verdict", {}, row("qa", disposition="referred-to-owner", missingVerdict=dict(terminal="t9")),
             ("qa", "qa", True, "ended without a verdict")),
            ("a worker that referred without a change", {}, row("development", disposition="referred-to-owner"),
             ("development", "development", True, "referred it without delivering a change")),
            ("an interrupted developer", dict(interruptedWorker="a" * 64), row("development"),
             ("development", "development", True, "interrupted on its last turn")),
            ("a launch that failed on the last turn", dict(exhaustedLaunch="a" * 64), row("qa"),
             ("qa", "qa", True, "could not be launched")),
            ("a plan limit with no stopping turn", dict(approvedPlan=None), None, ("plan", "plan", True, "plan review used all its turns")),
            ("a delivery gate the process holds is the Governor's to rule on, and a resumption measures the gates again",
             dict(gateDecision=dict(digest="g" * 64, reason="stage limit")),
             row("qa"), ("completion", "verify-task-completion", True, "its delivery gate is held and the process has no route left: stage limit")),
            ("a hold the Governor already kept is not put to the Governor again",
             dict(gateDecision=dict(digest="g" * 64, reason="outside scope", held="The Governor kept the delivery hold: Hold it")),
             row("qa"), ("completion", "completion", False, "the Governor kept the delivery hold and nobody else is asked")),
            ("a hold the owner chose asks nothing more", dict(gateDecision=dict(digest="g" * 64, ownerAnswer="x")), row("qa"),
             ("completion", "completion", False, "you kept the delivery hold")),
        )
        for name, fields, last, (stage, back, ask, words) in cases:
            with self.subTest(name):
                own = describe(self.state, 31, dict(self.task, **fields), last, 5)
                self.assertEqual((own["stage"], own["resume"], own["ask"], own["at"]), (stage, back, ask, 5))
                self.assertIn(words, own["reason"])
                self.assertEqual("Answer the Alert" in notice(own), ask)

    def test_a_review_that_ended_without_a_verdict_runs_again_and_a_moved_task_recalls_its_team(self):
        action = next_turn(self.state)
        action.update(status="settled", disposition="referred-to-owner", missingVerdict=dict(terminal="t9"), settledAt=3,
                      inputHead=HEAD, plan="p" * 64)
        self.task.update(stage="owner-decision", active=None)
        forward_or_park(self.state, 31, self.task, 100)
        self.assertEqual((self.task["stage"], self.task["ownerReopened"], self.lead["status"]),
                         ("conformance", [action["id"]], "acknowledged"))
        self.assertEqual(review_again(self.state, "c1")["ordinal"], 2)
        with self.subTest("another route moved a parked Task on"):
            self.setUp()
            self.exhaust()
            self.advance()
            self.state["tasks"]["31"]["stage"] = "development"
            self.assertTrue(self.advance())
            self.assertNotIn("ownerDecision", self.task)
            self.assertEqual(self.lead["disposition"], "interrupted")

    def test_the_released_leads_own_terminal_is_closed_and_nothing_else(self):
        info = dict(address="t5", state="live")
        calls = []
        def run(argv, **_):
            calls.append(argv)
            return Mock(returncode=0, stdout="")
        lead = dict(self.lead, status="settled", disposition="owner-decision")
        cfg = dict(worktree="/wt")
        from unittest.mock import patch
        with patch("kit.runtime.herdr.launch_info", return_value=info):
            self.assertTrue(close_lead(cfg, self.state, lead, run=run))
        self.assertEqual(calls, [["hc", "kill", "t5"], ["hc", "rm", "t5"]])
        for name, found, expected in (("no terminal is open", None, True), ("another terminal carries the label", dict(info, address="t6"), False)):
            with self.subTest(name), patch("kit.runtime.herdr.launch_info", return_value=found):
                del calls[:]
                self.assertEqual(close_lead(cfg, self.state, lead, run=run), expected)
                self.assertEqual(calls, [])
        with self.subTest("an unreadable terminal is tried again"), patch("kit.runtime.herdr.launch_info", side_effect=Refused("x")):
            self.assertFalse(close_lead(cfg, self.state, lead, run=run))


if __name__ == "__main__":
    unittest.main()
