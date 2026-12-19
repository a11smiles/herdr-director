"""Liveness under forced refusal: recorded stalls, every gate on the seated-Task path forced to refuse, nobody acting.

Each recorded state is run for 90 simulated minutes, a pass a minute, through the process's own sweeps with every
lead and worker idle and GitHub and the Governor unreachable. The seat must come free and the Task must end in a
place that has a name. `python3 liveness_world.py` prints the whole table.

KNOWN lists what the rehearsal finds wrong today. A row leaves it when the process is repaired; a new row is a
regression. Nothing here is repaired by the test."""
import unittest

from liveness_world import ISSUES, gates, matrix

CRASH = "lead request crashes (KeyError)"
BASE = "no gate forced (GitHub and Governor unreachable)"
# An error other than a refusal in the minute check of a lead (issue_team.service_lead) no longer skips the seat
# yield: the seat is judged all the same and the Task is held as a process defect. Nothing is known stuck.
STUCK = set()
# A hold on an existing pull request's dispatch is no longer lifted by the clock: it lifts when the gate that refused
# admits or the pull request's state changes, so no lead is seated to be refused the same dispatch. Nothing is known
# to cycle.
CYCLES = set()
KNOWN = {**{row: "stuck" for row in STUCK}, **{row: "cycles" for row in CYCLES}}
FREE_WITHIN = 30


class ForcedRefusals(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = {(fixture, gate): result for fixture, gate, result in matrix() if result is not None}

    def test_every_fixture_meets_every_gate(self):
        self.assertEqual({fixture for fixture, _ in self.rows}, set(ISSUES))
        for fixture in ISSUES:
            ran = {gate for name, gate in self.rows if name == fixture}
            self.assertTrue(set(gates()) - ran <= {"worker receipt refused 3 times"}, fixture)

    def test_no_sweep_crashes_and_no_seat_is_held_unowned(self):
        for row, result in self.rows.items():
            with self.subTest(row=row):
                self.assertEqual(result["failed"], {})
                self.assertEqual(result["unowned"], [])

    def test_the_seat_comes_free_and_the_task_ends_in_a_named_place(self):
        wrong = {row: result["verdict"] for row, result in self.rows.items() if result["verdict"] != "ends"}
        self.assertEqual(wrong, KNOWN)
        for row, result in self.rows.items():
            with self.subTest(row=row):
                if result["freed"] is not None:
                    self.assertLessEqual(result["freed"], FREE_WITHIN)
                if result["verdict"] == "ends" and result["end"][1].startswith("named hold"):
                    self.assertEqual(result["place"], "held")


class WholePass(unittest.TestCase):
    def test_the_broker_pass_and_the_minute_selection_run_whole_in_the_rehearsal(self):
        import tempfile
        from liveness_world import World
        with tempfile.TemporaryDirectory() as root:
            world = World("adopted-failed-check.json", root)
            with world.installed():
                names = [name for name, _ in world.sweeps()]
                failed = [world.step(60) for _ in range(5)]
                _, state = world.store.read()
        self.assertIn("delivery watch", names)
        self.assertIn("selection", names)
        self.assertEqual(failed, [[]] * 5, "no part of the pass raises")
        # The selection ran each minute to its answer; the rehearsal's project has no tracker to select from.
        cycle = state["directorBootstrap"]
        self.assertGreaterEqual(cycle["cycle"], 5)
        self.assertEqual(cycle["action"]["next"], "no-eligible-task")
        self.assertIn("Docker does not answer", world.heard.getvalue())


class FileQueue(unittest.TestCase):
    def test_two_queued_dispatches_never_wait_on_each_other(self):
        import tempfile
        from unittest.mock import patch
        from kit.runtime import admission
        from liveness_world import file_deadlocks, two_waiters
        with tempfile.TemporaryDirectory() as root:
            binding, state = dict(root=root, project={}), two_waiters()
            self.assertEqual(file_deadlocks(state, binding), [])
            # Without the rule that an idle claim behind an older waiter does not block it, this state is the deadlock.
            with patch.object(admission, "behind", return_value=False):
                self.assertEqual(file_deadlocks(state, binding), [(361, 433)])


if __name__ == "__main__":
    unittest.main()
