"""A turn left behind with a yielded seat holds no seat, and the Tasks that wait for one stand in one line: the
earliest iteration first, then whoever has been without a seat longest."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import director, places, scope_intake
from kit.runtime.broker import CapacityFull
from kit.runtime.director_channel import DirectorChannel


def stranded():
    """Task #341 gave up its seat with its developer's refused handoff still out: its lead is stood down, the
    worker's terminal is closed. Tasks #361 and #434 are seated; the project has three seats."""
    lead = lambda key, issue, terminal, **more: dict(dict(id=key, issue=issue, stage="issue-team", epoch=11, status="acknowledged",
                                                          terminal=terminal), **more)
    actions = dict(
        old=lead("old", 341, "t562", status="settled", disposition="interrupted", seatYield=dict(step="s", at=900)),
        dev=dict(id="dev", issue=341, stage="development", epoch=11, status="acknowledged", terminal="t56h", reservedAt=100,
                 receiptRefusal=dict(count=3, reason="a plan scope decision")),
        a=lead("a", 361, "t569"), b=lead("b", 434, "t56w"))
    return dict(project="o/r", epoch=11, owner=dict(machine="m", terminal="t0"), landedTasks={}, actions=actions,
                issueTeams={"341": "old", "361": "a", "434": "b"}, migrationInventory={},
                tasks={"341": dict(stage="development", active="dev", slotEpoch=11, scope_evidence="e", slotWait=900, slotYielded=900,
                                   seatYields=[dict(kind="owed", at=900, mark="m", step="s")]),
                       "361": dict(stage="qa", active=None, slotEpoch=11, scope_evidence="e"),
                       "434": dict(stage="plan", active=None, slotEpoch=11, scope_evidence="e")})


def route(issue, pr):
    return dict(issue=issue, next="verify-existing-pr", pulls=[dict(pr=pr, head="h")])


def line():
    """Tasks that wait for a seat: #9 yielded at 50 after asking for files at 10, #40 has waited since 30, #41 was
    resumed at 60, #50 waits since 5 in a later iteration; existing PR #70 has had no turn since 20 and #71 since 40."""
    state = dict(project="o/r", epoch=1, landedTasks={}, issueTeams={},
                 tasks={"9": dict(stage="development", slotWait=50, slotYielded=50, seatYields=[dict(kind="files", at=50, blockers=[])]),
                        "40": dict(stage="development", slotWait=30), "41": dict(stage="development", slotWait=60, slotResumed=True),
                        "50": dict(stage="development", slotWait=5, iterationStart="2026-12-15")},
                 fileWaits={"9": dict(since=10, files=["a.ts"], lead="gone", role="developer")},
                 migrationInventory={"70": dict(pr=7, head="h", next="resume-existing-pr"),
                                     "71": dict(pr=8, head="h", next="resume-existing-pr")},
                 repairQueue=dict(slot="s", routes=[route(71, 8), route(70, 7)]),
                 actions=dict(x=dict(id="x", issue=70, stage="qa", status="settled", epoch=1, settledAt=20, terminal="t1"),
                              y=dict(id="y", issue=71, stage="qa", status="settled", epoch=1, settledAt=40, terminal="t2")))
    for task in state["tasks"].values():
        task.setdefault("iterationStart", "2026-12-01")
    for entry in state["migrationInventory"].values():
        entry["iterationStart"] = "2026-12-01"
    state["tasks"]["9"]["seatYields"][0]["mark"] = "moved"      # its state changed since: it does not rest
    return state


def seats(state, live):
    return director.occupied_issues(state, live)


