"""A Task holds files against another only while it is WRITING them now (admission.writing): an open, unmerged pull request, a
published or parked or held Task, or one whose claims were released as merged, holds nothing. Selection, the sweep and the dispatch
guard answer from that one reading, so a Task freed by selection is admitted at dispatch and never returned again."""
import io
import tempfile
import unittest

from kit.runtime import admission
from kit.runtime import backlog_structure as bs
from kit.runtime import scope_intake, seat_yield
from kit.runtime.scope_intake import register_selected
from test_effects import MemoryStore

SINCE = "2026-12-01T00:00:00+00:00"
FRESH = dict(createdAt="2026-12-02T00:00:00Z", closedByPullRequestsReferences=dict(totalCount=0), body="")
MINE = ["src/a.py", "src/b.py"]
MERGE = {"f" * 64: dict(evidence="e" * 64, files=MINE, reason="merged")}


def task(stage, files=MINE, pr=None, **more):
    row = dict(stage=stage, active=None, criteria=["AC1"], resources=dict(files=list(files), sql=False, heavy=False),
               launchAdmission=dict(policy="launch-rules", writeFiles=list(files), hotFiles=[], requiresStart=False))
    if pr:
        row["publication"] = dict(pr=pr, head="h" * 40, merged=False)
    return dict(row, **more)


def turn(issue, status="sent", stage="development", **more):
    return dict(issue=issue, stage=stage, status=status, **more)


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = folder.name
        self.store = MemoryStore()
        self.store.state.update(owner=dict(machine="m"), scopeIntake=dict(issue=10, since=SINCE), epoch=1, actions={}, landedTasks={})
        self.binding = dict(slug="r", root=self.root, project=dict(director=dict(settings=dict(holdExistingBacklog=True))))

    @property
    def state(self):
        return self.store.state

    def tasks(self, **rows):
        self.state["tasks"] = rows

    def select(self):
        board = dict(iteration="week", issues=[dict(issue=484, parent=9, status="Planned")])
        options = dict(observe=lambda binding, row: (dict(FRESH), ["One result"]), ready=lambda *_: True, ancestor=lambda root, issue: "",
                       coverage=lambda n: dict(issue=n, ready=True, next="bug-task-ready"))
        return register_selected(dict(machine="m", witness=self.root + "/head"), self.store, self.binding, board, frozenset(), 1,
                                 lambda: True, **options)

    def sweep(self):
        out = io.StringIO()
        bs.return_blocked(self.store, dict(epoch=1, owner=self.state["owner"]), lambda: True, {}, out=out)
        return out.getvalue().splitlines()

    def asks(self):
        """The check a lead's developer dispatch of Task 484 passes (admission.claim_conflict, then check_files)."""
        admission.claim_conflict(self.state, 484)
        return admission.check_files(self.binding, self.state, 484, MINE)

    def why(self):
        return scope_intake.PASSED.get("r", {}).get(484, "")


class NotWriting(Base):
    """(a) the claimant has an open pull request but no turn that writes: it holds nothing."""
    STAGES = ("qa", "development", "review-task-security", "verify-task-completion", "complete")

    def waiter(self, claimant):
        self.tasks(**{"361": claimant, "484": task("development")})

    def test_the_dispatch_of_a_task_is_admitted_on_a_file_a_claimant_with_an_open_pull_request_shares(self):
        for stage in self.STAGES:
            with self.subTest(stage=stage):
                self.setUp()
                self.waiter(task(stage, pr=900))
                self.asks()

    def test_the_sweep_does_not_return_a_task_for_the_claimant_of_a_pull_request_that_is_not_written(self):
        for stage in self.STAGES:
            with self.subTest(stage=stage):
                self.setUp()
                self.waiter(task(stage, pr=900))
                self.assertEqual(self.sweep(), [])
                self.assertIn("484", self.state["tasks"])
                self.assertNotIn("484", self.state.get("backlogReturns") or {})

    def test_selection_starts_a_returned_task_whatever_the_row_recorded_of_a_claimant_that_is_not_written(self):
        for row in (dict(at=1, waitsOn=[361], files=MINE), dict(at=1, waitsOn=[361]), dict(at=1, waitsOn=[361], blockers=[], files=None)):
            for stage in self.STAGES:
                with self.subTest(row=row, stage=stage):
                    self.setUp()
                    self.tasks(**{"361": task(stage, pr=900)})
                    self.state["backlogReturns"] = {"484": dict(row)}
                    self.assertEqual(self.select()["next"], "dispatch", self.why())

    def test_a_claimant_still_gives_way_while_the_pull_request_is_written(self):
        self.waiter(task("development", pr=900))
        self.state["actions"] = {"t1": turn(361)}
        with self.assertRaises(admission.FilesHeld):
            self.asks()


