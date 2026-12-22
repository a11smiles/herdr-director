"""Liveness under forced refusal: recorded stalls, every gate on the seated-Task path forced to refuse, nobody acting.

Each recorded state is run for 90 simulated minutes, a pass a minute, through the process's own sweeps with every
lead and worker idle and GitHub and the Governor unreachable. The seat must come free and the Task must end in a
place that has a name. `python3 liveness_world.py` prints the whole table.

KNOWN lists what the rehearsal finds wrong today. A row leaves it when the process is repaired; a new row is a
regression. Nothing here is repaired by the test."""
import json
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


class FreshPath(unittest.TestCase):
    """The path a new Task is on, from the board to Ready, which no recorded stall covers."""

    # Where the process itself holds the next step and the rehearsal's host gives it nothing (the publication sweep
    # does not run at all): the seat is given up and the Task then waits under a named hold or queued, with no
    # Governor case. A sweep that runs and is refused is another case: the start is stopped after ten minutes
    # (test_task_publication_flow), and audit item S2 covers publication.
    WAITS = {"start", "publish-task-pr", "verify-task-completion"}

    def test_a_new_task_goes_from_selection_to_ready_when_its_team_and_the_host_do_their_part(self):
        import tempfile
        from liveness_world import FRESH, PATH, FreshWorld, seat_state
        with tempfile.TemporaryDirectory() as root:
            world = FreshWorld(root)
            with world.installed():
                trail, failed = world.walk(40)
                _, state = world.store.read()
                standing = seat_state(world.channel, state, FRESH, world.now)
        self.assertEqual(failed, [], "no part of the pass raises")
        self.assertEqual(trail, list(PATH[1:]))
        task = state["tasks"][str(FRESH)]
        self.assertEqual((task["stage"], task["completionCheck"]["next"], task["publication"]["pr"], task["started"]["plan"]),
                         ("complete", "complete", 901, task["approvedPlan"]))
        # every turn was admitted once and approved, and the lead was stood down when the Task was Ready
        turns = [(row["stage"], row["ordinal"], row["disposition"]) for row in state["actions"].values() if row["stage"] != "issue-team"]
        self.assertEqual(turns, [(stage, 1, "approved") for stage in PATH[1:8] if stage != "start"])
        lead = next(row for row in state["actions"].values() if row["stage"] == "issue-team")
        self.assertEqual((lead["status"], lead["disposition"]), ("settled", "awaits-delivery-review"))
        self.assertEqual(standing, (False, "moved: complete"))
        # Each stage's dispatch went out once: by its lead when the lead was at work, by the process when it was idle.
        # After the project started the Task, its development dispatch was named with its command like any other.
        log = "\n".join(world.log)
        by_lead = [done for _, done in world.acts if done.startswith("dispatch")]
        by_process = log.count("sent by the process for its idle lead")
        self.assertEqual(len(by_lead) + by_process, len([stage for stage in PATH[1:8] if stage != "start"]), (by_lead, log))
        self.assertIn("dispatch development-role", by_lead + ["dispatch development-role"] * ("(developer) sent by the process" in log))
        self.assertIn("Selected #%d from MVP1" % FRESH, "\n".join(world.log))

    def test_a_task_whose_team_delivers_no_change_reaches_its_owner_in_the_pass_that_finds_it(self):
        import tempfile
        from liveness_world import FRESH, HEAD, PATH, FreshWorld, seated
        with tempfile.TemporaryDirectory() as root:
            world = FreshWorld(root)
            world.began = HEAD  # the head the developer hands off is the commit the branch started from
            with world.installed():
                trail, failed = world.walk(40)
                _, state = world.store.read()
                held = seated(world)[1]
        task = state["tasks"][str(FRESH)]
        # publication is tried by nobody: the Task stands at it for the one pass that finds the empty delivery
        self.assertEqual((failed, trail), ([], [*PATH[1:PATH.index("publish-task-pr") + 1], "owner-decision"]))
        self.assertEqual((task["ownerDecision"]["verify"]["delivered"], task["ownerDecision"]["ask"], task.get("publicationError"), held),
                         (HEAD, True, None, set()))
        lead = next(row for row in state["actions"].values() if row["stage"] == "issue-team")
        # its lead was stood down on the pass that saw the Task at the stage the process carries, or parked with it
        self.assertEqual((lead["status"], lead["disposition"] in ("owner-decision", "awaits-delivery-review")), ("settled", True))

    def test_a_task_already_stopped_for_an_empty_delivery_is_parked_for_its_owner_before_any_ruling(self):
        from kit.runtime import director, operational, scope_amendment
        from liveness_world import empty_delivery_stop
        from test_effects import MemoryStore
        store, said = MemoryStore(), []
        store.state = empty_delivery_stop()
        cfg = dict(machine="m")
        self.assertTrue(scope_amendment.release_repairs(cfg, store, store.read()[1], lambda: True, clock=lambda: 5000, out=said.append))
        state = store.read()[1]
        task = state["tasks"]["123"]
        own = task["ownerDecision"]
        # the Governor's hold is gone with its cause, the owner is asked once and the Task holds no seat
        self.assertEqual((task["stage"], own.get("governor"), own["ask"], own["verify"]["delivered"][:8], own["receipt"], "slotWait" in task),
                         ("owner-decision", None, True, "d7df806a", "p" * 64, False))
        self.assertEqual((len(said), said[0][:33], director.seat_line(state, 5000)),
                         (1, "Task #123 delivered no change: th", []))
        self.assertIn("delivered no change", operational.packet(state, 123, task, own, "Site build")["evidence"])
        # the next pass finds a Task that waits for its owner and changes nothing
        before = json.dumps(state, sort_keys=True)
        self.assertFalse(scope_amendment.release_repairs(cfg, store, state, lambda: True, clock=lambda: 6000, out=said.append))
        self.assertEqual((json.dumps(store.read()[1], sort_keys=True), len(said)), (before, 1))

    def test_a_task_that_waits_on_an_open_question_is_passed_over_with_that_cause_and_starts_once_it_is_answered(self):
        import tempfile
        from kit.runtime import scope_intake
        from liveness_world import FRESH, FreshWorld
        with tempfile.TemporaryDirectory() as root:
            world = FreshWorld(root)
            world.more = [dict(issue=456, status="Todo", parent=70, item="ITEM_456")]
            open_questions = ["Condition 2 failed: open Questions: #789."]
            world.measure = lambda issue: list(open_questions) if issue == FRESH else []
            with world.installed():
                failed = world.step(1)
                said = list(scope_intake.SELECTION_LOG["o/r"])
                # the next Task takes the seat, and the log says what the first one waits on, in words
                self.assertEqual((failed, list(world.store.read()[1]["tasks"]), said[0][:14], said[2]), ([], ["456"], "Selected #456 ", (
                    "Passed over #%d: it waits on the owner's answer to open Question #789; its readiness check failed: "
                    "Condition 2 failed: open Questions: #789") % FRESH))
                # the check is made again on every selection: the Task starts once the Question is closed
                open_questions.clear()
                failed = world.step(2)
                self.assertEqual((failed, sorted(world.store.read()[1]["tasks"])), ([], ["456", str(FRESH)]))

    def test_a_new_task_whose_team_stops_at_any_stage_gives_up_its_seat_and_reaches_an_owner(self):
        from liveness_world import PATH, fresh_path
        rows = fresh_path(400)  # two fresh leads replace an idle one before the Governor rules
        self.assertEqual([stage for stage, _, _, _ in rows], list(PATH[:-1]))
        for stage, result, trail, failed in rows:
            with self.subTest(stage):
                self.assertIsNotNone(result, "the Task never stood at %s: %s" % (stage, trail))
                self.assertEqual((failed, result["failed"]), ([], {}))
                self.assertEqual(result["verdict"], "ends", result["trail"])
                self.assertLessEqual(result["freed"], 45)
                held, why = result["end"]
                self.assertFalse(held)
                if stage in self.WAITS:
                    self.assertRegex(why, "seat released and queued|named hold: its development dispatch is held|Governor case open|process owns it")
                else:
                    self.assertEqual((why, result["place"]), ("Governor case open", "owner-decision"))


    def test_a_task_whose_launch_fails_before_every_start_reaches_the_governor_with_its_seat_free(self):
        import tempfile
        from kit.runtime.dispatch import unstarted
        from liveness_world import FRESH, FreshWorld, rehearse
        with tempfile.TemporaryDirectory() as root:
            world = FreshWorld(root, stop_at="development")
            with world.installed():
                world.fail_launch("development")
                world.walk()
                # The third lead waits out the growing wait the process puts between failed launches before its dispatch is sent.
                result = rehearse(world, FRESH, minutes=240, bound=65)
                _, state = world.store.read()
        launches = [row for row in state["actions"].values() if row["stage"] == "development"]
        self.assertTrue(launches and all(unstarted(row) for row in launches), "no launch reached a worker")
        self.assertEqual((result["verdict"], result["end"], result["failed"]), ("ends", (False, "Governor case open"), {}))
        self.assertLessEqual(max(minute for minute, _, _ in result["trail"]), 200)
        said = "\n".join(world.log)
        self.assertIn("was not launched (worker checkout could not be prepared): no turn is out", said)
        # The lead was told the dispatch the process could not launch, and at its bound the Governor has the Task.
        self.assertIn("yielded its seat twice at the same step with nothing changed", said)


