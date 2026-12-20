"""A Task its owner closed on the tracker is finished in whatever state it is in, with one read for all of them."""
import unittest
from types import SimpleNamespace

from kit.runtime import alerts, owner_closed, owner_stop
from kit.runtime.dispatch_wait import note
from test_refused_handoff import Store, idle_team


def channel(state):
    return SimpleNamespace(store=Store(state), enabled=lambda: True, cfg=dict(worktree="/w"), broker=SimpleNamespace())


def swept(state, said, *, now=1000, closed=(432,), reads=None, closes=None, keep=False):
    if not keep:
        owner_closed.LAST.clear()
    def read(live, issues):
        (reads if reads is not None else []).append(list(issues))
        return [n for n in issues if n in closed]
    return owner_closed.sweep(channel(state), clock=lambda: now, out=said.append, closed=read,
                              close=lambda *a: (closes if closes is not None else []).append(a))


class OwnerClosedTests(unittest.TestCase):
    def test_a_task_parked_for_its_owner_with_an_open_alert_is_finished_and_its_alert_ends(self):
        state, said = idle_team(), []
        state["tasks"]["432"].update(stage="owner-decision", ownerDecision=dict(receipt="r1", ask=True), slotWait=5)
        rec = dict(issue=432)
        details = dict(action="owner-stop/r1")
        self.assertFalse(alerts.finished_by_owner(state, rec))
        self.assertEqual(swept(state, said), [(432, "finished")])
        task = state["tasks"]["432"]
        self.assertEqual((task["stage"], state["landedTasks"]["432"]["status"]), ("done", "closed-by-owner"))
        self.assertNotIn("ownerDecision", task)
        self.assertTrue(owner_stop.stale(state, rec, details))
        self.assertTrue(alerts.finished_by_owner(state, rec))
        self.assertEqual(len(said), 1)
        self.assertIn("finished by its owner", said[0])

    def test_a_task_seated_mid_development_loses_its_lead_workers_files_and_reports_its_open_pull_request(self):
        state, said, closes = idle_team(), [], []
        task = state["tasks"]["432"]
        task.update(stage="development", launchAdmission=dict(writeFiles=["a.py"]), publication=dict(pr=7))
        state["actions"]["w1"] = dict(id="w1", issue=432, stage="development", status="launched", epoch=state["epoch"])
        self.assertEqual(swept(state, said, closes=closes), [(432, "finished")])
        self.assertEqual((state["actions"]["lead"]["status"], state["actions"]["w1"]["status"], len(closes)), ("settled", "settled", 1))
        self.assertEqual(task["launchAdmission"]["writeFiles"], [])
        self.assertIn("pull request #7 is left open", said[0])

    def test_a_defect_hold_goes_and_one_batched_read_serves_every_unfinished_task_once_per_interval(self):
        state, said, reads = idle_team(), [], []
        note(state, 432, "review-stop", "stage has a recorded stop", 50)
        state["tasks"]["433"] = dict(stage="plan", active=None)
        state["tasks"]["434"] = dict(stage="complete", active=None)
        self.assertEqual(swept(state, said, closed=(), reads=reads), [])
        self.assertEqual(reads, [[432, 433]])
        self.assertEqual(swept(state, said, now=1000 + owner_closed.EVERY - 1, reads=reads, keep=True), [])
        self.assertEqual(len(reads), 1)
        self.assertEqual(swept(state, said, now=1000 + owner_closed.EVERY, reads=reads, keep=True), [(432, "finished")])
        self.assertNotIn("dispatchWait", state["tasks"]["432"])
        self.assertEqual(swept(state, said, now=9999, closed=(433,), reads=reads), [(433, "finished")])
        self.assertEqual(reads[-1], [433])


if __name__ == "__main__":
    unittest.main()
