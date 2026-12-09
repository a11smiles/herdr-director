import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock

from kit.runtime.director import automation_window, finished_local_launch
from kit.runtime.dispatch import Refused
from kit.runtime.herdr import verify_director_session


class ProjectDirectoryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.subdir = self.root / "source"
        self.subdir.mkdir()
        subprocess.run(["git","init","--quiet","--template=",self.root], check=True)
        self.labels = {"herdr.space":"s2","herdr.tab":"a1","process.director":"a"*64}
        self.info = dict(address="t2",state="live",cwd=str(self.subdir),labels=self.labels)

    def read(self,*args,**kwargs):
        return Mock(stdout=json.dumps(self.info))

    def test_ordinary_session_inside_its_project_can_become_director(self):
        self.assertEqual(verify_director_session("t2",self.root,self.read),self.info)
        subprocess.run(["git","init","--quiet","--template=",self.subdir],check=True)
        with self.assertRaisesRegex(Refused,"this checkout"):
            verify_director_session("t2",self.root,self.read)

    def test_scheduled_window_follows_its_owning_session_within_the_same_checkout(self):
        cfg = dict(machine="m",project="example/project",worktree=str(self.root))
        state = dict(project=cfg["project"],owner=dict(machine="m",terminal="t2"),directorLaunch=dict(
            machine="m",terminal="t2",state="launched",id=self.labels["process.director"],startedAtMs=100))
        self.assertEqual(automation_window(cfg,state,self.read),dict(terminal="t2",sinceMs=100))
        self.info["cwd"] = str(self.root.parent)
        self.assertIsNone(automation_window(cfg,state,self.read))

    def test_closed_session_in_a_project_subfolder_can_be_replaced(self):
        self.info["state"] = "finished"
        cfg = dict(machine="m",worktree=str(self.root))
        launch = dict(machine="m",terminal="t2",state="launched",id=self.labels["process.director"])
        self.assertTrue(finished_local_launch(cfg,launch,self.read))
