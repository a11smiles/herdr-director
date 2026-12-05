import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import Mock,patch

from kit.runtime.config import project_binding
from kit.runtime.delivery_publish import publish,write_verdict
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from test_effects import MemoryStore


class DeliveryPublishTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.fx = runpy.run_path(str(Path(__file__).resolve().parents[1]/"carried/adapters/codex/scripts/tests/run_set_verdict.py"))
        cfg = self.fx["fixture"]()
        cfg.update(train=dict(readyStatus="Ready"),review=dict(queue=dict(notReadyStatus="Not Ready")))
        (root/".process").mkdir()
        (root/".process/project.json").write_text(json.dumps(cfg))
        def git(*args):
            subprocess.run(["git","-C",root,*args],check=True,capture_output=True)
        git("init","--template=","-qb","main")
        git("add",".process")
        git("-c","user.email=t@localhost","-c","user.name=t","commit","-qm","Fixture")
        git("remote","add","origin",root.as_uri())
        self.binding = project_binding(root)
        self.cfg = dict(worktree=str(root),machine="host",project=self.binding["slug"],witness=str(root/"witness"))
        self.slot = self.cfg["project"]+"/completed-work-review/time"
        self.row = dict(issue=self.fx["ISSUE"],pr=50,head=self.fx["HEAD"])
        self.packet = dict(previousHead=None,task=dict(criteria=[dict(number=1)],criterionProblems=[]),
                           pull=dict(body="body",unresolved=[],draft=False,state="OPEN",mergeable="MERGEABLE"),
                           metadata=dict(current=True,valid=True),trunk=dict(required=False),provenance=dict(required=False),
                           qaGate=dict(required=True,passed=True),exemptions=dict(required=False),patch=dict(bytes=12),
                           ownerReviewDependencies=[])
        archive = root/"witness.review-evidence"
        evidence = save_bytes(archive,json.dumps(self.packet).encode())
        self.answer = dict(**self.row,evidence=evidence,criteria=[dict(number=1,result="passed",evidence="test output")],
                           checks=["unit test"],findings=[])
        self.action = dict(**self.row,evidence=evidence,id="a"*64,epoch=1,status="settled",stage="delivery-review",
                           disposition="approved",assessment=save_bytes(archive,json.dumps(self.answer).encode()))
        self.db = MemoryStore()
        self.db.state.update(project=self.cfg["project"],owner={"machine":"host"},actions={self.action["id"]:self.action},
                             jobs={self.slot:dict(job="completed-work-review",left=7,state="reserved",inventory="inventory",
                                  candidates=[self.row],preparations={str(self.row["issue"]):dict(next="review-evidence",
                                  evidence=evidence,pr=50,head=self.row["head"])})})
        self.scenario,self.log = root/"scenario.json",root/"gh.log"
        self.log.touch()
        self.env = dict(PATH=self.fx["FAKE_DIR"]+os.pathsep+os.environ["PATH"],
                        FAKE_GH_SCENARIO=str(self.scenario),FAKE_GH_LOG=str(self.log))

    def test_actual_writer_resumes_after_lost_readback_and_closes_the_capped_slot(self):
        measure = Mock(return_value=self.packet)
        def send():
            return publish(self.cfg,self.db,lambda:True,self.slot,self.row,self.action["id"],measure=measure)
        first = self.fx["scenario"]()
        first["readback"] = {"code":1,"stderr":"read unavailable"}
        self.scenario.write_text(json.dumps(first))
        with patch.dict(os.environ,self.env):
            with self.assertRaises(Refused):
                send()
            self.assertNotIn("verdicts",self.db.state["jobs"][self.slot])
            self.scenario.write_text(json.dumps(self.fx["scenario"](status="Ready",comments=[self.fx["marker_line"]()])))
            self.assertTrue(send())
            self.assertFalse(send())
        self.assertEqual(self.db.state["jobs"][self.slot]["state"],"complete")
        self.assertEqual(self.db.state["jobs"][self.slot]["verdicts"]["5"]["status"],"Ready")
        self.assertEqual(measure.call_count,2)
        self.assertEqual([json.loads(line)["kind"] for line in self.log.read_text().splitlines()],
                         ["read","comment","mutation","readback","read"])

    def test_same_sha_on_another_pr_is_refused_before_any_external_write(self):
        self.scenario.write_text(json.dumps(self.fx["scenario"]()))
        with patch.dict(os.environ,self.env), self.assertRaises(Refused):
            write_verdict(self.binding,dict(self.action,pr=87),self.answer,"Ready",True)
        self.assertEqual([json.loads(line)["kind"] for line in self.log.read_text().splitlines()],["read"])

    def test_dependency_or_changed_body_cannot_publish_ready(self):
        writer = Mock()
        def send(current):
            return publish(self.cfg,self.db,lambda:True,self.slot,self.row,self.action["id"],
                           measure=Mock(return_value=current),write=writer)
        self.assertFalse(send(dict(self.packet,ownerReviewDependencies=[42])))
        with self.assertRaises(Refused):
            send(dict(self.packet,pull=dict(self.packet["pull"],body="changed")))
        writer.assert_not_called()
