from pathlib import Path
import tempfile
import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.migration import history_baseline
from kit.runtime.task_source import prepare_source
from kit.runtime.train_source import git
from kit.runtime.worker_receipts import source_for


class TaskSourceTests(unittest.TestCase):
    def test_qa_receives_the_approved_developer_commit_after_trunk_advances(self):
        from kit.runtime.worker_receipts import action_area
        receipt,head="a"*64,"b"*40
        cfg=dict(project="example/glory",checkoutRoot="/workers",taskSources={"413":{"revision":"c"*40}})
        task=dict(artifact=receipt,launchAdmission={"source":{"revision":"d"*40}})
        state=dict(tasks={"413":task},actions={receipt:dict(issue=413,stage="development",disposition="approved",head=head)})
        source=source_for(cfg,state,413)
        self.assertEqual(source,dict(revision=head,verifiedHistory=True,
                                     repository=str(action_area(cfg,receipt)/f"verified-{head}.git")))

    def test_receipts_from_another_issue_or_role_cannot_supply_qa_source(self):
        receipt="a"*64
        for issue,stage,disposition in ((412,"development","approved"),(413,"qa","approved"),(413,"development","interrupted")):
            with self.subTest(issue=issue,stage=stage,disposition=disposition):
                state=dict(tasks={"413":{"artifact":receipt}},
                           actions={receipt:dict(issue=issue,stage=stage,disposition=disposition,head="b"*40)})
                with self.assertRaisesRegex(Refused,"does not belong"):
                    source_for({},state,413)

    def test_verified_new_task_keeps_its_first_trunk_revision_after_a_different_machine_resumes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            git(root,"init","--quiet","--template=","-b","trunk")
            git(root,"config","user.name","test")
            git(root,"config","user.email","test@localhost")
            git(root,"commit","-qm","initial","--allow-empty")
            original = git(root,"rev-parse","HEAD")
            cfg = dict(witness=str(root/"first"),remote=str(root),worktree=str(root),taskSources={})
            binding = {"branch":"trunk"}
            task = dict(historyBaseline=history_baseline({"newTask":True}))
            state = dict(tasks={"2":task})
            source = prepare_source(cfg,state,2,binding)
            self.assertEqual(source,dict(ref="refs/heads/trunk",revision=original))
            task["launchAdmission"] = {"source":source}
            git(root,"commit","-qm","advance trunk","--allow-empty")
            next_host = dict(cfg,witness=str(root/"second"))
            self.assertEqual(prepare_source(next_host,state,2,binding),source)
            cached = source_for(next_host,state,2)
            self.assertEqual(cached["revision"],original)
            self.assertEqual(git(cached["repository"],"cat-file","-t",original),"commit")
            task.clear()
            task["historyBaseline"] = history_baseline({})
            with self.assertRaisesRegex(Refused,"migrated"):
                prepare_source(cfg,state,2,binding)
            task["source"] = source
            with self.assertRaisesRegex(Refused,"moved"):
                prepare_source(cfg,state,2,binding)
