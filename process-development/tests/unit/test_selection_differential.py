"""The selection that decides from facts answers exactly as the selection loop it replaced (kept in the runtime as
select_next_reference, for this test only) on thousands of generated passes: the same answer, the same journal, the same
number of journal writes, the same measurements in the same order, and the same lines said."""
import copy
import io
import random
import subprocess
import unittest
from unittest.mock import patch

from kit.runtime import director, scope_intake
from kit.runtime.broker import CapacityFull
from kit.runtime.dispatch import Refused, new_state
from kit.runtime.journal import Conflict
from kit.runtime.scope_intake import Measure, register_selected
from test_effects import MemoryStore

WORKING, LATER = "2026-12-01", "2027-01-01"
FAILURES = [Refused("held"), Conflict("busy"), OSError("gone"), subprocess.CalledProcessError(1, "gh"), KeyError("x"),
            TypeError("x"), ValueError("x"), RuntimeError("x")]


class CountingStore(MemoryStore):
    appends = 0

    def append(self, base, state):
        self.appends += 1
        return super().append(base, state)


def world(rng):
    """One generated pass: the journal, the queue, who is claimed, and how each candidate answers when measured."""
    pool = rng.sample(range(11, 60), 16)
    take = lambda low, high: [pool.pop() for _ in range(min(len(pool), rng.randint(low, high)))]
    rows, others, existing, heads, registered = take(1, 6), take(0, 2), take(0, 2), take(0, 3), take(0, 2)
    state = new_state("r")
    state.update(epoch=1, project="r", owner=dict(machine="host", terminal="t1"),
                 scopeIntake={"issue": 10, "since": "2026-12-01T00:00:00+00:00"})
    state["tasks"], state["migrationInventory"] = {}, {}
    listed_nums = rows + others
    for key in rng.sample(["900", "901"], rng.choice([0, 1, 1, 2])):
        waits = rng.sample(listed_nums + registered + heads + [98, 99], min(rng.randint(1, 3), len(listed_nums + registered + heads) + 2))
        state["tasks"][key] = dict(stage="owner-decision", active=None, slotEpoch=1, scope_evidence="e",
                                   ownerDecision=dict(waitsOnTasks=waits, ask=False))
    for number in registered:
        state["tasks"][str(number)] = dict(stage="plan", active=None, slotEpoch=1, scope_evidence="e",
                                           iterationStart=rng.choice([WORKING, LATER, None]))
        if rng.random() < .4:
            state.setdefault("taskRecovery", {})[str(number)] = dict(issue=number, admissionHold="a hold " + str(number))
    iteration = lambda: rng.choice(["w", "w", "l"])
    queue = dict(iteration="w", starts={"w": WORKING, "l": LATER}, titles={"w": "Week"},
                 issues=[dict(issue=n, parent=9, status="Todo", iteration=iteration()) for n in rows],
                 others=[dict(issue=n, parent=9, status="Todo", iteration=iteration()) for n in others],
                 existing=[dict(issue=n, parent=9, status="In Progress", iteration=iteration()) for n in existing], finished=[])
    for row in queue["existing"]:
        state["migrationInventory"][str(row["issue"])] = dict(next="resume-existing-pr", pr=5, head="h",
                                                              row=row if rng.random() < .4 else dict(row, status="Old"))
    for number in heads:
        entry = dict(next="resume-existing-pr", slotWait=5 + number, pr=number, head="h", iterationStart=rng.choice([WORKING, LATER, None]))
        if rng.random() < .2:
            entry["ownerDecision"] = dict(pr=number, head="h")
        state["migrationInventory"][str(number)] = entry
    for number in rng.sample(rows + others + registered + [98], min(rng.randint(0, 3), len(rows + others + registered) + 1)):
        state.setdefault("slotLent", {})[str(number)] = dict(reason=rng.choice(["an old reason", "#5 belongs to a later iteration"]), at=1)
    seated = [n for n in rows if rng.random() < .1]
    for number in seated:
        state.setdefault("issueTeams", {})[str(number)] = "lead" + str(number)
        state.setdefault("actions", {})["lead" + str(number)] = dict(status="running", epoch=1, issue=number)
    claimed = {int(key) for key in state["tasks"]} | {n for n in rows if rng.random() < .08}
    script = {}
    def raiser():
        return ("raise", rng.choice(FAILURES))
    for number in rows + others:
        script[number] = dict(
            measure=rng.choice([("ready",)] * 5 + [("unready",), ("unready",), ("held-by-ancestor",), ("legacy",), ("unreadable",),
                                                   ("review", "correct-task-readiness"), ("review", "await-requirement-review"),
                                                   ("result",), ("waiting",), ("refresh",), ("unready-then-raise", rng.choice(FAILURES)), raiser(), raiser()]),
            register=rng.choice([("ok",)] * 5 + [("none",), ("refresh",), ("capfull",) if rng.random() < .3 else ("none",), raiser()]),
            blockers=rng.sample(rows + others + [98], min(rng.randint(0, 3), len(rows + others) + 1)) if rng.random() < .8 else raiser())
    for number in existing:
        script[number] = dict(
            reconcile=rng.choice([("result",), ("result",), ("waiting",), ("refresh",), raiser(), ("capfull",) if rng.random() < .3 else ("refresh",)]),
            observe=rng.choice([("ok",)] * 6 + [raiser()]))
    return state, queue, claimed, script


