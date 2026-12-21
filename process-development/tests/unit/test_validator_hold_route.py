"""A pull request the hosted validator on the default branch holds out of every train goes back to its security review on
the current default branch head: the review that is repeated is the one the process already makes for a moved base."""
import contextlib
import io
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import hosted_validator, review_coverage
import test_liveness_strands as strands

HEAD = "a" * 40


def covered_by_kit(binding, pr, head, answer=True):
    """What review_coverage.covered answers from the kit's validator, for a hosted validator that does or does not count a
    pass on a moved base."""
    run = lambda *a, **k: SimpleNamespace(returncode=0, stdout=json.dumps(dict(head=head, risk=dict(principalCovered=answer))))
    return review_coverage.covered(dict(binding, root="/checkout"), pr, head, run=run)


class HostedCountsTests(unittest.TestCase):
    def test_a_covered_pass_stands_only_where_the_hosted_validator_counts_it(self):
        with patch.object(hosted_validator, "reads_standing", return_value=False):
            self.assertFalse(covered_by_kit({}, 12, HEAD))
        with patch.object(hosted_validator, "reads_standing", return_value=True):
            self.assertTrue(covered_by_kit({}, 12, HEAD))
            self.assertFalse(covered_by_kit({}, 12, HEAD, answer=False))


class LiveShapeTests(unittest.TestCase):
    def test_a_finished_task_the_hold_names_waits_for_its_review_on_the_current_base_and_a_counted_one_is_left_alone(self):
        Shape = strands.DefaultBranchMovedUnderAFinishedRegisteredTask
        harness = Shape("advance")
        self.addCleanup(harness.doCleanups)
        owed = dict(next="review-task-security", head=Shape.HEAD, pr=12)
        for counts, stage in ((False, "verify-task-completion"), (True, "complete")):
            state = harness.state()
            state["tasks"]["7"]["completionBase"] = "e" * 40      # measured on the base before this one
            complete = unittest.mock.Mock(return_value=owed)
            with patch.object(hosted_validator, "reads_standing", return_value=counts):
                covered = covered_by_kit({}, 12, Shape.HEAD)
            said = harness.advance(state, complete, Shape.NEW, covered=covered)
            self.assertEqual(state["tasks"]["7"]["stage"], stage)
            self.assertEqual("waits for the security review on that base" in said, not counts)

    def test_an_existing_pull_request_the_hold_names_is_measured_again_on_the_current_base_and_once(self):
        import tempfile
        from pathlib import Path
        from kit.runtime import migration_completion
        from kit.runtime.authority import canonical
        from kit.runtime.plans import save_bytes
        from test_effects import MemoryStore
        Shape = strands.DefaultBranchMovedUnderAPassedSecurityReview
        harness = Shape("state")
        with tempfile.TemporaryDirectory() as tmp:
            witness = Path(tmp) / "head"
            pull = dict(pr=8, head=Shape.HEAD, state="OPEN")
            digest = save_bytes(witness.with_suffix(".scope-evidence"), canonical(dict(inventory=dict(issue=7, pulls=[pull]))))
            store = MemoryStore()
            store.state.update(harness.state(digest))
            for table in (migration_completion.MOVED, migration_completion.OPEN, migration_completion.COVERED):
                table.clear()
            afresh = []
            def refresh(cfg, store, binding, action, enabled):
                afresh.append(action["issue"])
                again = save_bytes(witness.with_suffix(".scope-evidence"), canonical(dict(inventory=dict(issue=7, pulls=[pull]), base=Shape.NEW)))
                entry = store.state["migrationInventory"]["7"]
                for name in ("completionCheck", "completionSource"):
                    entry.pop(name)
                entry["evidence"] = again
            with patch.object(hosted_validator, "reads_standing", return_value=False), patch("sys.stderr", io.StringIO()):
                covers = lambda binding, pr, head: covered_by_kit(binding, pr, head)
                for _ in range(2):
                    migration_completion.advance_migrations(
                        dict(machine="m", witness=str(witness)), store, dict(branch="main", slug="r"), store.read()[1],
                        lambda: True, complete=lambda *a: dict(next="resolve-existing-pr-gates", pr=8, head=Shape.HEAD,
                                                              failed=["security"], evidence="e"),
                        secure=lambda *a, **k: False, live=lambda _: Shape.NEW, opened=lambda *a: True, refresh=refresh,
                        covers=covers)
            self.assertEqual(afresh, [7])
            self.assertEqual(store.state["migrationInventory"]["7"]["completionBase"], Shape.NEW)


class ExistingCompletionTests(unittest.TestCase):
    def test_a_covered_pass_on_an_earlier_base_fails_the_security_gate_until_the_hosted_validator_counts_it(self):
        import hashlib
        from kit.runtime import migration_completion as mc
        from kit.runtime.authority import canonical
        task = dict(issue=7, base="b" * 40, criteria=[dict(text="c", ticked=True, number=1)], qaRecords={"1": dict(evidence=HEAD + " ok")})
        packet = dict(task=task, qaGate=dict(required=False, passed=True), ownerReviewDependencies=[],
                      pull=dict(state="OPEN", head=HEAD, pr=8, base="main", pendingChecks=[]),
                      metadata=dict(valid=True, current=True, evidence=dict(risk=dict(principalCovered=True,
                                    intermediate=dict(verdict="passed")))))
        pull = dict(head=HEAD, pr=8, planGate=dict(reason="no-record"), delivery=dict(criteria=1, missingQa=[], qaWithoutExactHead=[],
                    criterionProblems=[], pendingChecks=[], base="b" * 40, qaSnapshot=hashlib.sha256(canonical(task)).hexdigest()),
                    securityReview=dict(verdict="pass", head=HEAD, issue=7, base="d" * 40), signedQa=dict(head=HEAD))
        binding = dict(branch="main", project=dict(tracker=dict(openStatuses=["Complete"], completion=dict(finished=["Complete"], status="Complete"))))
        import tempfile
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        outcome = {}
        for counts in (False, True):
            with patch.object(hosted_validator, "reads_standing", return_value=counts), \
                    patch.object(mc, "failed_completion_gates", return_value=[]), patch.object(mc, "inspect_pull", return_value=dict(head=HEAD)):
                try:
                    outcome[counts] = mc.complete_existing(binding, 7, pull, folder.name, lambda: None, measure=lambda *a: packet,
                                                           status=lambda *a: "Complete", live=lambda _: "c" * 40,
                                                           checkout=unittest.mock.MagicMock()).get("failed", [])
                except Exception as error:
                    outcome[counts] = [type(error).__name__]
        self.assertIn("security", outcome[False])
        self.assertNotIn("security", outcome[True])


class RepeatedReviewTests(unittest.TestCase):
    def test_the_repeated_review_says_so_once_for_a_pull_request_and_base(self):
        from kit.runtime import reviewer_launch
        reviewer_launch.REPEATED.clear()
        said = io.StringIO()
        with patch.object(hosted_validator, "reads_standing", return_value=False), contextlib.redirect_stderr(said):
            for _ in range(2):
                reviewer_launch.say_repeated(dict(branch="main"), 440, "c" * 40)
        self.assertEqual(said.getvalue(), "PR #440 security review is repeated on main " + "c" * 12 +
                         ": the hosted validator on main counts it only there\n")


if __name__ == "__main__":
    unittest.main()
