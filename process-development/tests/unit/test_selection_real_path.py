"""The selection that decides from facts, run over the real measuring and registering code (readiness, start groups,
registration, seats and kept slots) with a journal that is written, answers exactly as the loop it replaced
(select_next_reference): the same result, journal, interleaved calls and journal writes, and lines said. The two things that
differ on purpose are asserted as such."""
import collections
import copy
import io
import random
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import director, scope_intake as si
from kit.runtime.broker import CapacityFull
from kit.runtime.dispatch import Refused, new_state
from kit.runtime.journal import Conflict
from test_effects import MemoryStore

W, L = "2026-12-01", "2027-01-01"
FAIL = [Refused("held"), Conflict("busy"), OSError("gone"), KeyError("x"), ValueError("x"), RuntimeError("x")]
MODES = ["own", "own", "own", "own", "filtered", "refresh", "repair"]


def world(rng):
    """One generated pass over the real code: rows with readiness, pull requests and declared files; blockers; existing
    pull requests with receipts; seated teams; a cap of 1 to 4."""
    pool = rng.sample(range(11, 60), 14)
    take = lambda low, high: [pool.pop() for _ in range(rng.randint(low, high))]
    rows, others, existing, reg = take(1, 6), take(0, 2), take(0, 2), take(0, 2)
    state = new_state("r")
    state.update(epoch=1, project="r", owner=dict(machine="host", terminal="t1"),
                 scopeIntake={"issue": 10, "since": "2026-12-01T00:00:00+00:00"})
    state["tasks"], state["migrationInventory"] = {}, {}
    iteration = lambda: rng.choice(["w", "w", "l"])
    queue = dict(iteration="w", starts={"w": W, "l": L}, titles={"w": "Week"}, finished=[],
                 issues=[dict(issue=n, parent=rng.choice([9, 9, 8]), status=rng.choice(["Todo", "Todo", "Todo", "Not Ready"]),
                              iteration=iteration()) for n in rows],
                 others=[dict(issue=n, parent=9, status="Todo", iteration=iteration()) for n in others],
                 existing=[dict(issue=n, parent=9, status="In Progress", iteration=iteration()) for n in existing])
    for key in rng.sample(["900", "901"], rng.choice([0, 1, 1, 2])):
        state["tasks"][key] = dict(stage="owner-decision", active=None, slotEpoch=1, scope_evidence="e",
                                   ownerDecision=dict(waitsOnTasks=rng.sample(rows + others + reg + [98], rng.randint(1, 2)), ask=False))
    for number in reg:
        state["tasks"][str(number)] = dict(stage=rng.choice(["plan", "plan", "owner-decision"]), active=None, slotEpoch=1,
                                           scope_evidence="e", iterationStart=rng.choice([W, L]))
        if rng.random() < .4:
            state["tasks"][str(number)]["slotWait"] = 3 + number
    for row in queue["existing"] + [r for r in queue["issues"] if rng.random() < .25]:
        entry = dict(next="resume-existing-pr", pr=5, head="h", observedAt=990,
                     row=row if rng.random() < .4 else dict(row, status="Old"))
        if rng.random() < .5:
            entry["slotWait"] = 5 + row["issue"]
        if rng.random() < .5:
            entry["iterationStart"] = rng.choice([W, L])
        if rng.random() < .15:
            entry["ownerDecision"] = dict(pr=5, head="h")
        state["migrationInventory"][str(row["issue"])] = entry
    for number in rng.sample(rows + others + reg, min(rng.randint(0, 2), len(rows + others + reg))):
        state.setdefault("slotLent", {})[str(number)] = dict(reason="an old reason", at=1)
    for number in [n for n in rows + existing if rng.random() < .12]:
        state.setdefault("issueTeams", {})[str(number)] = "lead%d" % number
        state.setdefault("actions", {})["lead%d" % number] = dict(status="running", epoch=1, issue=number)
    claimed = {int(key) for key in state["tasks"]}
    script = {}
    for number in rows + others + existing:
        script[number] = dict(
            ready=rng.choice([True] * 5 + [False, False, rng.choice(FAIL)]), pulls=rng.choice([0, 0, 0, 1]), files=rng.random() < .2,
            blockers=rng.sample(rows + others, min(rng.randint(0, 2), len(rows + others))) if rng.random() < .85 else rng.choice(FAIL),
            rec=rng.choice(["ok", "ok", "refresh", rng.choice(FAIL)]))
    return state, queue, claimed, script, rng.randint(1, 4), rng.choice(MODES), rng.choice([0, 0, 7])


