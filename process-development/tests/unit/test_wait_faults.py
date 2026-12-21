"""A wait that outlives its bound is said by the process, once and again every half hour, and its clearing once. The
check only reads: it recovers nothing and writes nothing to the journal."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import foresee, wait_faults

MIN = 60


def row(issue=123, place="parked", who="process", stage="publish-task-pr", reason="the process publishes", since=0):
    return dict(issue=issue, stage=stage, place=place, who=who, reason=reason, since=since)


class World:
    """One broker's check with a fake journal, a fake clock and the lines it said."""

    def __init__(self, folder, rows, tasks=None, cap=3):
        self.rows, self.now, self.lines = rows, 0, []
        self.state = dict(project="o/r", owner=dict(machine="m"), tasks=tasks or {})
        self.store = Mock()
        self.store.read.return_value = ("tip", self.state)
        self.cfg = dict(machine="m", witness=str(Path(folder) / "journal.json"))
        self.cap = cap

    def check(self):
        service = wait_faults.WaitFaults(self.cfg, self.store, lambda: True, wall=lambda: self.now, cap=lambda: self.cap, out=self.lines.append, act=False)
        return service


class WaitFaultTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)

    def world(self, rows, **kw):
        return World(tempfile.mkdtemp(dir=self.folder.name), rows, **kw)

    def at(self, world, service, minutes):
        world.now = minutes * MIN
        return self.run_again(world, service)

    def run_again(self, world, service):
        before = len(world.lines)
        with patch.object(foresee, "waiting", side_effect=lambda state, now: list(world.rows)):
            service.run()
        return world.lines[before:]

    def test_each_bound_fires_once_and_again_every_half_hour(self):
        kinds = [
            ("queued", 10, row(place="queued", reason="position 1 of 1 in the slot queue"), {}),
            ("process", 30, row(), {}),
            ("repair", 30, row(place="held", reason="the Governor held it for process repair"), {}),
            ("hosted", 45, row(place="held", reason="the train's hosted checks are still running"), {}),
            ("owner", 5, row(who="owner", place="parked", reason="waits for the owner: x"), {}),
            ("answered", 15, row(reason="its Question #456 is answered and is being applied by the process"), {}),
            ("unknown", 60, row(place="resting", stage="plan", reason="yielded its seat"), {}),
        ]
        for name, bound, found, task in kinds:
            with self.subTest(name):
                world = self.world([found], tasks={"123": task})
                service = world.check()
                self.assertEqual(self.at(world, service, bound - 1), [])
                said = self.at(world, service, bound)
                self.assertEqual(len(said), 1)
                self.assertRegex(said[0], r"^Wait fault: Task #123 \w+ at \S+ for %d min, past its %d-min bound: " % (bound, bound))
                self.assertEqual(self.at(world, service, bound + 29), [])
                self.assertEqual(len(self.at(world, service, bound + 30)), 1)

    def test_a_cleared_fault_is_said_once_and_a_restart_does_not_say_it_again(self):
        world = self.world([row()], tasks={"123": {}})
        service = world.check()
        self.assertEqual(len(self.at(world, service, 31)), 1)
        restarted = world.check()
        self.assertEqual(self.at(world, restarted, 32), [])
        world.rows = []
        cleared = self.at(world, restarted, 33)
        self.assertEqual(len(cleared), 1)
        self.assertTrue(cleared[0].startswith("Wait fault cleared: Task #123 parked at publish-task-pr for 31 min"))
        self.assertEqual(self.at(world, restarted, 34), [])
        self.assertEqual(json.loads(Path(world.cfg["witness"]).with_suffix(".wait-faults.json").read_text())["said"], {})

    def test_waits_that_are_legitimate_never_fire(self):
        owned = {"123": dict(ownerDecision=dict(question="alert")), "456": {}, "789": {}}
        found = [row(issue=789, who="Task #456", reason="waits for Task #456"), row(issue=456, who="Question #789", reason="waits"),
                 row(issue=123, who="owner", reason="waits for the owner"), row(issue=1, place="queued", reason="position 1 of 4")]
        found += [row(issue=n, who="lead", place="seated") for n in (2, 3, 4)]
        world = self.world(found, tasks=owned)
        service = world.check()
        self.assertEqual(self.at(world, service, 600), [])
        self.assertEqual(wait_faults.faults(world.state, world.rows, 600 * MIN, 3), [])

    def test_a_stop_ruled_on_three_times_is_said_at_once(self):
        rulings = [dict(stage="stop", case="stop/task/abc/%d" % n) for n in range(3)]
        rulings.append(dict(stage="stop", case="stop/task/abc/3", outage=True))
        world = self.world([row(who="process", since=None)], tasks={"123": dict(governorRulings=rulings, ownerDecision=dict(asked="abc", governor="stop"))})
        service = world.check()
        self.assertEqual(self.at(world, service, 1), ["Wait fault: Task #123 has been ruled on 3 times for the same stop"])
        self.assertEqual(self.at(world, service, 2), [])
        world.state["tasks"]["123"]["ownerDecision"]["asked"] = "def"
        self.assertEqual(self.at(world, service, 3), ["Wait fault cleared: Task #123 has been ruled on 3 times for the same stop"])
        self.assertEqual(wait_faults.ruled_counts(world.state["tasks"]["123"]), {"stop/task/abc": 3})

    def test_a_question_answered_or_closed_is_a_fault_after_fifteen_minutes(self):
        state = dict(tasks={"123": dict(ownerDecision=dict(waitsOn=[456]))}, productQuestions={"k": dict(number=456, status="answered")})
        found = row(who="Question #456", reason="it waits on your answer")
        self.assertEqual([f["kind"] for f in wait_faults.faults(state, [found], 15 * MIN)], ["answer-unapplied"])
        self.assertEqual(wait_faults.faults(state, [found], 14 * MIN), [])
        state["productQuestions"]["k"]["status"] = "filed"
        self.assertEqual(wait_faults.faults(state, [found], 90 * MIN), [])

    def test_a_row_with_no_since_is_aged_from_when_it_was_first_seen(self):
        world = self.world([row(since=None)], tasks={"123": {}})
        service = world.check()
        self.assertEqual(self.at(world, service, 0), [])
        self.assertEqual(self.at(world, service, 29), [])
        self.assertEqual(len(self.at(world, service, 30)), 1)

    def test_a_failed_check_is_contained_and_said_once(self):
        world = self.world([row()], tasks={"123": {}})
        world.store.read.side_effect = RuntimeError("journal unreadable")
        service = world.check()
        said = self.at(world, service, 40)
        self.assertEqual(len(said), 1)
        self.assertRegex(said[0], r"^Wait fault check failed: RuntimeError at \S+ in \S+ journal unreadable$")
        self.assertEqual(self.at(world, service, 41), [])

    def test_the_check_writes_nothing_to_the_journal(self):
        world = self.world([row()], tasks={"123": {}})
        service = world.check()
        self.at(world, service, 40)
        self.assertEqual(len(world.lines), 1)
        for name in ("append", "write", "update", "commit"):
            getattr(world.store, name).assert_not_called()
        self.assertEqual([c[0] for c in world.store.method_calls], ["read"] * len(world.store.method_calls))

    def test_the_under_work_reading_adds_the_faults_and_leaves_the_rows(self):
        state = dict(project="o/r", epoch=1, tasks={"123": {}})
        rows = [row()]
        with patch.object(foresee, "waiting", return_value=rows):
            found = foresee.under_work(foresee.Copy(state), now=45 * MIN)
        self.assertEqual((found["rows"], [f["issue"] for f in found["waitFaults"]]), (rows, [123]))
        self.assertEqual(found["waitFaults"][0]["bound"], 30)
        self.assertNotIn("text", found["waitFaults"][0])
        with patch.object(foresee, "waiting", return_value=rows), patch.object(wait_faults, "faults", side_effect=ValueError):
            self.assertEqual(foresee.under_work(foresee.Copy(state), now=45 * MIN)["waitFaults"], [])


if __name__ == "__main__":
    unittest.main()