class OwnerVerification(unittest.TestCase):
    def test_a_task_its_owner_verifies_by_hand_rests_with_no_seat_and_nothing_is_started_or_sent(self):
        import tempfile
        from liveness_world import World, place_of, rehearse, verification_wait
        with tempfile.TemporaryDirectory() as root:
            world = World(verification_wait(), root)
            turns = sorted(world.store.state["actions"])
            with world.installed():
                result = rehearse(world, 434)
                _, state = world.store.read()
                place = place_of(state, 434)
        self.assertEqual((result["verdict"], result["freed"], result["end"]), ("ends", 1, (False, "owner Question open")))
        self.assertEqual((result["failed"], result["unowned"]), ({}, []))
        self.assertEqual(place[:2], ("parked", "waits for the owner: verify by hand: its approved plan changes no repository file"))
        # Ninety minutes with nobody answering: no turn was reserved, no seat was taken and nothing was sent.
        self.assertEqual(sorted(state["actions"]), turns)
        self.assertEqual(world.sent, [])
        self.assertEqual((state["tasks"]["434"]["stage"], state["tasks"]["434"]["approvedPlan"]), ("owner-decision", "p" * 64))


class LeftBehindTurn(unittest.TestCase):
    def test_a_yielded_task_with_a_turn_out_and_no_worker_holds_no_seat_and_the_next_in_the_queue_is_seated(self):
        import tempfile
        from liveness_world import World, seated, stranded_turn
        with tempfile.TemporaryDirectory() as root:
            world = World(stranded_turn(), root)
            world.closed.add("t56h")        # the developer's container and terminal are gone
            with world.installed():
                # four leads sit and the fifth seat is free: the turn nobody works is not counted as one
                self.assertEqual(seated(world), (5, {1, 2, 3, 4}))
                failed = world.step(60)
                _, state = world.store.read()
                after = seated(world)
        self.assertEqual(failed, [])
        # within the pass the Task that waited longest has the seat, and #341 is next for one
        lead = state["actions"][state["issueTeams"]["7"]]
        self.assertEqual((lead["status"], "slotWait" in state["tasks"]["7"], after), ("acknowledged", False, (5, {1, 2, 3, 4, 7})))
        self.assertEqual(state["issueTeams"]["341"], "e" * 64)


