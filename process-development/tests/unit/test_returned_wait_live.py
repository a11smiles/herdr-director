"""A Task returned to the backlog waits only for the Tasks that hold it NOW: a blocker that is not delivered, or a Task that still edits
files it needs. The list recorded at the return is a list of candidates, never the answer."""
import tempfile
import unittest

from kit.runtime import backlog_structure as bs
from kit.runtime import scope_intake
from kit.runtime.scope_intake import register_selected
from test_effects import MemoryStore

SINCE = "2026-12-01T00:00:00+00:00"
FRESH = dict(createdAt="2026-12-02T00:00:00Z", closedByPullRequestsReferences=dict(totalCount=0), body="")
MINE = ["src/a.py", "src/b.py"]


def task(stage, files, **more):
    return dict(dict(stage=stage, active=None, criteria=["AC1"], launchAdmission=dict(policy="launch-rules", writeFiles=list(files),
                                                                                        hotFiles=[], requiresStart=False)), **more)


class Returned(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = folder.name
        self.store = MemoryStore()
        self.store.state.update(owner=dict(machine="m"), scopeIntake=dict(issue=10, since=SINCE), epoch=1)
        self.binding = dict(slug="r", root=self.root, project=dict(director=dict(settings=dict(holdExistingBacklog=True))))

    def put(self, row, **tasks):
        self.store.state["tasks"] = tasks
        self.store.state["backlogReturns"] = {"484": row}

    def select(self):
        board = dict(iteration="week", issues=[dict(issue=484, parent=9, status="Planned")])
        options = dict(observe=lambda binding, row: (dict(FRESH), ["One result"]), ready=lambda *_: True, ancestor=lambda root, issue: "",
                       coverage=lambda n: dict(issue=n, ready=True, next="bug-task-ready"))
        return register_selected(dict(machine="m", witness=self.root + "/head"), self.store, self.binding, board, frozenset(), 1,
                                 lambda: True, **options)

    def sweep(self):
        """The sweep that returns Tasks to the backlog and ends the record of one nothing holds."""
        import io
        out = io.StringIO()
        bs.return_blocked(self.store, dict(epoch=1, owner=self.store.state["owner"]), lambda: True, {}, out=out)
        return out.getvalue().splitlines()

    def why(self):
        return scope_intake.PASSED.get("r", {}).get(484, "")

    def test_claimants_that_are_complete_with_no_claim_no_longer_hold_it_and_its_dispatch_admits_it(self):
        from kit.runtime.admission import overlap_holder
        self.put(dict(at=1, waitsOn=[361, 481]), **{"361": task("complete", []), "481": task("complete", [])})
        result = self.select()
        self.assertEqual((result["next"], result.get("issue")), ("dispatch", 484))
        self.store.state["tasks"]["484"].update(launchAdmission=dict(policy="launch-rules", writeFiles=MINE, hotFiles=[], requiresStart=False),
                                                stage="development")
        self.assertIsNone(overlap_holder(self.store.state, 484))

    def test_a_claimant_still_in_development_on_its_files_holds_it_and_only_that_one_is_named(self):
        self.store.state["actions"] = {"t": dict(issue=366, stage="development", status="sent")}
        self.put(dict(at=1, waitsOn=[361, 366, 367], files=MINE),
                 **{"361": task("complete", MINE), "366": task("development", ["src/b.py"], started=dict(plan="p"), approvedPlan="p"),
                    "367": task("development", ["src/other.py"], started=dict(plan="p"), approvedPlan="p")})
        self.assertEqual(self.select()["next"], "no-eligible-task")
        self.assertEqual(self.why(), "returned to the backlog: waits for files #366 still edits")

    def test_a_blocker_that_is_not_delivered_holds_it_however_its_files_stand(self):
        self.put(dict(at=1, waitsOn=[361], blockers=[361], files=MINE), **{"361": task("complete", [])})
        self.assertEqual(self.select()["next"], "no-eligible-task")
        self.assertEqual(self.why(), "returned to the backlog: blocked by #361, not delivered")
        self.store.state["landedTasks"] = {"361": {}}
        self.assertEqual(self.select()["next"], "dispatch")

    def test_a_task_that_is_not_registered_holds_nothing(self):
        self.put(dict(at=1, waitsOn=[999], blockers=[999], files=MINE), **{"361": task("complete", [])})
        self.assertEqual(self.select()["next"], "dispatch")

    def test_the_record_ends_when_nothing_holds_it_any_more(self):
        self.store.state["actions"] = {"t": dict(issue=366, stage="development", status="sent")}
        self.put(dict(at=1, waitsOn=[361, 366], files=MINE), **{"361": task("complete", MINE), "366": task("development", MINE)})
        self.assertEqual(self.sweep(), [])
        self.assertIn("484", self.store.state["backlogReturns"])
        self.store.state["tasks"]["366"]["stage"] = "complete"
        self.store.state["actions"]["t"]["status"] = "settled"
        self.assertEqual(self.sweep(), [])
        self.assertEqual(self.store.state["backlogReturns"], {})