class LeftBehind(unittest.TestCase):
    def test_a_turn_left_out_by_a_task_that_waits_for_a_seat_holds_none(self):
        state, live = stranded(), {"t569", "t56w"}
        self.assertEqual(seats(state, live), {361, 434})
        # the Task takes the free seat itself, in its turn
        director.require_slot(state, seats(state, live), 3, 341)
        # a worker that still runs is a seat, and so is the turn of a Task that does not wait
        self.assertEqual(seats(state, live | {"t56h"}), {341, 361, 434})
        # and the Task never stands in the way of its own lead's return, while any other Task is refused
        director.require_slot(state, seats(state, live | {"t56h"}), 3, 341)
        state["tasks"]["342"] = dict(stage="development", slotWait=950)
        with self.assertRaises(CapacityFull):
            director.require_slot(state, seats(state, live | {"t56h"}), 3, 342)
        del state["tasks"]["342"]
        state["tasks"]["341"].pop("slotWait")
        self.assertEqual(seats(state, live), {341, 361, 434})

    def test_a_pass_stopped_by_a_turn_that_is_out_names_the_seats(self):
        state, said = stranded(), []
        state["tasks"]["340"] = dict(stage="development", active=None, slotEpoch=11, scope_evidence="e")
        done = SimpleNamespace(result=lambda: dict(action=dict(next="reconcile-existing-action", stage="qa", receipt="18435e1b", observed=True)))
        channel = SimpleNamespace(boot_future=done, store=SimpleNamespace(read=lambda: (None, state)),
                                  broker=SimpleNamespace(capacity=lambda: (3, {"t569", "t56w"})), boot_check_at=1)
        channel.full_seats = lambda state: DirectorChannel.full_seats(channel, state)
        channel.say_no_selection = said.append
        DirectorChannel.collect_bootstrap(channel)
        self.assertEqual(len(said), 1)
        self.assertEqual(said[0], "every team seat is taken (3): #340 at development, registered and waiting for its lead; "
                         "#361 at qa, its lead open in t569; #434 at plan, its lead open in t56w")


