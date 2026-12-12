"""Exercise GitHub review writes and readbacks inside the private, disposable vetting repository."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
import uuid

from kit.runtime.pull_review import inspect_pull
from kit.runtime.dispatch import Refused
from kit.runtime.security_threads import resolve_verified
from kit.runtime.task_security import publish_security,verify_security
from kit.runtime.train_source import git


class HostedThreadTests(unittest.TestCase):
    def test_only_the_independently_verified_thread_is_answered_and_resolved(self):
        slug=os.environ["PROCESS_VETTING_HOSTED_REPO"]
        output=Path(os.environ["PROCESS_VETTING_HOSTED_EVIDENCE"])
        scratch=Path.home()/".process"/"vetting"/"scratch"
        self.assertTrue(output.resolve().is_relative_to(scratch.resolve()))
        def gh(*args):
            return subprocess.check_output(["gh",*args],text=True,stderr=subprocess.PIPE,timeout=90).strip()
        repo=json.loads(gh("repo","view",slug,"--json","nameWithOwner,isPrivate,isArchived,defaultBranchRef"))
        self.assertTrue(repo["isPrivate"] and not repo["isArchived"])
        self.assertEqual(repo["nameWithOwner"],slug)
        self.assertTrue(slug.split("/")[1].startswith("herdr-process-vetting-"))
        branch="fixture/security-"+uuid.uuid4().hex
        base=repo["defaultBranchRef"]["name"]
        binding=dict(slug=slug,branch=base,project=dict(review=dict(codeReviewer="fixture")))
        with tempfile.TemporaryDirectory(dir=scratch) as tmp:
            root=Path(tmp)
            git(root,"clone","-q","--depth=1","--branch",base,"https://github.com/"+slug+".git",".")
            git(root,"switch","-qc",branch)
            file=root/"thread-fixture.txt"
            file.write_text("Initial fixture row\nSeparate review row\n")
            def commit(message):
                git(root,"add",file)
                git(root,"-c","user.name=Fixture","-c","user.email=fixture@localhost","commit","-qm",message)
                git(root,"push","-q","origin",branch)
                return git(root,"rev-parse","HEAD")
            first=commit("Create disposable review fixture")
            pr=None
            try:
                url=gh("pr","create","--repo",slug,"--base",base,"--head",branch,"--draft","--title","[fixture] Verify security thread recovery",
                       "--body","Disposable process verification for review thread replies and resolution.")
                pr=int(url.rsplit("/",1)[1])
                def digest(text):
                    return hashlib.sha256(text.encode()).hexdigest()
                findings=[dict(level="R3",path=file.name,line=1,body="Verify the first fixture row."),
                          dict(level="R0",path=file.name,line=2,body="Unrelated observation on the second fixture row.")]
                def review(head,rows,outcome,rechecks=(),results=(),previous=None):
                    identity=dict(issue=7,pr=pr,head=head,evidence=digest(head))
                    action=dict(identity,assessment=digest(head+"signed fixture"),disposition=outcome)
                    packet=dict(identity,blockAtLevel="R3")
                    report=dict(identity,findings=rows,verdict="fail" if outcome=="revision-required" else "pass")
                    if rechecks:
                        packet["rechecks"]=rechecks
                        report["rechecks"]=results
                    verify_security(packet,action,report,outcome)
                    deadline=time.monotonic()+90
                    while True:
                        observed=gh("api",f"repos/{slug}/pulls/{pr}","--jq",".head.sha")
                        if observed==head:
                            try:
                                review_id=publish_security(binding,action,report,"fixture",lambda:None)
                                break
                            except Refused as error:
                                if previous is None or str(error)!="security PR advanced before publication":
                                    raise
                        else:
                            self.assertEqual(observed,previous,"An unexpected commit replaced the fixture PR head")
                        current=git(root,"ls-remote","--exit-code","origin","refs/heads/"+branch).split()[0]
                        self.assertEqual(current,head,"The pushed fixture branch changed during review")
                        self.assertLess(time.monotonic(),deadline,"GitHub did not confirm the pushed PR head")
                        time.sleep(2)
                    self.assertEqual(publish_security(binding,action,report,"fixture",lambda:None),review_id)
                    return review_id,action,packet,report
                old,*_=review(first,findings,"revision-required")
                file.write_text("Verified corrected fixture row\nSeparate review row\n")
                end=commit("Correct the measured fixture row")
                prior=[dict(id="check-1",review=old,head=first,finding=findings[0])]
                results=[dict(id="check-1",fixed=True,evidence="The first row contains the expected corrected text.")]
                new,action,packet,report=review(end,[],"approved",prior,results,previous=first)
                def threads():
                    return inspect_pull(binding,pr,end)["unresolved"]
                rows=threads()
                self.assertEqual(len(rows),2)
                resolve_verified(binding,action,packet,report,rows,lambda:None)
                pending=threads()
                self.assertEqual(len(pending),1)
                self.assertEqual(pending[0]["line"],2)
                resolve_verified(binding,action,packet,report,rows,lambda:None)
                self.assertEqual(threads(),pending)
                output.write_text(json.dumps(dict(pr=url,original=first,corrected=end,reviews=[old,new],
                                                  initialThreads=2,resolved=1,unrelatedStillOpen=1)))
            finally:
                if pr:
                    gh("pr","close",str(pr),"--repo",slug)
                git(root,"push","origin","--delete",branch)
