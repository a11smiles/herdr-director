import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch

from kit.runtime.config import project_binding
from kit.runtime.plans import save_bytes
from kit.runtime.task_publication import publish_task
from kit.runtime.task_completion import write_status
from kit.runtime.reviewer_launch import run_task_security
from kit.runtime.dispatch import new_state
from kit.runtime.dispatch import Refused
from kit.runtime.train_source import git


class TaskPublicationTests(unittest.TestCase):
    def test_trusted_opener_publishes_approved_head_and_retry_reuses_the_same_pr(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            checkout = root/"main"
            checkout.mkdir()
            git(checkout,"init","-qb","main","--template=")
            git(checkout,"config","user.name","Fixture")
            git(checkout,"config","user.email","fixture@localhost")
            origin = root/"host.git"
            git(root,"init","-q","--bare","--template=","-b","main",origin)
            git(checkout,"remote","add","origin",origin.as_uri())
            (checkout/".process").mkdir()
            (checkout/".process/project.json").write_text(json.dumps(dict(repository=dict(slug="o/r",defaultBranch="main"),
                    scripts=dict(openPr="opener.sh",setStatus="status.sh"))))
            writer = checkout/"status.sh"
            measured = root/"head-measured-by-writer"
            writer.write_text(f'#!/bin/sh\nset -eu\ngit rev-parse HEAD > "{measured}"\necho "#$1 Status: $2"\n')
            writer.chmod(0o755)
            opener = checkout/"opener.sh"
            hosted = root/"hosted"
            opener.write_text(f'#!/bin/sh\nset -eu\ntest "$1" = 7\ntest ! -e "{hosted}"\n'
                              'test "$(git rev-parse @{upstream})" = "$(git rev-parse HEAD)"\n'
                              f'cp "$3" "{hosted}"\n')
            opener.chmod(0o755)
            git(checkout,"add",".")
            git(checkout,"commit","-qm","Base")
            git(checkout,"push","-q","origin","main")
            branch = "issue-7-feature"
            git(checkout,"switch","-qc",branch)
            opener.write_text("#!/bin/sh\nexit 9\n")
            writer.write_text("#!/bin/sh\nexit 9\n")
            git(checkout,"commit","-qam","Task commit")
            head = git(checkout,"rev-parse","HEAD")
            git(checkout,"switch","-q","main")
            base = git(checkout,"rev-parse","HEAD")
            git(origin,"-c","user.name=Existing","-c","user.email=existing@localhost","notes","--ref=agent",
                "add","-m","existing attribution",base)
            git(checkout,"notes","--ref=agent","add","-m","worker attribution",head)
            source = dict(repository=str(checkout),revision=head,verifiedHistory=True)
            qa_storage,pr_storage = root/"qa",root/"pr"
            qa = save_bytes(qa_storage,json.dumps(dict(issue=7,head=head,report="QA evidence")).encode())
            proposal = dict(issue=7,head=head,qa=qa,branch=branch,title="[area] Deliver the task",
                            body="Closes #7\n\nQA evidence")
            handoff = save_bytes(pr_storage,json.dumps(proposal).encode())
            state = dict(tasks={"7":dict(prReceipt="architect",qaReceipt="qa",stage="publish-task-pr",active=None)},
                         actions=dict(architect=dict(issue=7,inputHead=head,stage="completion",status="settled",
                                                     disposition="approved",assessment=handoff),
                                      qa=dict(inputHead=head,status="settled",disposition="approved",assessment=qa)))
            def lookup(*_):
                if hosted.is_file():
                    return dict(pr=42,state="open",merged=False,body=hosted.read_text(),head=git(origin,"rev-parse",branch))
            verify,fence = Mock(),Mock()
            trace = root / "publication-git.jsonl"
            with patch.dict(os.environ, GIT_TRACE2_EVENT=str(trace)):
                for _ in range(2):
                    receipt = publish_task(project_binding(checkout),state,7,source,pr_storage,qa_storage,
                                           fence,lookup=lookup,verify=verify,confirm_issue=Mock())
                    self.assertEqual(receipt,dict(pr=42,head=head,merged=False,handoff=handoff))
            events = [json.loads(line) for line in trace.read_text().splitlines()]
            scratch = {event["sid"] for event in events if event["event"] == "def_repo"
                       and Path(event["worktree"]).name == "task"}
            self.assertTrue(scratch)
            self.assertFalse(any(event["sid"] in scratch and event["event"] == "child_start"
                                 and "maintenance" in event["argv"] and "--detach" in event["argv"]
                                 for event in events), "background maintenance can outlive the publication checkout")
            self.assertEqual(fence.call_count,4)
            self.assertEqual(git(origin,"notes","--ref=agent","show",head),"worker attribution")
            self.assertEqual(git(origin,"notes","--ref=agent","show",base),"existing attribution")
            self.assertEqual(verify.call_count,2)
            self.assertEqual(git(origin,"rev-parse",branch),head)
            git(checkout,"push","origin",head+":refs/pull/42/head")
            binding = project_binding(checkout)
            with self.assertRaises(Refused):
                write_status(binding,7,"Complete",42,git(checkout,"rev-parse","HEAD"),fence)
            self.assertFalse(measured.exists())
            write_status(binding,7,"Complete",42,head,fence)
            self.assertEqual(measured.read_text().strip(),head)
            self.assertEqual(git(checkout,"worktree","list","--porcelain").count("worktree "),1)
            cfg = dict(machine="m",targets=dict(security=dict(model="review-model",harness="claude",role="security-reviewer"),
                                                development=dict(model="developer-model")))
            binding["project"]["prMetadata"]=dict(security=dict(intermediateModel="legacy-model"))
            binding["project"]["stageTargets"]=dict(security=dict(harness="claude",model="review-model"))
            security_state=new_state("o/r")
            security_state.update(epoch=1,owner=dict(machine="m"),tasks={"7":dict(stage="verify-task-completion",
                                  publication=receipt,completionCheck=dict(next="review-task-security"))})
            class Store:
                def read(self):
                    from copy import deepcopy
                    return "tip",deepcopy(security_state)
                def append(self,tip,state):
                    security_state.update(state)
            pull = dict(state="OPEN",base="main",baseOid=git(checkout,"rev-parse","origin/main"),body='<!-- pr-metadata:\n{"agents":[{"model":"developer-model"}]}\n-->')
            with patch("kit.runtime.reviewer_launch.inspect_pull",return_value=pull), \
                    patch("kit.runtime.reviewer_launch.send_reviewer",return_value="t2") as launch:
                from kit.runtime.effects import team_request
                security_state["issueTeams"]={"7":"lead"}
                security_state["actions"]["lead"]=dict(id="lead",issue=7,epoch=1,stage="issue-team",
                                                        status="acknowledged",terminal="architect")
                run_task_security(cfg,Store(),None,lambda:True,binding,security_state,7,pr_storage,fence)
                launch.assert_not_called()
                token=team_request.set(dict(lead="lead",nonce="security-assignment"))
                try:
                    run_task_security(cfg,Store(),None,lambda:True,binding,security_state,7,pr_storage,fence)
                finally:
                    team_request.reset(token)
                binding["project"]["stageTargets"] = {}
                binding["project"]["prMetadata"] = {}
                cfg["targets"]["development"]["model"] = None
                run_task_security(cfg,Store(),None,lambda:True,binding,security_state,7,pr_storage,fence)
                launch.assert_called_once()
                action = security_state["actions"][security_state["stages"]["7/security"][-1]]
                self.assertEqual(security_state["workerLaunchParents"][action["id"]],"architect")
                self.assertEqual((action["issue"],action["pr"],action["head"],action["status"]),(7,42,head,"launched"))
                self.assertFalse(launch.call_args.kwargs["writable"])
                self.assertIn(b"exit 9",launch.call_args.args[-2]["change.patch"])
            # Correct the published task through its original branch. Preserve the owner's later PR note.
            state["tasks"]["7"]["publication"]=receipt
            git(checkout,"switch",branch)
            (checkout/"fixed").touch()
            git(checkout,"add","fixed")
            git(checkout,"commit","-qm","Correct verified finding")
            corrected=git(checkout,"rev-parse","HEAD")
            git(checkout,"switch","main")
            source["revision"]=corrected
            hosted.write_text("Owner note\n\n"+hosted.read_text())
            second_qa=save_bytes(qa_storage,json.dumps(dict(issue=7,head=corrected,report="New QA evidence")).encode())
            body="Closes #7\n\nNew QA evidence"
            second=save_bytes(pr_storage,json.dumps(dict(proposal,head=corrected,qa=second_qa,body=body)).encode())
            state["actions"]["qa"].update(inputHead=corrected,assessment=second_qa)
            state["actions"]["architect"].update(inputHead=corrected,assessment=second)
            update=Mock(side_effect=lambda binding,pr,text:hosted.write_text(text))
            for _ in range(2):
                result=publish_task(binding,state,7,source,pr_storage,qa_storage,fence,lookup=lookup,verify=verify,
                                    confirm_issue=Mock(),update=update)
                self.assertEqual((result["pr"],result["head"],result["handoff"]),(42,corrected,second))
            update.assert_called_once()
            self.assertEqual(hosted.read_text(),"Owner note\n\n"+body)
            state["tasks"]["7"]["publication"]=result
            identity=dict(id="architect",role="application-architect",model="test",harness="Codex")
            block=dict(agents=[identity],
                       assessments=dict(risk=dict(level="R0",assessor="architect")))
            def description():
                return hosted_base+"\n<!-- pr-metadata:\n"+json.dumps(block)+"\n-->"
            hosted_base=hosted.read_text()
            before=description()
            evidence=save_bytes(pr_storage,json.dumps(dict(issue=7,pr=42,head=corrected,body=before,
                               validator="- assessments.risk.level R0 is below the floor R1")).encode())
            hosted.write_text("Later comment\n"+before)
            block["assessments"]["risk"]["level"]="R1"
            repaired=dict(proposal,head=corrected,qa=second_qa,body=description())
            repair=save_bytes(pr_storage,json.dumps(repaired).encode())
            state["actions"]["architect"].update(assessment=repair,metadataEvidence=evidence,metadataArchitect=identity)
            update.reset_mock()
            with patch("kit.runtime.task_publication.review_checkout",side_effect=AssertionError("metadata needs no push")):
                for _ in range(2):
                    result=publish_task(binding,state,7,source,pr_storage,qa_storage,fence,lookup=lookup,
                                        verify=verify,confirm_issue=Mock(),update=update)
                    self.assertEqual((result["pr"],result["head"],result["handoff"]),(42,corrected,repair))
            update.assert_called_once()
            self.assertEqual(hosted.read_text(),"Later comment\n"+repaired["body"])