class EarliestIterationFirst(unittest.TestCase):
    def setUp(self):
        from kit.runtime import director
        self.addCleanup(lambda: [memory.clear() for memory in (director.WORKING, director.BOARD, director.OFFERED, director.ASKED)])

    def test_a_free_seat_goes_to_a_ready_task_of_the_earlier_iteration_and_else_to_the_queued_later_pull_request(self):
        import tempfile
        from liveness_world import FRESH, seated, two_iterations
        for ready, taken in ((True, FRESH), (False, 451)):
            with self.subTest(ready=ready), tempfile.TemporaryDirectory() as root:
                world = two_iterations(root, ready=ready)
                with world.installed():
                    failed = world.step(60)
                    _, state = world.store.read()
                    self.assertEqual((failed, seated(world)), ([], (1, {taken})))
                    self.assertEqual(list(state["issueTeams"]), [str(taken)])
                    # the pull request of the later iteration keeps its place while the earlier Task has the seat
                    self.assertEqual("slotWait" in state["migrationInventory"]["451"], ready)


    def test_a_pass_that_measures_past_its_budget_gives_the_free_seat_to_the_queued_pull_request(self):
        import tempfile
        from kit.runtime import scope_intake, step_clock
        from liveness_world import seated, two_iterations
        self.addCleanup(step_clock.SPENT.clear)
        with tempfile.TemporaryDirectory() as root:
            world = two_iterations(root, ready=False)
            world.seats = 2
            world.more = [dict(issue=n, status="Todo", parent=70, item="ITEM_%d" % n, iteration="MVP1") for n in range(601, 613)]
            clock, select, swept = [1000.0], scope_intake.select_next, scope_intake.SWEPT
            def slow(*args, **kwargs):
                def unstartable(*_):
                    clock[0] += 90    # every candidate costs ninety seconds to measure
                    step_clock.charge("GitHub reads", 7)
                    return False
                return select(*args, **dict(kwargs, ready=unstartable, clock=lambda: clock[0]))
            scope_intake.select_next = slow
            self.addCleanup(lambda: (setattr(scope_intake, "select_next", select), swept.clear()))
            with world.installed():
                world.step(60)
                self.assertIn("candidates, slowest step ready 90 s on candidate #", world.heard.getvalue())
                self.assertIn("); seat given to #451 meanwhile", world.heard.getvalue())
                self.assertIn("7 s in 1 GitHub reads)", world.heard.getvalue())
                self.assertIn("; the pass spent ", world.heard.getvalue())
                # the seat is filled in the pass that ran out of time, and the candidates it measured are kept
                self.assertEqual(seated(world), (2, {451}))
                self.assertTrue(swept["o/r"])
                self.assertEqual(len(swept["o/r"]), 1)


    def test_the_slot_queue_of_the_earlier_iteration_goes_before_a_later_pull_request_and_before_any_measuring(self):
        import tempfile
        from kit.runtime import scope_intake
        from liveness_world import seated, two_iterations
        from kit.runtime import director
        real, select = director.launchable_queue, scope_intake.select_next
        self.addCleanup(setattr, director, "launchable_queue", real)
        self.addCleanup(setattr, scope_intake, "select_next", select)
        for seats, measured_for in ((3, "the slot queue head #777 meanwhile"), (2, "Selection not run: the free seat goes to the slot queue head #777")):
            with self.subTest(seats=seats), tempfile.TemporaryDirectory() as root:
                world = two_iterations(root, ready=False)
                world.seats = seats
                world.more = [dict(issue=n, status="Todo", parent=70, item="ITEM_%d" % n, iteration="MVP1") for n in range(601, 613)]
                clock, swept = [1000.0], scope_intake.SWEPT
                calls = []
                def slow(*args, **kwargs):
                    def unstartable(*_):
                        calls.append(1)
                        clock[0] += 90
                        return False
                    return select(*args, **dict(kwargs, ready=unstartable, clock=lambda: clock[0]))
                scope_intake.select_next = slow
                self.addCleanup(swept.clear)
                with world.installed():
                    world.store.state["tasks"]["777"] = dict(stage="development", active=None, slotWait=5, iterationStart="2000-01-01", scope_evidence="e")
                    director.launchable_queue = lambda state, *rest, **more: [777] + [n for n in real(state, *rest, **more) if n != 777]
                    world.step(60)
                    # the queued existing pull request of the later iteration is not seated while earlier work waits
                    self.assertNotIn(451, seated(world)[1])
                    self.assertIn(measured_for, world.heard.getvalue())
                    self.assertEqual(bool(calls), seats == 3)


    def test_a_slot_kept_for_a_later_blocker_is_lent_to_a_ready_task_of_the_earlier_iteration(self):
        import tempfile
        from kit.runtime import scope_intake
        from liveness_world import FRESH, kept_later_slot, seated
        for ready, taken in ((True, FRESH), (False, 601)):
            with self.subTest(ready=ready), tempfile.TemporaryDirectory() as root:
                world = kept_later_slot(root, ready=ready)
                with world.installed():
                    world.step(60)
                    _, state = world.store.read()
                    self.assertEqual((seated(world), list(state["issueTeams"])), ((1, {taken}), [str(taken)]))
                    # the later blocker keeps its slot only when nothing of the earlier iteration can start
                    self.assertEqual("601" in state.get("slotLent", {}), ready)
                    self.assertEqual(scope_intake.SELECTION_LOG["o/r"][0].split(":")[0], f"Selected #{taken} from " + ("MVP1" if ready else "S2"))


    def test_a_released_later_blocker_takes_the_seat_only_when_no_task_of_the_earlier_iteration_can_start(self):
        import tempfile
        from kit.runtime import director
        from liveness_world import FRESH, asks_seat, kept_later_slot, seated
        for ready, taken in ((True, FRESH), (False, 601)):
            with self.subTest(ready=ready), tempfile.TemporaryDirectory() as root:
                director.OFFERED.clear(), director.ASKED.clear()
                world = kept_later_slot(root, ready=ready, registered=True)
                with world.installed():
                    # until the earlier iteration was offered the seat, the blocker is refused it
                    self.assertIn("the earliest open iteration is offered the free team slot first", asks_seat(world, 601))
                    world.step(1)
                    asked = asks_seat(world, 601)
                    # a released blocker stands in the slot queue: it is refused in its place, like any queued Task
                    self.assertTrue(asked.startswith("project issue cap reached") if ready else asked is None, asked)
                    world.step(3)
                    self.assertEqual((seated(world), list(world.store.read()[1]["issueTeams"])), ((1, {taken}), [str(taken)]))


