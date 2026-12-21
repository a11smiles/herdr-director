"""A turn left behind with a yielded seat holds no seat, and the Tasks that wait for one stand in one line: the
earliest iteration first, then whoever has been without a seat longest."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import director, places, scope_intake
from kit.runtime.broker import CapacityFull
from kit.runtime.director_channel import DirectorChannel
from kit.runtime.scope_intake import free_slots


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
        for memory in memories:
            memory.clear()      # what an earlier selection in this process noted is not this project's
        # nothing is known of the board: nobody waits for a selection
        self.assertIsNone(director.earlier_first(state, 50, 1000))
        director.WORKING["o/r"] = "2026-12-01"
        self.assertIsNone(director.earlier_first(state, 40, 1000), "a Task of the earliest open iteration waits for nothing")
        self.assertIn("offered the free team slot first", director.earlier_first(state, 50, 1000))
        self.assertIn("offered the free team slot first", director.earlier_first(state, 50, 1000 + director.OFFER_WAIT - 1))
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

    def test_a_later_blocker_of_an_unready_earlier_task_waits_for_the_earlier_tasks_that_can_start(self):
        self.addCleanup(lambda: [memory.clear() for memory in (director.WORKING, director.BOARD, director.OFFERED)])
        row = lambda issue, iteration: dict(issue=issue, status="Todo", iteration=iteration)
        queue = dict(iteration="MVP1", issues=[row(1, "MVP1"), row(2, "MVP1"), row(9, "S2")], existing=[], finished=[], others=[],
                     starts={"MVP1": "2026-12-01", "S2": "2026-12-15"}, titles={})
        state = dict(project="o/r", epoch=1, owner=dict(machine="m"), tasks={}, actions={}, migrationInventory={})
        store = SimpleNamespace(read=lambda: (0, state), append=lambda tip, new: None)
        for startable, taken in (({2, 9}, 2), ({9}, 9)):
            def consider(ctx, found):
                # Task 1 fails its readiness: Task 9 of the later iteration blocks it
                if found["issue"] in startable:
                    return dict(next="dispatch", issue=found["issue"])
                ctx.unready.append(found["issue"])
            with self.subTest(startable=startable), patch.object(scope_intake, "consider_row", consider), \
                    patch.object(scope_intake, "intake_start", return_value=None), patch("sys.stderr"):
                result = scope_intake.register_selected(dict(machine="m"), store, dict(slug="o/r"), queue, set(), 1, lambda: True,
                                                        blockers=lambda binding, issue: [9] if issue == 1 else [])
                self.assertEqual(result["issue"], taken)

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
        # a broker that has just started has read nothing: the journal tells it the earliest open iteration, so a
        # queued Task of a later iteration waits for the first selection there as well
        self.assertEqual(store.state["boardOrder"]["working"], "2026-12-01")
        for memory in (director.WORKING, director.BOARD, director.OFFERED, director.ASKED):
            memory.clear()
        self.addCleanup(director.ASKED.clear)
        store.state["tasks"]["8"].update(slotWait=5, iterationStart="2026-12-15")
        self.assertIn("offered the free team slot first", director.earlier_first(store.state, 8, 1000))
        self.assertIsNone(director.earlier_first(store.state, 7, 1000))
        # the order is written again only when the earliest open iteration changes
        self.assertTrue(scope_intake.stamp_iterations(store, 1, lambda: True, dict(queue, iteration="i2")))
        self.assertEqual(store.state["boardOrder"]["working"], "2026-12-15")
        self.assertFalse(scope_intake.stamp_iterations(store, 1, lambda: True, dict(iteration="i1", issues=[])))

    def test_a_waiter_without_a_seat_loses_its_turn_for_files_when_it_is_not_next_for_a_seat(self):
        from kit.runtime import admission
        wait = lambda lead, since: dict(lead=lead, role="developer", files=["a.ts"], since=since)
        yielded = lambda at, start: dict(stage="development", slotWait=at, slotYielded=at, iterationStart=start,
                                         seatYields=[dict(kind="files", at=at, mark="m")])
        state = dict(project="o/r", epoch=1, landedTasks={}, issueTeams={"7": "gone", "8": "gone8"}, migrationInventory={},
                     actions=dict(gone=dict(id="gone", issue=7, stage="issue-team", status="settled"),
                                  gone8=dict(id="gone8", issue=8, stage="issue-team", status="settled")),
                     tasks={"7": yielded(100, "2026-12-01"), "8": yielded(200, "2026-12-01")},
                     fileWaits={"7": wait("gone", 50), "8": wait("gone8", 150)})
        # both gave their seat up for a.ts, which is free: #7 asked first and is first for a seat, so #8 waits for it
        self.assertEqual((admission.files_free(state, 7, ["a.ts"], 500), admission.files_free(state, 8, ["a.ts"], 500)), (True, False))
        # #7 belongs to a later iteration: it is seated after #8, so #8 does not wait for it
        state["tasks"]["7"]["iterationStart"] = "2026-12-15"
        self.assertTrue(admission.files_free(state, 8, ["a.ts"], 500))
        # the process holds the dispatch of #7: it takes no seat, and its place holds nobody back meanwhile
        state["tasks"]["7"].update(iterationStart="2026-12-01", dispatchWait=dict(kind="LaunchHeld", reason="held", at="dispatch", since=90))
        from kit.runtime import dispatch_wait
        self.assertTrue(dispatch_wait.unseated(state, 7))
        self.assertTrue(admission.files_free(state, 8, ["a.ts"], 500))

    def test_a_task_between_two_leads_has_its_seat_and_is_no_task_without_a_place(self):
        state = stranded()
        state["tasks"]["341"].pop("slotWait")
        state["actions"]["dev"]["status"] = "settled"
        import time
        from liveness_world import place_of
        ended = int(time.time()) - 90
        state["actions"]["old"].update(settledAt=ended, kitReplaced=dict(kit="a", release="b", at=ended))
        state["actions"]["old"].pop("seatYield")
        self.assertEqual(place_of(state, 341)[:2], (
            "seated", "its lead ended 1 minute(s) ago and its replacement is being seated; its team is at development"))
        # a replacement that has not come within the bound is a Task without a place
        self.assertEqual((places.replacing(state, 341, ended + 90), places.replacing(state, 341, ended + places.REPLACE_WITHIN)), (90, None))
        state["actions"]["old"]["settledAt"] = ended - places.REPLACE_WITHIN
        self.assertEqual(place_of(state, 341)[:2], ("none", "tracked at development with no team seated in this epoch"))
        # a lead that gave its seat up is not being replaced
        state["actions"]["old"].update(settledAt=ended, seatYield=dict(step="s", at=ended))
        self.assertIsNone(places.replacing(state, 341, ended + 90))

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


class RefusedHead(unittest.TestCase):
    def setUp(self):
        self.addCleanup(director.HEADS_REFUSED.clear)

    def test_a_queued_task_whose_launch_was_refused_never_keeps_the_free_seat_from_the_row_behind_it(self):
        # Task #366 heads the queue and its launch is refused every pass; existing PR #451 of a later iteration waits behind it.
        state = dict(project="o/r", epoch=1, landedTasks={}, issueTeams={}, actions={},
                     tasks={"366": dict(stage="development", slotWait=100, iterationStart="2026-12-01")},
                     migrationInventory={"451": dict(pr=461, head="h", next="resume-existing-pr", slotWait=50, slotResumed=True,
                                                     iterationStart="2027-01-25")})
        line = lambda: director.seats_left_for_others(state, set(), 1)
        self.assertEqual(line(), ["#366 waits in the slot queue and is given the free seat first"])
        director.note_head_refused(state, 366)
        self.assertEqual(line(), ["#451 waits in the slot queue and is given the free seat first"])
        # the refused head keeps its place, and is counted again when it asks for the seat itself
        self.assertEqual(director.launchable_queue(state), [451])
        self.assertEqual(director.launchable_queue(state, 366), [366, 451])


class TrainFirst(unittest.TestCase):
    def setUp(self):
        self.addCleanup(director.HEADS_REFUSED.clear)

    """Task #345 owes the review comments of a draft train and heads the queue; one seat is free. A slot is kept for
    Task #769, which held Task #341 waits on, and Task #488 is another blocker."""
    def state(self):
        tasks = {"1": dict(stage="development", slotEpoch=1, scope_evidence="e"), "2": dict(stage="development", slotEpoch=1, scope_evidence="e"),
                 "345": dict(stage="development", slotWait=100, iterationStart="2026-11-30", slotEpoch=1),
                 "367": dict(stage="development", slotWait=50, iterationStart="2026-11-30", slotEpoch=1),
                 "341": dict(stage="owner-decision", slotEpoch=1, scope_evidence="e",
                             ownerDecision=dict(waitsOnTasks=[769], reason="blocked")),
                 "480": dict(stage="owner-decision", slotEpoch=1, scope_evidence="e", ownerDecision=dict(waitsOnTasks=[488], reason="b"))}
        return dict(project="o/r", epoch=1, landedTasks={}, issueTeams={}, actions={}, tasks=tasks, migrationInventory={},
                    slotLent={"488": dict(at=1, reason="not startable")})

    def test_a_train_correction_takes_the_free_seat_before_a_kept_slot_a_blocker_and_the_rest_of_the_queue(self):
        state = self.state()
        with patch.object(director, "queue_rank", side_effect=lambda state, issue: 0 if issue == 345 else 1):
            rows = director.seats_left_for_others(state, {1, 2}, 3)
            # #345 is admitted though a slot is kept for #769, and the other queued Task is behind it
            self.assertEqual(rows, ["#345 waits in the slot queue and is given the free seat first"])
            # a blocker asks for the seat: it waits for the train correction
            with self.assertRaises(CapacityFull) as refused:
                free_slots(state, lambda: (3, set()), 488)
            self.assertIn("owes the review comments of a draft train", str(refused.exception))
        # without a train correction the blocker still waits for the started Tasks that are queued
        with patch.object(director, "queue_rank", return_value=1):
            with self.assertRaises(CapacityFull) as refused:
                free_slots(state, lambda: (3, set()), 488)
            self.assertIn("started before it", str(refused.exception))
        # and takes the seat when no started Task is queued
        for number in ("345", "367"):
            del state["tasks"][number]
        free_slots(state, lambda: (3, set()), 488)
        # Live 11:38Z: #759 heads the queue and is also a blocker of parked #342, at conformance, with one free seat. It was
        # refused for the Task behind it, and that Task was refused for it: the seat stayed free. A queued blocker is
        # a started Task and is admitted in its place; the Task behind it waits.
        state = self.state()
        state["tasks"].update({"759": dict(stage="conformance", slotWait=10, iterationStart="2026-11-30", scope_evidence="e"),
                               "342": dict(stage="owner-decision", slotEpoch=1, scope_evidence="e",
                                           ownerDecision=dict(waitsOnTasks=[759], reason="blocked"))})
        del state["tasks"]["345"], state["tasks"]["341"], state["tasks"]["480"]
        with patch.object(director, "queue_rank", return_value=1):
            self.assertEqual(director.seats_left_for_others(state, {1, 2}, 3),
                             ["#759 waits in the slot queue and is given the free seat first"])
            free_slots(state, lambda: (3, set()), 759)
            with self.assertRaises(CapacityFull):
                free_slots(state, lambda: (3, set()), 367)

        # Property: with a free seat, exactly min(free, launchable) queued Tasks are admitted, whatever refused the others.
        import random
        rng = random.Random(7)
        for round_ in range(60):
            director.HEADS_REFUSED.clear()
            count = rng.randint(1, 9)
            numbers = rng.sample(range(100, 140), count)
            stages = ("plan", "development", "conformance", "qa")
            tasks = {str(n): dict(stage="development", slotEpoch=1, scope_evidence="e") for n in (1, 2, 3)}
            for n in numbers:
                tasks[str(n)] = dict(stage=rng.choice(stages), slotWait=rng.randint(1, 500), iterationStart="2026-11-30",
                                     scope_evidence="e", slotResumed=rng.random() < 0.2)
            if rng.random() < 0.5:
                tasks["9"] = dict(stage="owner-decision", slotEpoch=1, scope_evidence="e",
                                  ownerDecision=dict(waitsOnTasks=[rng.choice(numbers)], reason="blocked"))
            state = dict(project="o/r", epoch=1, landedTasks={}, issueTeams={}, actions={}, tasks=tasks, migrationInventory={}, stages={})
            refused = rng.sample(numbers, rng.randint(0, count))
            for n in refused:
                director.note_head_refused(state, n)
            cap = rng.randint(3, 5)
            occupied = set(rng.sample([1, 2, 3], min(3, cap - 1)))
            launchable = [n for n in numbers if n not in refused]
            free = cap - len(occupied)
            with patch.object(director, "queue_rank", return_value=1):
                rows = [row for row in director.seats_left_for_others(state, occupied, cap) if "waits in the slot queue" in row]
            self.assertEqual(len(rows), min(free, len(launchable)), (numbers, refused, occupied, cap))

    def test_a_train_correction_is_never_hidden_from_the_queue_by_a_refused_launch(self):
        state = self.state()
        director.note_head_refused(state, 345)
        director.note_head_refused(state, 367)
        with patch.object(director, "queue_rank", side_effect=lambda state, issue: 0 if issue == 345 else 1):
            self.assertEqual(director.launchable_queue(state), [345])


