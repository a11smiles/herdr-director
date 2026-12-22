"""A selection pass keeps what it measured about a Task that cannot start and measures it again only when something it depends on changed."""
import io
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import scope_intake, tracker
from kit.runtime.dispatch import new_state
from test_effects import MemoryStore, intake_context

ROW = dict(issue=30, status="Todo", parent=9, iteration="week")
TASK = dict(id="I", state="OPEN", createdAt="2026-12-05T00:00:00Z", body="", closedByPullRequestsReferences=dict(totalCount=0))
BLOCKED = dict(issue=30, ready=False, gaps=[dict(issue=30, reason="Condition 5 failed: blockers not merged or in the change the branch starts from: #29.")])


def stamps(blocker="a", own="a"):
    return {30: ["OPEN", own, "Todo"], 29: ["OPEN", blocker, "In Progress"], 9: ["OPEN", "p", None]}


class Measuring:
    """One project's passes over Task #30, which waits on #29, counting what each pass measured."""

    def __init__(self, root, clock=None):
        self.root, self.store, self.reads, self.now = root, MemoryStore(), [], [1000.0]
        self.store.state.update(owner=dict(machine="m"), scopeIntake=dict(issue=15, since="2026-12-01T00:00:00+00:00"))
        scope_intake.VERDICTS.clear()

    def pass_over(self, **marks):
        queue = dict(issues=[ROW], iteration="week", stamps=stamps(**marks))
        def measure(root, issue, **_):
            self.reads.append(issue)
            return BLOCKED
        ctx = intake_context(dict(witness=self.root + "/head", machine="m"), self.store, dict(slug="r", root=self.root),
                             queue, [], 1, lambda: True, observe=lambda *_: (TASK, ["AC1"]), clock=lambda: self.now[0])
        ctx.passed, ctx.unready, ctx.unreadable = [], [], {}
        with patch.object(tracker, "task_readiness", measure):
            return scope_intake.consider_row(ctx, ROW), ctx


class KeptVerdictTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(scope_intake.VERDICTS.clear)

    def test_a_task_that_cannot_start_is_not_measured_again_while_nothing_it_names_changed(self):
        with tempfile.TemporaryDirectory() as root:
            world = Measuring(root)
            first, one = world.pass_over()
            second, two = world.pass_over()
            self.assertEqual((first, second, world.reads), (None, None, [30]))
            self.assertEqual((one.passed, two.reused), (two.passed, 1))
            self.assertIn("#29", two.passed[0][1])

    def test_a_change_to_the_task_or_to_a_blocker_it_names_measures_it_again(self):
        with tempfile.TemporaryDirectory() as root:
            world = Measuring(root)
            world.pass_over()
            world.pass_over(blocker="b")
            world.pass_over(blocker="b", own="b")
            self.assertEqual(world.reads, [30, 30, 30])

    def test_a_kept_verdict_ends_after_its_lifetime(self):
        with tempfile.TemporaryDirectory() as root:
            world = Measuring(root)
            world.pass_over()
            world.now[0] += scope_intake.VERDICT_TTL - 1
            world.pass_over()
            world.now[0] += 2
            world.pass_over()
            self.assertEqual(world.reads, [30, 30])

    def test_a_scan_without_stamps_keeps_nothing(self):
        with tempfile.TemporaryDirectory() as root:
            world = Measuring(root)
            ctx = intake_context(dict(witness=root + "/head", machine="m"), world.store, dict(slug="r", root=root),
                                 dict(issues=[ROW], iteration="week"), [], 1, lambda: True)
            scope_intake.keep_verdict(ctx, ROW, "ready", [29], reasons=[])
            self.assertEqual((scope_intake.VERDICTS, scope_intake.kept_verdict(ctx, ROW, "ready")), ({}, None))


class OutOfTimeTests(unittest.TestCase):
    def test_a_pass_that_ran_out_of_time_says_how_many_candidates_wait_for_the_next_pass(self):
        from kit.runtime.scope_intake import select_next
        store = MemoryStore()
        store.state.update(owner=dict(machine="m"), scopeIntake=dict(issue=15, since="2026-12-01T00:00:00+00:00"))
        rows = [dict(issue=n, status="Todo", parent=9, iteration="week") for n in (30, 31, 32)]
        clock = [1000.0]
        def slow(*_):
            clock[0] += 90
            return False
        self.addCleanup(scope_intake.SWEPT.clear)
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as root, patch("sys.stderr", err):
            result = select_next(dict(witness=root + "/head", machine="m"), store, dict(slug="r", root=root),
                                       dict(issues=rows, iteration="week", starts={"week": "2026-12-01"}), [], 1, lambda: True,
                                       observe=lambda *_: (TASK, ["AC1"]), ready=slow, clock=lambda: clock[0],
                                       blockers=lambda *_: [])
        self.assertEqual(result["next"], "no-eligible-task")
        self.assertIn("2 candidates of the earliest open iteration are not measured yet (first #31) and the next pass goes on with them", err.getvalue())
        self.assertEqual(scope_intake.SWEPT["r"], {30})


class CycleRecordTests(unittest.TestCase):
    def test_the_cycle_record_is_applied_again_to_what_another_writer_left_when_it_loses_the_race(self):
        from kit.runtime.bootstrap import record
        from kit.runtime.journal import Conflict
        store = MemoryStore()
        store.state.update(owner=dict(machine="m"))
        append, lost = store.append, [2]
        def contested(tip, state):
            if lost[0]:
                lost[0] -= 1
                raise Conflict("another writer")
            return append(tip, state)
        store.append = contested
        seen = []
        result = record(store, dict(machine="m"), 1, lambda prior: seen.append(dict(prior)) or dict(prior, cycle=2))
        self.assertEqual((len(seen), result["cycle"], store.state["directorBootstrap"]["cycle"]), (3, 2, 2))


class SweepRecordTests(unittest.TestCase):
    def select(self, **options):
        from kit.runtime.scope_intake import select_next
        store = MemoryStore()
        store.state.update(owner=dict(machine="m"), scopeIntake=dict(issue=15, since="2026-12-01T00:00:00+00:00"))
        rows = [dict(issue=n, status="Todo", parent=9, iteration="week") for n in (30, 31)]
        with tempfile.TemporaryDirectory() as root, patch("sys.stderr", io.StringIO()):
            return select_next(dict(witness=root + "/head", machine="m"), store, dict(slug="r", root=root),
                               dict(issues=rows, iteration="week", starts={"week": "2026-12-01"}), [], 1, lambda: True,
                               observe=lambda *_: (TASK, ["AC1"]), ready=lambda *_: False, **options)

    def test_the_record_of_measured_candidates_survives_a_pass_that_is_not_the_projects_own_and_ends_when_one_measures_them_all(self):
        self.addCleanup(scope_intake.SWEPT.clear)
        scope_intake.SWEPT["r"] = {30}
        self.select()                          # a pass for one named Task, not the project's own choice
        self.assertEqual(scope_intake.SWEPT["r"], {30})
        self.select(blockers=lambda *_: [])    # the project's own pass measures every candidate
        self.assertNotIn("r", scope_intake.SWEPT)


def tearDownModule():
    """The selection passes here leave the board they read in the process's memory; the next test file starts without it."""
    from kit.runtime import director
    for memory in (director.WORKING, director.BOARD, director.OFFERED, director.ASKED):
        memory.clear()
