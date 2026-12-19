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
DOCKER = "Docker down 10 minutes, back with no containers"
# An error other than a refusal in the minute check of a lead (issue_team.service_lead) skips the seat yield of
# that pass; while it repeats, the seat is never given up.
STUCK = {("adopted-failed-check.json", CRASH), ("adopted-scope-referral.json", CRASH),
         # The stored review report its repair reads is absent here: the same unguarded error, from the process's own files.
         ("adopted-scope-referral.json", BASE), ("adopted-scope-referral.json", "every settle refused"),
         ("adopted-scope-referral.json", DOCKER)}
# A hold on an existing pull request's dispatch is lifted after its retry interval without the gate being asked
# again (only the iteration gate is asked for a Task the process did not plan): its lead is seated for another
# fifteen idle minutes each round.
CYCLES = {(fixture, "dispatch " + name) for fixture in ("adopted-failed-check.json", "adopted-scope-referral.json")
          for name in ("LaunchHeld", "ReviewStopped", "CapacityFull")}
KNOWN = {**{row: "stuck" for row in STUCK}, **{row: "cycles" for row in CYCLES}}
FREE_WITHIN = 30
DOCKER_BACK = 12    # the ten minutes without Docker and the two passes that confirm a container is gone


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
                    self.assertLessEqual(result["freed"], FREE_WITHIN + (DOCKER_BACK if row[1] == DOCKER else 0))
                if result["verdict"] == "ends" and result["end"][1].startswith("named hold"):
                    self.assertEqual(result["place"], "held")

    def test_a_lead_whose_container_died_is_replaced_when_docker_answers_again(self):
        for fixture in ISSUES:
            with self.subTest(fixture=fixture):
                result = self.rows[(fixture, DOCKER)]
                if result["freed"] is not None and result["freed"] <= 10:
                    continue    # its seat was already free when Docker came back: no lead was left to replace
                ended = [line for line in result["heard"] if "container no longer exists" in line]
                self.assertTrue(ended and ended[0].startswith("Lead "), ended)


if __name__ == "__main__":
    unittest.main()
