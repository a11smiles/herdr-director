"""A report that the owner's answer needs work outside the Task is kept once, and stops the Task at once."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kit.runtime import incidental, question_hold
from test_answer_scope import answered
from test_question_hold import BINDING, Store, seated


def finding(source="c1", status="awaiting-architect", **more):
    return dict(issue=7, source=source, status=status, digest=source * 8, answerScope=True, **more)


class ScopeHoldTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = dict(machine="m", project="r", witness=str(Path(self.tmp.name) / "w.json"), worktree=self.tmp.name)

    def report(self, store, action, text):
        raw = json.dumps(dict(title="Answer scope: sign-in returns the user", observed=text, outcome="The verify response carries the user.")).encode()
        digest = hashlib.sha256(raw).hexdigest()
        live = store.state["actions"][action]
        sent = dict(schema=1, operation="incidental", project=store.state["project"], epoch=1, issue=7, stage=live["stage"],
                    cause=action, target=digest, expires=5)
        area = Path(self.tmp.name)
        with patch.object(incidental, "signed_report", return_value=(sent, digest, raw)):
            incidental.retain_worker_report(self.cfg, store, area, action, area / "incidental-x.json")

    def test_the_same_gap_reported_again_attaches_to_the_first_report_and_workers_are_told(self):
        state = answered()
        state["actions"]["q1"] = dict(id="q1", issue=7, stage="qa", ordinal=1, status="acknowledged", epoch=1)
        self.assertEqual(question_hold.scope_note(state, 7), question_hold.SCOPE_REPORT)
        store = Store(state)
        self.report(store, "c1", "The API returns no user.")
        self.report(store, "q1", "Sign-in verify has no user field.")
        self.report(store, "q1", "Sign-in verify has no user field.")
        (identity, row), = store.state["incidentalFindings"].items()
        self.assertEqual((row["sources"], len(row["reports"]), row["questions"], row["status"]), (["c1", "q1"], 1, [518], "awaiting-architect"))
        self.assertEqual((question_hold.scope_pending(store.state, 7), question_hold.scope_reported(store.state, 7)), (identity, identity))
        note = question_hold.scope_note(store.state, 7)
        self.assertIn("already reported. Its Task is being filed. Do not report it again", note)
        row.update(status="filed", blocking=[40], number=40)
        self.assertIn("was reported before and filed as Task #40. Report only work", question_hold.scope_note(store.state, 7))
        held = json.loads(json.dumps(store.state))
        held["tasks"]["7"].update(stage="owner-decision", ownerDecision=dict(waitsOnTasks=[40]))
        self.assertIn("It is filed as Task #40, which blocks this Task", question_hold.scope_note(held, 7))
        # only after that blocker was delivered and the Task resumed is another gap taken as a new report
        self.assertIsNone(question_hold.scope_reported(store.state, 7))
        self.report(store, "q1", "The contract lacks the role.")
        self.assertEqual(len(store.state["incidentalFindings"]), 2)
        row.update(blocking=None, number=None, notFiled="already covered")
        self.assertIn("needs no Task of its own", question_hold.scope_note(dict(store.state, incidentalFindings={identity: row}), 7))

    def test_the_first_report_stops_the_task_frees_its_slot_and_the_filed_blocker_takes_the_hold_over(self):
        state = answered()
        task = state["tasks"]["7"]
        task.update(stage="development", slotEpoch=1)
        state["incidentalFindings"] = {"f": finding(questions=[518])}
        task["active"] = "c1"
        self.assertFalse(question_hold.hold_on_tasks(state, 7, task, [], 50))
        task["active"] = None
        self.assertIn(7, seated(state))
        self.assertTrue(question_hold.hold_on_tasks(state, 7, task, [], 50))
        own = task["ownerDecision"]
        self.assertEqual((task["stage"], own["resume"], own["ask"], own["waitsOnFiling"], own["waitsOnTasks"], question_hold.blocked(task)),
                         ("owner-decision", "development", False, "f", [], True))
        self.assertIn("waits on the Task being filed for the owner's answer to #518", own["reason"])
        self.assertEqual((state["actions"]["lead"]["disposition"], seated(state)), ("owner-decision", set()))
        self.assertFalse(question_hold.hold_on_tasks(state, 7, task, [], 60))
        store = Store(state)
        with patch.object(question_hold, "edit") as edit:
            question_hold.block_on(store, store.state, lambda: True, BINDING, "f", 7, [40])
        edit.assert_called_once()
        task = store.state["tasks"]["7"]
        self.assertEqual((task["ownerDecision"]["waitsOnTasks"], "waitsOnFiling" in task["ownerDecision"], task["answerBlockers"]), ([40], False, [40]))
        self.assertIn("Task #40 blocks it", task["ownerDecision"]["reason"])
        self.assertFalse(question_hold.hold_on_tasks(store.state, 7, task, [40], 70))
        self.assertTrue(question_hold.hold_on_tasks(store.state, 7, task, [], 80))
        self.assertEqual((task["stage"], task["slotWait"], "ownerDecision" in task), ("development", 80, False))

    def test_repeated_open_reports_collapse_into_the_first_and_a_report_in_filing_is_kept(self):
        state = answered()
        state["incidentalFindings"] = {"a": finding("c1"), "b": finding("d1"), "c": finding("q1", sources=["q1", "q2"]),
                                       "debt": dict(issue=7, source="d1", status="awaiting-architect", digest="9" * 8)}
        self.assertTrue(question_hold.collapse(state))
        rows = state["incidentalFindings"]
        self.assertEqual((rows["a"]["status"], rows["a"]["sources"], rows["a"]["reports"], rows["a"]["questions"]),
                         ("awaiting-architect", ["c1", "d1", "q1", "q2"], ["d1" * 8, "q1" * 8], [518]))
        self.assertEqual([(rows[k]["status"], rows[k]["mergedInto"]) for k in "bc"], [("filed", "a")] * 2)
        self.assertEqual((rows["debt"]["status"], question_hold.scope_pending(state, 7), question_hold.collapse(state)), ("awaiting-architect", "a", False))
        busy = answered()
        busy["incidentalFindings"] = {"a": finding("c1"), "b": finding("d1")}
        busy["actions"]["file"] = dict(id="file", issue=7, stage="backlog-filing", status="launched", cause="b")
        question_hold.collapse(busy)
        self.assertEqual([(k, row["status"]) for k, row in busy["incidentalFindings"].items()], [("a", "filed"), ("b", "awaiting-architect")])


if __name__ == "__main__":
    unittest.main()
