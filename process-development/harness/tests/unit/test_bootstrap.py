import json
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock,patch
from pathlib import Path
from kit.runtime.bootstrap import first_action
from kit.runtime.director_channel import DirectorChannel
from kit.runtime.directions import record_direction
from kit.runtime.workflow import begin_task
from test_effects import MemoryStore


class BootstrapTests(unittest.TestCase):
    def test_argv_status_and_unsafe_pointer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            launcher=root/"bin/process"
            launcher.parent.mkdir()
            shutil.copy2(Path(__file__).resolve().parents[2]/"packaging/process-bootstrap",launcher)
            target=root/"releases/rev/bin/process"
            target.parent.mkdir(parents=True)
            target.write_text('#!/bin/sh\nprintf "%s" "$1"\nexit 7\n')
            target.chmod(0o755)
            active=root/"current"
            active.symlink_to("releases/rev")
            result=subprocess.run([launcher,'two words; $x'],text=True,capture_output=True)
            self.assertEqual((result.stdout,result.returncode),('two words; $x',7))
            active.unlink()
            active.symlink_to(root)
            rejected=subprocess.run([launcher],text=True,capture_output=True)
            self.assertNotEqual(rejected.returncode,0)
            self.assertIn("outside",rejected.stderr)


class DirectorBootstrapTests(unittest.TestCase):
    def setUp(self):
        scratch=tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root=Path(scratch.name)
        self.store=MemoryStore()
        self.owner=dict(machine="m",terminal="t1")
        self.store.state.update(owner=self.owner,directorLaunch=dict(self.owner,id="d"*64,state="launched"))
        self.cfg=dict(machine="m",project="r",automaticSources=True,witness=str(self.root/"head"),worktree=str(self.root))
        self.broker=Mock()
        self.broker.capacity.return_value=(3,["t1"])
        self.enabled=Mock(return_value=True)
        self.channel=DirectorChannel(self.cfg,self.store,self.broker,Mock(),enabled=self.enabled)
        self.addCleanup(self.channel.close)
        self.channel.select=Mock(return_value=dict(next="no-eligible-task"))
        self.channel.dispatch=Mock(return_value=dict(id="a"*64,stage="refinement"))

    def start(self,**kwargs):
        return first_action(self.channel,self.root,self.owner,1,**kwargs)

    def test_registered_project_without_tracker_waits_for_work_after_start(self):
        subprocess.run(["git","init","-q",self.root],check=True)
        (self.root/".process").mkdir()
        (self.root/".process/project.json").write_text(json.dumps(dict(repository=dict(slug="fixture/sample",defaultBranch="main"))))
        self.cfg["project"]="fixture/sample"
        del self.channel.select
        result=self.start(clock=lambda:1)
        self.assertEqual(result["action"],dict(next="no-eligible-task",reason="project has no registered tracker"))
        self.assertEqual(result["wakeAt"],60)
        self.channel.dispatch.assert_not_called()

    def test_empty_queue_restores_one_due_check_in_a_fresh_broker_and_repeated_start_reuses_it(self):
        decision=record_direction(self.cfg,self.store,dict(instruction="Use the project's signed plan.",source="owner",
                                                          scope="project",supersedes=None))
        first=self.start(clock=lambda:89)
        self.assertEqual((first["action"],first["wakeAt"],first["directions"]),(dict(next="no-eligible-task"),120,[decision["id"]]))
        tip=self.store.tip
        self.assertEqual(self.start(clock=lambda:91),first)
        self.assertEqual(self.store.tip,tip)
        self.channel.select.assert_called_once()
        self.channel=DirectorChannel(self.cfg,self.store,self.broker,Mock(),enabled=self.enabled)
        self.addCleanup(self.channel.close)
        self.channel.select=Mock(return_value=dict(next="dispatch",issue=3))
        self.channel.dispatch=Mock(return_value=dict(id="a"*64,stage="refinement"))
        with patch("kit.runtime.director_channel.find_director",return_value="t1"),patch("kit.runtime.bootstrap.time.time",return_value=120):
            self.channel.scheduled_bootstrap(119)
            self.assertIsNone(self.channel.boot_future)
            self.channel.scheduled_bootstrap(120)
            self.channel.boot_future.result(timeout=3)
            self.channel.scheduled_bootstrap(121)
        self.assertEqual(self.store.state["directorBootstrap"]["action"]["receipt"],"a"*64)
        self.channel.select.assert_called_once()
        self.channel.dispatch.assert_called_once()

    def test_existing_session_full_capacity_and_owner_hold_each_prevent_a_new_assignment(self):
        self.enabled.return_value=False
        self.assertEqual(self.start(clock=lambda:1)["action"]["next"],"observe-project-hold")
        self.broker.capacity.assert_not_called()
        self.enabled.return_value=True
        self.broker.capacity.return_value=(3,["t1","t2","t3"])
        self.assertEqual(self.start(wake=True,clock=lambda:60)["action"]["next"],"observe-capacity")
        self.store.state["actions"]["work"]=dict(status="acknowledged",id="work",issue=10,terminal="t2",stage="development")
        with patch("kit.runtime.bootstrap.find_launch",return_value="t2") as find:
            observed=self.start(wake=True,clock=lambda:120)["action"]
        find.assert_called_once_with("work","t1",str(self.root))
        self.assertEqual(observed,dict(next="reconcile-existing-action",observed=True,receipt="work",stage="development"))
        self.channel.select.assert_not_called()
        self.channel.dispatch.assert_not_called()
        self.assertEqual(self.store.state["directorBootstrap"]["wakeAt"],180)
        with patch("kit.runtime.director_channel.find_director",return_value="t1"):
            self.channel.scheduled_bootstrap(180)
            self.assertIsNone(self.channel.boot_future,"An occupied issue must not race a no-op scheduler journal write")
        self.store.state["actions"]["work"]["status"]="settled"
        self.broker.capacity.return_value=(3,["t1"])
        self.channel.select.return_value=dict(next="dispatch",issue=12)
        recovered=self.start(wake=True,clock=lambda:180)
        self.assertEqual(recovered["action"]["issue"],12)
        self.assertEqual(self.start(clock=lambda:181),recovered)
        self.channel.dispatch.assert_called_once()

    def test_interruption_after_intake_recovers_the_registered_task_without_selecting_a_second_one(self):
        def interrupted(streams,claimed,active,epoch,*,origin,start_group):
            self.assertTrue(start_group)
            begin_task(self.store.state,8,["Original scope."])
            self.store.state["tasks"]["8"].update(registrationOrigin=origin,scope_evidence="original")
            raise ConnectionError("interrupted after registration")
        self.channel.select.side_effect=interrupted
        with self.assertRaises(ConnectionError):
            self.start()
        recovered=self.start()
        self.assertEqual(recovered["action"]["issue"],8)
        self.assertEqual(self.start(),recovered)
        self.channel.select.assert_called_once()
        self.channel.dispatch.assert_called_once()