class Writing(Base):
    """(b) the claimant writes the file now: the dispatch waits for it and ends the moment it stops; (c) never two writers."""

    def test_the_dispatch_waits_for_the_writer_and_ends_when_it_stops_with_no_launch_meanwhile(self):
        self.tasks(**{"361": task("development", pr=900), "484": task("development")})
        self.state["actions"] = {"t1": turn(361)}
        with self.assertRaisesRegex(admission.FilesHeld, "task #361"):
            self.asks()
        self.state["actions"]["t1"]["status"] = "settled"
        self.asks()

    def test_selection_and_the_dispatch_agree_so_a_task_returned_for_a_writer_is_not_started_again_until_it_stops(self):
        self.tasks(**{"361": task("development", pr=900), "484": task("development")})
        self.state["actions"] = {"t1": turn(361)}
        launches = 0
        for _ in range(6):
            self.sweep()
            if "484" not in self.state["tasks"]:
                result = self.select()
                if result["next"] == "dispatch":
                    launches += 1
                    self.state["tasks"]["484"] = task("development")
        self.assertEqual(launches, 0)
        self.assertEqual(self.state["backlogReturns"]["484"]["waitsOn"], [361])
        self.state["actions"]["t1"]["status"] = "settled"
        self.sweep()
        for _ in range(6):
            if "484" not in self.state["tasks"]:
                if self.select()["next"] == "dispatch":
                    launches += 1
                    self.state["tasks"]["484"] = task("development")
            self.sweep()
        self.assertEqual(launches, 1)
        self.asks()

    def test_the_later_to_ask_is_refused_in_both_orders(self):
        for first, second in ((361, 484), (484, 361)):
            with self.subTest(first=first):
                self.setUp()
                self.tasks(**{"361": task("development", pr=900), "484": task("development")})
                self.state["actions"] = {"t1": turn(first)}
                with self.assertRaisesRegex(admission.FilesHeld, f"task #{first}"):
                    admission.claim_conflict(self.state, second)


class Merged(Base):
    """A Task whose claims were released as merged and that writes nothing now is delivered: it holds no one."""

    def merged(self, **more):
        return task("complete", pr=847, claimReleases=dict(MERGE), **dict(more, launchAdmission=dict(policy="launch-rules", writeFiles=[],
                                                                                                     hotFiles=[], requiresStart=True)))

    def test_a_returned_task_does_not_wait_for_a_merged_task_as_file_claimant_or_as_blocker(self):
        for row in (dict(at=1, waitsOn=[481]), dict(at=1, waitsOn=[481], files=MINE), dict(at=1, waitsOn=[481], blockers=[481], files=MINE)):
            with self.subTest(row=row):
                self.setUp()
                self.tasks(**{"481": self.merged()})
                self.state["backlogReturns"] = {"484": dict(row)}
                self.assertEqual(self.select()["next"], "dispatch", self.why())

    def test_a_merged_task_with_a_repair_turn_out_still_holds_the_files(self):
        self.tasks(**{"481": self.merged()})
        self.state["actions"] = {"r1": turn(481, stage="complete", repairPr=True, repairFiles=MINE)}
        self.state["backlogReturns"] = {"484": dict(at=1, waitsOn=[481])}
        self.assertEqual(self.select()["next"], "no-eligible-task")

    def test_a_claimant_that_is_not_written_or_is_merged_is_not_a_holder_for_a_task_that_gave_its_seat_up(self):
        self.tasks(**{"361": task("qa", pr=900), "481": self.merged(), "484": task("development")})
        self.assertFalse(seat_yield.blockers_hold(self.state, 484, [361, 481]))
        self.state["actions"] = {"t1": turn(361)}
        self.assertTrue(seat_yield.blockers_hold(self.state, 484, [361, 481]))
