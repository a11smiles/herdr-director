"""A Task that a held Task waits on gets the next free team slot before anything else, and a review stage's turn
limit stops a loop on one finding, not a new finding."""
import copy
import tempfile
import unittest

from kit.runtime import owner_stop
from kit.runtime.admission import LaunchHeld
from kit.runtime.analyst import require_task_review
from kit.runtime.broker import CapacityFull, require_capacity
from kit.runtime.director import kept_slots, occupied_issues, require_slot, slot_queue
from kit.runtime.dispatch import acknowledge, last_turn, new_state, settle
from kit.runtime.scope_intake import register_selected
from test_effects import MemoryStore


def seats():
    """Tasks 1 and 2 at work under a cap of three, Task 7 held until Tasks 40 and 41 are delivered."""
    state = new_state("r")
    state.update(epoch=1, owner=dict(machine="host", terminal="t1"))
    state["tasks"] = {str(n): dict(stage="development", active=None, slotEpoch=1, scope_evidence="e") for n in (1, 2)}
    state["tasks"]["7"] = dict(stage="owner-decision", active=None, slotEpoch=1, scope_evidence="e",
                               ownerDecision=dict(waitsOnTasks=[40, 41], ask=False))
    return state


def seated(state):
    return occupied_issues(state, set())


def take(state, issue=None, cap=3, **options):
    return require_slot(state, seated(state), cap, issue, **options)


def review_turns(count, *, extra=0, stage="qa"):
    """Issue 7 with `count` settled review turns, the last one acknowledged and about to settle."""
    state = new_state("r")
    state["epoch"] = 1
    state["tasks"] = {"7": dict(stage=stage, active=None, criteria=["AC1"], **({"ownerTurns": {stage: extra}} if extra else {}))}
    for ordinal in range(1, count + 1):
        key = f"r{ordinal}"
        state["actions"][key] = dict(id=key, issue=7, stage=stage, ordinal=ordinal, epoch=1, status="settled",
                                     disposition="approved", cause=f"recheck/d{ordinal}", terminal="t1")
        state["stages"].setdefault(f"7/{stage}", []).append(key)
    state["actions"][f"r{count}"].update(status="acknowledged", disposition=None)
    return state, state["actions"][f"r{count}"]


