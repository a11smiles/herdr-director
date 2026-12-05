import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime
from unittest.mock import Mock
from kit.runtime.job_cli import collect_due
from test_effects import MemoryStore
D=Path(__file__).resolve().parents[2]


class JobEntryTests(unittest.TestCase):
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
