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
        service = wait_faults.WaitFaults(self.cfg, self.store, lambda: True, wall=lambda: self.now, cap=lambda: self.cap, out=self.lines.append)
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
        with patch.object(foresee, "waiting", side_effect=lambda state, now, cap=None: list(world.rows)):
            service.run()
        return world.lines[before:]

    def test_each_bound_fires_once_and_again_every_half_hour(self):
        kinds = [
            ("process", 1, row(), {}),   # the owner's bound: no process-owned step waits over a minute unsaid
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
        self.assertEqual(len(self.at(world, service, 1)), 1)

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
        self.assertEqual((found["rows"] + found["ownerWait"], [f["issue"] for f in found["waitFaults"]]), (rows, [123]))
        self.assertEqual(found["waitFaults"][0]["bound"], 1)
        self.assertNotIn("text", found["waitFaults"][0])
        with patch.object(foresee, "waiting", return_value=rows), patch.object(wait_faults, "faults", side_effect=ValueError):
            self.assertEqual(foresee.under_work(foresee.Copy(state), now=45 * MIN)["waitFaults"], [])


T0 = 1_000_000


def queue_state(seats=0, later=False):
    """Task #451 queued for a seat with `seats` other Tasks seated (an acknowledged lead each)."""
    from kit.runtime.dispatch import new_state
    state = new_state("o/r")
    state["epoch"], state["owner"] = 3, dict(machine="m", terminal="t")
    for name in ("tasks", "actions", "issueTeams", "migrationInventory"):
        state.setdefault(name, {})
    state["tasks"]["451"] = dict(stage="qa", approvedPlan="p", slotEpoch=3, slotWait=T0 - 9000, criteria=[])
    if later:
        state["tasks"]["451"]["iterationStart"] = "2027-01-25"
    for number in range(1, seats + 1):
        lead = "%064x" % number
        state["tasks"][str(number)] = dict(stage="development", approvedPlan="p", slotEpoch=3, criteria=[])
        state["actions"][lead] = dict(id=lead, issue=number, stage="issue-team", status="acknowledged", epoch=3, terminal="t%d" % number)
        state["issueTeams"][str(number)] = lead
    return state


class QueuedFaultTests(unittest.TestCase):
    def passes(self, state, minutes, cap=3, free=None, change=None):
        free = {} if free is None else free
        said = []
        for minute in range(minutes + 1):
            now = T0 + minute * MIN
            if change:
                change(state, minute)
            rows = foresee.waiting(state, now, cap)
            said += [(minute, f["text"]) for f in wait_faults.faults(state, rows, now, cap, {}, free) if f["kind"] == "queued"]
        return said

    def test_a_queued_head_is_a_fault_only_after_a_seat_was_free_for_the_whole_bound(self):
        said = self.passes(queue_state(seats=2), 25)
        self.assertEqual([minute for minute, _ in said], list(range(10, 26)))
        self.assertIn("queued at qa for 10 min", said[0][1])

    def test_with_every_seat_taken_no_queued_row_is_a_fault_however_long_it_waits(self):
        self.assertEqual(self.passes(queue_state(seats=3), 300), [])

    def test_a_seat_taken_inside_the_bound_starts_the_clock_again_and_a_reserved_lead_counts_as_taken(self):
        def reserve(state, minute):
            lead = "%064x" % 2
            state["actions"][lead]["status"] = "reserved" if minute == 6 else "acknowledged"
            if minute == 6:
                state["tasks"].pop("2")
                state["tasks"]["2"] = dict(stage="development", approvedPlan="p", criteria=[])
        state = queue_state(seats=2)
        state["tasks"]["3"] = dict(stage="development", approvedPlan="p", criteria=[])
        lead = "%064x" % 3
        state["actions"][lead] = dict(id=lead, issue=3, stage="issue-team", status="reserved", epoch=3)
        state["issueTeams"]["3"] = lead
        self.assertEqual(self.passes(state, 40), [])
        def freed(state, minute):
            if minute == 0:
                state["actions"]["%064x" % 3]["status"] = "settled"
            if minute == 5:
                state["actions"]["%064x" % 3]["status"] = "reserved"
            if minute == 6:
                state["actions"]["%064x" % 3]["status"] = "settled"
        minutes = [minute for minute, _ in self.passes(state, 25, change=freed)]
        self.assertEqual(minutes[0], 16)

    def test_a_row_behind_the_head_of_the_queue_is_never_a_fault(self):
        state = queue_state(seats=2)
        state["tasks"]["452"] = dict(state["tasks"]["451"], slotWait=T0 - 100)
        said = self.passes(state, 25)
        self.assertEqual({text.split("#")[1].split()[0] for _, text in said}, {"451"})

    def test_the_view_says_why_a_queued_row_waits_and_since_when(self):
        rows = {row["issue"]: row for row in foresee.waiting(queue_state(seats=3), T0, 3)}
        self.assertEqual(rows[451]["reason"], "waits for a free seat (3 of 3 taken)")
        self.assertEqual(rows[451]["since"], T0 - 9000)
        state = queue_state(seats=3, later=True)
        state["boardOrder"] = dict(working="2026-12-14")
        self.assertEqual(foresee.waiting(state, T0, 3)[-1]["reason"], "waits behind current-iteration work (its iteration starts 2027-01-25)")

    def test_an_existing_pull_request_that_waits_has_its_wait_in_the_view(self):
        state = queue_state(seats=3)
        state["migrationInventory"]["480"] = dict(next="resume-existing-pr", pr=9, head="h" * 40, slotWait=T0 - 500)
        row = [found for found in foresee.waiting(state, T0, 3) if found["issue"] == 480][0]
        self.assertEqual(row["since"], T0 - 500)
        self.assertEqual(row["reason"], "waits for a free seat (3 of 3 taken)")


class DirtyDataTests(unittest.TestCase):
    MUTATIONS = {
        "slotWait str": lambda st: st["tasks"]["2"].update(slotWait="soon"),
        "ownerDecision str": lambda st: st["tasks"]["2"].update(ownerDecision="stopped"),
        "ownerDecision list": lambda st: st["tasks"]["2"].update(ownerDecision=["x"]),
        "own.at str": lambda st: st["tasks"]["2"].update(ownerDecision=dict(process=True, at="yesterday")),
        "waitsOnTasks strs": lambda st: st["tasks"]["2"].update(ownerDecision=dict(waitsOnTasks=["#601", "x"], at=T0 - 9000)),
        "seatYields str": lambda st: st["tasks"]["2"].update(seatYields="x"),
        "seatYields rows not dict": lambda st: st["tasks"]["2"].update(seatYields=[1, "a"]),
        "dispatchWait str": lambda st: st["tasks"]["2"].update(dispatchWait="held"),
        "issueTeams None": lambda st: st.update(issueTeams=None),
        "actions rows lose id": lambda st: [row.pop("id") for row in st["actions"].values()],
        "landedTasks None": lambda st: st.update(landedTasks=None),
        "migrationInventory entry str": lambda st: st["migrationInventory"].update({"413": "x"}),
        "publication str": lambda st: st["tasks"]["2"].update(publication="x"),
        "fileWaits garbage": lambda st: st.update(fileWaits={"2": "x"}),
    }

    def test_one_dirty_value_never_stops_the_others_from_being_read_and_checked(self):
        for name, mutate in self.MUTATIONS.items():
            with self.subTest(name):
                state = queue_state(seats=1)
                state["tasks"]["2"] = dict(stage="qa", approvedPlan="p", slotEpoch=3, slotWait=T0 - 7000, criteria=[])
                mutate(state)
                rows = foresee.waiting(state, T0, 3)
                self.assertIn(451, [found["issue"] for found in rows])
                wait_faults.faults(state, rows, T0 + 10 ** 5, 3, {}, {})

    def test_a_dirty_task_is_said_once_and_left_out(self):
        foresee.TOLD.clear()
        state = queue_state(seats=1)
        state["tasks"]["2"] = dict(stage="qa", slotWait="soon")
        lines = []
        with patch("sys.stderr") as err:
            foresee.waiting(state, T0, 3)
            foresee.waiting(state, T0, 3)
            lines = [call.args[0] for call in err.write.call_args_list if "Task #2" in call.args[0]]
        self.assertEqual(len(lines), 1)
        self.assertNotIn(2, [found["issue"] for found in foresee.waiting(state, T0, 3)])

    def test_a_row_that_cannot_be_checked_is_said_once_and_the_rest_are_checked(self):
        wait_faults.TOLD.clear()
        good = row(issue=1, since=0)
        bad = row(issue=2, since="x")
        found = wait_faults.faults(dict(tasks={"1": {}, "2": {}}), [bad, good], 10 ** 5, 3, {}, {})
        self.assertEqual([item["issue"] for item in found], [1])


if __name__ == "__main__":
    unittest.main()