class Store(MemoryStore):
    def append(self, base, state):
        self.log.append(("append", tuple(sorted((k, v.get("reason")) for k, v in state.get("slotLent", {}).items())),
                         tuple(sorted(state.get("tasks", {})))))
        return super().append(base, state)


def run(select, state, queue, claimed, script, cap, mode, tick, root):
    """One pass of `select` over a copy of the world: what it returned, left in the journal, called and wrote in order, said."""
    calls, store, now = [], Store(), [1000]
    store.log, store.state = calls, copy.deepcopy(state)
    def observe(binding, row):
        now[0] += tick
        calls.append(("observe", row["issue"]))
        return dict(id="n", state="OPEN", createdAt="2026-12-02T00:00:00Z", body="x",
                    closedByPullRequestsReferences=dict(totalCount=script[row["issue"]]["pulls"])), ["One result"]
    def ready(root, issue):
        calls.append(("ready", issue))
        how = script[issue]["ready"]
        if isinstance(how, BaseException):
            raise how
        return how
    def blockers(binding, issue):
        calls.append(("blockers", issue))
        how = script[issue]["blockers"]
        if isinstance(how, BaseException):
            raise how
        return how
    def reconcile(ctx, row, task, criteria):
        issue = row["issue"]
        calls.append(("reconcile", issue))
        how = script[issue]["rec"]
        if isinstance(how, BaseException):
            raise how
        if how == "refresh":
            return dict(next="refresh-selection", issue=issue)
        tip, current = ctx.store.read()
        entry = dict(current.get("migrationInventory", {}).get(str(issue), {}), next="resume-existing-pr", pr=5, head="h2",
                     row=row, observedAt=int(ctx.clock()))
        if how == "wait":
            entry["ownerDecision"] = dict(pr=5, head="h2")
        else:
            entry.pop("ownerDecision", None)
        current.setdefault("migrationInventory", {})[str(issue)] = entry
        ctx.store.append(tip, current)
        return dict(issue=issue, **{k: v for k, v in entry.items() if k != "row"})
    real_register = si.register_once
    def register_once(ctx, issue, candidates):
        calls.append(("register", issue, tuple(c[0]["issue"] for c in candidates)))
        return None if script[issue]["files"] else real_register(ctx, issue, candidates)
    for memory in (director.WORKING, director.BOARD, director.OFFERED, director.ASKED, si.SELECTION_LOG, si.PASSED):
        memory.clear()
    said = io.StringIO()
    options = dict(observe=observe, ready=ready, clock=lambda: now[0], blockers=blockers, capacity=lambda: (cap, set()))
    shown = queue
    if mode == "filtered":
        shown = dict(queue, filtered=True)
    if mode == "refresh":
        options["refresh_pr"] = (queue["issues"][0]["issue"], 5, "h")
    if mode == "repair":
        options["repair_issue"] = queue["issues"][0]["issue"]
    if mode == "own" and cap % 2:
        options["origin"] = "origin-1"
    with patch("sys.stderr", said), patch.object(si, "reconcile_scope", reconcile), patch.object(si, "register_once", register_once), \
            patch.object(si, "select_next", select), patch("time.time", return_value=1000), \
            patch.object(si, "save_bytes", lambda path, data: "ev"), patch.object(si, "unready_gaps", lambda ctx, issue: []):
        try:
            result = si.register_selected(dict(machine="host", witness=root + "/head"), store, dict(slug="r", root=root),
                                          shown, set(claimed), 1, lambda: True, **options)
        except BaseException as error:
            result = ("raised", type(error).__name__, str(error)[:90])
    for lent in store.state.get("slotLent", {}).values():
        lent["at"] = 0
    return dict(result=result, state=store.state, calls=calls, said=said.getvalue(), offered=bool(director.OFFERED),
                working=dict(director.WORKING), board=dict(director.BOARD))


def outcome(found):
    return found[1] if isinstance(found, tuple) else found.get("next")