def run(select, state, queue, claimed, script, *, filtered=False, tick=0):
    """One pass of `select` over a copy of the world, with the measurements answered by the script: what it returned, what
    it left in the journal, how it wrote, what it measured and in which order, and what it said."""
    store = CountingStore()
    store.state = copy.deepcopy(state)
    calls, said, now = [], io.StringIO(), [1000]
    def measure_row(ctx, row):
        issue = row["issue"]
        how = script[issue]["measure"]
        if len(calls) > 3000:
            raise KeyboardInterrupt("the pass does not end")     # a livelock fails the test and does not hang it
        now[0] += tick      # the clock moves while a pass measures: a slow scan is no reason to measure anything twice
        if issue in ctx.seated:
            ctx.passes(issue, "its team is already at work")
            return Measure(True)
        calls.append(("measure", issue))
        if how[0] == "raise":
            raise how[1]
        if how[0] in ("unready", "unready-then-raise", "unreadable", "held-by-ancestor"):
            if how[0] != "held-by-ancestor":
                ctx.unready.append(issue)
            if how[0] == "unreadable":
                ctx.unreadable[issue] = "cannot be read"
            ctx.passes(issue, "it is not ready" if how[0] != "unreadable" else "cannot be read")
            if how[0] == "unready-then-raise":
                raise how[1]
            return Measure(True)
        if how[0] == "legacy":
            ctx.legacy.append(issue)
            ctx.passes(issue, "it has earlier delivery history to reconcile")
            return Measure(True)
        if how[0] == "review":
            ctx.pending.append(dict(issue=issue, ready=False, next=how[1], gaps=[dict(reason="a gap")]))
            ctx.passes(issue, how[1] + " (a gap)")
            return Measure(True)
        if how[0] == "result":
            return Measure(True, dict(next="dispatch", issue=issue))
        if how[0] == "waiting":
            return Measure(True, dict(next="resume-existing-pr", issue=issue, pr=1, head="h", ownerDecision=dict(pr=1, head="h")))
        if how[0] == "refresh":
            return Measure(True, dict(next="refresh-selection", issue=issue))
        return Measure(False, dict(id="n"), ["One result"])
    def hand_out_row(ctx, row, task, criteria):
        issue = row["issue"]
        how = script[issue]["register"]
        calls.append(("register", issue))
        if how[0] == "raise":
            raise how[1]
        if how[0] == "capfull":
            raise CapacityFull("project issue cap reached")
        if how[0] == "none":
            ctx.passes(issue, "a file it declares is claimed by work under way")
            return None
        if how[0] == "refresh":
            return dict(next="refresh-selection", issue=issue)
        return dict(next="dispatch", issue=issue)
    def reconcile_scope(ctx, row, task, criteria):
        issue = row["issue"]
        how = script[issue]["reconcile"]
        calls.append(("reconcile", issue))
        if how[0] == "raise":
            raise how[1]
        if how[0] == "capfull":
            raise CapacityFull("project issue cap reached")
        if how[0] == "none":
            return None
        if how[0] == "refresh":
            return dict(next="refresh-selection", issue=issue)
        if how[0] == "waiting":
            return dict(next="resume-existing-pr", issue=issue, pr=1, head="h", ownerDecision=dict(pr=1, head="h"))
        return dict(next="resume-existing-pr", issue=issue, pr=1, head="h")
    def observe(binding, row):
        calls.append(("observe", row["issue"]))
        how = script[row["issue"]]["observe"]
        if how[0] == "raise":
            raise how[1]
        return dict(id="n"), ["One result"]
    def blockers(binding, issue):
        calls.append(("blockers", issue))
        how = script[issue]["blockers"]
        if isinstance(how, tuple):
            raise how[1]
        return how
    for memory in (director.WORKING, director.BOARD, director.OFFERED, scope_intake.SELECTION_LOG, scope_intake.PASSED):
        memory.clear()
    options = dict(observe=observe, ready=lambda *_: True, clock=lambda: now[0], blockers=blockers)
    queue = dict(queue, filtered=True) if filtered else queue
    with patch("sys.stderr", said), patch.object(scope_intake, "measure_row", measure_row), \
            patch.object(scope_intake, "hand_out_row", hand_out_row), patch.object(scope_intake, "reconcile_scope", reconcile_scope), \
            patch.object(scope_intake, "select_next", select), patch("time.time", return_value=5000):
        try:
            result = register_selected(dict(machine="host", witness="/nowhere/head"), store, dict(slug="r", root="/nowhere"),
                                       queue, claimed, 1, lambda: True, **options)
        except BaseException as error:
            result = ("raised", type(error).__name__, str(error))
    for lent in store.state.get("slotLent", {}).values():
        if tick:
            lent["at"] = 0      # when a slot was lent is the clock of the moment, which a moving clock makes differ
    return dict(result=result, state=store.state, appends=store.appends, calls=calls, said=said.getvalue(),
                offered=dict(director.OFFERED), working=dict(director.WORKING), board=dict(director.BOARD))