class NearestToMergeFirst(unittest.TestCase):
    """The live queue [345 train, 769, 367, 482, 366, 433, 361, 483] with one free seat and fresh blockers 488/759."""
    STAGES = {345: "development", 769: "plan", 367: "development", 482: "qa", 366: "completion", 433: "conformance",
              361: "qa", 483: "development"}

    def state(self):
        tasks = {str(n): dict(stage=stage, slotWait=100 + n, iterationStart="2026-11-30", slotEpoch=1, scope_evidence="e")
                 for n, stage in self.STAGES.items()}
        for n in (1, 2):
            tasks[str(n)] = dict(stage="development", slotEpoch=1, scope_evidence="e")
        tasks["341"] = dict(stage="owner-decision", slotEpoch=1, scope_evidence="e",
                            ownerDecision=dict(waitsOnTasks=[488, 759], reason="blocked"))
        return dict(project="o/r", epoch=1, landedTasks={}, issueTeams={}, actions={}, tasks=tasks, migrationInventory={})

    def test_the_queue_is_served_train_first_then_by_nearness_to_merge_and_a_fresh_blocker_comes_last(self):
        state = self.state()
        state["stages"] = {}
        with patch.object(director, "queue_rank", side_effect=lambda state, issue: 0 if issue == 345 else 1):
            rows = sorted(director.slot_rows(state), key=lambda row: director.seat_order(state, row))
            self.assertEqual([issue for _, issue in rows], [345, 366, 361, 482, 433, 367, 483, 769])
            # one free seat: the train correction has it, and a fresh blocker is refused behind the queue
        with patch.object(director, "queue_rank", return_value=1):
            self.assertEqual(director.launchable_queue(state)[0], 366)

