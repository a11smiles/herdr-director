"""End to end: backlog structure and selection (runtime/backlog_structure.py with the registered issue editor
scripts/edit_issue.py), against the GitHub stub with a real git origin."""
import io
import time
import unittest
from contextlib import redirect_stderr

from kit.runtime import ancestor_blockers, backlog_structure
from tests.e2e_project import TrainBoard


class Edges(TrainBoard):
    def setUp(self):
        super().setUp()
        backlog_structure.SAID.clear()
        self.addCleanup(backlog_structure.SAID.clear)

    def graph(self):
        """Feature 1 > Requirements 11, 12 > Tasks 21 (of 11) and 31 (of 12); Task 21 is blocked by Task 31."""
        self.gh.issue(1, kind="Feature")
        self.gh.issue(11, kind="Requirement", parent=1)
        self.gh.issue(12, kind="Requirement", parent=1)
        self.gh.issue(21, kind="Task", parent=11, blocked_by=[31], status="Todo")
        self.gh.issue(31, kind="Task", parent=12, status="Todo")

    def sweep(self):
        structure = backlog_structure.Structure(dict(machine="m", worktree=str(self.root)), self.store, lambda: True)
        out = io.StringIO()
        with redirect_stderr(out):
            structure.sweep()
        return out.getvalue()

    def test_a_cross_parent_edge_is_written_at_the_parents_level_before_the_old_edge_is_removed(self):
        self.graph()
        said = self.sweep()
        self.assertIn("Backlog corrected: block #21<-#31 moved to #11<-#12", said)
        self.assertEqual(self.gh.attempted_writes(), [
            ("POST", "repos/o/r/issues/11/dependencies/blocked_by", {"issue_id": 5012}, 201),
            ("DELETE", "repos/o/r/issues/21/dependencies/blocked_by/5031", {}, 200)])
        issues = self.gh.model()["issues"]
        self.assertEqual((issues["11"]["blocked_by"], issues["21"]["blocked_by"]), ([12], []))
        self.gh.clear_log()
        self.assertEqual(self.sweep(), "")                       # a second pass has nothing to say and writes nothing
        self.assertEqual(self.gh.attempted_writes(), [])

    def test_a_refused_new_edge_leaves_the_old_one_in_place_and_the_next_pass_tries_again(self):
        self.graph()
        self.gh.fault(r"POST repos/o/r/issues/11/dependencies/blocked_by", status=422,
                      body=dict(message="Validation Failed", errors=[dict(resource="Issue", code="custom", message="cycle")]))
        said = self.sweep()
        self.assertIn("block #21<-#31 is not moved to #11<-#12", said)
        self.assertEqual([w[0] for w in self.gh.attempted_writes()], ["POST"])
        self.assertEqual(self.gh.model()["issues"]["21"]["blocked_by"], [31])
        backlog_structure.SAID.clear()
        self.assertIn("Backlog corrected", self.sweep())
        self.assertEqual(self.gh.model()["issues"]["21"]["blocked_by"], [])


class FeatureBlock(TrainBoard):
    """Feature 2 is blocked by Feature 1, which has an undelivered Requirement 10; Task 21 is under Requirement 11 of Feature 2.
    The project's featureBlockers mode is "planned", so the Feature block holds every Task under Feature 2."""
    feature_blockers = "planned"

    def setUp(self):
        super().setUp()
        backlog_structure.SAID.clear()
        self.addCleanup(backlog_structure.SAID.clear)
        self.gh.issue(1, kind="Feature", status="In Progress")
        self.gh.issue(10, kind="Requirement", parent=1, status="In Progress")
        self.gh.issue(15, kind="Task", parent=10, status="In Progress")
        self.gh.issue(2, kind="Feature", blocked_by=[1], status="Todo")
        self.gh.issue(11, kind="Requirement", parent=2, status="Todo")
        self.gh.issue(21, kind="Task", parent=11, status="Todo", body="Lane: Standard\n\n## Acceptance criteria\n- [ ] one")
        self.store.state["tasks"] = {"21": dict(stage="plan")}

    def sweep(self):
        ancestor_blockers.PASSES.clear()                         # each sweep and each selection begins its own pass
        structure = backlog_structure.Structure(dict(machine="m", worktree=str(self.root)), self.store, lambda: True)
        out = io.StringIO()
        with redirect_stderr(out):
            structure.sweep()
        return out.getvalue()

    def blockers(self):
        ancestor_blockers.PASSES.clear()
        from kit.runtime.tracker import task_readiness
        return [g for g in task_readiness(str(self.root), 21, ancestors=True)["gaps"] if g.get("ancestor")]

    def test_a_task_held_by_a_feature_block_is_returned_once_and_never_started_again_until_the_blocker_is_delivered(self):
        first = self.blockers()
        self.assertEqual([g["issue"] for g in first], [21])
        self.assertIn("#1", first[0]["reason"])
        said = self.sweep()
        self.assertIn("Task #21 returned to the backlog: blocked by", said)
        self.assertEqual(list(self.store.state["tasks"]), [])
        self.assertIn("21", self.store.state["backlogReturns"])
        for _ in range(3):                                      # several passes: nothing starts it, nothing is written, nothing said
            self.gh.clear_log()
            self.assertEqual(self.sweep(), "")
            self.assertEqual(self.gh.attempted_writes(), [])
            self.assertEqual(list(self.store.state["tasks"]), [])
            self.assertEqual(len(self.blockers()), 1)
        # the blocker is delivered: Requirement 10 closes, so Feature 1 has nothing undelivered
        self.gh.mutate(lambda m: m["issues"]["10"].update(state="closed"))
        self.gh.mutate(lambda m: m["issues"]["15"].update(state="closed"))
        self.assertEqual(self.blockers(), [])
        self.sweep()
        self.assertNotIn("21", self.store.state.get("backlogReturns", {}))      # selection is free to start it by itself
        self.assertEqual(self.sweep(), "")


if __name__ == "__main__":
    unittest.main()
