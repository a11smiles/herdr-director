import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.authority import canonical
from kit.runtime.config import project_binding
from kit.runtime.dispatch import new_state,reserve
from kit.runtime.instruction_sources import registered_rules,protected_files
from kit.runtime.worker import worker_argv
from kit.runtime.worker_receipts import action_area,issue_grant
from kit.runtime.workspace import mount_checkout


class InstructionSourceTests(unittest.TestCase):
    def test_cold_worker_receives_published_sources_and_enforces_protected_files_and_test_admission(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            repo=root/"checkout"
            subprocess.run(["git","init","-qb","main",repo],check=True)
            def git(*args):
                return subprocess.check_output(["git","-C",repo,*args],text=True).strip()
            slug="example/instructions"
            project=dict(repository=dict(slug=slug,defaultBranch="main"),sandbox=dict(writeProtected=["./protected"]),
                         coaching=dict(folder=".coaching/",changelog=".coaching/CHANGELOG.md"),
                         testSuites=dict(slots=2,loadCeiling=20),director=dict(settings=dict(sessionCap=3)),
                         sources=dict(testSuites="Fixture owner decision 1",sandbox="Fixture owner decision 2"))
            (repo/".process/roles").mkdir(parents=True)
            (repo/".process/project.json").write_text(json.dumps(project))
            (repo/".process/roles/director.md").write_text("Use the recorded release condition.\n")
            (repo/".coaching").mkdir()
            (repo/".coaching/qa-analyst.md").write_text("Use the recorded QA release condition.")
            protected=repo/"protected"
            protected.write_text("published")
            protected.chmod(0o666)
            git("add",".")
            git("-c","user.name=test","-c","user.email=test@localhost","commit","-qm","Publish project instructions")
            head=git("rev-parse","HEAD")
            git("update-ref","refs/remotes/origin/main",head)
            captured=registered_rules(project_binding(repo))
            # A transient checkout edit cannot rewrite already registered instructions.
            (repo/".process/roles/director.md").write_text("A local draft")
            (repo/".coaching/qa-analyst.md").write_text("Unpublished coaching")
            image=subprocess.check_output(["docker","image","inspect","--format","{{.Id}}","process-vetting-harnesses:disposable"],text=True).strip()
            cfg=dict(project=slug,checkoutRoot=tmp,worktree=str(repo),instructionSources=captured,workerImage=image,
                     targets=dict(qa=dict(role="codex-qa-analyst",harness="codex"),plan=dict(harness="codex",role="reviewer")))
            state=new_state(slug)
            state.update(epoch=1,owner=dict(machine="fixture",terminal="t1"))
            action=reserve(state,7,"qa","test",1)
            area=action_area(cfg,action["id"])
            area.mkdir()
            command=["sh","-ec",'cat /run/process-grant/guidance/instructions.json; '
                     'grep -Fxq "Use the recorded QA release condition." /run/process-grant/guidance/project-coaching.md; '
                     'if echo changed > /workspace/protected; then exit 5; fi; '
                     'if /run/process-grant/process-worker test node -v >/dev/null 2>&1; then exit 6; fi; '
                     '/run/process-grant/process-worker test node --version >/dev/null']
            args=mount_checkout(worker_argv(image,command),image,repo,writable=True,protected=protected_files(cfg))
            args=issue_grant(cfg,action,args,qa_commands=[["node","--version"]])
            result=subprocess.run(args,text=True,capture_output=True,timeout=40)
            self.assertEqual(result.returncode,0,result.stderr)
            brief=json.loads(result.stdout)
            rules=brief["rules"]
            self.assertEqual(protected.read_text(),"published")
            self.assertEqual(rules["launch"]["value"][:3],["codex","--no-daemon","--dangerously-bypass-approvals-and-sandbox"])
            self.assertEqual(brief["projectCoaching"]["source"],".coaching/qa-analyst.md")
            self.assertEqual(rules["testAdmission"],dict(value=project["testSuites"],source=dict(
                path=".process/project.json",field="testSuites",decision="Fixture owner decision 1",
                revision=head,sha256=hashlib.sha256(canonical(project)).hexdigest())))
            self.assertEqual(rules["sessionCap"]["value"],3)
            self.assertEqual(rules["planReviewer"]["value"]["harness"],"codex")
            self.assertEqual(rules["protectedPaths"]["source"]["decision"],"Fixture owner decision 2")
            docs=brief["documentation"]
            self.assertEqual(docs["blobs"][".process/roles/director.md"],git("rev-parse",head+":.process/roles/director.md"))
