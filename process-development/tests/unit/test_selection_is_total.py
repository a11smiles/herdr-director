"""Selection never ends on a candidate it cannot measure or start: it is passed over and the next one is tried."""
import io
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import scope_intake
from kit.runtime.dispatch import Refused, new_state
from kit.runtime.journal import Conflict
from kit.runtime.scope_intake import register_selected
from test_effects import MemoryStore

# The documented order in which one pass offers the free seat to the five kinds of candidate when all can start:
# the blocker a held Task waits on, the queue head (an existing PR that waits for a slot), an existing PR row,
# an unstarted Task, and last the blocker of a later iteration.
ORDER = [123, 456, 789, 321, 654]
LENT, HEAD, EXISTING, UNSTARTED, LATER = ORDER
FAILURES = [Conflict("busy"), Refused("held"), OSError("gone"), subprocess.CalledProcessError(1, "gh"),
            KeyError("x"), TypeError("x"), ValueError("x"), RuntimeError("x")]
MODES = ["notready", "parked", "unregistered"] + FAILURES


class Pass:
    """One selection pass over the five candidates, each one startable unless the case says how it fails."""

    def __init__(self, failing=(), claimed=()):
        self.store = MemoryStore()
        state = new_state("r")
        state.update(epoch=1, owner=dict(machine="host", terminal="t1"),
                     scopeIntake={"issue": 10, "since": "2026-12-01T00:00:00+00:00"})
        state["tasks"] = {"999": dict(stage="owner-decision", active=None, slotEpoch=1, scope_evidence="e",
                                      ownerDecision=dict(waitsOnTasks=[LENT, LATER], ask=False))}
        state["migrationInventory"] = {str(HEAD): dict(next="resume-existing-pr", slotWait=5, pr=9, head="h",
                                                       iterationStart="2026-12-01")}
        self.how = dict(failing)
        if self.how.get(HEAD) == "parked":
            state["migrationInventory"][str(HEAD)]["ownerDecision"] = dict(pr=9, head="h")
        self.store.state.update(state)
        self.claimed = [999, *claimed]
        if self.how.get(HEAD) == "notready":
            # A queue head that cannot be seated is one an earlier pass of this loop already refused.
            self.claimed.append(HEAD)
        self.queue = dict(
            iteration="week", starts={"week": "2026-12-01", "later": "2027-01-01"},
            issues=[dict(issue=LENT, parent=9, status="Todo", iteration="week"),
                    dict(issue=UNSTARTED, parent=9, status="Todo", iteration="week"),
                    dict(issue=LATER, parent=9, status="Todo", iteration="later")],
            existing=[dict(issue=EXISTING, parent=9, status="In Progress", iteration="week")])

    def candidate(self, ctx, row):
        issue, how = row["issue"], self.how.get(row["issue"])
        if isinstance(how, BaseException):
            raise how
        if how == "notready":
            ctx.passes(issue, "not ready")
            return None
        if how == "parked":
            return dict(issue=issue, next="resume-existing-pr", pr=1, head="h", ownerDecision=dict(pr=1, head="h"))
        return dict(next="resume-existing-pr" if issue == EXISTING else "dispatch", issue=issue)

    def measure(self, ctx, row):
        # A Task that can be registered measures ready; whatever else is said of it is its measurement's answer.
        if self.how.get(row["issue"]) == "unregistered":
            return scope_intake.Measure(False, dict(id="n"), ["One result"])
        return scope_intake.Measure(True, self.candidate(ctx, row))

    def register(self, ctx, row, task, criteria):
        ctx.passes(row["issue"], "a file it declares is claimed by work under way")
        return None

    def select(self):
        observe = lambda binding, row: (dict(id="n"), ["One result"])
        with tempfile.TemporaryDirectory() as root, patch("sys.stderr", io.StringIO()), \
                patch.object(scope_intake, "measure_row", self.measure), patch.object(scope_intake, "hand_out_row", self.register), \
                patch.object(scope_intake, "reconcile_scope", lambda ctx, row, *_: self.candidate(ctx, row)):
            return register_selected(dict(machine="host", witness=root + "/head"), self.store, dict(slug="r", root=root),
                                     self.queue, self.claimed, 1, lambda: True, observe=observe, ready=lambda *_: True,
                                     blockers=lambda *_: [])


def reachable(failure, issue):
    """The queue head is taken from the journal and measures nothing, so it can only be not ready or parked."""
    if failure == "unregistered":
        return issue in (LENT, UNSTARTED, LATER)    # only a Task that is registered can fail to be
    return issue != HEAD or failure in ("notready", "parked")


class TotalSelectionTests(unittest.TestCase):
    def test_every_candidate_failing_in_every_way_never_ends_the_pass_nor_hides_the_next_startable_one(self):
        for position in ORDER:
            for failure in MODES:
                if not reachable(failure, position):
                    continue
                with self.subTest(position=position, failure=repr(failure)):
                    result = Pass({position: failure}).select()
                    expected = next(issue for issue in ORDER if issue != position)
                    self.assertEqual(result["issue"], expected)

    def test_the_first_startable_candidate_in_order_is_taken_however_many_in_front_of_it_fail(self):
        for failed in range(len(ORDER) + 1):
            for turn, failure in enumerate(MODES):
                front = {issue: MODES[(turn + step) % len(MODES)] for step, issue in enumerate(ORDER[:failed])}
                front = {issue: how if reachable(how, issue) else "notready" for issue, how in front.items()}
                with self.subTest(failed=failed, turn=turn):
                    result = Pass(front).select()
                    if failed == len(ORDER):
                        self.assertEqual(result["next"], "no-eligible-task")
                    else:
                        self.assertEqual(result["issue"], ORDER[failed])

    def test_three_free_seats_are_filled_with_three_distinct_tasks_behind_candidates_that_fail_every_way(self):
        for turn in range(len(MODES)):
            front = {LENT: MODES[turn], HEAD: "parked"}
            if not reachable(front[LENT], LENT):
                continue
            claimed, seated = [], []
            for _ in range(3):
                result = Pass(front, claimed).select()
                seated.append(result["issue"])
                claimed.append(result["issue"])
            with self.subTest(turn=turn):
                self.assertEqual(seated, [EXISTING, UNSTARTED, LATER])
