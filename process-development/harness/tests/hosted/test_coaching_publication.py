"""Publish and recover an issue-free coaching PR against the private qualification repository."""
import json
from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import uuid

from kit.runtime.coaching_changes import inspect_changes
from kit.runtime.coaching_metadata import assessed_body
from kit.runtime.coaching_publish import prepare_publication,publish_tree
from kit.runtime.config import project_binding
from kit.runtime.metadata_correction import architect_identity,split_block
from kit.runtime.pull_review import _read_metadata,refresh_attribution,review_checkout
from kit.runtime.task_publication import update_description
from kit.runtime.tracker import query


class HostedCoachingTests(unittest.TestCase):
    def test_published_note_native_metadata_and_retry_identify_one_issue_free_pr(self):
        slug = os.environ["PROCESS_VETTING_HOSTED_REPO"]
        scratch = Path.home()/".process/vetting/scratch"
        output = Path(os.environ["PROCESS_VETTING_HOSTED_EVIDENCE"]).resolve()
        self.assertTrue(output.is_relative_to(scratch.resolve()))
        def run(*args,cwd=None):
            return subprocess.check_output(args,cwd=cwd,text=True,stderr=subprocess.PIPE,timeout=180).strip()
        gh = lambda *args: run("gh",*args)
        info = json.loads(gh("repo","view",slug,"--json","isPrivate,nameWithOwner,isArchived"))
        self.assertEqual(info,dict(isPrivate=True,nameWithOwner=slug,isArchived=False))
        self.assertTrue(slug.split("/")[1].startswith("herdr-process-vetting-"))
        unique = uuid.uuid4()
        base = "fixture/coaching-"+unique.hex
        end = 1780000000+unique.int%100000000
        with tempfile.TemporaryDirectory(dir=scratch) as tmp, ExitStack() as stack:
            checkout = Path(tmp)/"repository"
            gh("repo","clone",slug,str(checkout),"--","--single-branch")
            git = lambda *args: run("git","-c","core.hooksPath=/dev/null","-C",checkout,*args)
            git("switch","-c",base)
            policy = dict(folder=".coaching/",changelog=".coaching/CHANGELOG.md",maxInstructionEdits=5,maxActiveItems=15)
            config = dict(repository=dict(slug=slug,defaultBranch=base),coaching=policy,
                          prMetadata=dict(riskRules=[dict(paths=[".coaching/**"],domains=["ci-cd"],minLevel="R1")]))
            project = checkout/".process/project.json"
            project.parent.mkdir(exist_ok=True)
            project.write_text(json.dumps(config))
            log = checkout/policy["changelog"]
            log.parent.mkdir(exist_ok=True)
            log.write_text("Synthetic coaching window.\n")
            git("add","--",project,log)
            git("-c","user.name=Fixture","-c","user.email=fixture@localhost","commit","-qm","Prepare isolated coaching base")
            head = git("rev-parse","HEAD")
            git("push","origin",base)
            # Cleanup must run before the temporary clone is removed.
            try:
                log.write_text(log.read_text()+"Verified the fixture window.\n")
                patch = git("diff")+"\n"
                git("restore","--",log)
                record = inspect_changes(checkout,head,patch)
                job = dict(end=end,reviewedTree=record["tree"],assessment="fixture-writer",qaAssessment="fixture-qa",lane=record["lane"])
                target = dict(harness="codex",role="performance-coach",model="fixture-coach")
                writer = dict(target=target,settledAt=end,inputHead=head)
                report = dict(sources=[],delivery=dict(files=record["files"],patch=patch))
                intent = prepare_publication("fixture-window",job,writer,report,query)
                binding = project_binding(checkout)
                receipt = publish_tree(binding,intent,report,policy,fence=lambda:None)
                pr = receipt["pr"]
                try:
                    trusted = stack.enter_context(review_checkout(binding))
                    refresh_attribution(trusted,pr,receipt["head"])
                    native = _read_metadata(trusted,pr,receipt["head"])
                    self.assertTrue(native["current"])
                    hosted = json.loads(gh("pr","view",str(pr),"-R",slug,"--json","body,closingIssuesReferences"))
                    self.assertEqual(hosted["closingIssuesReferences"],[])
                    metadata = json.loads(split_block(hosted["body"])[1])
                    self.assertEqual(metadata["agents"][0]["role"],target["role"])
                    actor = architect_identity(dict(harness="codex",role="application-architect",model="fixture-architect"))
                    packet = dict(pr=pr,head=receipt["head"],actor=actor,body=hosted["body"],evidence=native["evidence"])
                    assessment = dict(pr=pr,head=receipt["head"],risk="R1",confidence="unknown",
                                      rationale="Only synthetic coaching text changed.",limitations=[])
                    update_description(binding,pr,assessed_body(packet,assessment))
                    final = _read_metadata(trusted,pr,receipt["head"])
                    self.assertTrue(final["valid"] and final["current"],final["validationReport"])
                    self.assertEqual(publish_tree(binding,intent,report,policy,fence=lambda:None),receipt)
                    output.write_text(json.dumps(dict(receipt=receipt,validation=final["validationReport"])))
                finally:
                    gh("pr","close",str(pr),"-R",slug,"--delete-branch")
            finally:
                git("push","origin","--delete",base)
