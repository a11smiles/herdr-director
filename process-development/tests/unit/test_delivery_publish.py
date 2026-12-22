import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import Mock,patch

from kit.runtime.config import project_binding
from kit.runtime.delivery_publish import publish,publish_locked,verdict_name,write_verdict
from kit.runtime.journal import Conflict
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from test_effects import MemoryStore


from launched import past_interpreter  # noqa: E402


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

    def test_verdict_name_selects_the_reviewer_status_or_refuses_unowned_projects(self):
        self.assertEqual(verdict_name(self.binding,True),"Ready")
        self.assertEqual(verdict_name(self.binding,False),"Not Ready")
        for label,change in (("no reviewer statuses",lambda p:p["codex"].update(reviewer="nobody")),
                             ("negative not owned",lambda p:p["review"]["queue"].update(notReadyStatus="Elsewhere")),
                             ("ready status differs",lambda p:p["train"].update(readyStatus="Other"))):
            with self.subTest(label):
                project = json.loads(json.dumps(self.binding["project"]))
                change(project)
                with self.assertRaises(Refused):
                    verdict_name(dict(self.binding,project=project),True)

    def test_write_verdict_reports_negative_comment_and_refuses_unconfirmed_results(self):
        def run(stdout=None,code=0,approved=False,verdict="Not Ready",**override):
            record = dict(issue=self.action["issue"],verdict=verdict,head=self.action["head"],
                          pr=[dict(number=50,head=self.action["head"])],result="done",read_back=verdict)
            record.update(override)
            seen = {}
            real_run = subprocess.run
            def fake(args,**kw):
                if Path(str(past_interpreter(args)[0])).name!="set-verdict":
                    return real_run(args,**kw)
                seen["args"] = args
                if "--comment-file" in args:
                    seen["comment"] = Path(args[args.index("--comment-file")+1]).read_text()
                return subprocess.CompletedProcess(args,code,stdout=json.dumps(record) if stdout is None else stdout,stderr="")
            answer = dict(self.answer,findings=["finding one"],checks=["check one"])
            with patch("kit.runtime.delivery_publish.subprocess.run",fake):
                return write_verdict(self.binding,self.action,answer,verdict,approved),seen
        receipt,seen = run()
        self.assertEqual(receipt,dict(status="Not Ready",head=self.action["head"],pr=50,issue=self.action["issue"]))
        self.assertEqual(seen["comment"],"Findings:\n- finding one\n\nChecks:\ncheck one\n")
        receipt,seen = run(approved=True,verdict="Ready",result="already set",status_before="Ready",read_back=None)
        self.assertNotIn("comment",seen)
        for label,kwargs in (("exit",dict(stdout="",code=3)),("wrong head",dict(head="f"*40)),
                             ("wrong pr",dict(pr=[])),("unread",dict(read_back="Ready")),
                             ("already set elsewhere",dict(result="already set",status_before="Ready")),
                             ("ownership changed",dict(approved=True,verdict="Not Ready"))):
            with self.subTest(label), self.assertRaises(Refused):
                run(**kwargs)

    def test_publish_locked_declines_or_refuses_and_retries_the_receipt_append(self):
        key = str(self.row["issue"])
        original = json.loads(json.dumps(self.action))
        self.db.state["actions"][self.action["id"]] = dict(original)
        good = dict(status="Ready",head=self.row["head"],pr=50,issue=self.row["issue"])
        def call(**kw):
            return publish_locked(self.cfg,self.db,kw.get("enabled",lambda:True),self.slot,self.row,
                                  self.action["id"],kw.get("measure",Mock(return_value=self.packet)),
                                  kw.get("write",Mock(return_value=good)))
        self.assertFalse(call(enabled=lambda:False))
        self.db.state["owner"]["machine"] = "other"
        self.assertFalse(call())
        self.db.state["owner"]["machine"] = "host"
        for label,change in (("not settled",lambda a:a.update(status="open")),("future epoch",lambda a:a.update(epoch=9)),
                             ("no verdict authorized",lambda a:a.update(disposition="approved-ish")),
                             ("other project",None)):
            with self.subTest(label):
                saved = json.loads(json.dumps(self.db.state))
                if change:
                    change(self.db.state["actions"][self.action["id"]])
                    with self.assertRaises(Refused):
                        call()
                else:
                    with patch("kit.runtime.delivery_publish.project_binding",return_value=dict(self.binding,slug="elsewhere")), self.assertRaises(Refused):
                        call()
                self.db.state = saved
        def drift(*a):
            self.db.state["actions"][self.action["id"]] = dict(original,note="drift")
            return self.packet
        writer = Mock()
        self.assertFalse(call(measure=drift,write=writer))
        writer.assert_not_called()
        self.db.state["actions"][self.action["id"]] = dict(original)
        real = self.db.append
        raced = []
        def append(base,state):
            if not raced:
                raced.append(base)
                raise Conflict()
            return real(base,state)
        self.db.append = append
        self.assertTrue(call())
        self.assertEqual(len(raced),1)
        self.assertEqual(self.db.state["jobs"][self.slot]["verdicts"][key]["status"],"Ready")
        self.db.append = real
        self.db.state["jobs"][self.slot].pop("verdicts")
        def conflicting(*a):
            self.db.state["jobs"][self.slot]["verdicts"] = {key:dict(status="Other")}
            return good
        with self.assertRaises(Refused):
            call(write=conflicting)
        def same(*a):
            self.db.state["jobs"][self.slot]["verdicts"] = {key:dict(good,action=self.action["id"],assessment=self.action["assessment"])}
            return good
        self.db.state["jobs"][self.slot].pop("verdicts")
        self.assertTrue(call(write=same))
        self.db.state["jobs"][self.slot].pop("verdicts")
        self.db.append = Mock(side_effect=Conflict())
        with self.assertRaises(Conflict):
            call()
        self.assertEqual(self.db.append.call_count,8)
        self.db.append = real
        def moved(*a):
            self.db.state["jobs"][self.slot]["preparations"][key]["head"] = "e"*40
            return good
        with self.assertRaises(Refused):
            call(write=moved)

    def test_publish_returns_false_while_another_publisher_holds_the_verdict_lock(self):
        with patch("kit.runtime.delivery_publish.fcntl.flock",side_effect=BlockingIOError):
            self.assertFalse(publish(self.cfg,self.db,lambda:True,self.slot,self.row,self.action["id"]))
