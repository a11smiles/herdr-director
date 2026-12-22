"""A Task's claim on files is read as the files it holds that its approved scope still lists, so a row narrowed before
claims were trimmed at narrowing (stale claims, no further narrowing) stops holding other Tasks back at once."""
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from kit.runtime import admission
from kit.runtime.admission import FilesHeld, check_files, claimed_files, files_free, held_by

STALE = ["a.ts", "b.ts", "c.ts", "d.ts", "e.ts"]


def world(scope=("a.ts", "b.ts"), claimed=tuple(STALE), active=None, resources=True, hot=()):
    """Task 12 (at plan, scope narrowed to `scope`) still records `claimed`; Task 11 and Task 13 wait behind it."""
    row = dict(stage="plan", active=active, slotWait=None, iterationStart="2026-12-01",
               launchAdmission=dict(policy="launch-rules", hotFiles=list(hot), writeFiles=list(claimed)))
    if resources:
        row["resources"] = dict(files=list(scope), sql=False, heavy=False)
    waiting = lambda: dict(stage="development", active=None, slotWait=5, iterationStart="2026-12-01",
                           launchAdmission=dict(policy="launch-rules", hotFiles=[], writeFiles=["z.ts"]))
    state = dict(project="o/r", epoch=1, landedTasks={}, actions={}, issueTeams={}, tasks={"11": waiting(), "12": row, "13": waiting()},
                 fileWaits={"11": dict(since=1, files=["d.ts"], lead="gone", role="developer")})
    state["actions"]["w12"] = dict(id="w12", issue=12, stage="development", status="sent")   # a claim holds only while a turn writes
    if active:
        state["actions"][active] = dict(id=active, issue=12, stage="development", status="acknowledged")
    return state


def check(state, names=("d.ts",)):
    with tempfile.TemporaryDirectory() as root:
        return check_files(dict(root=root, project={}), state, 11, list(names))


class StaleClaimsRead(unittest.TestCase):
    def test_a_row_narrowed_before_claims_were_trimmed_holds_nobody_back(self):
        state = world()
        self.assertEqual((held_by(state, 11, ["d.ts"]), files_free(state, 11, ["d.ts"], 100), claimed_files(state["tasks"]["12"])),
                         (None, True, ["a.ts", "b.ts"]))
        self.assertEqual(check(state), (["d.ts"], []))

    def test_a_claim_inside_the_scope_still_holds(self):
        state = world()
        self.assertEqual(held_by(state, 11, ["a.ts"]), 12)
        with self.assertRaises(FilesHeld):
            check(state, ["a.ts"])

    def test_a_hot_claim_outside_the_scope_is_dropped_too(self):
        state = world(hot=["d.ts"])
        self.assertEqual(check(state), (["d.ts"], []))

    def test_a_row_whose_claims_are_all_in_scope_reads_unchanged(self):
        state = world(claimed=("a.ts", "b.ts"))
        self.assertEqual([held_by(state, 11, [name]) for name in ("a.ts", "b.ts", "c.ts")], [12, 12, None])

    def test_a_row_without_a_recorded_scope_keeps_every_claim(self):
        state = world(resources=False)
        self.assertEqual((claimed_files(state["tasks"]["12"]), held_by(state, 11, ["d.ts"])), (STALE, 12))

    def test_a_turn_out_keeps_a_claim_outside_the_scope_and_says_so_once(self):
        state = world(active="act1")
        with self.assertLogs("kit.runtime.admission", "WARNING") as logged:
            self.assertEqual(claimed_files(state["tasks"]["12"]), STALE)
            claimed_files(state["tasks"]["12"])
        self.assertEqual(len(logged.records), 1)
        self.assertEqual(held_by(state, 11, ["d.ts"]), 12)

    def test_a_claim_is_kept_while_a_scope_entry_has_no_equal_claim_for_it_may_be_that_entry_under_another_name(self):
        """A symlinked scope entry is claimed under its resolved name: with no root to resolve it, an unmatched claim
        is dropped only when every scope entry already has an equal claim."""
        state = world(scope=("link/a.ts", "b.ts"), claimed=("real/a.ts", "b.ts", "d.ts"))
        self.assertEqual([held_by(state, 11, [name]) for name in ("real/a.ts", "d.ts")], [12, 12])

    def test_reading_never_writes_the_row(self):
        state = world()
        before = deepcopy(state)
        files_free(state, 11, ["d.ts"], 100)
        check(state)
        self.assertEqual(state, before)

    def test_the_saved_shape_of_a_narrowed_task_at_plan_frees_the_waiting_tasks(self):
        """The shape recorded live: the narrowed Task at plan with no turn, five claims, two scope entries."""
        state = world(scope=("p/one.ts", "p/two.ts"), claimed=("p/one.ts", "p/two.ts", "q/a.ts", "q/b.ts", "q/c.ts"))
        state["tasks"]["12"]["launchAdmission"].update(requiresStart=True, source="lead")
        self.assertEqual([files_free(state, n, ["q/a.ts", "q/c.ts"], 100) for n in (11, 13)], [True, True])
