"""A seat whose team does nothing for fifteen minutes is given to the next work, and a second idle turn at the same
step goes to the Governor."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import copy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

# issue_team is loaded here, not first under a patch of herdr: it would keep the patched function for every later test.
from kit.runtime import director, issue_team, places, seat_yield
from kit.runtime.broker import CapacityFull

STEP = "dispatch plan with process-director dispatch-role 7 plan-reviewer"
NOW = 10_000
IDLE = dict(state="live", address="t2", status=dict(state="idle"), status_ms=(NOW - 100) * 1000)


class Store:
    def __init__(self, state):
        self.state = state

    def read(self):
        return 0, copy.deepcopy(self.state)

    def append(self, tip, state):
        self.state = copy.deepcopy(state)


def seated(**task):
    lead = dict(id="lead", issue=7, stage="issue-team", status="acknowledged", epoch=1, terminal="t2", acknowledgedAt=100)
    plan = dict(id="plan1", issue=7, stage="plan", status="settled", disposition="approved", epoch=1, settledAt=NOW - 1000)
    return dict(project="r", epoch=1, owner=dict(machine="m", terminal="d"), actions=dict(lead=lead, plan1=plan),
                issueTeams={"7": "lead"}, stages={"7/plan": ["plan1"]},
                tasks={"7": dict(stage="plan", slotEpoch=1, criteria=["AC1"], **task)})


class SeatYieldTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.area = Path(scratch.name)
        (self.area / "outbox").mkdir()
        (self.area / "grant/team-replies").mkdir(parents=True)
        self.store = Store(seated())
        self.channel = SimpleNamespace(cfg=dict(worktree="/w"), enabled=lambda: True, store=self.store)
        self.closed, self.said = [], []

    def check(self, step=STEP, now=NOW, info=IDLE):
        state = self.store.read()[1]
        lead = state["actions"][state["issueTeams"]["7"]]
        with patch.object(seat_yield, "idle_step", return_value=step), \
                patch("kit.runtime.herdr.worker_launch_parent", return_value=None):
            return seat_yield.yield_idle_seat(self.channel, self.area, state, lead, clock=lambda: now, observe=lambda *a: info,
                                              close=lambda cfg, live, lead: self.closed.append(lead["id"]), out=self.said.append)

    def test_an_idle_seat_yields_to_the_queue_and_selection_and_its_task_keeps_its_stage(self):
        self.store.state["tasks"]["9"] = dict(stage="development", slotWait=50, criteria=["AC1"])
        self.assertEqual(director.teamed_issues(self.store.state), {7})
        self.assertTrue(self.check())
        state = self.store.state
        task, lead = state["tasks"]["7"], state["actions"]["lead"]
        self.assertEqual((task["stage"], task["slotWait"], "slotResumed" in task, len(task["seatYields"])), ("plan", NOW, False, 1))
        self.assertEqual(task["seatYields"][0]["reason"], "yielded its seat after 15 idle minutes: " + STEP)
        self.assertEqual((lead["status"], lead["disposition"], self.closed), ("settled", "interrupted", ["lead"]))
        self.assertIn("stood down", self.said[0])
        self.assertEqual(director.teamed_issues(state), set())
        with patch.object(director.time, "time", return_value=NOW + 10):
            self.assertEqual(places.line_up(state), [9], "the queue and selection have the seat first")
        with patch.object(director.time, "time", return_value=NOW + seat_yield.REST):
            self.assertEqual(places.line_up(state), [9, 7], "then it waits at the back")
        with patch.object(director.time, "time", return_value=NOW + 10):
            with self.assertRaises(CapacityFull):
                director.require_slot(state, set(), 1, 7)
            director.require_slot(state, set(), 1, 9)
            state["tasks"].pop("9")
            director.require_slot(state, set(), 1)
            self.assertEqual(seat_yield.place_note(state["tasks"]["7"]), "; yielded its seat after 15 idle minutes: " + STEP + " (yielded 1 time)")
        with patch.object(director.time, "time", return_value=NOW + seat_yield.REST):
            director.require_slot(state, set(), 1, 7)
        self.assertIn("The step was: " + STEP, seat_yield.brief_note(state, 7))
        self.assertEqual(seat_yield.brief_note(seated(), 7), "")

    def test_a_seat_is_kept_while_anyone_works_it_or_the_process_holds_the_next_move(self):
        self.assertFalse(self.check(step=None), "the process holds the next move")
        self.assertFalse(self.check(info=dict(IDLE, status=dict(state="working"))))
        self.assertFalse(self.check(info=dict(IDLE, status_ms=(NOW - 20) * 1000)), "the lead stopped a moment ago")
        self.assertFalse(self.check(info=dict(IDLE, address="t9")))
        self.assertFalse(self.check(now=NOW - 200), "a turn settled less than fifteen minutes ago")
        (self.area / "outbox/request-n1").write_text("{}")
        self.assertFalse(self.check(), "the lead waits on the broker's answer")
        (self.area / "outbox/request-n1").unlink()
        state = self.store.state
        state["actions"]["dev"] = dict(id="dev", issue=7, stage="development", status="acknowledged", epoch=1, acknowledgedAt=1)
        self.assertFalse(self.check(), "a worker's turn is out")
        state["actions"].pop("dev")
        state["taskPRReviewAttempts"] = dict(a=dict(issue=7, running=True))
        self.assertFalse(self.check(), "the process runs a review of it")
        state.pop("taskPRReviewAttempts")
        state["actions"]["lead"]["rateHolds"] = dict(a=dict(at=1))
        self.assertFalse(self.check(), "the lead's account is rate-held")
        state["actions"]["lead"].pop("rateHolds")
        self.assertFalse(self.check(now=NOW - 950))
        state["tasks"]["7"]["correction"] = "c" * 64
        self.assertFalse(self.check(), "the broker saw the Task's state change, though no turn recorded it")
        self.assertEqual((state["actions"]["lead"]["status"], self.closed), ("acknowledged", []))
        self.assertTrue(self.check(now=NOW + seat_yield.IDLE_AFTER))

    def test_a_minute_check_the_process_fails_on_frees_the_seat_as_a_process_defect(self):
        state = self.store.read()[1]
        lead = state["actions"]["lead"]
        said = []
        run = lambda now: seat_yield.yield_idle_seat(self.channel, self.area, state, lead, clock=lambda: now, observe=lambda *a: IDLE,
                                                     close=lambda *a: None, waiting=lambda area: False, out=said.append)
        with patch.object(issue_team, "owed_step", side_effect=KeyError("report")), \
                patch("kit.runtime.herdr.worker_launch_parent", return_value=None):
            early, done = run(NOW - 800), run(NOW + 900)
        task = self.store.state["tasks"]["7"]
        own = task["ownerDecision"]
        self.assertEqual((early, done, task["stage"], own["defect"]), (False, True, "owner-decision", True))
        self.assertRegex(own["reason"], r"fails on the minute check of this seat with KeyError 'report' at \w+\.py:\d+")
        self.assertIn("examined", own)
        self.assertIn("held as a process defect and its seat is free", said[0])
        self.assertEqual(self.store.state["actions"]["lead"]["disposition"], "owner-decision")
        # An error earlier in the check is judged the same way, and a worker at its turn keeps the seat.
        self.assertEqual(seat_yield.failed_check(self.channel, state, lead, "KeyError at x.py:1")["kind"], "defect")
        state["actions"]["w"] = dict(id="w", issue=7, stage="development", status="acknowledged", epoch=1)
        self.assertIsNone(seat_yield.failed_check(self.channel, state, lead, "KeyError at x.py:1"))

    def test_a_read_that_fails_the_same_way_for_five_minutes_frees_the_seat_as_a_process_defect(self):
        state = self.store.read()[1]
        lead = state["actions"]["lead"]
        said = []
        run = lambda now: seat_yield.yield_idle_seat(self.channel, self.area, state, lead, clock=lambda: now, observe=lambda *a: IDLE,
                                                     close=lambda *a: None, waiting=lambda area: False, out=said.append)
        with patch.object(issue_team, "owed_step", side_effect=OSError("terminal host")), \
                patch("kit.runtime.herdr.worker_launch_parent", return_value=None):
            for minute in range(4):
                with self.assertRaises(OSError):
                    run(NOW + 600 + 60 * minute)
            self.assertEqual(self.store.state["actions"]["lead"]["status"], "acknowledged")
            done = run(NOW + 900)
        task = self.store.state["tasks"]["7"]
        self.assertEqual((done, task["stage"], task["ownerDecision"]["defect"]), (True, "owner-decision", True))
        self.assertRegex(task["ownerDecision"]["reason"], r"fails on the minute check of this seat with OSError at \w+\.py:\d+")
        self.assertEqual(sum("Seat judgement of #7 process defect" in line for line in said), 1)
        self.assertEqual(sum("held as a process defect and its seat is free" in line for line in said), 1)

    def test_a_success_between_failed_reads_starts_the_count_again(self):
        state = self.store.read()[1]
        lead = state["actions"]["lead"]
        run = lambda now: seat_yield.yield_idle_seat(self.channel, self.area, state, lead, clock=lambda: now, observe=lambda *a: IDLE,
                                                     close=lambda *a: None, waiting=lambda area: False, out=lambda text: None)
        with patch("kit.runtime.herdr.worker_launch_parent", return_value=None):
            with patch.object(issue_team, "owed_step", side_effect=OSError("terminal host")):
                for minute in range(4):
                    with self.assertRaises(OSError):
                        run(NOW + 600 + 60 * minute)
            with patch.object(seat_yield, "idle_step", return_value=None):
                run(NOW + 840)
            with patch.object(issue_team, "owed_step", side_effect=OSError("terminal host")):
                with self.assertRaises(OSError):
                    run(NOW + 900)
        self.assertEqual(self.store.state["actions"]["lead"]["status"], "acknowledged")

    def test_a_dispatch_refused_for_files_joins_the_file_queue_and_never_goes_to_the_governor(self):
        from kit.runtime.admission import FilesHeld
        state = self.store.read()[1]
        lead = state["actions"]["lead"]
        state["tasks"]["8"] = dict(stage="development")
        state["actions"]["w8"] = dict(id="w8", issue=8, stage="development", status="sent")   # #8 holds the files only while a turn writes
        held = FilesHeld("write scope overlaps task #8", ["a.py"])
        queued = []
        run = lambda live, now: seat_yield.yield_idle_seat(self.channel, self.area, live, live["actions"]["lead"], clock=lambda: now,
                                                           observe=lambda *a: IDLE, close=lambda *a: None, waiting=lambda area: False)
        wait = dict(kind="files", bound=seat_yield.HELD_AFTER, ends=[], queue=("developer", held), step="its development dispatch waits")
        with patch.object(seat_yield, "idle_step", return_value=None), patch.object(seat_yield, "process_wait", return_value=wait), \
                patch.object(issue_team, "queue_file_wait", side_effect=lambda channel, lead, packet, error, **more: queued.append(packet["role"])):
            self.assertFalse(run(state, NOW + 5000))
        self.assertEqual(queued, ["developer"], "the process queues the dispatch itself, as it does a lead's own refusal")
        # Once queued, the step the lead would owe is nobody's: the seat is free after a minute, then rests while #8 edits.
        state["fileWaits"] = {"7": dict(lead="lead", role="developer", since=NOW, files=["a.py"], reason=str(held))}
        self.store.state = copy.deepcopy(state)
        self.assertEqual(seat_yield.file_wait(state, lead)["kind"], "files")
        with patch.object(seat_yield, "idle_step", return_value=STEP), patch("kit.runtime.herdr.worker_launch_parent", return_value=None):
            self.assertFalse(run(state, NOW + 30))
            self.assertTrue(run(state, NOW + 500))
        after = self.store.state
        row = after["tasks"]["7"]["seatYields"][-1]
        self.assertEqual(seat_yield.FILES_AFTER, 60)
        self.assertIn("yielded its seat after 1 idle minute", row["reason"])
        self.assertEqual((row["kind"], row["blockers"], after["tasks"]["7"]["stage"]), ("files", [8], "plan"))
        self.assertTrue(seat_yield.resting(after, 7, NOW + 90000), "while #8 holds the files")
        again = copy.deepcopy(after)
        again["tasks"]["7"]["seatYields"].append(dict(row, at=NOW + 1))
        self.assertEqual(seat_yield.give_up(again, dict(lead, status="acknowledged"), "its dispatch waits for files: task #8", NOW + 2, kind="files"),
                         "yielded", "a second such yield is no case for the Governor")
        after["tasks"]["8"]["stage"] = "complete"
        after["actions"]["w8"]["status"] = "settled"
        self.assertFalse(seat_yield.holds_files(after, 8))
        self.assertFalse(seat_yield.resting(after, 7, NOW + 90000))

    def test_a_second_yield_at_the_same_step_with_nothing_changed_goes_to_the_governor(self):
        def reseat(state, name):
            task = state["tasks"]["7"]
            task.pop("slotWait")
            state["actions"][name] = dict(id=name, issue=7, stage="issue-team", status="acknowledged", epoch=1, terminal="t2",
                                          acknowledgedAt=NOW + 500)
            state["issueTeams"]["7"] = name
        self.assertTrue(self.check())
        reseat(self.store.state, "lead2")
        later = NOW + 500 + seat_yield.IDLE_AFTER
        still = dict(IDLE, status_ms=(later - 100) * 1000)
        with self.subTest("a fresh lead replaces an idle one before anyone rules"):
            self.assertTrue(self.check(now=later, info=still))
            replaced = self.store.state["tasks"]["7"]
            self.assertEqual((replaced["idleReplacements"], "ownerDecision" in replaced, replaced["stage"]), (dict(plan=1), False, "plan"))
            self.store.state = seated()
            self.assertTrue(self.check())
            reseat(self.store.state, "lead2")
        self.store.state["tasks"]["7"]["idleReplacements"] = dict(plan=seat_yield.IDLE_REPLACEMENTS)
        self.assertTrue(self.check(now=later, info=still))
        task = self.store.state["tasks"]["7"]
        own = task["ownerDecision"]
        self.assertEqual((task["stage"], own["governor"], own["stage"], own["resume"], own["ask"]), ("owner-decision", "stop", "plan", "plan", False))
        self.assertIn("two leads in turn left the same step undone", own["reason"])
        self.assertEqual((self.store.state["actions"]["lead2"]["disposition"], "slotWait" in task), ("owner-decision", False))
        self.assertIn("the Governor rules on it", self.said[-1])
        with self.subTest("a Task whose state changed between yields again instead"):
            self.store.state = seated()
            self.assertTrue(self.check())
            reseat(self.store.state, "lead2")
            self.store.state["actions"]["plan2"] = dict(id="plan2", issue=7, stage="plan", status="settled", epoch=1,
                                                         disposition="revision-required", settledAt=NOW + 100)
            self.assertTrue(self.check(now=later, info=still))
            task = self.store.state["tasks"]["7"]
            self.assertEqual((task["stage"], len(task["seatYields"]), "ownerDecision" in task), ("plan", 2, False))
        with self.subTest("a stage the lead carried itself is ended with the seat and given to the next lead as the same step"):
            from kit.runtime.dispatch import idle_closed
            def own(state, name, lead):
                state["actions"][name] = dict(id=name, issue=7, stage="refinement", status="acknowledged", epoch=1, terminal="t2",
                                              cause="after/x", acknowledgedAt=NOW - 1000, architectRequest=dict(lead=lead, selfStage="refinement"))
                state["tasks"]["7"]["active"] = name
            self.store.state = seated()
            self.store.state["tasks"]["7"]["idleReplacements"] = dict(plan=seat_yield.IDLE_REPLACEMENTS)
            own(self.store.state, "a" * 64, "lead")
            state = self.store.read()[1]
            self.assertFalse(seat_yield.held_elsewhere(state, state["actions"]["lead"]))
            told = "your refinement assignment %s is ready in this session: read /run/%s/brief.txt, carry it out and settle it"
            if True:
                first = told % ("a" * 12, "a" * 64)
                self.assertTrue(self.check(step=first))
                turn = self.store.state["actions"]["a" * 64]
                self.assertEqual((turn["disposition"], turn["idleClosed"]["seatYielded"], self.store.state["tasks"]["7"]["active"]),
                                 ("interrupted", True, None))
                self.assertTrue(idle_closed(turn))
                reseat(self.store.state, "lead2")
                own(self.store.state, "b" * 64, "lead2")
                state = self.store.read()[1]
                second = told % ("b" * 12, "b" * 64)
                self.assertTrue(self.check(step=second, now=later, info=still))
            self.assertEqual(self.store.state["tasks"]["7"]["ownerDecision"]["governor"], "stop")
            self.assertEqual(self.store.state["actions"]["b" * 64]["disposition"], "interrupted")
        with self.subTest("an existing pull request is stopped the same way"):
            state = seated()
            entry = dict(pr=81, head="h" * 40, seatYields=[dict(step="x", mark="y", at=1, reason="r")])
            state["migrationInventory"] = {"7": entry}
            state["tasks"].pop("7")
            with patch("kit.runtime.owner_park.needed_stage", return_value="qa"):
                seat_yield.stop(state, 7, entry, STEP, NOW)
            self.assertEqual((entry["ownerDecision"]["governor"], entry["ownerDecision"]["stage"], entry["ownerDecision"]["pr"]), ("stop", "qa", 81))


class MeasuredTaskTests(unittest.TestCase):
    """Task #340 as it stood: published, its completion failing a gate no one on its team owns, its lead holding a
    seat for thirty minutes while four Tasks waited."""

    def setUp(self):
        self.state = seated()
        self.state["tasks"]["7"] = dict(stage="verify-task-completion", active=None, publication=dict(pr=656, head="a" * 40),
                                        completionCheck=dict(next="resolve-task-gates", head="a" * 40, failed=["provenance"]))
        self.lead = self.state["actions"]["lead"]
        self.channel = SimpleNamespace(cfg=dict(worktree="/w", targets=dict(qa={}, development={})), enabled=lambda: True)

    def wait(self):
        with patch("kit.runtime.issue_team.team_status", return_value=dict(stage="verify-task-completion", role=None, nextAction=None)):
            return seat_yield.process_wait(self.channel, self.state, self.lead)

    def test_a_published_head_the_process_is_measuring_frees_its_seat_in_minutes_and_takes_none_meanwhile(self):
        from kit.runtime.director_channel import DirectorChannel
        from kit.runtime.dispatch import Refused
        found = self.wait()
        self.assertEqual((found["kind"], found["bound"]), ("process", seat_yield.FINISHED_AFTER))
        self.assertEqual(found["step"], "PR #656 is published on aaaaaaaaaaaa and its completion fails provenance: the process "
                                        "owns that, which needs no team")
        with self.assertRaisesRegex(Refused, "takes no seat: PR #656 is published"):
            DirectorChannel.assign_team(SimpleNamespace(), 7, self.state)
        task = self.state["tasks"]["7"]
        self.state["tasks"]["7"] = dict(task, completionCheck=dict(next="await-task-checks", head="a" * 40))
        self.assertIn("waits for its hosted checks", self.wait()["step"])
        for change in (dict(stage="development"), dict(active="turn"), dict(completionCheck=dict(next="correct-task-metadata", head="a" * 40))):
            self.state["tasks"]["7"] = dict(task, **change)
            self.assertIsNone(seat_yield.gates_measured(self.state, 7), change)
        # A check of an older head is not what the process measured: it measures the published head itself, with no seat.
        self.state["tasks"]["7"] = dict(task, completionCheck=dict(next="resolve-task-gates", head="b" * 40))
        self.assertIn("measures the completion of PR #656", seat_yield.gates_measured(self.state, 7))


class FinishedExistingTests(unittest.TestCase):
    """An existing pull request that is verified complete waits only for the hourly review and holds no seat for it."""

    def setUp(self):
        self.state = seated()
        self.state["tasks"].pop("7")
        self.state["migrationInventory"] = {"7": dict(pr=56, head="a" * 40, next="resume-existing-pr", verifyCompletion=True,
                                                      completionCheck=dict(next="complete", head="a" * 40, pr=56, status="Complete"))}
        self.lead = self.state["actions"]["lead"]
        self.channel = SimpleNamespace(cfg=dict(worktree="/w", targets=dict(qa={}, development={})), enabled=lambda: True)

    def wait(self, stage="await-publication-verification"):
        with patch("kit.runtime.issue_team.team_status", return_value=dict(stage=stage, role=None, nextAction=None)):
            return seat_yield.process_wait(self.channel, self.state, self.lead)

    def test_a_verified_complete_existing_pr_frees_its_seat_in_minutes_and_any_other_state_keeps_the_long_bound(self):
        found = self.wait()
        self.assertEqual((found["kind"], found["bound"], found["ends"]), ("process", seat_yield.FINISHED_AFTER, []))
        self.assertEqual(found["step"], "PR #56 is verified complete on aaaaaaaaaaaa and waits for the hourly delivery review, "
                                        "which needs no team")
        self.assertLess(seat_yield.FINISHED_AFTER, seat_yield.HELD_AFTER)
        entry = self.state["migrationInventory"]["7"]
        for change in (dict(completionCheck=dict(next="resolve-existing-pr-gates", head="a" * 40, failed=["reviewed"])),
                       dict(completionCheck=dict(next="complete", head="b" * 40)), dict(verifyCompletion=False),
                       dict(ownerDecision=dict(reason="stopped"))):
            self.state["migrationInventory"]["7"] = dict(entry, **change)
            self.assertIsNone(seat_yield.finished(self.state, 7), change)
            self.assertEqual(self.wait()["bound"], seat_yield.PROCESS_AFTER, change)
        self.state["migrationInventory"]["7"] = entry
        self.state["tasks"]["7"] = dict(stage="complete")
        self.assertIsNone(seat_yield.finished(self.state, 7), "a registered Task is carried by its own stages")

    def test_no_lead_is_seated_for_a_complete_pr_before_or_after_its_review_approves_and_a_not_ready_has_a_team(self):
        from kit.runtime.director_channel import DirectorChannel
        from kit.runtime.dispatch import Refused
        review = dict(id="rev", issue=7, stage="delivery-review", status="settled", head="a" * 40, assessment="x", settledAt=NOW)
        self.assertIn("waits for the hourly delivery review", seat_yield.needs_no_team(self.state, 7))
        self.state["actions"]["rev"] = dict(review, disposition="approved")
        self.assertEqual(seat_yield.needs_no_team(self.state, 7), "PR #56 is verified complete on aaaaaaaaaaaa and its delivery "
                         "review approved it: it waits for the train, which needs no team")
        self.assertEqual(self.wait("anything")["bound"], seat_yield.FINISHED_AFTER, "a lead already seated for it is stood down")
        with patch("kit.runtime.issue_team.assign", side_effect=AssertionError("no lead is assigned")), \
                self.assertRaisesRegex(Refused, "the pull request takes no seat: PR #56 is verified complete"):
            DirectorChannel.assign_team(SimpleNamespace(), 7, self.state)
        entry = self.state["migrationInventory"]["7"]
        entry["delivery"] = dict(mergeable="CONFLICTING")
        self.assertIsNone(seat_yield.needs_no_team(self.state, 7), "a head that no longer merges has a developer")
        entry["delivery"] = dict(mergeable="MERGEABLE")
        with patch("kit.runtime.review_repair.owed_threads", return_value=True):
            self.assertIsNone(seat_yield.needs_no_team(self.state, 7), "unanswered review comments have a developer")
        self.state["actions"]["rev2"] = dict(review, id="rev2", disposition="revision-required", settledAt=NOW + 5)
        self.assertIsNone(seat_yield.needs_no_team(self.state, 7), "a Not Ready on this head is a correction")
        with patch("kit.runtime.issue_team.assign", return_value=dict(id="lead2")):
            self.assertEqual(DirectorChannel.assign_team(SimpleNamespace(), 7, self.state), dict(id="lead2"))
        self.state["actions"]["rev2"]["head"] = "b" * 40
        self.assertIsNotNone(seat_yield.needs_no_team(self.state, 7), "a review of another head says nothing about this one")

    def test_the_seat_is_given_up_a_minute_after_the_last_turn_and_the_task_rests_until_its_state_changes(self):
        area_root = tempfile.TemporaryDirectory()
        self.addCleanup(area_root.cleanup)
        area = Path(area_root.name)
        (area / "outbox").mkdir()
        (area / "grant/team-replies").mkdir(parents=True)
        self.state["actions"]["plan1"].update(stage="qa", settledAt=NOW - 70)
        store, closed, said = Store(self.state), [], []
        channel = SimpleNamespace(cfg=self.channel.cfg, enabled=lambda: True, store=store)
        def check(now):
            state = store.read()[1]
            with patch.object(seat_yield, "idle_step", return_value=None), patch("kit.runtime.herdr.worker_launch_parent", return_value=None), \
                    patch("kit.runtime.issue_team.team_status", return_value=dict(stage="await-publication-verification", role=None, nextAction=None)):
                return seat_yield.yield_idle_seat(channel, area, state, state["actions"]["lead"], clock=lambda: now, observe=lambda *a: IDLE,
                                                  close=lambda cfg, live, lead: closed.append(lead["id"]), out=said.append)
        self.assertFalse(check(NOW - 20), "under a minute since the last turn")
        self.assertTrue(check(NOW))
        self.assertEqual(closed, ["lead"])
        self.assertIn("Task #7 yielded its seat after 1 idle minute: PR #56 is verified complete on aaaaaaaaaaaa", said[0])
        self.assertIn("takes a seat again when its state changes", said[0])
        entry = store.state["migrationInventory"]["7"]
        self.assertEqual((entry["seatYields"][-1]["kind"], store.state["actions"]["lead"]["disposition"]), ("process", "interrupted"))
        self.assertTrue(seat_yield.resting(store.state, 7, NOW + 7200), "nothing changed: no lead is seated for it again")
        store.state["actions"]["review"] = dict(id="review", issue=7, stage="delivery-review", status="settled",
                                                disposition="revision-required", epoch=1, settledAt=NOW + 60)
        self.assertFalse(seat_yield.resting(store.state, 7, NOW + 120), "a Not Ready is a change: its team is seated again")


class ProcessWaitTests(unittest.TestCase):
    """Each state in which nobody owes a step has a bound, after which the seat yields."""

    def setUp(self):
        self.state = seated()
        self.lead = self.state["actions"]["lead"]
        self.channel = SimpleNamespace(cfg=dict(worktree="/w", targets=dict(plan={}, development={})), enabled=lambda: True)

    def wait(self, status, refused=None):
        with patch("kit.runtime.issue_team.team_status", return_value=dict(dict(stage="plan", role="reviewer", nextAction=None), **status)), \
                patch("kit.runtime.workflow.stage_refusal", return_value=refused):
            return seat_yield.process_wait(self.channel, self.state, self.lead)

    def test_every_state_without_an_owed_step_is_a_bounded_wait_or_a_refused_step(self):
        kinds = lambda found: found and (found["kind"], found["bound"], found["ends"])
        self.assertIsNone(self.wait({}), "the lead owes the dispatch: that is the reminder's and the idle rule's case")
        self.assertEqual(kinds(self.wait({}, refused="this head and plan already have a review receipt")), ("owed", seat_yield.IDLE_AFTER, []))
        held = self.wait(dict(nextAction=dict(next="await-security-launch", reason="the start gate")))
        self.assertEqual(kinds(held), ("held", seat_yield.PROCESS_AFTER, []))
        self.assertIn("await-security-launch: the start gate; the process holds this step", held["step"])
        self.assertEqual(self.wait(dict(nextAction=dict(next="route-owner-decision")))["kind"], "held")
        self.assertIsNone(self.wait(dict(nextAction=dict(next="dispatch-development"))), "a delayed launch has its own bound")
        self.state["tasks"]["7"]["publicationError"] = "task branch was changed by another writer"
        carried = self.wait(dict(stage="publish-task-pr", role=None))
        self.assertEqual((carried["kind"], carried["step"]), ("process", "the process is at publish-task-pr and has not moved it: "
                                                               "task branch was changed by another writer"))
        self.state["fileWaits"] = {"7": dict(lead="lead", since=5, reason="src/a.ts is held by #9")}
        self.assertIn("waits for files another Task is editing: src/a.ts is held by #9", self.wait({})["step"])
        self.state.pop("fileWaits")
        self.state["actions"]["sec"] = dict(id="s" * 64, issue=7, stage="security", status="launched", epoch=1, reservedAt=NOW - 4000)
        stale = self.wait({})
        self.assertEqual((stale["kind"], stale["ends"]), ("held", ["s" * 64]))
        self.assertIn("the security turn ssssssssssss is launched and has returned nothing", stale["step"])
        self.state["actions"]["dev"] = dict(id="d" * 64, issue=7, stage="development", status="acknowledged", epoch=1)
        self.assertIsNone(self.wait({}), "a worker at its turn is ended by the idle-worker rule if it stops")
        self.state["actions"]["dev"]["stage"] = "governor"
        self.assertEqual(self.wait({})["ends"], ["s" * 64], "work beside the teams holds no seat")
        self.state["actions"].pop("dev")
        self.state["actions"].pop("sec")
        self.state["taskPRReviewAttempts"] = dict(a=dict(issue=7, running=True))
        self.assertIsNone(self.wait({}))

    def test_a_wait_the_process_held_past_its_bound_frees_the_seat_until_the_state_changes(self):
        state, lead = self.state, self.lead
        state["actions"]["s" * 64] = dict(id="s" * 64, issue=7, stage="security", status="launched", epoch=1, reservedAt=NOW - 1000)
        step = "the security turn is launched and has returned nothing"
        since = NOW - 100
        self.assertFalse(seat_yield.due(state, lead, step, since, NOW), "the turn is out for the fifteen-minute rule")
        self.assertFalse(seat_yield.due(state, lead, step, since, NOW, bound=seat_yield.HELD_AFTER, ends=["s" * 64]))
        later = NOW - 1000 + seat_yield.HELD_AFTER
        self.assertTrue(seat_yield.due(state, lead, step, later - 100, later, bound=seat_yield.HELD_AFTER, ends=["s" * 64]))
        self.assertFalse(seat_yield.due(state, lead, step, later - 100, later, bound=seat_yield.HELD_AFTER, ends=[]), "another turn came out since")
        self.assertEqual(seat_yield.give_up(state, lead, step, later, kind="held", bound=seat_yield.HELD_AFTER, ends=["s" * 64]), "yielded")
        task, turn = state["tasks"]["7"], state["actions"]["s" * 64]
        self.assertEqual((turn["status"], turn["disposition"], turn["idleClosed"]["seatYielded"]), ("settled", "interrupted", True))
        self.assertEqual(task["seatYields"][-1]["reason"], "yielded its seat after 30 idle minutes: " + step)
        self.assertTrue(seat_yield.resting(state, 7, later + seat_yield.REST), "no lead has anything to do while nothing changed")
        self.assertFalse(seat_yield.resting(state, 7, later + seat_yield.HELD_REST), "then a lead looks at it again")
        task["correction"] = "c" * 64
        self.assertFalse(seat_yield.resting(state, 7, later + 10), "a change of state ends the rest at once")
        self.assertIn("while the process held its next step", seat_yield.brief_note(state, 7))
        with self.subTest("a stage the process carries is never stopped and needs no team until it leaves that stage"):
            state = seated()
            lead, task = state["actions"]["lead"], state["tasks"]["7"]
            task["stage"] = "verify-task-completion"
            words = "the process is at verify-task-completion and has not moved it"
            for name in ("lead", "lead2"):
                self.assertEqual(seat_yield.give_up(state, state["actions"].setdefault(name, dict(lead, id=name)), words, NOW, kind="process"), "yielded")
            self.assertEqual((task["stage"], len(task["seatYields"]), "ownerDecision" in task), ("verify-task-completion", 2, False))
            self.assertTrue(seat_yield.resting(state, 7, NOW + 10 * seat_yield.HELD_REST))
            # its hosted checks finished and the check answers with the security review: a team step is owed
            task.update(publication=dict(pr=700, head="5" * 40), completionCheck=dict(next="await-task-checks", head="5" * 40, checks=["verify"]))
            self.assertTrue(seat_yield.resting(state, 7, NOW + 10), "hosted checks are the process's wait")
            task["completionCheck"] = dict(next="review-task-security", head="5" * 40, pr=700)
            self.assertFalse(seat_yield.resting(state, 7, NOW + 10), "the review is a step a team owes: queued, not left resting")
            task.update(active="s1")
            self.assertTrue(seat_yield.resting(state, 7, NOW + 10), "the review is out")
            for name in ("publication", "completionCheck", "active"):
                task.pop(name)
            task["stage"] = "complete"
            self.assertTrue(seat_yield.resting(state, 7, NOW + 10), "a finished Task waits for its review without a lead")
            task["stage"] = "development"
            self.assertFalse(seat_yield.resting(state, 7, NOW + 10))
        with self.subTest("a pull request that is measured again keeps what its yields recorded"):
            from kit.runtime.scope_intake import carry_history
            previous = dict(head="h", seatYields=[dict(step="x", mark="y", at=5, reason="r")], slotWait=5, slotYielded=5)
            receipt = dict(head="h")
            carry_history(receipt, previous, dict(next="measure"), {}, state, 7)
            self.assertEqual((receipt["seatYields"], receipt["slotWait"], receipt["slotYielded"]), (previous["seatYields"], 5, 5))

    def test_the_same_state_twice_goes_to_the_governor_with_the_scope_its_drafts_asked_for(self):
        import hashlib
        import json
        import os
        import tempfile
        from kit.runtime import stop_rulings
        from kit.runtime.dispatch import uncounted
        from kit.runtime.worker_receipts import unread_settle
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        cfg = dict(project="r", checkoutRoot=root.name)
        state, lead = self.state, self.lead
        task = state["tasks"]["7"]
        task["idleReplacements"] = dict(plan=2, refinement=2)
        task.update(scopeDecision="d1", scopeDecisions=dict(d1=dict(resources=dict(files=["infra/main.tf"]))))
        turn = lambda name, lead: dict(id=name, issue=7, stage="refinement", status="launched", epoch=1, terminal="t2",
                                       cause="after/x", architectRequest=dict(lead=lead, selfStage="refinement"))
        first, second = "a" * 64, "b" * 64
        state["actions"][first] = turn(first, "lead")
        state["stages"]["7/refinement"] = [first]
        self.assertEqual(seat_yield.give_up(state, lead, "your refinement assignment is ready. Its settle was refused", NOW, cfg=cfg), "yielded")
        self.assertTrue(uncounted(state["actions"][first]), "a turn the process ended with the seat uses up no turn")
        review = dict(id="c" * 64, issue=7, stage="conformance", status="launched", epoch=1, recheck=dict(head="h1"))
        state["actions"][review["id"]] = review
        seat_yield.end_turns(state, lead, NOW, ends=(review["id"],))
        self.assertEqual(task["rechecks"], dict(conformance=dict(head="h1")), "a recheck the ended turn took is owed again")
        task.pop("rechecks")
        area = lambda key: Path(root.name) / (hashlib.sha256(b"r").hexdigest() + "-" + key)
        (area(second) / "outbox").mkdir(parents=True)
        (area(second) / "outbox/settle.json").write_text(json.dumps(dict(request=dict(assessment="e" * 64))))
        (area(second) / "outbox" / ("e" * 64 + ".assessment")).write_text(json.dumps(dict(text="plan")))
        state["actions"][second] = turn(second, "lead2")
        self.assertTrue(unread_settle(area(second), state["actions"][second]), "handed in without an acknowledgment: never read")
        self.assertFalse(unread_settle(area(second), dict(status="acknowledged")))
        self.assertGreaterEqual(seat_yield.wrote_since(area(second)), int(os.path.getmtime(area(second) / "outbox/settle.json")))
        self.assertEqual(seat_yield.wrote_since(area(first)), 0)
        state["stages"]["7/refinement"].append(second)
        state["actions"]["lead2"] = dict(lead, id="lead2", status="acknowledged")
        state["issueTeams"]["7"] = "lead2"
        task.pop("slotWait")
        with patch("kit.runtime.plans.extract_scope", return_value=["infra/main.tf", "infra/modules/compute/outputs.tf"]):
            done = seat_yield.give_up(state, state["actions"]["lead2"], "your refinement assignment is ready", NOW + 2000, cfg=cfg)
        own = task["ownerDecision"]
        self.assertEqual((done, task["stage"], own["scope"], own["stage"], own["resume"]),
                         ("stopped", "owner-decision", ["infra/modules/compute/outputs.tf"], "refinement", "plan"))
        self.assertIn("needs infra/modules/compute/outputs.tf beyond its recorded scope decision", own["reason"])
        packet = stop_rulings.case(dict(project="r"), state, 7, task, own, words=lambda *a: "{}", load=lambda action: {})
        self.assertEqual(packet["options"][0], stop_rulings.GRANT_SCOPE)
        # The next own turn is briefed with the draft and the command, and the next lead is not sent to the ended turn.
        task.update(stage="plan")
        task["seatYields"][-1]["reason"] = seat_yield.reason("your refinement assignment bbbbbbbbbbbb is ready in this session: read x", 900)
        grant = Path(root.name) / "grant"
        grant.mkdir()
        with patch("kit.runtime.plans.extract_scope", return_value=["infra/modules/compute/outputs.tf"]):
            note = seat_yield.stage_note(cfg, state, dict(issue=7, stage="refinement"), grant)
            told = seat_yield.brief_note(state, 7, cfg)
        self.assertEqual((grant / "yielded-draft.md").read_text(), "plan")
        self.assertIn("/run/process-grant/yielded-draft.md", note)
        self.assertIn("process-director amend-plan-scope 7 --add infra/modules/compute/outputs.tf --reason", note)
        self.assertIn("amend-plan-scope 7 --add infra/modules/compute/outputs.tf", told)
        self.assertNotIn("bbbbbbbbbbbb", told)
        self.assertIn("ended with its seat and is not yours", told)
        self.assertEqual(seat_yield.stage_note(cfg, state, dict(issue=7, stage="completion"), grant), "")

    def test_a_lead_that_is_refused_its_seat_is_logged_once_until_the_answer_changes(self):
        import contextlib
        import io
        from concurrent.futures import Future

        def failed(text):
            job = Future()
            job.set_exception(CapacityFull(text))
            return job
        channel = SimpleNamespace(store=SimpleNamespace(read=lambda: (0, None)), mailbox_jobs={})
        log = io.StringIO()
        with contextlib.redirect_stderr(log):
            for text in ("the queue goes first", "the queue goes first", "project issue cap reached"):
                channel.mailbox_jobs["lead"] = failed(text)
                issue_team.service(channel)
            done = Future()
            done.set_result(None)
            channel.mailbox_jobs["lead"] = done
            issue_team.service(channel)
            channel.mailbox_jobs["lead"] = failed("the queue goes first")
            issue_team.service(channel)
        self.assertEqual(log.getvalue().splitlines(), ["Issue architect mailbox lead CapacityFull the queue goes first",
                                                       "Issue architect mailbox lead CapacityFull project issue cap reached",
                                                       "Issue architect mailbox lead CapacityFull the queue goes first"])


if __name__ == "__main__":
    unittest.main()
