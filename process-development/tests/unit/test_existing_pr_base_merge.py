"""An existing PR that conflicts with the default branch has that merge resolved before any review goes on."""
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kit.runtime import base_merge, review_repair, reviewer_launch, worker_receipts
from kit.runtime.dispatch import Refused
from test_base_merge import Project
from test_director_channel_methods import make_channel
from test_effects import MemoryStore

HEAD = "a" * 40


class AdoptedMergeTests(unittest.TestCase):
    def measure(self, project):
        return base_merge.adopted_conflict(project.cfg, dict(branch="main", root=str(project.repo)), 421, 438, project.head, "Standard",
                                           head_of=lambda binding: project.base, make=project.make, cache=project.cache)

    def test_a_conflicting_pr_head_gets_the_prepared_merge_and_a_mergeable_one_gets_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Project(tmp)
            merge = self.measure(project)
            self.assertEqual((merge["head"], merge["base"], merge["files"]), (project.head, project.base, ["app.txt"]))
            start = base_merge.adopted_source(project.cfg, merge)
            self.assertEqual((start["revision"], Path(start["repository"]).name), (merge["merge"], merge["merge"] + ".git"))
            self.assertEqual(base_merge.unresolved(start["repository"], merge["merge"], merge["files"]), ["app.txt"])
            with self.assertRaisesRegex(Refused, "prepared merge of the default branch is missing"):
                base_merge.adopted_source(project.cfg, dict(merge, merge="f" * 40))
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(self.measure(Project(tmp, conflict=False)))

    def test_a_merge_that_cannot_be_measured_never_holds_the_pr_back(self):
        binding = dict(branch="main")
        measure = Mock(return_value=dict(merge="m", files=["app.txt"]))
        self.assertEqual(review_repair.existing_base_conflict({}, binding, 421, dict(pr=438, head=HEAD), measure=measure)["files"], ["app.txt"])
        self.assertEqual(measure.call_args.args, ({}, binding, 421, 438, HEAD))
        with patch("sys.stderr") as log:
            self.assertIsNone(review_repair.existing_base_conflict({}, binding, 421, dict(pr=438, head=HEAD),
                                                                  measure=Mock(side_effect=RuntimeError("no remote"))))
        self.assertRegex("".join(c.args[0] for c in log.write.call_args_list),
                         r"Existing PR #438 merge with main not measured: RuntimeError at review_repair\.py:\d+ in \w+: no remote")

    def test_the_corrected_head_is_compared_with_the_prepared_merge_and_markers_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Project(tmp)
            merge = self.measure(project)
            action = dict(id="turn", issue=421, stage="development", repairPr=438, inputHead=project.head, approvedRepairFiles=["src", "app.txt"],
                          baseMerge=dict(base=merge["base"], merge=merge["merge"], files=merge["files"], head=project.head))
            seen, left = {}, []
            def import_head(area, source, head, *, scope, attribution=None, protected=(), rounds=()):
                seen.update(source=source, scope=list(scope))
            def settle():
                with patch.object(worker_receipts, "import_head", import_head), patch("kit.runtime.instruction_sources.protected_files", return_value=()), \
                        patch.object(worker_receipts, "materialize_source", return_value=dict(repository="pr", revision=project.head)), \
                        patch("kit.runtime.base_merge.unresolved", side_effect=lambda repo, head, files: left):
                    worker_receipts.verify_worker_head(project.cfg, Path(tmp) / "area", dict(tasks={}), action, "f" * 40)
            settle()
            self.assertEqual((seen["source"]["revision"], seen["scope"]), (merge["merge"], ["src", "app.txt", "app.txt"]))
            left.append("app.txt")
            with self.assertRaisesRegex(Refused, "conflict markers remain in app.txt"):
                settle()
            with self.assertRaisesRegex(Refused, "needs a corrected commit"):
                worker_receipts.verify_worker_head(project.cfg, Path(tmp) / "area", dict(tasks={}), action, project.head)


class DelegationTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.state.update(owner=dict(machine="m", terminal="t"), migrationInventory={"421": dict(next="resume-existing-pr", pr=438, head=HEAD)})
        self.cfg = dict(project="o/r", machine="m", worktree="/wt", witness="/w/head",
                        targets=dict(development=dict(harness="claude", role="dev"), qa=dict(harness="codex", role="qa")))
        self.channel = SimpleNamespace(cfg=self.cfg, store=self.store, enabled=lambda: True, broker=SimpleNamespace(capacity=None))
        self.binding = dict(slug="o/r", branch="main", root="/r", project={})
        self.merge = dict(merge="c" * 40, files=["app.txt"], head=HEAD, base="b" * 40)

    def delegate(self, merge, pulls=None):
        delivered = {}
        def deliver(store, issue, stage, cause, epoch, send, *, admit):
            state = store.read()[1]
            delivered.update(stage=stage, cause=cause, action=admit(state, issue, stage, cause, epoch))
            return dict(id="receipt", status="reserved")
        live = [dict(pr=438, head=HEAD, state="OPEN")] if pulls is None else pulls
        with patch("kit.runtime.config.project_binding", return_value=self.binding), \
                patch.object(review_repair, "linked_pull_inventory", return_value=dict(pulls=live)), \
                patch("kit.runtime.migration.pull_files", return_value=["src/a.ts"]), \
                patch("kit.runtime.pull_review.task_evidence", return_value=dict(criteria=[dict(text="AC1")])), \
                patch("kit.runtime.scope_intake.delivery_lane", return_value="Standard"), \
                patch("kit.runtime.admission.check_files", side_effect=lambda binding, state, issue, paths: (list(paths), None)), \
                patch("kit.runtime.dispatch.reserve", side_effect=lambda state, *a, **k: dict(id="receipt")), \
                patch("kit.runtime.effects.deliver", deliver):
            return review_repair.delegate_base_merge(self.channel, 421, measure=Mock(return_value=merge)), delivered

    def test_a_conflicting_pr_goes_to_its_developer_on_the_prepared_merge_and_a_mergeable_one_does_not(self):
        result, delivered = self.delegate(self.merge)
        action = delivered["action"]
        self.assertEqual((result, delivered["stage"], delivered["cause"]),
                         (dict(id="receipt", status="reserved"), "development", f"base-merge/{HEAD}/{'b' * 40}"))
        self.assertEqual((action["repairPr"], action["inputHead"], action["criteria"], action["deliveryLane"]), (438, HEAD, ["AC1"], "Standard"))
        self.assertEqual(action["baseMerge"], dict(base="b" * 40, merge="c" * 40, files=["app.txt"], head=HEAD))
        self.assertTrue({"app.txt"} <= set(action["approvedRepairFiles"]))
        self.assertEqual(self.delegate(None), (None, {}))
        with self.assertRaisesRegex(Refused, "requires the registered PR head"):
            self.delegate(self.merge, pulls=[dict(pr=438, head="d" * 40, state="OPEN")])
        self.store.state["actions"]["sent"] = dict(id="sent", issue=421, cause=f"base-merge/{HEAD}/{'b' * 40}", status="launched",
                                                   transport="send-claimed", terminal="t9")
        waiting, delivered = self.delegate(self.merge)
        self.assertEqual((waiting["next"], waiting["receipt"], waiting["terminal"], delivered), ("await-existing-pr-base-merge", "sent", "t9", {}))

    def test_qa_does_not_start_on_a_head_that_conflicts_with_the_default_branch(self):
        self.store.state["migrationInventory"] = {"7": dict(next="resume-existing-pr", pr=4)}
        pull = dict(pr=4, head=HEAD, base="main", state="OPEN", draft=False, headRepository="O/R")
        task = dict(criteria=[dict(text="AC1", number=1, ticked=False)], qaRecords={}, criterionProblems=[])
        inspect = Mock(side_effect=AssertionError("hosted checks are read only for a head that merges"))
        with patch.object(reviewer_launch, "project_binding", return_value=self.binding), patch("kit.runtime.iteration.check_iteration"), \
                patch("kit.runtime.migration.linked_pull_inventory", return_value=dict(pulls=[pull])), \
                patch.object(reviewer_launch, "task_evidence", return_value=task), patch.object(reviewer_launch, "inspect_pull", inspect), \
                patch("kit.runtime.review_repair.existing_base_conflict", return_value=self.merge) as measure:
            result = reviewer_launch.delegate_existing_qa(self.channel, 7)
        self.assertEqual((result["next"], result["role"], result["files"], result["base"], result["pr"], result["head"]),
                         ("correct-existing-pr-base", "dev", ["app.txt"], "b" * 40, 4, HEAD))
        self.assertIn("PR #4 no longer merges with main", result["reason"])
        self.assertEqual(measure.call_args.args[2:], (7, dict(pr=4, head=HEAD)))

    def test_the_developer_is_sent_to_the_merge_before_any_other_correction_or_review(self):
        with tempfile.TemporaryDirectory() as scratch:
            channel, store, _ = make_channel(scratch, targets=dict(development=dict(role="dev"), qa=dict(role="qa"), security=dict(role="sec")))
            self.addCleanup(channel.close)
            state = dict(tasks={}, actions={}, migrationInventory={"5": dict(next="resume-existing-pr", pr=9)})
            with patch("kit.runtime.issue_team.rejected_criterion", return_value=None), \
                    patch("kit.runtime.review_repair.rejection_for_assignment", return_value=None), \
                    patch("kit.runtime.issue_team.team_status", return_value=dict(stage="security", nextAction=None)), \
                    patch("kit.runtime.review_repair.delegate_thread_repair", return_value="answering") as threads, \
                    patch("kit.runtime.review_repair.delegate_base_merge", return_value="merging") as merge:
                self.assertEqual(channel.dispatch_member(Path(scratch), dict(issue=5, nonce="n", role="dev"), state), "merging")
                merge.assert_called_once_with(channel, 5)
                threads.assert_not_called()
                # a head that merges and has review comments nobody resolved: the developer answers them next
                merge.return_value = None
                self.assertEqual(channel.dispatch_member(Path(scratch), dict(issue=5, nonce="n", role="dev"), state), "answering")
                threads.assert_called_once_with(channel, 5)
                threads.return_value = None
                with self.assertRaisesRegex(Refused, "security review requires the configured security role"):
                    channel.dispatch_member(Path(scratch), dict(issue=5, nonce="n", role="dev"), state)