class DifferentialTests(unittest.TestCase):
    def test_the_decision_from_facts_answers_as_the_loop_it_replaced_on_generated_passes(self):
        rng = random.Random(20261220)
        differences, picked, raised, lent = [], 0, 0, 0
        for number in range(2400):
            state, queue, claimed, script = world(rng)
            old = run(scope_intake.select_next_reference, state, queue, claimed, script)
            new = run(scope_intake.select_next, state, queue, claimed, script)
            picked += isinstance(old["result"], dict) and old["result"].get("next") in ("dispatch", "resume-existing-pr")
            raised += isinstance(old["result"], tuple)
            lent += bool(old["state"].get("slotLent"))
            if isinstance(new["result"], tuple):
                self.assertEqual(new["result"][1], "CapacityFull", number)
            if number % 4 == 0:
                # a selection narrowed to named Tasks, and a pass whose clock runs 2 s for each measurement
                old, new = (run(select, state, queue, claimed, script, filtered=True, tick=2)
                            for select in (scope_intake.select_next_reference, scope_intake.select_next))
            if old != new:
                differences.append((number, {key: (old[key], new[key]) for key in old if old[key] != new[key]}))
        self.assertEqual(differences[:3], [], f"{len(differences)} of 2400 passes differ")
        self.assertGreater(picked, 800)
        self.assertGreater(raised, 20)
        self.assertGreater(lent, 400)


class ReviewedFaultTests(unittest.TestCase):
    """The faults an independent review found in the first version of the separated selection."""
    def answer(self, rows, script, **held):
        state = new_state("r")
        state.update(epoch=1, project="r", owner=dict(machine="host", terminal="t1"),
                     scopeIntake={"issue": 10, "since": "2026-12-01T00:00:00+00:00"})
        state["tasks"] = {key: dict(stage="owner-decision", active=None, slotEpoch=1, scope_evidence="e",
                                    ownerDecision=dict(waitsOnTasks=waits, ask=False)) for key, waits in held.items()}
        queue = dict(iteration="w", starts={"w": WORKING}, titles={}, existing=[], others=[], finished=[],
                     issues=[dict(issue=n, parent=9, status="Todo", iteration="w") for n in rows])
        script = {n: {**dict(measure=("ready",), register=("ok",), blockers=[]), **script.get(n, {})} for n in rows}
        claimed = {int(key) for key in held}
        return [run(select, state, queue, claimed, script, tick=2)
                for select in (scope_intake.select_next_reference, scope_intake.select_next)]

    def test_a_slow_scan_of_forty_unready_rows_ends_and_measures_each_once_and_writes_what_the_loop_wrote(self):
        old, new = self.answer(range(31, 71), {n: dict(measure=("unready",)) for n in range(31, 71)})
        self.assertEqual(new["result"]["next"], "correct-task-readiness")
        self.assertEqual([call for call in new["calls"] if call[0] == "measure"], [("measure", n) for n in range(31, 71)])
        self.assertEqual((new["appends"], new["state"]), (old["appends"], old["state"]))

    def test_a_blocker_that_cannot_be_registered_lends_its_slot_and_the_next_task_is_seated_and_every_row_is_tried_once(self):
        old, new = self.answer([31, 32], {31: dict(register=("none",))}, **{"900": [31]})
        self.assertEqual(new["result"], dict(next="dispatch", issue=32))
        self.assertIn("claimed by work under way", new["state"]["slotLent"]["31"]["reason"])
        self.assertEqual(new, old)
        rows = list(range(31, 71))
        old, new = self.answer(rows, {n: dict(register=("none",)) for n in rows[:-1]})
        self.assertEqual((new["result"], new["appends"]), (dict(next="dispatch", issue=70), old["appends"]))

    def test_a_blocker_is_given_back_its_slot_only_after_it_was_handed_out_and_a_full_seat_ends_the_pass(self):
        old, new = self.answer([31, 32], {31: dict(register=("capfull",))}, **{"900": [31]})
        self.assertEqual(new["result"][:2], ("raised", "CapacityFull"))
        self.assertEqual(new, old)
        old, new = self.answer([31], {}, **{"900": [31]})
        self.assertEqual((new["result"], new["state"].get("slotLent")), (dict(next="dispatch", issue=31), old["state"].get("slotLent")))
