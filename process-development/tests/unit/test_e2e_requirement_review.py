"""End to end: what a Requirement review's verdict does (runtime/requirement_correction.py, correction_release.py,
description_rewrite.py, question_hold.py): gaps only the architect owns are released and filed once; a contradiction the written
record decides is the analyst's and raises no Question; an undecided one raises exactly one Question however many passes see
it, whose link to the Task is written through the real edit script against the GitHub stub and whose close clears the hold.
Not here: filing a Task for an unowned criterion (planning_filing.run_task_batch needs a signed review receipt and evidence
archive that only a review worker produces)."""
import io
import unittest
from contextlib import redirect_stderr

from kit.runtime import correction_release, requirement_correction as rc
import subprocess

from tests.e2e_project import E2E, MemoryJournal, git

REASON = "Criterion 2 says the export is nightly while Criterion 4 says it is hourly."


def verdict(*gaps, **extra):
    return dict(requirement=2, receipt="rv1", ready=False, gaps=list(gaps), questionRoutes=[], findings=[], delivers={"21": [1], "22": [2]},
                **extra)


def contradiction(issue=21, resolution=None, **extra):
    return dict(dict(issue=issue, conflict="contradiction", reason=REASON, criterion=2, **({"resolution": resolution} if resolution else {})), **extra)


class Verdicts(E2E):
    def setUp(self):
        super().setUp()
        self.cfg["witness"] = str(self.tmp / "witness")
        bare = self.tmp / "q-origin.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(self.root), str(bare)], check=True)
        git(self.root, "remote", "add", "origin", str(bare))
        git(self.root, "fetch", "-q", "origin")
        self.binding = dict(slug="o/r", branch="main", root=str(self.root), project=dict(productOwnerLogin="owner"))
        self.enabled = lambda: True
        self.store.state["tasks"].update({"21": dict(stage="plan"), "22": dict(stage="plan")})

    def release(self, gaps, items=()):
        with self.quiet():
            return correction_release.release(self.cfg, self.store, self.binding, self.enabled, 2, 21, list(items), gaps,
                                              "a dependency conflict no description settles")

    def questions(self, gaps, issue=21):
        with self.quiet():
            return rc.file_conflicts(self.cfg, self.store, self.binding, self.enabled, 2, issue, verdict(*gaps))


class ArchitectOwned(Verdicts):
    def test_gaps_only_the_architect_owns_release_their_issues_file_one_finding_and_an_idle_pass_writes_nothing(self):
        gaps = [dict(issue=21, conflict="dependency-conflict", reason="Task 21 needs 22 first."),
                dict(issue=22, conflict="duplicate-owner", reason="Tasks 21 and 22 both own the export.")]
        self.assertEqual(correction_release.unsupported(verdict(*gaps)), gaps)
        self.assertTrue(self.release(gaps))
        tip = self.store.tip
        state = self.store.state
        self.assertEqual(correction_release.released(state, 2), {21, 22})
        (finding,) = state["incidentalFindings"].values()
        self.assertEqual((finding["status"], finding["source"]), ("awaiting-architect", "requirement-correction/2"))
        self.assertFalse(self.release(gaps))                                  # a second pass: nothing new, no journal write
        self.assertEqual(self.store.tip, tip)
        self.assertEqual(self.writes(), [])                                    # the finding is the architect's to file, not a GitHub write here
        held = correction_release.holds_nothing(state, 2, verdict(*gaps))
        self.assertEqual(held, {(21, "Task 21 needs 22 first."), (22, "Tasks 21 and 22 both own the export.")})
        self.assertEqual(rc.blocking(verdict(*gaps), 21, {"21": 1, "22": 1}, clerical=held)["ready"], True)


class Contradictions(Verdicts):
    def test_a_contradiction_the_record_decides_is_the_analysts_and_raises_no_question(self):
        gap = contradiction(resolution="criterion")
        self.assertEqual(rc.conflicts(verdict(gap)), [])
        self.assertEqual(self.questions([gap]), [])
        self.assertEqual(self.store.state.get("productQuestions", {}), {})
        out = io.StringIO()
        rc.OWNED.clear()
        rc.say_owner(2, 21, verdict(gap), verdict(gap), rc.REVIEWING, out=out)
        self.assertIn("1 gap(s) resolved from the record, 0 Question(s) for the owner", out.getvalue())
        self.assertIn("the business analyst, who resolves it from the written record", out.getvalue())

    def test_an_undecided_contradiction_raises_exactly_one_question_across_passes_and_across_the_criteria_that_cite_it(self):
        gaps = [contradiction(), contradiction(criterion=4)]
        first = self.questions(gaps)
        self.assertEqual([number for gap, number in first], [None])           # one conflict, queued, not filed yet
        for _ in range(3):
            self.questions(gaps)
        queued = self.store.state["productQuestions"]
        self.assertEqual(len(queued), 1)
        (row,) = queued.values()
        self.assertEqual((row["issue"], row["status"], row["source"]), (21, "pending", "rv1"))
        self.assertEqual(self.questions(gaps, issue=22) and len(self.store.state["productQuestions"]), 1)   # another Task waits on the same one
        self.assertEqual(self.writes(), [])

    def test_a_filed_question_is_linked_to_its_task_once_and_its_close_clears_the_hold(self):
        self.questions([contradiction()])
        (identity, row), = self.store.state["productQuestions"].items()
        self.gh.issue(40, title="Question", kind="Question")
        self.gh.issue(21, title="Task", kind="Task")
        row.update(status="filed", number=40)
        self.store.state["productQuestions"][identity] = row
        self.store.tip += 0
        from kit.runtime import description_rewrite
        with self.quiet():
            waits = description_rewrite.waits_on_question(self.store, self.binding, self.enabled, self.store.read()[1], 21)
        self.assertTrue(waits)
        writes = self.writes()
        self.assertEqual([w[0] for w in writes], ["ISSUE EDIT", "POST"])        # the Question lists the Task it blocks, then the link
        self.assertEqual(writes[1][1], "repos/o/r/issues/21/dependencies/blocked_by")
        self.assertTrue(self.store.state["productQuestions"][identity]["linked"])
        with self.quiet():
            description_rewrite.waits_on_question(self.store, self.binding, self.enabled, self.store.read()[1], 21)
        self.assertEqual(len(self.writes()), 2)                                # linked once
        self.gh.mutate(lambda m: m["issues"]["40"].update(state="closed"))
        with self.quiet():
            waits = description_rewrite.waits_on_question(self.store, self.binding, self.enabled, self.store.read()[1], 21)
        self.assertFalse(waits)
        self.assertTrue(self.store.state["productQuestions"][identity]["applied"])


if __name__ == "__main__":
    unittest.main()