class KeptSlotTests(unittest.TestCase):
    def test_the_free_slot_is_kept_for_the_task_a_held_task_waits_on(self):
        state = seats()
        self.assertEqual(kept_slots(state, seated(state)), {7: [40, 41]})
        # any other new Task, by whatever route it is seated, is refused the last free slot and told why
        with self.assertRaises(CapacityFull) as refused:
            take(state, 99)
        self.assertIn("kept for Task #40, which Task #7 waits on", str(refused.exception))
        # a selection that names no Task yet goes ahead, the blocker is seated, and so is work done on its behalf
        take(state)
        take(state, 40)
        take(state, 32, behalf=40)
        require_capacity(state, lambda: (3, set()), 32, behalf=40)
        with self.assertRaises(CapacityFull):
            require_capacity(state, lambda: (3, set()), 32, behalf=99)
        # a released Task is a started Task: it is seated before a fresh blocker
        state["tasks"]["8"] = dict(stage="qa", active=None, slotEpoch=1, scope_evidence="e", slotWait=5)
        self.assertEqual(slot_queue(state), [8])
        take(state, 8)
        # with a second free slot a new Task still is not seated
        with self.assertRaises(CapacityFull):
            take(state, 99, cap=4)

    def test_no_slot_is_kept_once_a_blocker_is_at_work_or_all_are_delivered(self):
        state = seats()
        state["tasks"]["40"] = dict(stage="plan", active=None, slotEpoch=1, scope_evidence="e")
        self.assertEqual(kept_slots(state, seated(state)), {})
        with self.assertRaises(CapacityFull) as full:
            take(state, 99)
        self.assertEqual(str(full.exception), "project issue cap reached")
        take(state, 99, cap=5)   # four Tasks are under way: a cap of four would refuse a fifth by the count
        # the first blocker landed and the second has no seat: a slot is kept for the second
        state["tasks"]["40"]["stage"] = "complete"
        self.assertEqual(kept_slots(state, seated(state)), {7: [41]})
        state["landedTasks"] = {"41": {}}
        self.assertEqual(kept_slots(state, seated(state)), {})
        # an existing PR held on a Task keeps a slot the same way
        state["migrationInventory"] = {"412": dict(ownerDecision=dict(waitsOnTasks=[589]))}
        self.assertEqual(kept_slots(state, seated(state)), {412: [589]})
        # and the cap itself still binds the blocker
        full = seats()
        full["tasks"]["3"] = dict(stage="development", active=None, slotEpoch=1, scope_evidence="e")
        with self.assertRaises(CapacityFull):
            take(full, 40)

    def test_a_kept_slot_is_lent_while_its_blocker_cannot_start_and_the_blocker_is_seated_first_once_it_can(self):
        import io
        from unittest.mock import patch
        store = MemoryStore()
        store.state.update(seats(), scopeIntake={"issue": 10, "since": "2026-12-01T00:00:00+00:00"}, epoch=1)
        rows = [dict(issue=n, parent=9, status="Todo") for n in (30, 40)]
        asked, startable = [], []
        def coverage(issue):
            asked.append(issue)
            ready = issue != 40 or bool(startable)
            return dict(issue=issue, ready=ready, requirement=9, next="ready" if ready else "correct-requirement",
                        gaps=[] if ready else [dict(reason="missing written acceptance criteria")])
        def observe(binding, row):
            return dict(createdAt="2026-12-02T00:00:00Z", closedByPullRequestsReferences=dict(totalCount=0)), ["One result"]
        def select(root, claimed, ready=lambda *_: True):
            with patch("sys.stderr", io.StringIO()) as log:
                result = register_selected(dict(machine="host", witness=root + "/head"), store, dict(slug="r", root=root),
                                           dict(issues=rows, iteration="week"), claimed, 1, lambda: True, observe=observe,
                                           ready=ready, coverage=coverage, blockers=lambda *_: [])
            return result, log.getvalue()
        with tempfile.TemporaryDirectory() as root:
            # the blocker is considered first, cannot start, and the next Task takes the slot instead of nobody
            result, said = select(root, [1, 2, 7])
            self.assertEqual((result["next"], result["issue"], asked), ("dispatch", 30, [40, 30]))
            self.assertEqual(store.state["slotLent"]["40"]["reason"], "correct-requirement (missing written acceptance criteria)")
            self.assertIn("Slot kept for #40 lent to #30: #40 is not startable "
                          "(correct-requirement (missing written acceptance criteria))", said)
            state = store.read()[1]
            # the other blocker is not in the queue at all, so it keeps no slot empty either
            self.assertIn("Slot kept for #41 lent to #30: #41 is not startable (it is not in the selection queue)", said)
            self.assertEqual((kept_slots(state, {1, 2}), kept_slots(state, {1, 2}, lent=False)), ({}, {7: [40, 41]}))
            # a queued Task is told nothing about the blockers any more
            state["tasks"]["8"] = dict(stage="qa", active=None, slotEpoch=1, scope_evidence="e", slotWait=5)
            state["tasks"].pop("30", None)
            take(state, 8)
            # once it can start selection seats it, and it keeps its slot again
            store.state = state
            startable.append(True)
            result, said = select(root, [1, 2, 7, 30])
            self.assertEqual((result["next"], result["issue"], "40" in store.state["slotLent"], said.count("lent")),
                             ("dispatch", 40, False, 0))
            # an existing pull request that waits for a slot is handed out in its turn though nothing about it changed
            startable.clear()
            store.state["migrationInventory"] = {"13": dict(next="resume-existing-pr", pr=44, head="a" * 40, slotWait=3, row=dict(issue=13))}
            result, said = select(root, [1, 2, 7, 30])
            self.assertEqual(result, dict(issue=13, next="resume-existing-pr", pr=44, head="a" * 40, slotWait=3))
            self.assertIn("Selected #13 from week: resume-existing-pr", said)
            self.assertEqual(select(root, [1, 2, 7, 13, 30])[0]["next"], "await-requirement-review")
            # the blocker asks for the seat itself: the started Task #8 in the queue goes before a fresh blocker
            with self.assertRaises(CapacityFull):
                take(store.read()[1], 40)
            # a registered blocker whose launch is held lends its slot too, and has it back when nothing holds the launch
            held = "Task #40 under Requirement #9 requires correct-requirement"
            store.state["tasks"]["40"] = dict(stage="plan", active=None, scope_evidence="e", criteria=["One result"])
            store.state["taskRecovery"] = {"40": dict(issue=40, next="dispatch", source="s", admissionHold=held)}
            _, said = select(root, [1, 2, 7, 13, 30, 40])
            self.assertEqual(store.state["slotLent"]["40"]["reason"], "its launch is held: " + held)
            self.assertIn("#40 is not startable (its launch is held: " + held + ")", said)
            self.assertEqual(kept_slots(store.read()[1], {1, 2}), {})
            # registered with a seat reserved, it holds that seat no longer while the slot is lent and no team has it
            reserved = store.read()[1]
            reserved["tasks"]["40"]["slotEpoch"] = 1
            self.assertNotIn(40, seated(reserved))
            self.assertIn(40, seated(dict(reserved, slotLent={})))
            store.state["taskRecovery"]["40"].pop("admissionHold")
            select(root, [1, 2, 7, 13, 30, 40])
            self.assertNotIn("40", store.state["slotLent"])
            # a readiness check that could not run for one adopted Task passes it over and the selection goes on
            from kit.runtime.dispatch import Refused
            def unreadable(folder, issue):
                raise Refused(f"readiness measurement unavailable for Task #{issue}")
            rows.insert(0, dict(issue=5, parent=9, status="Todo"))
            result, said = select(root, [1, 2, 7, 13, 30, 40], ready=unreadable)
            self.assertIn("Passed over #5: readiness measurement unavailable for Task #5", said)
            self.assertEqual((result["next"], result["items"]), ("correct-task-readiness", [dict(issue=5, gaps=[dict(
                issue=5, reason="readiness measurement unavailable for Task #5")])]))

    def test_the_review_asked_for_a_blocker_takes_the_kept_slot(self):
        store = MemoryStore()
        store.state.update(seats(), scopeIntake={"issue": 10, "since": "2026-12-01T00:00:00+00:00"})
        binding = dict(slug="r", root="/nowhere", project=dict(tracker=dict(requirementCoverage=True)))
        measured = dict(ready=True, gaps=[], size=dict(requirement=32))
        seen = []
        def assess(cfg, store_, binding_, number, enabled, capacity, *, behalf=None):
            seen.append((number, behalf))
            require_capacity(store_.read()[1], capacity, number, behalf=behalf)
            return dict(requirement=number, ready=False, next="await-requirement-review")
        from unittest.mock import patch
        with patch("kit.runtime.analyst.assess", assess):
            with self.assertRaises(LaunchHeld) as held:
                require_task_review(dict(machine="host"), store, binding, 40, lambda: True, lambda: (3, set()),
                                    ready=lambda *_: measured)
            self.assertIn("Task #40 under Requirement #32 requires await-requirement-review", str(held.exception))
            self.assertEqual(seen, [(32, 40)])
            # a Task nothing waits on gets no such seat for its Requirement's review
            with self.assertRaises(CapacityFull):
                require_task_review(dict(machine="host"), store, binding, 99, lambda: True, lambda: (3, set()),
                                    ready=lambda *_: measured)


