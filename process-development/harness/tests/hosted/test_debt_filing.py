"""Verify the actual GitHub Feature, debt Requirement and Task attachments in a disposable repository."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import uuid

from kit.runtime.debt_filing import debt_children,filing_child,open_debt_requirement
from kit.runtime.plans import save_bytes
from kit.runtime.task_create import create_task
from test_requirement_creation import Store


class HostedDebtTests(unittest.TestCase):
    def test_two_reports_leave_one_requirement_with_one_direct_task(self):
        slug=os.environ["PROCESS_VETTING_HOSTED_REPO"]
        output=Path(os.environ["PROCESS_VETTING_HOSTED_EVIDENCE"])
        scratch=Path.home()/".process/vetting/scratch"
        self.assertTrue(output.resolve().is_relative_to(scratch.resolve()))
        def gh(*args):
            return subprocess.check_output(["gh",*args],text=True,timeout=90).strip()
        repo=json.loads(gh("repo","view",slug,"--json","nameWithOwner,isPrivate,isArchived"))
        self.assertTrue(repo["isPrivate"] and not repo["isArchived"] and repo["nameWithOwner"]==slug
                        and slug.split("/")[1].startswith("herdr-process-vetting-"))
        api="repos/"+slug
        labels=gh("api",api+"/labels?per_page=100","--paginate","--jq",".[].name").splitlines()
        if "debt" not in labels:
            gh("label","create","debt","-R",slug,"--description","Synthetic technical debt filing tests")
        unique=uuid.uuid4().hex
        milestone="Debt rehearsal "+unique
        milestone_record=json.loads(gh("api","-X","POST",api+"/milestones","-f","title="+milestone))
        self.addCleanup(gh,"api","-X","PATCH",api+"/milestones/"+str(milestone_record["number"]),"-f","state=closed")
        feature=int(gh("issue","create","-R",slug,"--type","Feature","--title","Synthetic Feature "+unique,
                       "--body","Disposable debt filing fixture.").rsplit("/",1)[1])
        self.addCleanup(gh,"issue","close",str(feature),"-R",slug)
        source=int(gh("issue","create","-R",slug,"--type","Task","--title","Synthetic source "+unique,
                      "--body","Original Task continues independently.").rsplit("/",1)[1])
        self.addCleanup(gh,"issue","close",str(source),"-R",slug)
        def row(title):
            return dict(title=title,body="### Acceptance criteria\n- [ ] 1. A fallback is visible.\n\nSource #"+str(source))
        req=row("Synthetic fallback "+unique)
        work=row("Render synthetic fallback "+unique)
        binding=dict(slug=slug)
        store=Store(slug)
        with tempfile.TemporaryDirectory(dir=scratch) as tmp:
            cfg=dict(machine="fixture",witness=tmp+"/head")
            spec=dict(feature=feature,labels=["debt"],milestone=milestone,requirement=req,tasks=[work])
            proposal=dict(req,feature=feature,labels=["debt"],milestone=milestone,tasks=1,iteration=None)
            def requirement(identity):
                data=dict(spec,finding=identity)
                store.state.setdefault("incidentalFindings",{})[identity]=dict(issue=source,status="ready-to-file",
                        assessment=save_bytes(Path(tmp)/"head.incidental-evidence",json.dumps(data).encode()))
                return open_debt_requirement(cfg,store,binding,identity,proposal,lambda:True)
            first=requirement("a"*64)
            parent=first["number"]
            self.addCleanup(gh,"issue","close",str(parent),"-R",slug)
            self.assertEqual(requirement("b"*64)["number"],parent)
            self.assertEqual([r["number"] for r in debt_children(binding,feature)],[parent])
            inputs=dict(work,labels=spec["labels"],milestone=milestone,blockers=[])
            def size(binding,issue,*,adding):
                return dict(overLimit=len(json.loads(gh("api",f"{api}/issues/{issue}/sub_issues")))>=10,otherIteration=[])
            task=create_task(cfg,store,binding,parent,inputs,lambda:True,measure=size)["number"]
            self.addCleanup(gh,"issue","close",str(task),"-R",slug)
            self.assertEqual(filing_child(binding,parent,work["body"]),task)
            self.assertEqual(create_task(cfg,store,binding,parent,inputs,lambda:True,measure=size)["number"],task)
            for number,kind,row in ((parent,"Requirement",req),(task,"Task",work)):
                actual=json.loads(gh("api",f"{api}/issues/{number}"))
                self.assertEqual(actual["type"]["name"],kind)
                self.assertEqual(actual["title"],row["title"])
                self.assertTrue(actual["body"].endswith(row["body"]))
                self.assertEqual(actual["milestone"]["title"],milestone)
                self.assertIn("debt",[label["name"] for label in actual["labels"]])
                self.assertEqual(actual["state"],"open")
            self.assertEqual(json.loads(gh("api",f"{api}/issues/{source}/dependencies/blocked_by")),[])
            output.write_text(json.dumps(dict(feature=feature,source=source,requirement=parent,task=task,
                                              repeats=2,sourceBlockers=[]),indent=2))
