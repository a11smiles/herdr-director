import unittest
import json
import os
from pathlib import Path
import subprocess
import tempfile
from unittest.mock import patch

from kit.runtime.delivery_review import admit_review, verify_assessment
from kit.runtime.dispatch import acknowledge, BudgetExhausted, new_state, Refused, settle, record_launch
from kit.runtime.migration import history_baseline
from kit.runtime.plans import save_bytes
from kit.runtime.worker_receipts import issue_grant,action_area,receive


from kit.runtime.reviewer_launch import launch_reviewer
from test_effects import MemoryStore


class DeliveryReviewTests(unittest.TestCase):
    def test_architect_delegates_existing_pr_to_qa_for_the_live_fetched_revision(self):
        from types import SimpleNamespace
        from kit.runtime.issue_team import admit_team,member_request
        from kit.runtime.director_channel import DirectorChannel
        from kit.runtime.reviewer_launch import verify_existing_qa
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            repo=root/"repo"
            subprocess.run(["git","init","--template=","-qb","main",repo],check=True)
            def git(*args):
                return subprocess.check_output(["git","-C",repo,*args],text=True).strip()
            (repo/".process").mkdir()
            (repo/".process/project.json").write_text(json.dumps(dict(repository=dict(slug="o/r"),tracker=dict(ownerType="User",number=1))))
            git("add",".")
            git("-c","user.name=test","-c","user.email=test@localhost","commit","-qm","base")
            base=git("rev-parse","HEAD")
            git("checkout","-qb","feature")
            git("-c","user.name=test","-c","user.email=test@localhost","commit","--allow-empty","-qm","PR head")
            head=git("rev-parse","HEAD")
            git("update-ref","refs/pull/19/head",head)
            git("checkout","-q","main")
            git("remote","add","origin",repo.as_uri())
            cfg=dict(project="o/r",machine="m",worktree=str(repo),witness=str(root/"head"),
                     checkoutRoot=str(root/"workers"),workerImage="sha256:"+"a"*64,
                     automaticSources=True,targets=dict(qa=dict(harness="codex",role="qa-analyst")))
            db=MemoryStore()
            self.state.pop("tasks")
            self.state.update(owner=dict(machine="m",terminal="t2"),directorLaunch=dict(id="d"*64,machine="m",terminal="t2",state="launched"),
                              migrationInventory={"9":dict(next="resume-existing-pr",pr=19,head=base,
                                                           row=dict(issue=9,item="item",status="Not Ready"))})
            db.append(0,self.state)
            broker=SimpleNamespace(capacity=lambda:(3,["t2"]))
            channel=DirectorChannel(cfg,db,broker,None,enabled=lambda:True)
            self.addCleanup(channel.close)
            lead=admit_team(channel,db.state,9,1)
            lead.update(status="acknowledged",terminal="t4")
            pull=dict(state="OPEN",pr=19,head=head,base="main",headRepository="o/r",draft=False)
            task=dict(criteria=[dict(number=1,text="Render label",ticked=False)],qaRecords={},criterionProblems=[])
            checks=dict(checkRollup="PENDING",pendingChecks=["verify"])
            def dispatch():
                return member_request(channel,root,db.read()[1],lead,
                                      dict(operation="dispatch-role",role="qa-analyst",issue=9,nonce="qa-request"))
            with patch("kit.runtime.iteration.check_iteration"),patch("kit.runtime.migration.linked_pull_inventory",return_value=dict(pulls=[pull])),patch("kit.runtime.reviewer_launch.task_evidence",return_value=task),patch("kit.runtime.reviewer_launch.inspect_pull",return_value=checks),patch("kit.runtime.reviewer_launch.helper",return_value=["echo",'{"address":"t3"}']) as helper:
                self.assertEqual(dispatch()["next"],"await-existing-pr-ci")
                helper.assert_not_called()
                checks.update(checkRollup="SUCCESS",pendingChecks=[])
                result=dispatch()
                self.assertEqual(dispatch(),result)
                exhausted=db.state["actions"][result["receipt"]]
                with patch.dict(exhausted,status="settled",disposition="exhausted",ordinal=5):
                    route=dispatch()
                    self.assertEqual((route["next"],route["receipt"]),("route-owner-decision",exhausted["id"]))
                helper.assert_called_once()
                self.assertEqual(helper.call_args.args[0],"t4")
            action=db.state["actions"][result["receipt"]]
            from kit.runtime.monitor import observe_missing_verdict
            observe_missing_verdict(cfg,db,action["id"],channel.enabled,
                                    read=lambda *_: dict(address="t3",state="live"),clock=lambda:1)
            area=action_area(cfg,action["id"])
            self.assertEqual(subprocess.check_output(["git","-C",area/"checkout","rev-parse","HEAD"],text=True).strip(),head)
            assignment=json.loads((area/"grant/assignment.json").read_bytes())
            self.assertEqual((assignment["issue"],assignment["pr"],assignment["head"]),(9,19,head))
            answer=dict(issue=9,pr=19,head=head,criteria=[dict(criterion="Render label",result="passed",evidence="Rendered in the label test")])
            with self.assertRaises(Refused):
                verify_existing_qa(action,dict(answer,head=base),"approved")
            env=dict(os.environ,PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"),HC_TERMINAL_ID="t3")
            worker=area/"grant/process-worker"
            subprocess.run([worker,"ack"],env=env,check=True,capture_output=True)
            report=root/"report.json"
            report.write_text(json.dumps(answer))
            subprocess.run([worker,"settle","approved",report],env=env,check=True,capture_output=True)
            with patch("kit.runtime.reviewer_launch.task_evidence",return_value=task),patch("kit.runtime.task_completion.write_qa") as publish, \
                    patch("kit.runtime.task_completion.task_status",return_value="In Progress"), \
                    patch("kit.runtime.scope_intake.register_selected") as refresh:
                self.assertEqual(receive(cfg,db,action["id"],enabled=channel.enabled)["disposition"],"approved")
                self.assertEqual(json.loads(publish.call_args.args[2]),answer)
                self.assertEqual(refresh.call_args.kwargs["refresh_pr"],(9,19,head))
            self.assertNotIn("tasks",db.state)
            restarted=DirectorChannel(cfg,db,broker,None,enabled=lambda:True)
            self.addCleanup(restarted.close)
            from kit.runtime.issue_team import wake_architect
            with patch("kit.runtime.herdr.find_launch",return_value="t4"),patch("kit.runtime.issue_team.subprocess.run") as send:
                wake_architect(restarted,root,db.state,lead)
                send.assert_called_once_with(["hc","send","t4","resume"],check=True,capture_output=True,timeout=15)

    def setUp(self):
        self.state = new_state("o/r")
        self.state.update(epoch=1,jobs={},tasks={})

    def candidate(self,issue,turn=1):
        head = f"{turn:040x}"
        slot = f"o/r/completed-work-review/{issue}/{turn}"
        row = dict(issue=issue,pr=10+issue,head=head,claim="free")
        prep = dict(pr=row["pr"],head=head,next="review-evidence",evidence="a"*64)
        self.state["jobs"][slot] = dict(job="completed-work-review",state="reserved",
                                        candidates=[row],preparations={str(issue):prep})
        self.state["tasks"].setdefault(str(issue),dict(historyBaseline=history_baseline({"newTask":True}),active=None))
        def admit():
            return admit_review(self.state,issue,"delivery-review",f'review/{row["pr"]}/{head}',1,
                                slot=slot,evidence=prep["evidence"])
        return admit

    def test_each_head_has_one_authorization_and_five_total_even_across_slots(self):
        for turn in range(1,6):
            admit = self.candidate(9,turn)
            action = admit()
            self.assertEqual(admit()["id"],action["id"])
            self.assertEqual(action["ordinal"],turn)
            acknowledge(self.state,action["id"],1,"worker")
            settle(self.state,action["id"],1,"approved")
        with self.assertRaises(BudgetExhausted):
            self.candidate(9,6)()

    def test_three_reviews_fill_the_queue_and_unknown_history_never_refills(self):
        for issue in range(1,4):
            self.candidate(issue)()
        fourth = self.candidate(4)
        with self.assertRaisesRegex(Refused,"three"):
            fourth()
        self.state["tasks"]["4"].clear()
        with self.assertRaisesRegex(Refused,"history"):
            fourth()

    def test_original_pr_may_take_its_remaining_hourly_review_without_a_new_task(self):
        admit=self.candidate(9)
        del self.state["tasks"]["9"]
        head=f"{1:040x}"
        baseline=history_baseline({"delivery-review":dict(complete=True,stopped=False,receipts=["a","b","c","d"])})
        migration=dict(pr=19,head=head,verifyCompletion=True,completionSource="s",evidence="s",
                       completionCheck=dict(next="complete",pr=19,head=head),
                       registration=dict(historyBaseline=baseline,source=dict(ref="refs/pull/19/head",revision=head)))
        self.state["migrationInventory"]={"9":migration}
        migration["completionSource"]="obsolete"
        with self.assertRaises(Refused):
            admit()
        migration["completionSource"]="s"
        action=admit()
        self.assertEqual((action["ordinal"],action["head"]),(5,head))
        self.assertFalse(self.state["tasks"])
        acknowledge(self.state,action["id"],1,"worker")
        settle(self.state,action["id"],1,"approved")
        next_head=self.candidate(9,2)
        del self.state["tasks"]["9"]
        migration["head"]=migration["completionCheck"]["head"]=f"{2:040x}"
        with self.assertRaises(BudgetExhausted):
            next_head()

    def test_signed_worker_assessment_settles_the_review_without_reopening_implementation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = dict(project="o/r",witness=str(root/"witness"),checkoutRoot=tmp,
                       workerImage="sha256:"+"a"*64,machine="m")
            packet = dict(task=dict(criteria=[dict(number=1,text="Render the label")],criterionProblems=[]),
                          qaGate=dict(required=True,passed=True),exemptions=dict(required=False),trunk=dict(required=False),
                          provenance=dict(required=False),
                          pull=dict(unresolved=[],draft=False,state="OPEN",mergeable="MERGEABLE"),
                          metadata=dict(current=True,valid=True))
            archive = root/"witness.review-evidence"
            digest = save_bytes(archive,json.dumps(packet).encode())
            self.candidate(9)
            slot, = self.state["jobs"]
            self.state["jobs"][slot]["preparations"]["9"]["evidence"] = digest
            head = f"{1:040x}"
            action = admit_review(self.state,9,"delivery-review",f"review/19/{head}",1,slot=slot,evidence=digest)
            record_launch(self.state,action["id"],1,"t3")
            self.state["owner"] = dict(machine="m",terminal="t2")
            self.state["tasks"]["9"]["stage"] = "completion"
            db = MemoryStore()
            db.append(0,self.state)
            area = action_area(cfg,action["id"])
            area.mkdir()
            issue_grant(cfg,action,["docker",cfg["workerImage"]])
            env = dict(os.environ,PROCESS_WORKER_GRANT=str(area/"grant"),
                       PROCESS_WORKER_OUTBOX=str(area/"outbox"),HC_TERMINAL_ID="t3")
            worker = area/"grant/process-worker"
            subprocess.run([worker,"ack"],env=env,check=True,capture_output=True)
            answer = dict(issue=9,pr=19,head=head,evidence=digest,criteria=[
                dict(number=1,result="passed",evidence="The exact-head render test shows the label.")],
                checks=["render test"],findings=[],provenance=[])
            with self.assertRaises(Refused):
                verify_assessment(dict(packet,pull=dict(packet["pull"],unresolved=[{"thread":"x"}])),action,answer,"approved")
            with self.assertRaises(Refused):
                verify_assessment(dict(packet,pull=dict(packet["pull"],checkRollup="ERROR")),action,answer,"approved")
            # Ready needs the code reviewer's review of this head as well as no open comment.
            with self.assertRaises(Refused):
                verify_assessment(dict(packet,pull=dict(packet["pull"],reviewedHead=False)),action,answer,"approved")
            file = root/"assessment.json"
            file.write_text(json.dumps(answer))
            subprocess.run([worker,"settle","approved",file],env=env,check=True,capture_output=True)
            result = receive(cfg,db,action["id"])
            self.assertEqual(result["disposition"],"approved")
            self.assertEqual(json.loads((archive/result["assessment"]).read_bytes()),answer)
            self.assertEqual(db.state["tasks"]["9"]["stage"],"completion")

    def test_review_launch_mounts_its_actual_pr_head_and_patch_without_using_a_developer_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root/"repo"
            repo.mkdir()
            def git(*args):
                return subprocess.check_output(["git","-C",repo,*args],text=True).strip()
            git("init","--template=","-qb","main")
            config = repo/".process/project.json"
            config.parent.mkdir()
            config.write_text(json.dumps(dict(repository=dict(slug="o/r",defaultBranch="main"),
                                             tracker=dict(completion=dict(status="Complete")))))
            git("add",".")
            git("-c","user.name=test","-c","user.email=test@localhost","commit","-qm","Fixture")
            head = git("rev-parse","HEAD")
            git("remote","add","origin",repo.as_uri())
            git("update-ref","refs/pull/19/head",head)
            cfg = dict(project="o/r",machine="m",worktree=str(repo),witness=str(root/"witness"),
                       checkoutRoot=str(root/"workers"),workerImage="sha256:"+"a"*64,
                       targets={"delivery-review":dict(harness="codex",role="reviewer")})
            archive = root/"witness.review-evidence"
            diff = b"exact-head diff"
            packet = dict(pull=dict(repository="o/r"),task={"issue":9},metadata=dict(current=True),
                          patch={"sha256":save_bytes(archive,diff)})
            digest = save_bytes(archive,json.dumps(packet).encode())
            self.candidate(9)
            slot, = self.state["jobs"]
            job = self.state["jobs"][slot]
            prepared = job["preparations"]["9"]
            prepared.update(head=head,evidence=digest)
            row = job["candidates"][0]
            row["head"] = head
            self.state["owner"] = dict(machine="m",terminal="t2")
            db = MemoryStore()
            db.append(0,self.state)
            with patch("kit.runtime.reviewer_launch.status_queue",return_value={"items":[{"issue":9}]}), \
                 patch("kit.runtime.reviewer_launch.task_evidence",return_value=packet["task"]), \
                 patch("kit.runtime.reviewer_launch.inspect_pull",return_value=packet["pull"]), \
                 patch("kit.runtime.reviewer_launch.helper",return_value=["echo",'{"address":"t3"}']) as herdr:
                for _ in range(2):
                    action = launch_reviewer(cfg,db,None,lambda:True,slot,row,prepared,"review/19/"+head)
            herdr.assert_called_once()
            self.assertEqual(action["terminal"],"t3")
            grant = action_area(cfg,action["id"])/"grant"
            self.assertEqual((grant/"change.patch").read_bytes(),diff)
            delivered=json.loads((grant/"packet.json").read_bytes())
            # The section of what the process measured at this head is added to the packet the reviewer is handed.
            self.assertEqual(delivered.pop("Measured by the process at this head")["head"],head)
            self.assertEqual(delivered,packet)
