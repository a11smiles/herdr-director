"""Publish an architect-only repair against a disposable, private GitHub Task and PR."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import uuid

from kit.runtime.metadata_correction import architect_identity
from kit.runtime.plans import save_bytes
from kit.runtime.pull_review import _read_metadata,refresh_attribution
from kit.runtime.task_publication import branch_pull,confirm_issue_target,publish_task


class HostedMetadataTests(unittest.TestCase):
    def test_original_head_passes_native_validator_after_broker_body_repair(self):
        slug=os.environ["PROCESS_VETTING_HOSTED_REPO"]
        scratch=Path.home()/".process/vetting/scratch"
        evidence=Path(os.environ["PROCESS_VETTING_HOSTED_EVIDENCE"]).resolve()
        self.assertTrue(evidence.is_relative_to(scratch.resolve()))
        def run(*args,cwd=None,env=None):
            return subprocess.check_output(args,cwd=cwd,env=env,text=True,stderr=subprocess.PIPE,timeout=180).strip()
        repo=json.loads(run("gh","repo","view",slug,"--json","nameWithOwner,isPrivate,defaultBranchRef"))
        self.assertTrue(repo["isPrivate"] and repo["nameWithOwner"]==slug and slug.split("/")[1].startswith("herdr-process-vetting-"))
        branch="fixture/metadata-"+uuid.uuid4().hex
        base=repo["defaultBranchRef"]["name"]
        with tempfile.TemporaryDirectory(dir=scratch) as tmp:
            root=Path(tmp)
            run("gh","repo","clone",slug,str(root/"repo"),"--","--single-branch","--branch",base)
            checkout=root/"repo"
            def git(*args):
                return run("git","-c","core.hooksPath=/dev/null","-C",checkout,*args)
            task=int(run("gh","issue","create","-R",slug,"--type","Task","--title","Verify PR metadata repair",
                         "--body","Validate a synthetic PR metadata correction.").rsplit("/",1)[1])
            self.addCleanup(run,"gh","issue","close",str(task),"-R",slug)
            git("switch","-c",branch)
            (checkout/"metadata-fixture.txt").write_text(branch+"\n")
            git("add","metadata-fixture.txt")
            git("-c","user.name=Fixture","-c","user.email=fixture@localhost","commit","-m","Verify metadata repair")
            head=git("rev-parse","HEAD")
            git("push","origin",branch)
            qa_text="QA verified this synthetic metadata fixture."
            prose=f"Closes #{task}\n\nLane: Trivial\n\n"+qa_text
            title="[process] Verify hosted metadata repair"
            pr=int(run("gh","pr","create","-R",slug,"--head",branch,"--base",base,"--title",title,
                       "--draft","--body",prose).rsplit("/",1)[1])
            self.addCleanup(run,"gh","pr","close",str(pr),"-R",slug,"--delete-branch")
            binding=dict(root=str(checkout),branch=base,slug=slug)
            refresh_attribution(binding,pr,head)
            hosted=branch_pull(binding,branch)
            native=_read_metadata(binding,pr,head)
            self.assertTrue(native["current"])
            self.assertFalse(native["valid"])
            actor=architect_identity(dict(role="application-architect",harness="codex",model="fixture-only"))
            from kit.runtime.metadata_correction import BLOCK
            match=BLOCK.search(hosted["body"])
            meta=json.loads(match[1])
            meta["agents"].append(actor)
            for name,level in (("confidence","C0"),("risk","R0")):
                meta["assessments"][name]["assessor"]=actor["id"]
                if "- assessments."+name+".level " in native["validationReport"]:
                    meta["assessments"][name]["level"]=level
            corrected=hosted["body"][:match.start(1)]+json.dumps(meta,indent=2)+hosted["body"][match.end(1):]
            def archive(folder,data):
                return save_bytes(root/folder,json.dumps(data).encode())
            qa=archive("qa",dict(issue=task,head=head,report=qa_text))
            original=dict(issue=task,head=head,branch=branch,title=title,body=prose,qa=qa)
            prior=archive("pr",original)
            proposal=archive("pr",dict(original,body=corrected))
            digest=archive("pr",dict(issue=task,pr=pr,head=head,validator=native["validationReport"],body=hosted["body"]))
            state=dict(tasks={str(task):dict(active=None,stage="publish-task-pr",qaReceipt="qa",prReceipt="architect",
                               publication=dict(pr=pr,head=head,handoff=prior))},
                       actions=dict(qa=dict(inputHead=head,status="settled",disposition="approved",assessment=qa),
                               architect=dict(issue=task,inputHead=head,stage="completion",status="settled",disposition="approved",
                                              metadataArchitect=actor,assessment=proposal,metadataEvidence=digest)))
            for _ in range(2):
                receipt=publish_task(binding,state,task,dict(revision=head),root/"pr",root/"qa",lambda:None,
                                    verify=lambda binding,issue,number,sha:confirm_issue_target(binding,issue,dict(pr=number)))
            final=_read_metadata(binding,pr,head)
            self.assertTrue(final["current"] and final["valid"],final["validationReport"])
            self.assertEqual(branch_pull(binding,branch)["body"],corrected)
            evidence.write_text(json.dumps(dict(task=task,pr=pr,head=head,receipt=receipt,
                                original=native["validationReport"],corrected=final["validationReport"]),indent=2))
