"""A report that the owner's answer needs work outside the Task is kept once, and stops the Task at once."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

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

    def test_every_task_the_answer_needs_is_filed_in_order_and_the_task_waits_on_all_of_them(self):
        from kit.runtime.plans import save_bytes
        from kit.runtime.authority import canonical
        body = lambda text: f"### Outcome\n\n{text}\n\n### Acceptance criteria\n\n- [ ] 1. {text}\n"
        spec = dict(finding="f", milestone="MVP", labels=["web"], tasks=[
            dict(title="Verify returns the user", body=body("api"), labels=["api"]), dict(title="Share the user", body=body("ctx"), after=[1]),
            dict(title="Keep the user in the session", body=body("web"), after=[1, 2])])
        state = answered()
        task = state["tasks"]["7"]
        task.update(stage="development")
        archive = Path(self.cfg["witness"]).with_suffix(".incidental-evidence")
        state["incidentalFindings"] = {"f": finding(questions=[518], status="ready-to-file", assessment=save_bytes(archive, canonical(spec)))}
        question_hold.hold_on_tasks(state, 7, task, [], 50)
        store, link = Store(state), Mock()
        write = Mock(side_effect=[900, RuntimeError("tracker down")])
        filing = lambda **more: question_hold.file_scope(self.cfg, store, BINDING, "f", lambda: True, read=lambda args: dict(number=3),
                                                         child=lambda binding, parent, text: None, link=link, **more)
        with patch("kit.runtime.pull_review.review_checkout") as checkout:
            checkout.return_value.__enter__.return_value = dict(root=self.tmp.name)
            with self.assertRaises(RuntimeError):
                filing(write=write)
            # the filing continues after the Task already written; each later Task is blocked by the earlier ones it names
            self.assertEqual((store.state["incidentalFindings"]["f"]["numbers"], store.state["incidentalFindings"]["f"]["status"]), ([900], "ready-to-file"))
            write = Mock(side_effect=[901, 902])
            self.assertEqual(filing(write=write), [900, 901, 902])
        self.assertEqual([(c.args[2]["labels"], c.args[5].get("blockers")) for c in write.call_args_list], [(["web"], [900]), (["web"], [900, 901])])
        self.assertEqual([c.args[1:] for c in link.call_args_list], [("blocked-by", 7, 900), ("blocked-by", 7, 901), ("blocked-by", 7, 902)])
        live = store.state
        own = live["tasks"]["7"]["ownerDecision"]
        self.assertEqual((own["waitsOnTasks"], live["tasks"]["7"]["answerBlockers"], live["incidentalFindings"]["f"]["blocking"], question_hold.task_blockers(live)),
                         ([900, 901, 902], [900, 901, 902], [900, 901, 902], [900, 901, 902]))
        for title, same in (("Share the user", True), ("Share the users", False)):
            self.assertEqual(question_hold.answer_task(self.cfg, live, 3, dict(title=title, body=body("ctx"))), same)
        # the Task stays held while any of them is open and resumes when the last is delivered
        self.assertTrue(question_hold.hold_on_tasks(live, 7, live["tasks"]["7"], [902], 60))
        self.assertEqual(live["tasks"]["7"]["ownerDecision"]["waitsOnTasks"], [902])
        self.assertTrue(question_hold.hold_on_tasks(live, 7, live["tasks"]["7"], [], 70))
        self.assertEqual(live["tasks"]["7"]["stage"], "development")

    def test_a_one_task_decision_over_several_reports_is_withdrawn_once_for_a_new_session(self):
        state = answered()
        state["incidentalFindings"] = {"f": finding(status="ready-to-file", assessment="a" * 64, reports=["r1"], questions=[518])}
        state["actions"]["old"] = dict(id="old", issue=7, stage="backlog-filing", status="settled", disposition="approved", cause="f")
        self.assertTrue(question_hold.collapse(state))
        row = state["incidentalFindings"]["f"]
        self.assertEqual((row["status"], row["resession"], "assessment" in row), ("awaiting-architect", ["old"], False))
        # the finding gets a new session although its earlier one settled approved
        from kit.runtime.dispatch import reserve
        state["stages"]["7/backlog-filing"] = ["old"]
        again = reserve(state, 7, "backlog-filing", "f", 1)
        self.assertEqual((again["id"] != "old", again["status"], again["cause"]), (True, "reserved", "f"))
        row.update(status="ready-to-file", assessment="b" * 64)
        self.assertFalse(question_hold.collapse(state))


if __name__ == "__main__":
    unittest.main()
