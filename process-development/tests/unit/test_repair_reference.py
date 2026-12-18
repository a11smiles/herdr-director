import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kit.runtime.authority import canonical
from kit.runtime.plans import save_bytes
from kit.runtime import review_repair


class ConflictReferenceTests(unittest.TestCase):
    def test_repair_uses_the_issue_head_and_published_train_revision_with_the_actual_criteria(self):
        with tempfile.TemporaryDirectory() as directory:
            witness=Path(directory)/"journal"
            train=dict(train="train/night",head="b"*40)
            digest=save_bytes(witness.with_suffix(".build-evidence"),canonical(train))
            cfg=dict(project="owner/r",worktree="/project",witness=str(witness))
            action=dict(issue=413,repairPr=440,inputHead="a"*40,trainRejection=dict(train=train["train"],record=digest))
            binding=dict(slug=cfg["project"],branch="main")
            pull=dict(pr=440,head=action["inputHead"],state="OPEN",base="main",branch="issue-413-team-ids",headRepository="owner/r")
            criteria=["Preserve team IDs","Register the device"]
            task=dict(criterionProblems=[],criteria=[dict(text=text) for text in criteria])
            with patch("kit.runtime.config.project_binding",return_value=binding), \
                 patch("kit.runtime.iteration.check_iteration"), \
                 patch("kit.runtime.review_repair.linked_pull_inventory",return_value=dict(pulls=[pull])), \
                 patch("kit.runtime.pull_review.task_evidence",return_value=task), \
                 patch("kit.runtime.task_source.materialize_source",side_effect=[{"repository":"issue-tree"},{"repository":"train-tree"}]) as checkout:
                result=review_repair.prepare_repair_checkout(cfg,action)
            self.assertEqual(result,dict(root="issue-tree",branch=pull["branch"],repairReference={"repository":"train-tree"},criteria=criteria))
            self.assertEqual([call.args[1] for call in checkout.call_args_list],[
                dict(ref="refs/pull/440/head",revision="a"*40),dict(ref="refs/heads/train/night",revision="b"*40)])

            from kit.runtime.pull_review import task_evidence
            issue=dict(id="task",number=413,issueType={"name":"Task"},
                       body="### Acceptance criteria\n- [ ] 1. Preserve team IDs\n",
                       closedByPullRequestsReferences=dict(totalCount=1,nodes=[
                           dict(number=440,headRefOid=action["inputHead"],baseRefOid="c"*40,
                                baseRef=dict(target=dict(oid="c"*40)),repository=dict(nameWithOwner=cfg["project"]))]))
            def evidence(*args,**kwargs):
                return task_evidence(*args,**kwargs,read=lambda _:dict(data=dict(repository=dict(nameWithOwner=cfg["project"],issue=issue))))
            with patch("kit.runtime.config.project_binding",return_value=binding), \
                 patch("kit.runtime.iteration.check_iteration"), \
                 patch("kit.runtime.review_repair.linked_pull_inventory",return_value=dict(pulls=[pull])), \
                 patch("kit.runtime.pull_review.task_evidence",side_effect=evidence), \
                 patch("kit.runtime.task_source.materialize_source",return_value={"repository":"issue-tree"}):
                repair=dict(issue=413,repairPr=440,inputHead=action["inputHead"],qaRejection="failed")
                self.assertEqual(review_repair.prepare_repair_checkout(cfg,repair)["criteria"],["Preserve team IDs"])
                # a box ticked without QA's record is QA's to settle on the corrected head: the developer still starts
                issue["body"]=issue["body"].replace("- [ ] 1.","- [x] 1.")
                for kind in ("qaRejection","baseMerge"):
                    ticked={"issue":413,"repairPr":440,"inputHead":action["inputHead"],kind:"set"}
                    self.assertEqual(review_repair.prepare_repair_checkout(cfg,ticked)["criteria"],["Preserve team IDs"])
                issue["body"]=issue["body"].replace("- [x] 1.","- [ ] 1.")
                with self.assertRaises(review_repair.RepairCriteriaMissing):
                    review_repair.prepare_repair_checkout(cfg,action)
                issue["body"]+="- [ ] unnumbered criterion\n"
                with self.assertRaises(review_repair.RepairCriteriaMissing):
                    review_repair.prepare_repair_checkout(cfg,repair)

    def test_missing_criteria_is_local_to_the_rejected_task_and_precedes_checkout(self):
        cfg = dict(project="owner/r", worktree="/work")
        action = dict(issue=413,repairPr=440,inputHead="a"*40)
        pull = dict(pr=440,head="a"*40,state="OPEN",base="main",headRepository="owner/r")
        with patch("kit.runtime.config.project_binding", return_value={"slug":"owner/r","branch":"main"}), \
             patch("kit.runtime.iteration.check_iteration"), \
             patch("kit.runtime.review_repair.linked_pull_inventory",return_value=dict(pulls=[pull])), \
             patch("kit.runtime.pull_review.task_evidence",return_value=dict(criterionProblems=["invalid"],criteria=[])), \
             patch("kit.runtime.task_source.materialize_source") as checkout, \
             self.assertRaises(review_repair.RepairCriteriaMissing):
            review_repair.prepare_repair_checkout(cfg,action)
        checkout.assert_not_called()
    def test_issue_outside_selected_iteration_cannot_prepare_a_repair_checkout(self):
        from kit.runtime.dispatch import Refused
        cfg = dict(project="owner/r", worktree="/work")
        with patch("kit.runtime.config.project_binding", return_value={"slug":"owner/r","branch":"main"}), \
             patch("kit.runtime.iteration.check_iteration", side_effect=Refused("left selected iteration")), \
             patch("kit.runtime.review_repair.linked_pull_inventory") as observe, \
             self.assertRaisesRegex(Refused, "left selected iteration"):
            review_repair.prepare_repair_checkout(cfg, dict(issue=413,repairPr=440,inputHead="a"*40))
        observe.assert_not_called()

    def test_worker_receives_the_published_train_tree_for_comparison(self):
        with tempfile.TemporaryDirectory() as directory:
            record = dict(train="train/night", head="a"*40, base="b"*40)
            digest = save_bytes(Path(directory), canonical(record))
            self.assertEqual(review_repair.conflict_reference(directory, dict(train="train/night",record=digest)),
                             dict(ref="refs/heads/train/night",revision="a"*40))

    def test_all_dropped_worker_compares_with_the_recorded_base(self):
        with tempfile.TemporaryDirectory() as directory:
            record = dict(train="train/night", head="b"*40, base="b"*40)
            digest = save_bytes(Path(directory), canonical(dict(record=record,result={"pushed":False})))
            self.assertEqual(review_repair.conflict_reference(directory, dict(train="train/night",record=digest))["revision"],
                             "b"*40)
