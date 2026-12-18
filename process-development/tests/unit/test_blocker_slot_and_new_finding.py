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
        # a released Task waits behind the blocker too
        state["tasks"]["8"] = dict(stage="qa", active=None, slotEpoch=1, scope_evidence="e", slotWait=5)
        self.assertEqual(slot_queue(state), [8])
        with self.assertRaises(CapacityFull) as waits:
            take(state, 8)
        self.assertIn("after Task #40, which Task #7 waits on", str(waits.exception))
        # with a second free slot the released Task is seated, and a new Task still is not
        take(state, 8, cap=4)
        with self.assertRaises(CapacityFull):
            take(state, 99, cap=4)

    def test_no_slot_is_kept_once_a_blocker_is_at_work_or_all_are_delivered(self):
        state = seats()
        state["tasks"]["40"] = dict(stage="plan", active=None, slotEpoch=1, scope_evidence="e")
        self.assertEqual(kept_slots(state, seated(state)), {})
        with self.assertRaises(CapacityFull) as full:
            take(state, 99)
        self.assertEqual(str(full.exception), "project issue cap reached")
        take(state, 99, cap=4)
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

    def test_selection_waits_for_the_review_that_makes_a_blocker_startable(self):
        store = MemoryStore()
        store.state.update(seats(), scopeIntake={"issue": 10, "since": "2026-12-01T00:00:00+00:00"})
        rows = [dict(issue=n, parent=9, status="Todo") for n in (30, 40)]
        asked = []
        def coverage(issue):
            asked.append(issue)
            ready = issue != 40
            return dict(issue=issue, ready=ready, requirement=9, next="ready" if ready else "await-requirement-review")
        def observe(binding, row):
            return dict(createdAt="2026-12-02T00:00:00Z", closedByPullRequestsReferences=dict(totalCount=0)), ["One result"]
        with tempfile.TemporaryDirectory() as root:
            result = register_selected(dict(machine="host", witness=root + "/head"), store, dict(slug="r", root=root),
                                       dict(issues=rows, iteration="week"), [1, 2, 7], 1, lambda: True, observe=observe,
                                       ready=lambda *_: True, coverage=coverage, blockers=lambda *_: [])
        # Task 30 is first in the queue and ready, and it is not taken: the blocker's review is awaited
        self.assertEqual((result["next"], result["blocker"], asked), ("await-requirement-review", 40, [40]))
        self.assertNotIn("30", store.state["tasks"])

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
