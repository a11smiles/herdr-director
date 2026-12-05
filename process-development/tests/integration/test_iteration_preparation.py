import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.authority import Authority
from kit.runtime.dispatch import new_state
from kit.runtime.journal import Journal,SignedJournal
from kit.runtime.receipts import ObservedHead


class IterationPreparationTests(unittest.TestCase):
    def test_task_entry_verifies_the_report_against_a_fresh_default_branch_checkout(self):
        cli=Path(__file__).resolve().parents[2]/"kit/bin/process"
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            project=root/"repo"
            slug="org/repo"
            subprocess.run(["git","init","-qb","main",project],check=True)
            def git(*args):
                return subprocess.check_output(["git","-C",project,*args],text=True).strip()
            (project/".process").mkdir()
            (project/".process/project.json").write_text(json.dumps(dict(repository=dict(slug=slug,defaultBranch="main"),
                tracker=dict(kind="github-project",owner="org",number=1,statusField="Status",iterationField="Sprint"))))
            (project/"code").write_text("the observed value is 3")
            (project/"tests").write_text("assert value() == 3")
            git("add",".")
            git("-c","user.name=Fixture","-c","user.email=test@example.invalid","commit","-qm","result")
            base=git("rev-parse","HEAD")
            git("clone","-q","--bare",str(project),str(root/"origin"))
            git("remote","add","origin",str(root/"origin"))
            repo=dict(nameWithOwner=slug,defaultBranchRef=dict(name="main",target=dict(oid=base)))
            links=dict(totalCount=0,nodes=[],pageInfo=dict(hasNextPage=False,endCursor=None))
            issue=dict(number=3,state="OPEN",__typename="Issue",issueType=dict(name="Task"),repository=dict(nameWithOwner=slug),
                       parent=dict(number=2,issueType=dict(name="Bug"),repository=dict(nameWithOwner=slug)))
            row=dict(id="item",isArchived=False,content=issue,status=dict(name="Todo"),iteration=dict(iterationId="i"))
            responses={
                "board":dict(data=dict(node=dict(iterationField=dict(configuration=dict(iterations=[dict(id="i",title="MVP1")],
                        completedIterations=[])),items=dict(totalCount=1,nodes=[row],pageInfo=links["pageInfo"])))),
                "task":dict(node_id="I3",number=3,state="open",body="### Acceptance criteria\n\n- [ ] 1. Return 3."),
                "history":dict(data=dict(repository=dict(repo,issue=dict(issue,id="I3",closedByPullRequestsReferences=links)))),
                "open":dict(data=dict(repository=dict(repo,pullRequests=links)))}
            for name,data in responses.items():
                (root/(name+".json")).write_text(json.dumps(data))
            gh=root/"gh"
            gh.write_text("#!/bin/sh\ncase \"$*\" in\n'project view '*) echo '{\"id\":\"P\"}' ;;\n"
                          "*'closedByPullRequestsReferences'*) cat \"$HOME/history.json\" ;;\n*'states:[OPEN]'*) cat \"$HOME/open.json\" ;;\n"
                          "*'ProjectV2'*) cat \"$HOME/board.json\" ;;\n'api repos/org/repo/issues/3') cat \"$HOME/task.json\" ;;\n"
                          "*'/commits/'*'/pulls?'*) echo '[[]]' ;;\n*) exit 75 ;;\nesac\n")
            gh.chmod(0o755)
            def inspect(*args):
                return subprocess.run([cli,"iteration-context","--project",project,"--iteration","MVP1","--task","3",*args],
                    env=dict(os.environ,HOME=tmp,PATH=tmp+os.pathsep+os.environ["PATH"]),capture_output=True,text=True,timeout=45)
            first=inspect()
            self.assertEqual(first.returncode,0,first.stderr)
            packet=json.loads(first.stdout)
            def cite(path):
                return dict(path=path,blob=git("rev-parse","HEAD:"+path),quote=(project/path).read_text())
            row=dict(criterion=1,text="Return 3.",status="delivered",remaining=None,reason="The code and assertion return three.",
                     implementation=[cite("code")],verification=[cite("tests")],inFlight=[],merged=[],searches=[])
            report=dict(task=3,revision=base,digest=packet["digest"],criteria=[row])
            path=root/"assessment.json"
            path.write_text(json.dumps(report))
            accepted=inspect("--assessment",path)
            self.assertEqual(accepted.returncode,0,accepted.stderr)
            self.assertEqual(json.loads(accepted.stdout)["criteria"][0]["status"],"delivered")
            row["verification"][0]["quote"]="assert value() == 4"
            path.write_text(json.dumps(report))
            refused=inspect("--assessment",path)
            self.assertNotEqual(refused.returncode,0)
            self.assertIn("quoted evidence is absent",refused.stderr)

    def test_project_entry_refuses_paused_preparation_and_preserves_finished_history_on_repeat(self):
        cli=Path(__file__).resolve().parents[2]/"kit/bin/process"
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            project=root/"project"
            remote=root/"journal.git"
            subprocess.run(["git","init","-q",project],check=True)
            subprocess.run(["git","init","--bare","-q",remote],check=True)
            slug="example/prepare"
            config=dict(repository=dict(slug=slug,defaultBranch="main"),tracker=dict(kind="github-project",
                        owner="example",number=1,statusField="Status",iterationField="Sprint"))
            (project/".process").mkdir()
            (project/".process/project.json").write_text(json.dumps(config))
            key=root/"key"
            subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",key],check=True)
            trust=root/"trust"
            trust.write_text("process-owner,process-journal "+key.with_suffix(".pub").read_text())
            store=SignedJournal(Journal(root/"cache",str(remote)),slug,Authority(trust),key,ObservedHead(root/"head"))
            state=new_state(slug)
            state.update(owner=dict(machine="m",terminal="t1"),epoch=1)
            tip=store.append(None,state)
            registry=root/".process/brokers"
            registry.mkdir(parents=True)
            filename=registry/(hashlib.sha256(slug.encode()).hexdigest()+".json")
            broker=dict(project=slug,machine="m",remote=str(remote),targets={},worktree=str(project),allowedSigners=str(trust),
                        signingKey=str(key),cache=str(root/"cache"),witness=str(root/"head"),dispatchEnabled=False)
            filename.write_text(json.dumps(broker))
            filename.chmod(0o600)
            issue=dict(__typename="Issue",number=3,state="CLOSED",repository=dict(nameWithOwner=slug),issueType=dict(name="Task"),
                       parent=dict(number=2,repository=dict(nameWithOwner=slug),issueType=dict(name="Bug")))
            row=dict(id="I3",isArchived=False,content=issue,status=dict(name="Done"),iteration=dict(iterationId="i"))
            response=dict(data=dict(node=dict(iterationField=dict(configuration=dict(iterations=[dict(id="i",title="MVP1")],
                            completedIterations=[])),items=dict(totalCount=1,nodes=[row],pageInfo=dict(hasNextPage=False,endCursor=None)))))
            (root/"inventory.json").write_text(json.dumps(response))
            fake=root/"gh"
            fake.write_text("#!/bin/sh\ncase \"$1 $2\" in\n'project view') echo '{\"id\":\"P\"}' ;;\n"
                            "'api graphql') cat \"$HOME/inventory.json\" ;;\n*) exit 77 ;;\nesac\n")
            fake.chmod(0o755)
            env=dict(os.environ,HOME=tmp,PATH=tmp+os.pathsep+os.environ["PATH"])
            def prepare(*args):
                return subprocess.run([cli,"prepare-iteration","--project",project,"--iteration","MVP1",*args],
                                      env=env,capture_output=True,text=True,timeout=45)
            refused=prepare()
            self.assertNotEqual(refused.returncode,0)
            self.assertIn("enabled owning broker",refused.stderr)
            broker["dispatchEnabled"]=True
            filename.write_text(json.dumps(broker))
            for args in ([],["--task","3"]):
                run=prepare(*args)
                self.assertEqual(run.returncode,0,run.stderr)
                evidence=json.loads(run.stdout)
                self.assertEqual(evidence["finishedTasks"],[3])
                self.assertEqual(evidence["priorWork"],[])
                self.assertEqual(evidence["scopeGaps"],[])
                self.assertEqual(store.read()[0],tip)
            self.assertIn("outside the selected iteration",prepare("--task","99").stderr)
