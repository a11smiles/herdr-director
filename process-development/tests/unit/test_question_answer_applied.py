"""An answered Question is assessed and applied by the process with no human step. The analyst is told how to return its
result, a session that stopped without returning one is ended and the assessment given once more, a Task held on an
answered Question never says it waits on the owner, and a Question left unapplied is named a fault."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kit.runtime import dispatch, foresee, monitor, question_hold, question_sweep
from kit.runtime.question_hold import await_answer, question_faults
from test_effects import MemoryStore
from test_question_alert_answered import held_state

ACTION = "a" * 64


class BriefTests(unittest.TestCase):
    def test_the_brief_names_the_executables_that_return_the_result(self):
        brief = question_sweep.EVIDENCE_BRIEF
        self.assertIn("/run/process-grant/process-worker ack", brief)
        self.assertIn("/run/process-grant/process-worker settle approved /tmp/assessment.json", brief)
        self.assertIn("Printing the JSON in your reply returns nothing", brief)


class SilentAnalystTests(unittest.TestCase):
    def setUp(self):
        from kit.runtime.worker_receipts import action_area
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cfg = dict(machine="m", project="r", worktree=temp.name, checkoutRoot=temp.name, witness=str(Path(temp.name) / "head"))
        self.store = MemoryStore()
        self.store.state.update(project="r", owner=dict(machine="m", terminal="director"), epoch=1)
        self.store.state["actions"][ACTION] = dict(id=ACTION, issue=456, stage="question-sweep", status="launched", epoch=1,
                                                   ordinal=1, cause="question/e1", terminal="t9", sendClaimedAt=1000, reservedAt=990)
        self.store.state["stages"]["456/question-sweep"] = [ACTION]
        self.area = action_area(self.cfg, ACTION)
        (self.area / "grant").mkdir(parents=True)
        (self.area / "outbox").mkdir()
        patcher = patch("kit.runtime.worker_receipts.release_worker_grant", lambda *a, **k: None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def end(self, info, now, memory=None, killed=None):
        killed = [] if killed is None else killed
        return monitor.end_silent_analyst(self.cfg, self.store, ACTION, lambda: True, {} if memory is None else memory,
                                          read=lambda *a: info, clock=lambda: now, run=lambda argv, **k: killed.append(argv[-1]))

    def test_an_idle_analyst_with_no_result_is_ended_and_the_assessment_is_given_once_more(self):
        idle = dict(state="live", address="t9", status=dict(state="done"), status_ms=2000_000)
        killed = []
        self.assertFalse(self.end(idle, 2100))                     # idle for 100 seconds: still within its time
        self.assertTrue(self.end(idle, 2400, killed=killed))
        row = self.store.state["actions"][ACTION]
        self.assertEqual((row["status"], row["disposition"], row["voided"], killed), ("settled", "interrupted", True, ["t9"]))
        self.assertTrue(question_sweep.lost_analyst(row))
        again = dispatch.reserve(self.store.state, 456, "question-sweep", "question/e1", 1)
        self.assertNotEqual(again["id"], ACTION)
        self.assertEqual(again["status"], "reserved")

    def test_a_result_in_the_signed_outbox_is_never_ended(self):
        (self.area / "outbox/settle.json").write_text("{}")
        idle = dict(state="live", address="t9", status=dict(state="done"), status_ms=1000_000)
        self.assertFalse(self.end(idle, 9000))
        self.assertEqual(self.store.state["actions"][ACTION]["status"], "launched")

    def test_a_working_analyst_is_left_and_a_finished_one_is_ended_on_the_second_look(self):
        busy = dict(state="live", address="t9", status=dict(state="working"), status_ms=1000_000)
        self.assertFalse(self.end(busy, 9000))
        memory = {}
        gone = dict(state="finished", address="t9", exit_code=0)
        self.assertFalse(self.end(gone, 5000, memory))
        self.assertTrue(self.end(gone, 5200, memory))

    def test_the_second_silent_session_is_a_named_fault_and_the_answer_is_never_dropped(self):
        for number in (1, 2):
            row = self.store.state["actions"].get(ACTION) if number == 1 else None
            if number == 2:
                row = self.store.state["actions"]["b" * 64] = dict(id="b" * 64, issue=456, stage="question-sweep", cause="question/e1",
                                                                   epoch=1, ordinal=2, status="settled")
                self.store.state["stages"]["456/question-sweep"].append(row["id"])
            row.update(status="settled", disposition="interrupted", idleClosed=dict(silentAnalyst=True))
        lost = [self.store.state["actions"][key] for key in self.store.state["stages"]["456/question-sweep"]]
        self.assertTrue(all(question_sweep.lost_analyst(row) for row in lost))
        self.assertEqual(question_sweep.SILENT_LIMIT, 2)


class WordingTests(unittest.TestCase):
    def test_a_task_held_on_an_answered_question_never_says_it_waits_on_the_owner(self):
        state, task = held_state()
        self.assertIn("waits for the answer to its Question", foresee.waiting(state, 1000)[0]["reason"])
        self.assertTrue(await_answer(state, {518}))
        row = foresee.waiting(state, 1000)[0]
        self.assertEqual(row["who"], "process")
        self.assertIn("Question #518", row["reason"])
        self.assertIn("is answered and is being applied by the process", row["reason"])
        self.assertNotIn("waits", row["reason"])
        self.assertNotIn("your answer", task["ownerDecision"]["reason"])
        self.assertTrue(await_answer(state, set()))
        self.assertIn("waits on your answer", task["ownerDecision"]["reason"])

    def test_a_hold_recorded_with_the_old_wording_is_corrected_on_the_next_pass(self):
        state, task = held_state()
        task["ownerDecision"].update(ask=False, answering=True)      # as the live record stands: answered, old reason
        self.assertIn("waits on your answer", task["ownerDecision"]["reason"])
        self.assertTrue(await_answer(state, {518}))
        self.assertIn("is being applied by the process", task["ownerDecision"]["reason"])
        self.assertFalse(await_answer(state, {518}))

    def test_a_task_held_after_its_question_was_already_answered_says_so_from_the_start(self):
        from test_question_hold import ASKED, asking
        state = asking()
        task = state["tasks"]["7"]
        task["active"] = None
        question_hold.hold(state, 7, task, ASKED, 9, quiet=True)
        self.assertEqual(foresee.waiting(state, 1000)[0]["who"], "process")
        self.assertIn("being applied by the process", task["ownerDecision"]["reason"])


class FaultTests(unittest.TestCase):
    def test_an_answer_left_unapplied_for_fifteen_minutes_is_named_every_ten_minutes(self):
        said, memory = [], {}
        stamp = "2026-12-20T20:00:00Z"
        base = 1797796800
        for minute in range(0, 40):
            question_faults({789: stamp}, memory, base + 60 * minute, out=said.append)
        self.assertEqual(said, ["Question fault: #789 answered 15 minutes ago and not applied",
                                "Question fault: #789 answered 25 minutes ago and not applied",
                                "Question fault: #789 answered 35 minutes ago and not applied"])

    def test_an_applied_question_is_not_a_fault(self):
        said = []
        state = dict(productQuestions=dict(q=dict(number=789, applied=True)))
        question_faults({789: "2026-12-20T20:00:00Z"}, {}, 1797796800 + 7200, state, out=said.append)
        self.assertEqual(said, [])


if __name__ == "__main__":
    unittest.main()
