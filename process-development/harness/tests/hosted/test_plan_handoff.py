"""Read the plan-limit comment back from the disposable native issue after a lost status write."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from uuid import uuid4

from kit.runtime.plan_limit import publish_limit
from test_requirement_creation import Store


class HostedPlanHandoffTests(unittest.TestCase):
    def test_lost_status_write_reuses_one_github_comment_with_the_actual_finding(self):
        slug=os.environ["PROCESS_VETTING_HOSTED_REPO"]
        output=Path(os.environ["PROCESS_VETTING_HOSTED_EVIDENCE"])
        self.assertTrue(output.resolve().is_relative_to((Path.home()/".process/vetting/scratch").resolve()))
        def gh(*args):
            return subprocess.check_output(["gh",*args],text=True,timeout=90).strip()
        repo=json.loads(gh("repo","view",slug,"--json","nameWithOwner,isPrivate,isArchived"))
        self.assertTrue(repo["isPrivate"] and not repo["isArchived"])
        self.assertTrue(slug.split("/")[1].startswith("herdr-process-vetting-"))
        self.assertEqual(repo["nameWithOwner"],slug)
        url=gh("issue","create","--repo",slug,"--title","Disposable stopped plan "+uuid4().hex,
               "--type","Task","--body","Verify the review-count handoff.")
        n=int(url.rsplit("/",1)[1])
        self.addCleanup(gh,"issue","close",str(n),"-R",slug)
        store=Store(slug)
        latest=dict(result="rejected",feedback="The archive command selects a missing member.",candidate="e"*64)
        store.state["planHistory"]={str(n):dict(initial="a"*64,completed=[c*64 for c in "abcde"],turns=5,latest=latest)}
        binding=dict(slug=slug,project=dict(review=dict(queue=dict(needsReviewStatus="Needs Review"))))
        board=["Planned"]
        def write(b,issue,value,fence):
            fence()
            if len(board)==1:
                board.append("Planned")
                raise OSError("lost project writer")
            board.append(value)
        with tempfile.TemporaryDirectory() as tmp:
            cfg=dict(machine="fixture",witness=str(Path(tmp)/"journal"))
            def run():
                return publish_limit(cfg,store,binding,n,lambda:True,status=lambda *_:board[-1],write=write)
            with self.assertRaises(OSError):
                run()
            delivered=run()
            self.assertEqual(run(),delivered)
        notes=json.loads(gh("api",f"repos/{slug}/issues/{n}/comments"))
        self.assertEqual([c["id"] for c in notes],[delivered["comment"]])
        self.assertIn(latest["feedback"],notes[0]["body"])
        self.assertIn("4 distinct changed revisions",notes[0]["body"])
        output.write_text(json.dumps(dict(repository=slug,issue=n,comment=notes[0]["id"],handOff=delivered["status"])))