class NextOwnerTests(unittest.TestCase):
    """After QA on a resumed existing PR there is always a next owner."""
    def setUp(self):
        from kit.runtime.dispatch import new_state
        self.state = new_state("o/r")
        self.state.update(epoch=2, owner=dict(machine="m", terminal="d"), issueTeams={"412": "lead"},
                          migrationInventory={"412": dict(next="resume-existing-pr", pr=442, head=HEAD, delivery=dict(mergeable="CONFLICTING"))})
        self.state["actions"].update(
            lead=dict(id="lead", issue=412, stage="issue-team", status="acknowledged", epoch=2, terminal="t4nm"),
            qa=dict(id="qa", issue=412, stage="qa", status="settled", disposition="approved", epoch=2, existingPr=442, inputHead=HEAD))
        self.channel = SimpleNamespace(cfg=dict(machine="m", targets=dict(development=dict(role="developer"), qa=dict(role="qa"),
                                                                           security=dict(role="security-analyst"))),
                                       enabled=lambda: True, broker=SimpleNamespace(capacity=None))

    def test_a_qa_approved_pr_that_conflicts_with_the_default_branch_goes_to_its_developer(self):
        from kit.runtime import issue_team
        entry, lead = self.state["migrationInventory"]["412"], self.state["actions"]["lead"]
        self.assertTrue(issue_team.base_conflict(entry))
        # the idle lead is told the step in words, with the command that dispatches it
        owed = issue_team.owed_step(self.channel, self.state, lead)
        self.assertTrue(owed.startswith("correct-existing-pr-base: PR #442 no longer merges with the default branch."), owed)
        self.assertIn("process-director dispatch-role 412 developer", owed)
        # a head that merges goes on to what its completion still owes
        entry["delivery"]["mergeable"] = "MERGEABLE"
        self.assertFalse(issue_team.base_conflict(entry))
        # review comments nobody resolved are the developer's, before the security review of the head
        entry["completionCheck"] = dict(next="resolve-existing-pr-gates", pr=442, head=HEAD, failed=["threads", "security"])
        owed = issue_team.owed_step(self.channel, self.state, lead)
        self.assertTrue(owed.startswith("correct-existing-pr-threads: PR #442 has review comments nobody resolved."), owed)
        self.assertIn("process-director dispatch-role 412 developer", owed)
        entry["completionCheck"]["failed"] = ["security"]
        owed = issue_team.owed_step(self.channel, self.state, lead)
        self.assertTrue(owed.startswith("resolve-existing-pr-gates: PR #442 is QA-approved on " + HEAD[:12]
                                        + " and its completion fails security. Dispatch the security review"), owed)
        self.assertIn("process-director dispatch-role 412 security-analyst", owed)
        self.assertFalse(issue_team.base_conflict(dict(entry, next="verify-landed-task", delivery=dict(mergeable="CONFLICTING"))))

    def test_a_readback_of_an_existing_pr_is_not_logged_as_a_selection(self):
        from kit.runtime import scope_intake
        from test_scope_intake import intake_context
        store = MemoryStore()
        store.state.update(self.state, scopeIntake=dict(issue=476, since="2026-12-01T00:00:00+00:00"))
        rows = [dict(issue=412, status="Not Ready", iteration="M1")]
        def context(**options):
            return intake_context(dict(machine="m", witness="/w/head"), store, dict(slug="o/r", root="/r", project={}),
                                  dict(iteration="M1", issues=rows), [], 2, lambda: True, **options)
        said = []
        scope_intake.SELECTION_LOG.clear()
        ctx = context()
        ctx.refresh_pr = (412, 442, HEAD)
        result = dict(next="resume-existing-pr", issue=412)
        self.assertIs(scope_intake.selection_log(ctx, result, emit=said.append), result)
        self.assertEqual(said, [])
        scope_intake.selection_log(context(), result, emit=said.append)
        self.assertEqual(said, ["Selected #412 from M1: resume-existing-pr"])