class FileQueue(unittest.TestCase):
    def test_two_queued_dispatches_never_wait_on_each_other(self):
        import tempfile
        from unittest.mock import patch
        from kit.runtime import admission
        from liveness_world import file_deadlocks, two_waiters
        with tempfile.TemporaryDirectory() as root:
            binding, state = dict(root=root, project={}), two_waiters()
            # Both claimants WRITE their files now (a development turn is out for each): only a writer holds files.
            for key, issue in (("w361", 361), ("w433", 433)):
                state["actions"][key] = dict(id=key, issue=issue, stage="development", status="acknowledged", epoch=1)
            self.assertEqual(file_deadlocks(state, binding), [])
            # Without the rule that an idle claim behind an older waiter does not block it, the older one waits for
            # the newer one's claim. The newer one is still not refused for the older one's place: a place in the
            # line refuses nobody while its own wait cannot end, so the two never wait on each other.
            with patch.object(admission, "behind", return_value=False):
                self.assertEqual(file_deadlocks(state, binding), [])
                with patch.object(admission, "can_take", return_value=True), patch.object(admission, "claimed_files", return_value=[]):
                    self.assertEqual(file_deadlocks(state, binding), [(361, 433)])

    def test_a_holder_back_for_a_correction_and_two_waiters_all_reach_completion(self):
        import tempfile
        from liveness_world import file_triangle, run_triangle
        with tempfile.TemporaryDirectory() as root:
            state = file_triangle()
            done, trail, seatings = run_triangle(state, dict(root=root, project={}), minutes=60)
        # the holder's correction goes first; the files then go to the Task that can use them, and the one that
        # waited longest takes its own when the repair that also edits them has ended
        self.assertEqual(done, [361, 432, 433], trail)
        # nobody was seated only to be told to wait: each Task took a seat once and developed
        self.assertEqual(seatings, {361: 1, 433: 1, 432: 1}, trail)


if __name__ == "__main__":
    unittest.main()
