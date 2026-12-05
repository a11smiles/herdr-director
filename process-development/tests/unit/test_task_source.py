from pathlib import Path
import tempfile
import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.migration import history_baseline
from kit.runtime.task_source import prepare_source
from kit.runtime.train_source import git
from kit.runtime.worker_receipts import source_for


class TaskSourceTests(unittest.TestCase):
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