class OneLine(unittest.TestCase):
    def test_the_earliest_iteration_goes_first_then_the_longest_without_a_seat(self):
        state = line()
        # the existing pull requests of the repair queue stand in the same line by the end of their last turn
        self.assertEqual(director.seat_line(state), [41, 70, 40, 71, 9, 50])
        # one nobody has worked waits from when it was first measured, and with no record of that from now
        state["repairQueue"]["routes"].append(route(72, 9))
        state["migrationInventory"]["72"] = dict(pr=9, head="h", iterationStart="2026-12-01")
        self.assertEqual(director.seat_line(state)[-2:], [72, 50])
        state["migrationInventory"]["72"]["firstObservedAt"] = 1
        self.assertEqual(director.seat_line(state)[:3], [41, 72, 70])

    def test_a_queued_pull_request_waits_only_behind_those_before_it_in_the_line(self):
        state = line()
        queue = [41, 40, 9, 50]
        self.assertEqual(director.waits_ahead(state, 70, queue), [41])
        self.assertEqual(director.waits_ahead(state, 71, queue), [41, 40])
        self.assertEqual(director.waits_ahead(state, 99, queue), queue, "a new Task waits behind the whole queue")
        # two free seats: #70 is admitted behind #41, #71 is not, and neither is a new Task
        occupied = {1}
        director.require_slot(state, occupied, 3, 70)
        for issue in (71, 99):
            with self.assertRaises(CapacityFull):
                director.require_slot(state, occupied, 3, issue)

    def test_a_later_iteration_waits_for_one_selection_and_never_keeps_a_seat_empty(self):
        state = line()
        memories = (director.WORKING, director.BOARD, director.OFFERED, director.ASKED)
        self.addCleanup(lambda: [memory.clear() for memory in memories])
        # nothing is known of the board: nobody waits for a selection
        self.assertIsNone(director.earlier_first(state, 50, 1000))
        director.WORKING["o/r"] = "2026-12-01"
        self.assertIsNone(director.earlier_first(state, 40, 1000), "a Task of the earliest open iteration waits for nothing")
        self.assertIn("offered the free team slot first", director.earlier_first(state, 50, 1000))
        self.assertIn("offered the free team slot first", director.earlier_first(state, 50, 1060))
        director.OFFERED["o/r"] = 1090          # selection ran to its end after the seat came free
        self.assertIsNone(director.earlier_first(state, 50, 1100))
        # with no selection at all the seat is not kept empty
        director.OFFERED.clear(), director.ASKED.clear()
        self.assertIsNotNone(director.earlier_first(state, 50, 2000))
        self.assertIsNone(director.earlier_first(state, 50, 2000 + director.OFFER_WAIT))
        # a record that names no iteration is no earlier one
        state["tasks"]["50"].pop("iterationStart")
        director.ASKED.clear()
        self.assertIsNotNone(director.earlier_first(state, 50, 3000))
        # a new Task of the earlier iteration does not wait behind the later one, and one of the later iteration does
        state["tasks"] = {"50": dict(stage="development", slotWait=5, iterationStart="2026-12-15")}
        director.BOARD["o/r"] = {98: "2026-12-01", 99: "2026-12-15"}
        self.assertEqual([director.waits_ahead(state, issue, [50]) for issue in (98, 99, 97)], [[], [50], [50]])

    def test_the_board_read_gives_every_listed_record_its_iteration(self):
        from test_effects import MemoryStore
        self.addCleanup(lambda: [memory.clear() for memory in (director.WORKING, director.BOARD)])
        store = MemoryStore()
        store.state = dict(project="o/r", epoch=1, tasks={"7": dict(stage="qa"), "8": dict(stage="qa", iterationStart="x")},
                           migrationInventory={"9": dict(pr=1), "10": dict(pr=2), "11": dict(pr=3)})
        queue = dict(iteration="i1", starts=dict(i1="2026-12-01", i2="2026-12-15"), issues=[dict(issue=7, iteration="i1")],
                     existing=[dict(issue=9, iteration="i2"), dict(issue=8, iteration="i2")], others=[dict(issue=10, iteration=None)])
        self.assertTrue(scope_intake.stamp_iterations(store, 1, lambda: True, queue))
        found = {key: record.get("iterationStart") for field in ("tasks", "migrationInventory") for key, record in store.state[field].items()}
        self.assertEqual(found, {"7": "2026-12-01", "8": "x", "9": "2026-12-15", "10": "9999-12-31", "11": None})
        self.assertEqual((director.WORKING["o/r"], director.BOARD["o/r"][9]), ("2026-12-01", "2026-12-15"))
        self.assertFalse(scope_intake.stamp_iterations(store, 1, lambda: True, queue), "written once")
        self.assertFalse(scope_intake.stamp_iterations(store, 1, lambda: True, dict(iteration="i1", issues=[])))

    def test_a_measured_pull_request_keeps_its_wait_and_its_iteration(self):
        previous = dict(next="resume-existing-pr", pr=461, head="h", slotWait=70, slotResumed=True, observedAt=30)
        receipt = dict(next="resume-existing-pr", pr=461, head="h", observedAt=90)
        with patch("kit.runtime.review_repair.rejection_for_assignment", return_value=None), \
                patch("kit.runtime.plan_history.include_native"):
            scope_intake.carry_history(receipt, previous, dict(next="resume-existing-pr"), {}, {}, 451)
            self.assertEqual((receipt["slotWait"], receipt["slotResumed"], receipt["firstObservedAt"]), (70, True, 30))
            # a pull request that no longer resumes waits for no seat
            other = dict(next="verify-landed-task", observedAt=95)
            scope_intake.carry_history(other, receipt, dict(next="verify-landed-task"), {}, {}, 451)
            self.assertEqual((other.get("slotWait"), other["firstObservedAt"]), (None, 30))
        starts = dict(starts={"i1": "2026-12-01"})
        self.assertEqual(scope_intake.iteration_start(starts, dict(iteration="i1")), dict(iterationStart="2026-12-01"))
        self.assertEqual(scope_intake.iteration_start(starts, dict(iteration=None)), dict(iterationStart="9999-12-31"))
        self.assertEqual(scope_intake.iteration_start(dict(iteration="i1"), dict(iteration="i1")), {})


if __name__ == "__main__":
    unittest.main()