class RealPathTests(unittest.TestCase):
    def passes(self, seed, count):
        rng = random.Random(seed)
        seen, differ = collections.Counter(), []
        with tempfile.TemporaryDirectory() as root:
            for number in range(count):
                setup = world(rng)
                old = run(si.select_next_reference, *setup, root)
                new = run(si.select_next, *setup, root)
                seen[(setup[5], outcome(old["result"]))] += 1
                if isinstance(new["result"], tuple):
                    self.assertEqual(new["result"][1], "CapacityFull", number)
                if old != new:
                    differ.append((number, setup, old, new))
        return seen, differ

    def test_the_real_measuring_registering_and_seating_answer_as_the_loop_did_on_generated_passes(self):
        seen, differ = self.passes(20261221, 6000)
        self.assertEqual([number for number, *_ in differ[:5]], [], f"{len(differ)} of 6000 passes differ")
        for kind in ("own", "filtered", "refresh", "repair"):
            self.assertTrue(any(mode == kind for mode, _ in seen), kind)
        self.assertGreater(sum(count for (_, found), count in seen.items() if found == "dispatch"), 250)
        self.assertGreater(sum(count for (_, found), count in seen.items() if found == "CapacityFull"), 20)

    def hand(self, receipt, rows, existing, script, mode, cap):
        state = new_state("r")
        state.update(epoch=1, project="r", owner=dict(machine="host", terminal="t1"),
                     scopeIntake={"issue": 10, "since": "2026-12-01T00:00:00+00:00"})
        state["tasks"], state["migrationInventory"] = {}, receipt
        queue = dict(iteration="w", starts={"w": W, "l": L}, titles={"w": "Week"}, finished=[],
                     issues=[dict(issue=n, parent=9, status="Todo", iteration="w") for n in rows], others=[],
                     existing=[dict(issue=n, parent=9, status="In Progress", iteration="l") for n in existing])
        full = {n: dict(dict(ready=True, pulls=0, files=False, blockers=[], rec="ok"), **script.get(n, {})) for n in rows + existing}
        with tempfile.TemporaryDirectory() as root:
            return [run(select, state, queue, set(), full, cap, mode, 0, root) for select in (si.select_next_reference, si.select_next)]

    def test_a_queued_existing_pr_that_the_passes_own_measurement_parks_is_not_seated(self):
        # accepted difference: the loop seated the slot-queued PR from the receipt it read before measuring it
        receipt = {"22": dict(next="resume-existing-pr", pr=5, head="h", observedAt=990, slotWait=27, iterationStart=L,
                              row=dict(issue=22, parent=9, status="Old", iteration="l"))}
        old, new = self.hand(receipt, [51], [22], {51: dict(ready=False), 22: dict(rec="wait")}, "own", 4)
        self.assertEqual((old["result"].get("issue"), old["result"]["next"]), (22, "resume-existing-pr"))
        self.assertEqual(new["result"]["next"], "correct-task-readiness")
        self.assertEqual([call for call in new["calls"] if call[0] == "reconcile"], [("reconcile", 22)])

    def test_the_closing_refresh_does_not_measure_a_row_the_pass_reconciled_already(self):
        # accepted difference: the loop reconciled the stale receipt of the same PR a second time at the end of the pass
        receipt = {"22": dict(next="resume-existing-pr", pr=5, head="h", observedAt=0, ownerDecision=dict(pr=5, head="h"))}
        old, new = self.hand(receipt, [22], [], {22: dict(rec="wait", pulls=1)}, "filtered", 1)
        self.assertEqual(old["result"], new["result"])
        self.assertEqual([call[0] for call in old["calls"] if call[0] == "reconcile"], ["reconcile", "reconcile"])
        self.assertEqual([call[0] for call in new["calls"] if call[0] == "reconcile"], ["reconcile"])

    def test_a_queued_existing_pr_that_the_passes_own_measurement_unparks_is_seated_and_the_earlier_row_is_still_passed_over(self):
        # accepted difference, the mirror of the first: the slot queue reads the receipt this pass left, and the Task is seated from it
        row = lambda n: dict(issue=n, parent=9, status="Old", iteration="l")
        receipt = {"33": dict(next="resume-existing-pr", pr=5, head="h", observedAt=990, slotWait=38, iterationStart=L, row=row(33)),
                   "35": dict(next="resume-existing-pr", pr=5, head="h", observedAt=990, slotWait=40,
                              ownerDecision=dict(pr=5, head="h"), row=row(35))}
        old, new = self.hand(receipt, [], [33, 35], {33: dict(rec=OSError("gone")), 35: dict(rec="ok")}, "own", 1)
        self.assertEqual((old["result"]["issue"], new["result"]["issue"]), (35, 35))
        self.assertIn("Passed over #33: could not be measured in this pass", old["said"])
        self.assertIn("Passed over #33: could not be measured in this pass", new["said"])