class NewFindingTests(unittest.TestCase):
    def test_a_new_finding_on_the_last_review_turn_returns_to_development_with_one_more_turn_per_stage(self):
        state, last = review_turns(5)
        state["actions"]["r1"].update(disposition="revision-required", finding="f1")
        last["finding"] = "f5"
        settle(state, "r5", 1, "revision-required")
        task = state["tasks"]["7"]
        self.assertEqual((last["disposition"], task["ownerTurns"]),
                         ("revision-required", dict(development=1, conformance=1, qa=1, completion=1)))
        self.assertEqual(task["findingExtensions"], [dict(receipt="r5", stage="qa", finding="f5", reason="new-finding")])
        # the added turn is now the last one; a second new finding extends once more, a third does not
        for ordinal, verdict in ((6, "revision-required"), (7, "exhausted")):
            key = f"r{ordinal}"
            state["actions"][key] = dict(id=key, issue=7, stage="qa", ordinal=ordinal, epoch=1, status="acknowledged",
                                         cause="recheck/x", terminal="t1", finding=f"f{ordinal}")
            state["stages"]["7/qa"].append(key)
            self.assertTrue(last_turn(state, state["actions"][key]))
            settle(state, key, 1, "revision-required")
            self.assertEqual(state["actions"][key]["disposition"], verdict)
        self.assertEqual(([row["receipt"] for row in task["findingExtensions"]], task["ownerTurns"]["qa"]), (["r5", "r6"], 2))

    def test_the_same_finding_again_ends_the_stage_unless_a_gate_correction_made_the_work(self):
        state, last = review_turns(5)
        state["actions"]["r2"].update(disposition="revision-required", finding="same")
        last["finding"] = "same"
        repeated = copy.deepcopy(state)
        settle(repeated, "r5", 1, "revision-required")
        self.assertEqual(repeated["actions"]["r5"]["disposition"], "exhausted")
        self.assertNotIn("findingExtensions", repeated["tasks"]["7"])
        # the rejected work came from a correction the process dispatched for a delivery-gate finding
        state["actions"]["d5"] = dict(id="d5", issue=7, stage="development", ordinal=4, status="settled", gateEvidence="g" * 64)
        settle(state, "r5", 1, "revision-required")
        self.assertEqual((last["disposition"], state["tasks"]["7"]["findingExtensions"][0]["reason"]),
                         ("revision-required", "gate-correction"))
        # a verdict with no recorded finding, another stage, and an existing PR are left to the stage limit
        for label, change in (("no finding", lambda s: s["actions"]["r5"].pop("finding")),
                              ("development", lambda s: s["actions"]["r5"].update(stage="development")),
                              ("existing PR", lambda s: s.update(tasks={}))):
            with self.subTest(label):
                other, row = review_turns(5)
                row["finding"] = "new"
                change(other)
                settle(other, "r5", 1, "revision-required")
                self.assertEqual(row["disposition"], "exhausted")

    def test_a_turn_the_process_added_is_not_the_last_and_a_park_made_on_it_is_undone_into_the_slot_queue(self):
        # the gate correction gave the stage one more turn: the fifth turn is an ordinary rejection
        state, last = review_turns(5, extra=1)
        self.assertFalse(last_turn(state, last))
        settle(state, "r5", 1, "revision-required")
        self.assertEqual((last["disposition"], "findingExtensions" in state["tasks"]["7"]), ("revision-required", False))
        self.assertTrue(last_turn(state, dict(issue=7, stage="qa", ordinal=6)))
        # parked before this rule: the fifth turn was labelled exhausted although added turns were left
        parked, row = review_turns(5, extra=3)
        row.update(status="settled", disposition="exhausted", finding="f5", settledAt=9)
        task = parked["tasks"]["7"]
        task.update(stage="owner-decision", ownerDecision=dict(stage="qa", resume="qa", receipt="r5", reason="r", ask=True,
                                                               noticed=True, question="q"))
        parked["issueTeams"] = {"7": "lead"}
        parked["actions"]["lead"] = dict(id="lead", issue=7, stage="issue-team", epoch=1, status="settled", disposition="owner-decision")
        store = MemoryStore()
        store.state = parked
        store.state["owner"] = dict(machine="host", terminal="t1")
        told = []
        self.assertTrue(owner_stop.advance({}, store, {}, copy.deepcopy(parked), lambda: True, post=told.append, ask=told.append))
        task = store.state["tasks"]["7"]
        self.assertEqual((task["stage"], "ownerDecision" in task, bool(task["slotWait"]), told), ("qa", False, True, []))
        self.assertEqual((store.state["actions"]["r5"]["disposition"], store.state["actions"]["lead"]["disposition"]),
                         ("revision-required", "interrupted"))
        self.assertEqual((slot_queue(store.state), seated(store.state)), ([7], set()))
        self.assertTrue(owner_stop.stale(store.state, dict(issue=7), dict(action="owner-stop/r5")))


if __name__ == "__main__":
    unittest.main()
