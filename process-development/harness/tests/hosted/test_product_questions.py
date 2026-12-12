import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import uuid

from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.product_questions import open_question,question_spec
from kit.runtime.question_sweep import claim_comment,publish_answer,question_evidence,verify_answer
from kit.runtime.tracker import query
from kit.runtime.task_create import create_remote
from test_requirement_creation import Store


class HostedQuestionTests(unittest.TestCase):
    def test_lost_creation_reply_recovers_the_same_linked_question(self):
        slug=os.environ["PROCESS_VETTING_HOSTED_REPO"]
        def gh(*args):
            return subprocess.check_output(["gh",*args],text=True,timeout=90).strip()
        repo=json.loads(gh("repo","view",slug,"--json","nameWithOwner,isPrivate,isArchived"))
        self.assertTrue(repo["isPrivate"] and not repo["isArchived"] and repo["nameWithOwner"]==slug
                        and slug.split("/")[1].startswith("herdr-process-vetting-"))
        suffix=uuid.uuid4().hex
        api="repos/"+slug
        milestone="Question fixture "+suffix
        milestone_id=json.loads(gh("api","-X","POST",api+"/milestones","-f","title="+milestone))["number"]
        self.addCleanup(gh,"api","-X","PATCH",api+"/milestones/"+str(milestone_id),"-f","state=closed")
        if "question" not in gh("api",api+"/labels?per_page=100","--paginate","--jq",".[].name").splitlines():
            gh("label","create","question","-R",slug)
        parent=int(gh("issue","create","-R",slug,"--type","Requirement","--milestone",milestone,"--title",
                      "Synthetic Question parent "+suffix,"--body","Disposable receipt rehearsal.").rsplit("/",1)[1])
        self.addCleanup(gh,"issue","close",str(parent),"-R",slug)
        report=dict(parent=parent,title="Synthetic product decision "+suffix,body="### Question\nWhich fixture label is public?")
        binding=dict(slug=slug,project={"labels":{"question":"question"}})
        _,proposal=question_spec(binding,report)
        store=Store(slug)
        with tempfile.TemporaryDirectory() as tmp:
            cfg=dict(machine="fixture",witness=tmp+"/head")
            digest=save_bytes(Path(tmp)/"head.incidental-evidence",json.dumps(report).encode())
            identity="a"*64
            store.state["productQuestions"]={identity:dict(issue=parent,source="s",status="pending",digest=digest)}
            def lost(*args,**kwargs):
                create_remote(*args,**kwargs)
                raise TimeoutError("simulated lost hosted reply")
            with self.assertRaises(Refused):
                open_question(cfg,store,binding,identity,dict(proposal,parent=parent+1),lambda:True)
            with self.assertRaises(TimeoutError):
                open_question(cfg,store,binding,identity,proposal,lambda:True,send=lost,placement=lambda *_:None)
            record=open_question(cfg,store,binding,identity,proposal,lambda:True,send=self.fail)
            question=record["number"]
            self.addCleanup(gh,"issue","close",str(question),"-R",slug)
            self.assertEqual(open_question(cfg,store,binding,identity,proposal,lambda:True,send=self.fail),record)
            children=json.loads(gh("api",f"{api}/issues/{parent}/sub_issues"))
            self.assertEqual([(r["number"],r["type"]["name"]) for r in children],[(question,"Question")])
            self.assertEqual([label["name"] for label in children[0]["labels"]],["question"])
            self.assertEqual(children[0]["milestone"]["title"],milestone)
            self.assertEqual(json.loads(gh("api",f"{api}/issues/{parent}/dependencies/blocked_by")),[])
            login=json.loads(gh("api","user"))["login"]
            binding["project"].update(productOwnerLogin=login,tracker={"questions":{"type":"Question"}})
            owner=json.loads(gh("api","-X","POST",f"{api}/issues/{question}/comments","-f","body=Publish the blue fixture label."))
            packet=question_evidence(binding,question)
            self.assertEqual(packet["answer"]["id"],owner["id"])
            action=dict(epoch=store.state["epoch"],id=suffix,issue=question,status="settled",assessment="fixture",settledAt=0)
            store.state.setdefault("actions",{})[suffix]=action.copy()
            result=dict(issue=question,answer=owner["id"],route="resolve",text="Publish the blue fixture label.",evidence="blue fixture label")
            verify_answer(packet,action,result,"approved")
            statuses=[]
            def interrupt(args):
                reply=query(args)
                if "--method" in args:
                    raise TimeoutError("lost comment response")
                return reply
            def publish(read):
                return publish_answer(binding,packet,result,action,lambda: self.assertEqual(question_evidence(binding,question),packet),
                    lambda target,body:claim_comment(cfg,store,binding,lambda:True,action,target,body),read=read,
                    write_status=lambda _,i,s:statuses.append((i,s)),queue=lambda _,s,**kw:dict(items=[dict(issue=i) for i,v in statuses if v==s]))
            with self.assertRaises(TimeoutError):
                publish(interrupt)
            self.assertEqual(publish(query),"Resolved")
            self.assertEqual(publish(query),"Resolved")
            self.assertEqual(statuses,[(question,"Resolved")])
            for target in (parent,question):
                rows=query(["api",f"{api}/issues/{target}/comments"])
                self.assertEqual(sum(suffix+" -->" in row["body"] for row in rows),1)
            if os.environ.get("PROCESS_VETTING_HOSTED_EVIDENCE"):
                output=Path(os.environ["PROCESS_VETTING_HOSTED_EVIDENCE"]).resolve()
                self.assertTrue(output.is_relative_to((Path.home()/".process/vetting/scratch").resolve()))
                output.write_text(json.dumps(dict(repository=slug,parent=parent,question=question,answer=owner["id"],
                                                  decisionMarker=suffix,verifiedComments=2)))
