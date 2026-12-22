"""A Task whose published pull request GitHub reports as conflicting with the default branch is put back into work."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import functools
import io
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import base_merge, base_refresh, places
from kit.runtime.task_publication import TaskPublication

from test_base_refresh import World
from test_effects import MemoryStore

BINDING = dict(slug="o/r", branch="main", root="/r", project={})


def row(number, mergeable, head):
    return dict(number=number, headRefName="issue-123-x", headRefOid=head, baseRefName="main", isDraft=False,
                mergeable=mergeable, closingIssuesReferences=[dict(number=123)], body="")


class Case:
    """A finished Task #123 whose published head conflicts (or merges) with main, in the journal a broker holds."""
    def __init__(self, tmp, conflict=True, stage="complete", **task):
        self.tmp = tmp
        self.world = World(tmp, conflict=conflict)
        w = self.world
        found = dict(stage=stage, approvedPlan="p"*64, criteria=["c"], artifact="art", active=None, correction=None,
                     publication=dict(pr=77, head=w.head, merged=False), completionCheck=dict(head=w.head, next="complete",
                     pr=77, status="Complete"), launchAdmission=dict(writeFiles=["app.txt"]), **task)
        self.store = MemoryStore()
        self.store.state.update(owner=dict(machine="m"), project="o/r", epoch=1, tasks={"123": found}, landedTasks={},
                                actions=dict(art=dict(id="art", issue=123, stage="development", disposition="approved", head=w.head)),
                                stages={})
        self.service = TaskPublication(dict(machine="m", witness=tmp+"/head", worktree=tmp), self.store, lambda: True)
        self.pushed = []

    def mark(self, mergeable="CONFLICTING", head=None):
        """What the place audit does with the rows it reads."""
        from kit.runtime import pr_conflict
        audit = places.PlaceAudit(dict(machine="m", worktree="/r"), self.store, lambda: True)
        pr_conflict.note(self.store, [row(77, mergeable, head or self.world.head)])

    def run(self):
        w, tmp = self.world, self.tmp
        task = self.store.state["tasks"]["123"]
        said = io.StringIO()
        with patch("kit.runtime.base_merge.default_head", return_value=w.base), \
                patch("kit.runtime.pr_conflict.source_of", lambda cfg, state, issue: w.source), \
                patch("kit.runtime.pr_conflict.measure", w.measure_args), \
                patch("kit.runtime.pr_conflict.prepare", functools.partial(base_merge.prepare, cache=w.cache)), \
                patch("kit.runtime.pr_conflict.lane_of", lambda cfg, task: "Standard"), \
                patch("kit.runtime.pr_conflict.push", lambda *args: self.pushed.append(args)), \
                redirect_stderr(said):
            self.service.main_seen = None
            got = self.service._pr_conflict(dict(branch="main"), self.store.state, "123", task, Path(tmp)/"w")
        return got, self.store.state["tasks"]["123"], said.getvalue()


class ConflictTests(unittest.TestCase):
    def test_a_conflicting_pull_request_with_a_content_conflict_gets_one_developer_turn_naming_the_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            case = Case(tmp)
            case.mark()
            got, task, said = case.run()
            self.assertTrue(got)
            self.assertEqual((task["stage"], task["baseMerge"]["files"], case.pushed), ("development", ["app.txt"], []))
            self.assertIn("app.txt", said)
            self.assertEqual(task["prConflictHandled"], dict(head=case.world.head, base=case.world.base))

    def test_the_same_head_and_default_branch_tip_is_not_sent_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            case = Case(tmp)
            case.mark()
            case.run()
            task = case.store.state["tasks"]["123"]
            task.update(stage="complete", correction=None, gateCorrection=None)
            case.mark()
            got, task, _ = case.run()
            self.assertEqual((got, task["stage"]), (False, "complete"))

    def test_a_pull_request_that_is_not_conflicting_or_a_task_with_a_turn_out_is_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            case = Case(tmp)
            case.mark("MERGEABLE")
            self.assertEqual(case.run()[0], False)
            case.mark()
            case.store.state["tasks"]["123"]["active"] = "turn"
            got, task, _ = case.run()
            self.assertEqual((got, task["stage"], "baseMerge" in task), (False, "complete", False))

    def test_a_conflict_that_merges_cleanly_here_is_merged_and_pushed_by_the_process_with_no_developer_turn(self):
        with tempfile.TemporaryDirectory() as tmp:
            case = Case(tmp, conflict=False)
            case.mark()
            got, task, _ = case.run()
            merge = case.pushed[0][-1] if case.pushed else None
            self.assertEqual((got, bool(merge), task["publication"]["head"], task["stage"], "baseMerge" in task),
                             (True, True, merge, "verify-task-completion", False))
            self.assertIsNone(task["completionCheck"])

    def test_the_audit_reads_the_conflict_from_the_rows_it_has_and_clears_it_when_the_pull_request_merges(self):
        with tempfile.TemporaryDirectory() as tmp:
            case = Case(tmp)
            case.mark()
            self.assertEqual(case.store.state["tasks"]["123"]["prConflict"]["pr"], 77)
            tip = case.store.tip
            case.mark()
            self.assertEqual(case.store.tip, tip)
            case.mark("MERGEABLE")
            self.assertNotIn("prConflict", case.store.state["tasks"]["123"])


class AuditTests(unittest.TestCase):
    def test_the_place_audit_sweep_records_the_conflict_it_reads_and_the_place_row_says_the_task_is_in_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            case = Case(tmp)
            audit = places.PlaceAudit(dict(machine="m", worktree="/r"), case.store, lambda: True)
            with patch("kit.runtime.config.project_binding", return_value=dict(BINDING, project={})):
                audit.sweep(pulls=lambda _: [row(77, "CONFLICTING", case.world.head)], hosted=lambda *a: None,
                            update=lambda *a, **k: None, threads=lambda *a, **k: None, job=lambda *a, **k: None)
            task = case.store.state["tasks"]["123"]
            self.assertEqual(task["prConflict"]["pr"], 77)
            case.run()
            state = case.store.state
            found = next(r for r in places.places(BINDING, state, [row(77, "CONFLICTING", case.world.head)], cap=3))
            self.assertFalse(found["defect"])
            self.assertIn("resolve its merge with main", found["detail"])
