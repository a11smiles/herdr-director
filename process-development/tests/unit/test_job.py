import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime
from unittest.mock import Mock, patch
from kit.runtime.job_cli import collect_due, ScheduledJournal
from kit.runtime.dispatch import Refused
from kit.runtime.build_checks import run_train_step, wait_for_train
from test_effects import MemoryStore
D=Path(__file__).resolve().parents[2]


class JobEntryTests(unittest.TestCase):
    def test_inventory_skips_stopped_window_then_executes_only_newly_due_jobs(self):
        store=MemoryStore()
        store.state["owner"]=dict(machine="m",terminal="t1")
        cfg=dict(project="r",machine="m",worktree="/fixture",trainEnabled=True)
        when=datetime.fromisoformat("2026-12-07T19:20:00+00:00")
        previous=when.replace(hour=18)
        new_start=int(when.replace(minute=18).timestamp()*1000)
        observe=Mock(return_value=dict(terminal="t1",sinceMs=new_start))
        read=Mock(return_value=dict(scanned=0,items=[],candidates=[],excluded=[]))
        policy=dict(timezone="UTC",jobs={"train-build":dict(group="train",minutes=[17,21])})
        binding=dict(slug="r",project=dict(train=dict(readyStatus="Ready")))
        with patch("kit.runtime.job_cli.project_binding",return_value=binding),patch("kit.runtime.job_cli.schedules",return_value=policy):
            self.assertEqual(collect_due(cfg,store,when,read,since=previous,director_window=observe),[])
            observe.return_value=None
            self.assertEqual(collect_due(cfg,store,when.replace(minute=21),read,since=previous,director_window=observe),[])
            read.assert_not_called()
            observe.return_value=dict(terminal="t1",sinceMs=new_start)
            rows=collect_due(cfg,store,when.replace(minute=21),read,since=previous,director_window=observe)
            self.assertEqual([r["slot"] for r in rows],["r/train-build/2026-12-07T19:21:00+00:00"])
        with self.assertRaisesRegex(Refused,"stopped"):
            ScheduledJournal(store,lambda state:False).append(store.tip,store.state)

    def test_in_flight_train_wait_stops_if_a_different_director_starts(self):
        window=dict(terminal="t1",sinceMs=1000)
        changed=dict(terminal="t2",sinceMs=2000)
        check=Mock(side_effect=[window,window,changed])
        wait=Mock(side_effect=subprocess.TimeoutExpired("build",5))
        with self.assertRaisesRegex(Refused,"Director stopped"):
            run_train_step(check,lambda:wait_for_train(wait,3600))
        wait.assert_called_once()
    def test_queue_entry_reads_github_without_writing_project_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git","init","-q",root],check=True)
            (root/".process").mkdir()
            config = dict(repository=dict(slug="o/r",defaultBranch="main"),train=dict(readyStatus="Ready"),
                          tracker=dict(kind="github-project",number=2,owner="o",statusField="Status"))
            (root/".process/project.json").write_text(json.dumps(config))
            gh = root/"gh"
            gh.write_text("#!/bin/sh\ncase \"$1 $2\" in\n'project view') echo '{\"id\":\"P\"}';;\n"
                "'api graphql') echo '{\"data\":{\"node\":{\"items\":{\"nodes\":[],\"totalCount\":0,"
                "\"pageInfo\":{\"hasNextPage\":false,\"endCursor\":null}}}}}';;\n*) exit 9;; esac\n")
            gh.chmod(0o755)
            cmd = [D/"kit/bin/process-job","queue","--project",root,"--job","train-build"]
            env = dict(os.environ,PATH=str(root)+os.pathsep+os.environ["PATH"])
            reply = json.loads(subprocess.check_output(cmd,text=True,env=env))
            self.assertEqual(reply,dict(project="P",status="Ready",scanned=0,items=[],candidates=[],excluded=[]))

    def test_project_slots_and_no_dispatch_from_observation(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);subprocess.run(["git","init","-q",d],check=True)
            p=root/".process/project";p.mkdir(parents=True)
            (p.parent/"project.json").write_text('{"repository":{"slug":"o/r","defaultBranch":"main"}}')
            shutil.copyfile(D/"tests/fixtures/sample-project/.process/project/schedules.json",p/"schedules.json")
            cmd=[D/"kit/bin/process-job","due","--project",root,"--at","2026-12-02T01:30:00-05:00"]
            off=subprocess.run(cmd,capture_output=True,text=True)
            self.assertEqual(json.loads(off.stdout),[])
            on=subprocess.run(cmd+["--train-enabled"],capture_output=True,text=True)
            self.assertEqual(json.loads(on.stdout),[{"job":"train-promotion","slot":"o/r/train-promotion/2026-12-02T06:30:00+00:00"}])
            recovered = subprocess.run(cmd+["--train-enabled","--since","2026-12-01T22:17:01-05:00"],
                                       capture_output=True,text=True,check=True)
            self.assertEqual(json.loads(recovered.stdout), [
                {"job":"completed-work-review","slot":"o/r/completed-work-review/2026-12-02T06:00:00+00:00"},
                {"job":"train-build","slot":"o/r/train-build/2026-12-02T06:17:00+00:00"},
                {"job":"train-promotion","slot":"o/r/train-promotion/2026-12-02T06:30:00+00:00"}])
            self.assertNotEqual(subprocess.run(cmd+["--other"],capture_output=True).returncode,0)
