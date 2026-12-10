import os
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.dispatch import record_launch, new_state
from kit.runtime.review_repair import admit_repair
from kit.runtime.train_source import git
from kit.runtime.worker_receipts import action_area, issue_grant, receive


class Store:
    def __init__(self, state):
        self.state = state
        self.tip = 1

    def read(self):
        from copy import deepcopy
        return self.tip, deepcopy(self.state)

    def append(self, tip, state):
        assert tip == self.tip
        self.tip += 1
        self.state = state
        return self.tip


class RepairWorkerReturnTests(unittest.TestCase):
    def test_signed_repair_publishes_to_the_existing_issue_branch(self):
        self.verify_repair(qa_rejection=False)

    def test_rejected_qa_returns_a_corrected_commit_on_the_same_branch_to_independent_qa(self):
        self.verify_repair(qa_rejection=True)

    def verify_repair(self,qa_rejection):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "work"
            repo.mkdir()
            git(repo,"init","-qb","main")
            git(repo,"config","user.email","test@localhost")
            git(repo,"config","user.name","Test")
            file = repo/"model.md"
            file.write_text("before\n")
            git(repo,"add","model.md")
            git(repo,"commit","-qm","base")
            base = git(repo,"rev-parse","HEAD")
            git(repo,"branch","task-413")
            remote = root/"remote.git"
            git(repo,"clone","--bare",repo,remote)
            cfg = dict(project="owner/r",machine="m",worktree=str(repo),checkoutRoot=str(root/"workers"),
                       remote=str(remote),witness=str(root/"head"),workerImage="fixture")
            state = new_state(cfg["project"])
            rejection = dict(train="train/night",record="c"*64,
                             drop=dict(pr=440,head=base,reason="conflict",files=["model.md"]))
            state.update(epoch=1,owner=dict(machine="m",terminal="director"),
                         migrationInventory={"413":dict(pr=440,head=base,next="resume-existing-pr")},
                         repairQueue=dict(epoch=1,routes=[dict(issue=413,next="verify-existing-pr",trainRejection=rejection)]))
            if qa_rejection:
                from kit.runtime.dispatch import reserve
                from kit.runtime.issue_team import team_status
                from types import SimpleNamespace
                state.pop("repairQueue")
                qa=reserve(state,413,"qa","existing-pr-qa/original",1,existing_qa=base)
                qa.update(status="settled",disposition="revision-required",assessment="c"*64,
                          existingPr=440,inputHead=base,terminal="qa")
                channel=SimpleNamespace(cfg={"targets":{"development":{"role":"developer"},"qa":{"role":"qa-analyst"}}})
                self.assertEqual(team_status(channel,state,413)["role"],"developer")
                action=reserve(state,413,"development","qa-correction/"+qa["id"],1,qa_repair=True)
                action.update(qaRejection=qa["id"],repairPr=440,inputHead=base,approvedRepairFiles=["model.md"])
            else:
                action = admit_repair(state,413,rejection,1)
            record_launch(state,action["id"],1,"worker")
            area = action_area(cfg,action["id"])
            area.mkdir(parents=True)
            issue_grant(cfg,action,["docker","run","fixture","harness"],base=base)
            file.write_text("corrected\n")
            git(repo,"commit","-qam","resolve conflict")
            head = git(repo,"rev-parse","HEAD")
            note = json.dumps(dict(schemaVersion=1, agent={"role":"developer"}, session={}, lines={}))
            git(repo,"notes","--ref=agent","add","-m", note, head)
            env = dict(os.environ,PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"),
                       HC_TERMINAL_ID="worker")
            for args in (["ack"],["settle","approved"]):
                subprocess.run([area/"grant/process-worker",*args],cwd=repo,env=env,check=True,capture_output=True)
            binding = dict(branch="main",slug="owner/r",project={})
            def observe(*_):
                return dict(pulls=[dict(pr=440,head=git(remote,"rev-parse","task-413"),state="OPEN",
                                        base="main",branch="task-413",headRepository="owner/r",baseRepository="owner/r")])
            store = Store(state)
            with patch("kit.runtime.config.project_binding",return_value=binding), \
                 patch("kit.runtime.migration.linked_pull_inventory",side_effect=observe):
                from kit.runtime.dispatch import Refused
                with self.assertRaisesRegex(Refused,"owner"):
                    receive(cfg,store,action["id"],enabled=lambda:False)
                self.assertEqual(git(remote,"rev-parse","task-413"),base)
                from kit.runtime.director import retire
                with self.assertRaisesRegex(Refused,"publication"):
                    retire(store.read()[1],"m","director","another-machine")
                abandoned = Store(store.read()[1])
                with patch("kit.runtime.migration.linked_pull_inventory",side_effect=TimeoutError("read interrupted")), self.assertRaises(TimeoutError):
                    receive(cfg,abandoned,action["id"],enabled=lambda:True)
                self.assertEqual(abandoned.state["actions"][action["id"]]["repairPublication"],"pending")
                with patch("kit.runtime.migration.linked_pull_inventory",return_value=dict(pulls=[dict(pr=440,state="CLOSED")])):
                    receive(cfg,abandoned,action["id"],enabled=lambda:True)
                self.assertEqual(abandoned.state["actions"][action["id"]]["repairPublication"],"superseded")
                self.assertEqual(git(remote,"rev-parse","task-413"),base)
                retire(abandoned.read()[1],"m","director","another-machine")
                from kit.runtime.director import claim
                store.state["directorLaunch"]=dict(machine="m",terminal="director",id="a"*64,state="launched")
                retire(store.state,"m","director","m",replace_local=True)
                store.state["directorLaunch"]=dict(machine="m",terminal="replacement",id="b"*64,state="launched")
                claim(store.state,"m","replacement")
                receipt = receive(cfg,store,action["id"],enabled=lambda:True)
                self.assertEqual(json.loads(git(remote,"notes","--ref=agent","show",head)), json.loads(note))
                git(remote,"update-ref","-d","refs/notes/agent")
                with self.assertRaisesRegex(Refused,"owner"):
                    receive(cfg,store,action["id"],enabled=lambda:False)
                self.assertEqual(git(remote,"ls-remote","--refs",remote,"refs/notes/agent"),"")
                receive(cfg,store,action["id"],enabled=lambda:True)
            self.assertEqual((receipt["status"],git(remote,"rev-parse","task-413")),("settled",head))
            refreshed=store.state["migrationInventory"]["413"]
            self.assertEqual((refreshed["pr"],refreshed["head"]),(440,head))
            from kit.runtime.review_repair import rejection_for_assignment
            self.assertIsNone(rejection_for_assignment(store.state,dict(refreshed,issue=413)))
            self.assertEqual(git(remote,"rev-parse","main"),base)
            self.assertEqual(json.loads(git(remote,"notes","--ref=agent","show",head)), json.loads(note))
            retire(store.read()[1],"m","replacement","another-machine")
            if qa_rejection:
                from kit.runtime.reviewer_launch import verify_existing_qa
                self.assertEqual(team_status(channel,store.state,413)["role"],"qa-analyst")
                recheck=reserve(store.state,413,"qa","existing-pr-qa/corrected",store.state["epoch"],existing_qa=head)
                self.assertNotEqual(recheck["id"],qa["id"])
                recheck.update(existingPr=440,inputHead=head,criteria=["model.md contains corrected"])
                observed=git(remote,"show","task-413:model.md")
                report=dict(issue=413,pr=440,head=head,criteria=[dict(criterion=recheck["criteria"][0],
                            result="passed" if observed=="corrected" else "failed",evidence=observed)])
                verify_existing_qa(recheck,report,"approved")
                with self.assertRaises(Refused):
                    verify_existing_qa(recheck,dict(report,head=base),"approved")
