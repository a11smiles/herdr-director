import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import unittest
from types import SimpleNamespace
from unittest.mock import Mock,patch

from kit.runtime.dispatch import Refused,new_state
from kit.runtime.issue_team import admit_team,member_request


class IssueTeamTests(unittest.TestCase):
    def test_self_qa_records_the_identity_of_the_architect_who_actually_runs_it(self):
        from kit.runtime.effects import bind_architect,team_request
        architect=dict(role="application-architect",harness="claude",model="architect-model")
        qa=dict(harness="codex",model="qa-model")
        self.channel.cfg["targets"]=dict(refinement=architect,qa=qa)
        lead=admit_team(self.channel,self.state,413,2)
        lead.update(status="acknowledged",terminal="lead")
        action=dict(id="self-qa",epoch=2,issue=413,stage="qa",assignedAgent=qa)
        token=team_request.set(dict(lead=lead["id"],selfStage="qa"))
        try:
            bind_architect(self.state,action)
        finally:
            team_request.reset(token)
        self.assertEqual(action["assignedAgent"],dict(harness="claude",model="architect-model"))

    def release_security_assignment(self):
        from kit.runtime.issue_team import team_status
        from kit.runtime.reviewer_launch import security_launch_allowed
        from kit.runtime.effects import team_request
        lead=admit_team(self.channel,self.state,413,2)
        lead.update(status="acknowledged",terminal="architect")
        self.state.setdefault("tasks",{})["413"]=dict(stage="verify-task-completion",publication=dict(pr=440,head="a"*40),
                                       completionCheck=dict(next="review-task-security",pr=440,head="a"*40))
        self.channel.cfg.update(targets=dict(security=dict(role="security-analyst")),witness="/work/head",worktree="/work")
        self.channel.store=Mock()
        self.channel.store.read.return_value=("tip",self.state)
        seen=[]
        def security(cfg,store,capacity,enabled,binding,state,issue,storage,fence):
            fence()
            self.assertTrue(security_launch_allowed(state,issue))
            seen.append(team_request.get()["lead"])
            return {}
        self.assertFalse(security_launch_allowed(self.state,413))
        self.assertEqual(team_status(self.channel,self.state,413)["role"],"security-analyst")
        with patch("kit.runtime.config.project_binding",return_value={}),patch("kit.runtime.reviewer_launch.run_task_security",security):
            packet=dict(issue=413,operation="dispatch-role",nonce="security-request",role="security-analyst")
            with self.assertRaises(Refused):
                member_request(self.channel,None,self.state,lead,dict(packet,role="qa-analyst"))
            reply=member_request(self.channel,None,self.state,lead,packet)
        self.assertEqual((reply["stage"],seen),("security",[lead["id"]]))

    def test_status_request_cannot_replace_a_pending_specialist_handoff(self):
        import json
        import tempfile
        from pathlib import Path
        from uuid import uuid4
        from kit.runtime.issue_team import service_request
        with tempfile.TemporaryDirectory() as tmp:
            area=Path(tmp)
            (area/"outbox").mkdir()
            replies=area/"grant/team-replies"
            replies.mkdir(parents=True)
            packets=[dict(operation="dispatch-role",issue=413,role="developer"),dict(operation="resume")]
            for packet in packets:
                packet["nonce"]=str(uuid4())
                (area/"outbox"/("request-"+packet["nonce"])).write_text(json.dumps(packet))
            with patch("kit.runtime.issue_team.member_request",return_value={"issue":413}) as perform:
                for _ in range(3):
                    service_request(self.channel,area,self.state,{})
                self.assertEqual(perform.call_count,2)
            for packet in packets:
                self.assertTrue(json.loads((replies/packet["nonce"]).read_text())["accepted"])

    def setUp(self):
        self.state=new_state("org/repo")
        self.state.update(epoch=2,owner=dict(machine="local",terminal="director"),
                          migrationInventory={"413":dict(next="resume-existing-pr",pr=440,head="a"*40)})
        self.channel=SimpleNamespace(cfg=dict(machine="local"),enabled=lambda:True,broker=SimpleNamespace(capacity=None))

    def test_returning_pr_gets_one_architect_and_no_specialist_at_assignment(self):
        action=admit_team(self.channel,self.state,413,2)
        self.assertEqual(action["stage"],"issue-team")
        from kit.runtime.issue_team import intake_blocks_member
        from kit.runtime.effects import team_request
        self.state["taskIntakePaused"]=True
        self.assertTrue(intake_blocks_member(self.state,413))
        action["status"]="acknowledged"
        token=team_request.set(dict(lead=action["id"]))
        try:
            self.assertFalse(intake_blocks_member(self.state,413))
            self.assertTrue(intake_blocks_member(self.state,414))
        finally:
            team_request.reset(token)
        self.state["migrationInventory"]["414"]=dict(self.state["migrationInventory"]["413"])
        with self.assertRaises(Refused):
            admit_team(self.channel,self.state,414,2)
        self.assertEqual(admit_team(self.channel,self.state,413,2),action)
        self.assertEqual(list(self.state["actions"]),[action["id"]])
        action.update(status="settled",disposition="not-delivered")
        retry=admit_team(self.channel,self.state,413,2)
        self.assertNotEqual(retry["id"],action["id"])
        self.assertEqual(admit_team(self.channel,self.state,413,2),retry)
        self.state["epoch"]=3
        successor=admit_team(self.channel,self.state,413,3)
        self.assertEqual(successor["epoch"],3)
        self.assertNotEqual(successor["id"],retry["id"])
        with self.assertRaises(Refused):
            admit_team(self.channel,self.state,414,3)

    def test_member_requests_come_only_from_the_assigned_architect_for_its_own_issue(self):
        for scenario in (self.release_security_assignment, self.request_specialist):
            with self.subTest(scenario.__name__):
                self.setUp()
                scenario()

    def request_specialist(self):
        lead=admit_team(self.channel,self.state,413,2)
        lead.update(status="acknowledged",terminal="lead")
        packet=dict(operation="dispatch-role",issue=413,role="qa-analyst",nonce="nonce")
        self.channel.dispatch_member=Mock(return_value={"terminal":"qa"})
        self.assertEqual(member_request(self.channel,None,self.state,lead,packet),{"terminal":"qa"})
        for altered in (dict(packet,issue=414),dict(packet,operation="next")):
            with self.assertRaises(Refused):
                member_request(self.channel,None,self.state,lead,altered)
        self.channel.dispatch_member.assert_called_once()

    def test_director_dispatch_assigns_architect_and_refuses_a_named_specialist(self):
        from kit.runtime.director_channel import DirectorChannel
        self.channel.assign_team=Mock(return_value={"stage":"issue-team"})
        packet=dict(issue=413,nonce="nonce")
        self.assertEqual(DirectorChannel.dispatch(self.channel,None,packet,self.state)["stage"],"issue-team")
        with self.assertRaises(Refused):
            DirectorChannel.dispatch(self.channel,None,dict(packet,role="qa-analyst"),self.state)
        self.channel.assign_team.assert_called_once_with(413,self.state)

    def test_signed_settlement_wakes_only_its_current_architect_once_and_a_qa_rejection_hands_development_to_the_developer(self):
        from kit.runtime.issue_team import wake_architect
        from test_effects import MemoryStore
        import tempfile
        from pathlib import Path
        lead=admit_team(self.channel,self.state,413,2)
        lead.update(status="acknowledged",terminal="t2")
        self.state["actions"]["qa"]=dict(issue=413,epoch=2,id="qa",stage="qa",status="settled",
                                         disposition="revision-required",architectRequest={"lead":lead["id"]})
        self.channel.store=MemoryStore()
        self.channel.store.state=self.state
        self.channel.cfg["worktree"]="/project"
        with tempfile.TemporaryDirectory() as tmp,patch("kit.runtime.herdr.find_launch",return_value="t2"),patch("kit.runtime.issue_team.subprocess.run") as send:
            wake_architect(self.channel,Path(tmp),self.state,lead)
            self.channel.enabled=Mock(return_value=True)
            wake_architect(self.channel,Path(tmp),self.state,lead)
            self.channel.enabled.assert_not_called()
            send.assert_called_once()
            self.assertEqual(send.call_args.args[0],["hc","send","t2","resume"])
            from kit.runtime.issue_team import team_status
            self.channel.cfg["targets"]={"development":{"role":"developer"}}
            self.state["tasks"]={"413":{"stage":"development","approvedPlan":"abc","launchAdmission":{"requiresStart":True}}}
            self.assertEqual(team_status(self.channel,self.state,413)["nextAction"]["next"],"await-task-start")
            self.state["tasks"]["413"]["started"]={"plan":"abc"}
            self.assertEqual(team_status(self.channel,self.state,413)["nextAction"],
                             dict(next="dispatch-role",issue=413,role="developer",approvedPlan="abc"))
            for _ in range(2):
                wake_architect(self.channel,Path(tmp),self.state,lead)
            self.assertEqual(send.call_count,2)
            self.state["workerLaunchParents"]={lead["id"]:"director"}
            self.state["owner"]["terminal"]="replacement"
            self.state["tasks"]["413"]["stage"]="completion"
            with patch("kit.runtime.herdr.find_launch",return_value="t2") as locate:
                wake_architect(self.channel,Path(tmp),self.state,lead)
                locate.assert_called_once_with(lead["id"],"director","/project")
        with self.subTest("the architect receives development as the next role after QA rejects the delivered head"):
            self.setUp()
            head="a"*40
            self.state["tasks"]={"413":dict(stage="qa",artifact="artifact",criteria=["works"])}
            self.state["stages"]["413/qa"]=["verdict"]
            self.state["actions"].update(artifact=dict(issue=413,stage="development",head=head),
                                        verdict=dict(issue=413,stage="qa",inputHead=head,disposition="revision-required"))
            self.channel.cfg["targets"]={"qa":{"role":"qa-analyst"},"development":{"role":"developer"}}
            self.assertEqual(team_status(self.channel,self.state,413)["role"],"developer")

    def test_published_ready_releases_grant_before_marking_the_team_settled(self):
        import tempfile
        import subprocess
        import sys
        from pathlib import Path
        from kit.runtime.issue_team import service
        from kit.runtime.worker_receipts import ReceiptCollector,action_area
        from kit.runtime.hosted_worker import wait_for_assignment
        lead=admit_team(self.channel,self.state,413,2)
        lead.update(status="settled",readyReceipt="ready")
        self.channel.store=Mock()
        self.channel.store.read.return_value=(None,self.state)
        self.channel.mailbox_jobs={}
        self.channel.cfg["project"]="org/repo"
        with tempfile.TemporaryDirectory() as tmp,patch("kit.runtime.worker_receipts.release") as release:
            self.channel.cfg["checkoutRoot"]=tmp
            area=action_area(self.channel.cfg,lead["id"])
            (area/"grant").mkdir(parents=True)
            key=area/"grant/key"
            key.touch()
            for _ in range(2):
                service(self.channel)
            self.assertFalse(key.exists())
            release.assert_called_once_with(area,"org/repo",lead["id"])
            ReceiptCollector(self.channel.cfg,self.channel.store).poll()
            with subprocess.Popen([sys.executable,"-c","import time; time.sleep(2)"]) as child:
                self.assertEqual(wait_for_assignment(child,area),0)
                self.assertLess(child.returncode,0)
        # A team released because its PR waits for the owner gives its grant back the same way.
        del lead["readyReceipt"]
        lead["disposition"]="owner-decision"
        with tempfile.TemporaryDirectory() as tmp,patch("kit.runtime.worker_receipts.release") as release,\
                patch("kit.runtime.owner_stop.close_lead",return_value=True) as close:
            self.channel.cfg["checkoutRoot"]=tmp
            area=action_area(self.channel.cfg,lead["id"])
            (area/"grant").mkdir(parents=True)
            service(self.channel)
            release.assert_called_once_with(area,"org/repo",lead["id"])
            close.assert_called_once()

    def test_delayed_self_assignment_wakes_architect_before_any_specialist_settles(self):
        import tempfile
        from pathlib import Path
        from kit.runtime.issue_team import wake_architect
        lead=admit_team(self.channel,self.state,413,2)
        lead.update(status="acknowledged",terminal="t2")
        row=dict(id="refine",issue=413,status="reserved",architectRequest=dict(lead=lead["id"],selfStage="refinement"))
        self.state["actions"]["refine"]=row
        self.channel.store=Mock()
        self.channel.store.read.return_value=(None,self.state)
        self.channel.cfg["worktree"]="/project"
        with tempfile.TemporaryDirectory() as tmp,patch("kit.runtime.herdr.find_launch",return_value="t2"),patch("kit.runtime.issue_team.subprocess.run") as send:
            wake_architect(self.channel,Path(tmp),self.state,lead)
            send.assert_not_called()
            row.update(status="launched",terminal="t2")
            for _ in range(2):
                wake_architect(self.channel,Path(tmp),self.state,lead)
            send.assert_called_once()

    def test_adopted_pr_wakes_its_lead_after_ci_without_a_worker_receipt(self):
        import tempfile
        from pathlib import Path
        from kit.runtime.issue_team import wake_architect
        lead=admit_team(self.channel,self.state,413,2)
        lead.update(status="acknowledged",terminal="t2")
        self.channel.store=Mock()
        self.channel.store.read.return_value=(None,self.state)
        self.channel.cfg["worktree"]="/project"
        self.channel.dispatch_member=Mock(return_value=dict(next="await-existing-pr-ci",pr=440,head="a"*40))
        with tempfile.TemporaryDirectory() as tmp,patch("kit.runtime.config.project_binding"), \
                patch("kit.runtime.pull_review.inspect_pull",return_value=dict(checkRollup="SUCCESS",pendingChecks=[],draft=False)), \
                patch("kit.runtime.herdr.find_launch",return_value="t2"),patch("kit.runtime.issue_team.subprocess.run") as send:
            area=Path(tmp)
            member_request(self.channel,area,self.state,lead,dict(operation="dispatch-role",issue=413,role="qa",nonce="request"))
            for _ in range(2):
                wake_architect(self.channel,area,self.state,lead)
            send.assert_called_once()
            lead["reviewVerdict"]=dict(action="review",status="Not Ready")
            for _ in range(2):
                wake_architect(self.channel,area,self.state,lead)
            self.assertEqual(send.call_count,2)

    def test_team_releases_only_after_its_own_ready_verdict_is_published(self):
        from kit.runtime.issue_team import record_team_verdict
        lead=admit_team(self.channel,self.state,413,2)
        lead.update(status="acknowledged",terminal="t2")
        receipt=dict(action="delivery",head="a"*40,status="Not Ready")
        record_team_verdict(self.state,413,receipt,approved=False)
        record_team_verdict(self.state,414,dict(receipt,status="Ready"),approved=True)
        self.assertEqual(lead["status"],"acknowledged")
        record_team_verdict(self.state,413,dict(receipt,status="Ready"),approved=True)
        self.assertEqual((lead["status"],lead["readyReceipt"]),("settled","delivery"))


class ArchitectStageTests(unittest.TestCase):
    def test_adopted_conformance_assigns_the_measured_pull_diff_in_the_architect_session(self):
        from kit.runtime.native_review_worker import delegate_adopted
        from kit.runtime.effects import team_request
        head="a"*40
        gate=dict(approved=True,scope=True,conforms=False,plan="p"*64,version=1,diff="d"*64)
        prior=dict(pr=8,head=head,planGate=gate)
        state=dict(epoch=2,issueTeams={"7":"lead"},migrationInventory={"7":prior})
        channel=SimpleNamespace(cfg=dict(worktree="/repo"),store=Mock(),broker=SimpleNamespace(capacity=3),enabled=lambda:True)
        pull=dict(state="OPEN",pr=8,head=head)
        binding=dict(slug="org/project")
        token=team_request.set(dict(lead="lead"))
        self.addCleanup(team_request.reset,token)
        with patch("kit.runtime.config.project_binding",return_value=binding), \
             patch("kit.runtime.migration.linked_pull_inventory",return_value=dict(pulls=[pull])), \
             patch("kit.runtime.pull_review.task_evidence",return_value=dict(base="b"*40)), \
             patch("kit.runtime.migration.inspect_plan_records",return_value=[]), \
             patch("kit.runtime.migration.existing_plan_gate",return_value=dict(gate,prompt="approved scope",turns=1,stopped=False)), \
             patch("kit.runtime.issue_team.team_status",return_value=dict(stage="conformance")), \
             patch("kit.runtime.task_source.materialize_source",return_value=dict(repository="/verified")) as materialize, \
             patch("kit.runtime.native_review_worker.review") as reviewer:
            delegate_adopted(channel,state,7)
        materialize.assert_called_once_with(channel.cfg,dict(ref="refs/pull/8/head",revision=head))
        kwargs=reviewer.call_args.kwargs
        packet,used,phase=kwargs["measure"](channel.cfg,state,{})
        self.assertEqual((packet["subject"]["candidate"],packet["publication"]["base"],used,phase),
                         (gate["diff"],"b"*40,1,"ordinary"))
        self.assertEqual(kwargs["source"],dict(root="/verified"))

    def test_only_the_current_signed_conformance_clears_the_returning_pr_gate(self):
        from kit.runtime.native_review_worker import adopted_identity,apply_adopted_verdict
        pull=dict(pr=8,head="a"*40,delivery=dict(base="b"*40),
                  planGate=dict(approved=True,scope=True,conforms=False,version=1,plan="c"*64,diff="d"*64))
        pinned=adopted_identity(pull)
        action=dict(id="r",issue=7,stage="native-review",epoch=2,reviewStage="conformance",status="settled",
                    disposition="approved",assessment="e"*64,adoptedConformance=pinned,architectRequest=dict(lead="lead"))
        state=dict(epoch=2,nativeReviewWorkers={"7/conformance":"r"},actions={"r":action})
        pull["delivery"]["base"]="f"*40
        apply_adopted_verdict(state,7,pull)
        self.assertFalse(pull["planGate"]["conforms"])
        pull["delivery"]["base"]=pinned["base"]
        state["epoch"]+=1
        apply_adopted_verdict(state,7,pull)
        self.assertEqual((pull["planGate"]["conforms"],pull["planGate"]["receipt"]),(True,"r"))

    def test_confirmed_lead_exit_preserves_the_existing_issue_and_published_verdict(self):
        from kit.runtime.issue_team import reconcile_lead_exit
        from test_effects import MemoryStore
        store=MemoryStore()
        state=store.state
        state.update(owner=dict(machine="local",terminal="director"),migrationInventory={"7":dict(next="resume-existing-pr",pr=8,head="a"*40)})
        channel=SimpleNamespace(cfg=dict(machine="local",worktree="/project"),store=store,
                                enabled=lambda:True,broker=SimpleNamespace(capacity=None))
        lead=admit_team(channel,state,7,state["epoch"])
        lead.update(status="acknowledged",terminal="lead",reviewVerdict=dict(action="last",status="Not Ready"))
        def replace(issue,live):
            return admit_team(channel,live,issue,live["epoch"])
        channel.assign_team=Mock(side_effect=replace)
        live=Mock(return_value=dict(address="lead",state="live"))
        self.assertFalse(reconcile_lead_exit(channel,state,lead,observe=live))
        channel.assign_team.assert_not_called()
        live.return_value=dict(address="lead",state="finished")
        self.assertTrue(reconcile_lead_exit(channel,state,lead,observe=live))
        replacement=channel.assign_team.call_args.args[1]
        new=replacement["actions"][replacement["issueTeams"]["7"]]
        self.assertNotEqual(new["id"],lead["id"])
        self.assertEqual(new["reviewVerdict"],lead["reviewVerdict"])
        self.assertEqual(replacement["actions"][lead["id"]]["disposition"],"interrupted")

    def test_adopted_pr_with_a_published_failed_criterion_returns_to_development(self):
        from kit.runtime.issue_team import team_status,record_team_verdict
        from kit.runtime.delivery_publish import route_rejected_delivery
        s=new_state("org/repo")
        head="a"*40
        s.update(epoch=1,owner=dict(machine="local"),migrationInventory={"7":dict(next="resume-existing-pr",pr=8,head=head)})
        channel=SimpleNamespace(cfg=dict(machine="local",targets={"development":{"role":"developer"}}),
                                enabled=lambda:True,broker=SimpleNamespace(capacity=None))
        lead=admit_team(channel,s,7,1)
        lead["status"]="acknowledged"
        s["actions"]["qa"]=dict(issue=7,stage="qa",existingPr=8,inputHead=head,status="settled",disposition="approved")
        s["actions"]["review"]=dict(id="review",issue=7,stage="delivery-review",pr=8,head=head,status="settled",
                                    disposition="revision-required",assessment="signed")
        receipt=dict(issue=7,pr=8,head=head,action="review",assessment="signed",status="Not Ready")
        record_team_verdict(s,7,receipt,approved=False)
        route_rejected_delivery(s,receipt,dict(criteria=[dict(number=1,result="unverified")]),None)
        self.assertEqual(team_status(channel,s,7)["stage"],"qa")
        from kit.runtime.dispatch import reserve
        s["stages"]["7/qa"]=["qa"]
        retry=reserve(s,7,"qa","existing-pr-qa/recheck/review",1,existing_qa=head)
        retry.update(existingPr=8,inputHead=head,recheckVerdict="review",status="settled",disposition="approved")
        self.assertEqual(team_status(channel,s,7)["stage"],"await-publication-verification")
        s["migrationInventory"]["7"]["planGate"]=dict(approved=True,scope=True,conforms=False,plan="p",diff="d")
        channel.cfg["targets"]["conformance"]=dict(role="reviewer")
        self.assertEqual(team_status(channel,s,7)["role"],"reviewer")
        s["nativeReviewWorkers"]={"7/conformance":"rejected"}
        s["actions"]["rejected"]=dict(id="rejected",issue=7,stage="native-review",status="settled",epoch=1,
            disposition="revision-required",assessment="signed",adoptedConformance=dict(pr=8,head=head,plan="p",candidate="d"))
        self.assertEqual(team_status(channel,s,7)["role"],"developer")
        self.assertEqual(reserve(s,7,"qa",retry["cause"],1,existing_qa=head)["id"],retry["id"])
        route_rejected_delivery(s,receipt,dict(criteria=[dict(number=1,result="failed",evidence="wrong bytes")]),None)
        self.assertEqual(team_status(channel,s,7)["role"],"developer")
        s["migrationInventory"]["7"]["registration"]=dict(historyBaseline=dict(remaining={"development":0}))
        stopped=team_status(channel,s,7)
        self.assertIsNone(stopped["role"])
        self.assertEqual(stopped["nextAction"]["next"],"route-owner-decision")
        s["migrationInventory"]["7"]["head"]="b"*40
        self.assertEqual(team_status(channel,s,7)["stage"],"qa")


    def test_failed_delivery_criterion_returns_same_pr_to_development_and_rechecks_qa(self):
        import tempfile
        from pathlib import Path
        from kit.runtime.delivery_publish import route_rejected_delivery
        from kit.runtime.plans import read_plan
        import json
        head="b"*40
        task=dict(stage="complete",artifact="dev",publication=dict(pr=8,head=head),criteria=["Original criterion"])
        state=dict(tasks={"7":task},actions={"dev":{"head":head}})
        receipt=dict(issue=7,head=head,pr=8,action="review",assessment="report")
        answer=dict(criteria=[dict(number=1,result="failed",evidence="Expected file is missing")])
        with tempfile.TemporaryDirectory() as folder:
            # a late verdict on a head an earlier turn of this Task delivered changes nothing (a head nobody of the
            # Task delivered is decided: test_liveness_strands.NotReadyOnAHeadTheProcessDidNotPublish)
            state["actions"]["old"]=dict(issue=7,stage="development",head="c"*40)
            route_rejected_delivery(state,dict(receipt,head="c"*40),answer,Path(folder))
            self.assertEqual(task["stage"],"complete")
            route_rejected_delivery(state,receipt,answer,Path(folder))
            self.assertEqual(task["stage"],"development")
            self.assertEqual(task["gateCorrection"]["head"],head)
            packet=json.loads(read_plan(Path(folder),task["correction"]))
            self.assertEqual((packet["pr"],packet["head"],packet["criteria"]),(8,head,answer["criteria"]))
            for kind in ("failed","unverified"):
                task.update(stage="complete",historyBaseline=dict(remaining={"development":5,"conformance":5,"qa":5,"completion":1,
                                                                                 "delivery-review":5}))
                state["stages"]={"7/completion":["last"]}
                route_rejected_delivery(state,receipt,dict(criteria=[dict(number=1,result=kind)]),Path(folder))
                self.assertEqual(task["stage"],"adjudicate-delivery-gate")
                self.assertEqual(task["gateDecision"]["exhausted"],["completion"])

    def test_returned_ready_pr_gets_one_new_team_for_the_verified_train_drop(self):
        from kit.runtime.issue_team import record_team_verdict
        state=new_state("org/repo")
        head="b"*40
        state.update(epoch=1,owner=dict(machine="host"),migrationInventory={"7":dict(next="resume-existing-pr",pr=8,head=head)})
        channel=SimpleNamespace(cfg=dict(machine="host"),enabled=lambda:True,broker=SimpleNamespace(capacity=None))
        old=admit_team(channel,state,7,1)
        verdict=dict(action="review",pr=8,head=head,status="Ready")
        record_team_verdict(state,7,verdict,approved=True)
        drop=dict(drop=dict(pr=8,head=head,reason="conflict"),slot="new-train")
        state["repairQueue"]=dict(epoch=1,routes=[dict(issue=7,next="verify-existing-pr",trainRejection=drop)])
        fresh=admit_team(channel,state,7,1)
        self.assertNotEqual(fresh["id"],old["id"])
        self.assertEqual(admit_team(channel,state,7,1)["id"],fresh["id"])
        record_team_verdict(state,7,verdict,approved=True)
        self.assertEqual(admit_team(channel,state,7,1)["id"],fresh["id"])

    def test_returning_pr_routes_only_its_latest_failed_qa_head_to_development(self):
        from kit.runtime.issue_team import rejected_qa
        state=new_state("r")
        state["actions"]["qa"]=dict(id="qa",issue=7,stage="qa",status="settled",existingPr=5,
                                    inputHead="a"*40,disposition="revision-required",assessment="b"*64)
        state["stages"]["7/qa"]=["qa"]
        self.assertEqual(rejected_qa(state,7,dict(pr=5,head="a"*40))["id"],"qa")
        self.assertIsNone(rejected_qa(state,7,dict(pr=5,head="c"*40)))
        self.assertIsNone(rejected_qa(state,8,dict(pr=5,head="a"*40)))
        state["actions"]["qa"]["qaFollowup"]="recheck"
        from kit.runtime.issue_team import adopted_qa_recheck
        self.assertIsNone(rejected_qa(state,7,dict(pr=5,head="a"*40)))
        self.assertEqual(adopted_qa_recheck(state,7,dict(pr=5,head="a"*40)),"qa")
        state["stages"]["7/qa"].append("replacement")
        state["actions"]["replacement"]=dict(status="reserved",existingPr=5,inputHead="a"*40,recheckVerdict="qa")
        self.assertEqual(adopted_qa_recheck(state,7,dict(pr=5,head="a"*40)),"qa")
        self.assertIsNone(adopted_qa_recheck(state,7,dict(pr=5,head="c"*40)))
    def test_refinement_belongs_to_the_lead_and_only_trivial_qa_can_be_a_self_check(self):
        from kit.runtime.issue_team import performs_in_lead
        targets={"refinement":{"role":"application-architect"},"completion":{"role":"project-manager"},
                 "qa":{"role":"qa-analyst"}}
        self.assertTrue(performs_in_lead(targets,"refinement","Standard"))
        self.assertTrue(performs_in_lead(targets,"qa","Trivial"))
        for lane in ("Standard","High",None):
            self.assertFalse(performs_in_lead(targets,"qa",lane))
        self.assertFalse(performs_in_lead(targets,"completion","Standard"))
        # A project that registers no refinement or completion target runs the stage in its own worker.
        self.assertFalse(performs_in_lead({},"completion","Standard"))
        self.assertFalse(performs_in_lead(dict(completion={}),"completion","Standard"))
        targets["refinement"].update(harness="claude",model="architect-model")
        targets["completion"]=dict(targets["refinement"])
        self.assertTrue(performs_in_lead(targets,"completion","High"))
        for change in (dict(harness="copilot"),dict(model="other-model")):
            targets["completion"]=dict(targets["refinement"],**change)
            self.assertFalse(performs_in_lead(targets,"completion","High"))

    def test_self_assignment_exposes_only_its_workspace_grant_and_private_outbox(self):
        from kit.runtime.issue_team import attach_stage
        from pathlib import Path
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            lead=root/"lead"
            stage=root/"stage"
            for directory in (lead/"grant",lead/"stage-out",stage/"grant",stage/"outbox",stage/"checkout"):
                directory.mkdir(parents=True)
            (stage/"grant"/"assignment.json").write_text("assigned")
            (stage/"private-host-file").touch()
            packet=attach_stage(lead,stage,"a"*64,"Read the assigned plan.")
            self.assertTrue((stage/"attached-in-lead").is_file())
            self.assertIn("GIT_CONFIG_VALUE_1="+packet["workspace"],(lead/"grant/team-stages"/("a"*64)/"brief.txt").read_text())
            visible=lead/"grant"/"team-stages"/("a"*64)
            self.assertEqual((visible/"grant"/"assignment.json").read_text(),"assigned")
            self.assertFalse((visible/"private-host-file").exists())
            (lead/"stage-out"/("a"*64)/"ack.json").write_text("ack")
            self.assertEqual((stage/"outbox"/"ack.json").read_text(),"ack")
            self.assertIn("a"*64,packet["workspace"])


class ArchitectLaunchTests(unittest.TestCase):
    """The architect's terminal is launched with only its own grant, mailbox and read-only checkout."""

    def setUp(self):
        self.state=new_state("org/repo")
        self.state.update(epoch=2,owner=dict(machine="local",terminal="director"),
                          tasks={"7":dict(criteria=["works"],scope_evidence="e")})
        self.cfg=dict(machine="local",project="org/repo",worktree="/work",checkoutRoot="/co",workerImage="img",
                      targets=dict(refinement=dict(harness="claude",role="architect",model="m")))
        self.store=Mock()
        self.store.read.return_value=("tip",self.state)
        self.channel=SimpleNamespace(cfg=self.cfg,enabled=lambda:True,store=self.store,team_transport=None,
                                     broker=SimpleNamespace(capacity=None))

    def launch(self,action,patches=()):
        """Run the transport that assign() hands to deliver() and return the herdr helper call."""
        import tempfile
        from pathlib import Path
        from contextlib import ExitStack
        from kit.runtime.issue_team import assign
        seen={}
        def deliver(store,issue,stage,cause,epoch,transport,admit):
            seen["admit"]=admit
            return transport(action)
        with tempfile.TemporaryDirectory() as tmp,ExitStack() as stack:
            target=Path(tmp)/"area"/"checkout"
            (target.parent/"grant").mkdir(parents=True)
            enter=stack.enter_context
            enter(patch("kit.runtime.issue_team.deliver",deliver))
            enter(patch("kit.runtime.config.project_binding",return_value={}))
            enter(patch("kit.runtime.workspace.checkout",return_value=target))
            enter(patch("kit.runtime.workspace.mount_checkout",side_effect=lambda w,i,t,writable:w))
            enter(patch("kit.runtime.issue_team.launch_argv",return_value=["agent"]))
            enter(patch("kit.runtime.issue_team.worker_argv",return_value=["run","img","agent"]))
            enter(patch("kit.runtime.issue_team.provision",return_value=["run","img","local"]))
            enter(patch("kit.runtime.issue_team.issue_grant",side_effect=lambda cfg,a,w,criteria:w))
            enter(patch("kit.runtime.issue_team.governed_command",side_effect=lambda spec,w,image,grant:w))
            enter(patch("kit.runtime.issue_team.granted_launch"))
            helper=enter(patch("kit.runtime.issue_team.helper",return_value="cmd"))
            enter(patch("kit.runtime.issue_team.send_herdr",side_effect=lambda value:value))
            for item in patches:
                enter(item)
            result=assign(self.channel,7,self.state)
            self.assertIn("admit",seen)
            self.mailbox=(target.parent/"grant"/"team-replies").is_dir()
        return result,helper,target.parent

    def test_fresh_issue_gets_a_governed_architect_with_a_private_mailbox(self):
        action=dict(id="a"*40,epoch=2)
        result,helper,area=self.launch(action,[patch("kit.runtime.worker_receipts.source_for",
                                                     return_value=dict(repository="/r",revision="r"))])
        self.assertEqual(result,"cmd")
        command=helper.call_args.args[4]
        self.assertIn("--env=PROCESS_ISSUE_TEAM_MAILBOX=1",command)
        self.assertIn(f"type=bind,source={area/'stage-out'},target=/run/team-stage-out",command)
        self.assertLess(command.index("--env=PROCESS_ISSUE_TEAM_MAILBOX=1"),command.index("img"))
        self.assertEqual(helper.call_args.args[:2],("director","architect-7"))
        self.assertTrue(self.mailbox)

    def test_automatic_sources_and_local_inference_pin_the_prepared_revision(self):
        self.cfg.update(automaticSources=True)
        self.cfg["targets"]["refinement"]["localInference"]=True
        action=dict(id="b"*40,epoch=2,assignedAgent=dict(model="override"))
        prepare=patch("kit.runtime.task_source.prepare_source",return_value=dict(revision="pin"))
        materialize=patch("kit.runtime.task_source.materialize_source",return_value=dict(repository="/r",revision="pin"))
        with prepare as prepared,materialize:
            _,helper,_=self.launch(action)
        prepared.assert_called_once()
        self.assertIn("local",helper.call_args.args[4])

    def test_returning_pr_launches_from_its_pull_head_and_a_lost_owner_refuses(self):
        self.state["migrationInventory"]={"7":dict(pr=8,head="h"*40)}
        evidence=patch("kit.runtime.pull_review.task_evidence",return_value=dict(criteria=[dict(text="c")]))
        materialize=patch("kit.runtime.task_source.materialize_source",return_value=dict(repository="/r",revision="h"))
        with evidence as found,materialize as pinned:
            self.launch(dict(id="c"*40,epoch=2))
        self.assertEqual(pinned.call_args.args[1],dict(revision="h"*40,ref="refs/pull/8/head"))
        found.assert_called_once()
        self.state["owner"]={"machine":"local","terminal":"other"}
        stale=dict(self.state,owner=dict(machine="local",terminal="director"))
        self.store.read.return_value=("tip",stale)
        with self.assertRaises(Refused):
            self.launch(dict(id="c"*40,epoch=2))


class TeamAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.state=new_state("org/repo")
        self.state.update(epoch=2,owner=dict(machine="local",terminal="director"),
                          tasks={"7":dict(scope_evidence="e",stage="plan")})
        self.channel=SimpleNamespace(cfg=dict(machine="local"),enabled=lambda:True,broker=SimpleNamespace(capacity=None))

    def test_a_team_is_admitted_only_with_its_director_a_selected_issue_capacity_and_a_rejected_head(self):
        with self.subTest('a team is refused without its director, a selected issue or after delivery'):
            self.channel.enabled=lambda:False
            with self.assertRaisesRegex(Refused,"lost its project Director"):
                admit_team(self.channel,self.state,7,2)
            self.channel.enabled=lambda:True
            with self.assertRaisesRegex(Refused,"requires a selected issue"):
                admit_team(self.channel,self.state,8,2)
            self.state["tasks"]["7"]["stage"]="done"
            with self.assertRaisesRegex(Refused,"already finished"):
                admit_team(self.channel,self.state,7,2)
            self.state["tasks"]["7"]["stage"]="plan"
            self.state["taskIntakePaused"]=True
            with self.assertRaisesRegex(Refused,"paused"):
                admit_team(self.channel,self.state,7,2)
        with self.subTest('a new team waits for project capacity, the iteration and owner release'):
            self.setUp()
            from kit.runtime.admission import LaunchHeld
            from kit.runtime.broker import CapacityFull
            self.state["tasks"]["6"]=dict(slotEpoch=2,stage="development")
            self.channel.broker=SimpleNamespace(capacity=lambda:(1,set()),check_iteration=Mock(side_effect=Refused("outside iteration")))
            with self.assertRaises(CapacityFull):
                admit_team(self.channel,self.state,7,2)
            self.channel.broker.capacity=lambda:(2,set())
            with self.assertRaisesRegex(Refused,"outside iteration"):
                admit_team(self.channel,self.state,7,2)
            self.channel.broker.check_iteration=Mock()
            self.state["instructionConflicts"]={"c":dict(scope="project",topic="scope",current="a",proposed="b")}
            with self.assertRaises(LaunchHeld):
                admit_team(self.channel,self.state,7,2)
            self.assertEqual(self.state["actions"],{})
            del self.state["instructionConflicts"]
            self.assertEqual(admit_team(self.channel,self.state,7,2)["stage"],"issue-team")
            self.channel.broker.check_iteration.assert_called_with(7)
        with self.subTest('a ready PR keeps its team unless the train rejected its head'):
            self.setUp()
            from kit.runtime.issue_team import record_team_verdict
            self.state["migrationInventory"]={"7":dict(next="resume-existing-pr",pr=8,head="b"*40)}
            old=admit_team(self.channel,self.state,7,2)
            record_team_verdict(self.state,7,dict(action="review",status="Ready"),approved=True)
            self.assertEqual(admit_team(self.channel,self.state,7,2)["id"],old["id"])
        with self.subTest('a PR that waits for its owner gets no team until its head moves, then a new one'):
            self.setUp()
            del self.state["tasks"]["7"]
            parked=dict(next="resume-existing-pr",pr=8,head="b"*40,ownerDecision=dict(pr=8,head="b"*40,stage="qa"))
            self.state["migrationInventory"]={"7":parked}
            self.state["actions"]["lead"]=dict(id="lead",epoch=2,issue=7,stage="issue-team",status="settled",disposition="owner-decision")
            self.state["issueTeams"]={"7":"lead"}
            with self.assertRaisesRegex(Refused,"waits for its owner"):
                admit_team(self.channel,self.state,7,2)
            parked["ownerDecision"]["governor"]="stop"
            with self.assertRaisesRegex(Refused,"waits for the Governor's ruling on its stop"):
                admit_team(self.channel,self.state,7,2)
            parked.update(head="c"*40)
            team=admit_team(self.channel,self.state,7,2)
            self.assertEqual((team["status"],team["id"]!="lead",self.state["issueTeams"]["7"]),("reserved",True,team["id"]))


class TeamMailboxTests(unittest.TestCase):
    def setUp(self):
        self.state=new_state("org/repo")
        self.state.update(epoch=2,owner=dict(machine="local",terminal="director"),
                          migrationInventory={"7":dict(next="resume-existing-pr",pr=8,head="a"*40)})
        self.cfg=dict(machine="local",targets=dict(refinement=dict(role="architect")),witness="/w/head",
                      project="org/repo",worktree="/work")
        self.channel=SimpleNamespace(cfg=self.cfg,enabled=lambda:True,broker=SimpleNamespace(capacity=None),
                                     store=Mock())
        self.lead=admit_team(self.channel,self.state,7,2)
        self.lead.update(status="acknowledged",terminal="lead")

    def test_feedback_falls_back_to_the_signed_conformance_and_qa_assessments(self):
        import json
        import tempfile
        from pathlib import Path
        from kit.runtime.issue_team import team_feedback
        from kit.runtime.plans import save_bytes
        with tempfile.TemporaryDirectory() as tmp:
            self.cfg["witness"]=str(Path(tmp)/"head")
            native=Path(self.cfg["witness"]).with_suffix(".native-reviews")
            qa=Path(self.cfg["witness"]).with_suffix(".qa-evidence")
            ids={name:save_bytes(root,json.dumps(dict(verdict=name)).encode())
                 for name,root in (("conformance",native),("qa",qa))}
            base=dict(status="settled",disposition="revision-required")
            self.assertEqual(team_feedback(self.cfg,[dict(base,adoptedConformance={"pr":8},assessment=ids["conformance"])]),
                             dict(verdict="conformance"))
            self.assertEqual(team_feedback(self.cfg,[dict(base,existingPr=8,assessment=ids["qa"])]),dict(verdict="qa"))
            self.assertIsNone(team_feedback(self.cfg,[dict(base)]))

    def test_member_replies_resume_with_status_and_a_local_stage_reply_carries_the_assignment(self):
        with self.subTest("resume"):
            self.resume_reports_status_and_the_latest_failed_review()
        with self.subTest("stage reply"):
            self.local_stage_reply_carries_the_architect_assignment()

    def resume_reports_status_and_the_latest_failed_review(self):
        from kit.runtime.issue_team import team_feedback
        reply=member_request(self.channel,None,self.state,self.lead,dict(operation="resume",nonce="n"))
        self.assertEqual((reply["issue"],reply["stage"],reply["feedback"]),(7,"qa",None))
        with patch("kit.runtime.worker_receipts.load_review",return_value="finding") as load:
            rows=[dict(id="old",status="settled",disposition="exhausted",finding="x",settledAt=1),
                  dict(id="new",status="settled",disposition="revision-required",finding="y",settledAt=2),
                  dict(id="ok",status="settled",disposition="approved",settledAt=3)]
            self.assertEqual(team_feedback(self.cfg,rows),"finding")
            self.assertEqual(load.call_args.args[1]["id"],"new")

    def local_stage_reply_carries_the_architect_assignment(self):
        import tempfile
        from pathlib import Path
        self.state["migrationInventory"]={}
        self.state["tasks"]={"7":dict(stage="plan",criteria=["c"])}
        self.channel.dispatch_member=Mock(return_value=dict(id="a"*64,architectRequest=dict(selfStage="refinement")))
        with tempfile.TemporaryDirectory() as tmp:
            area=Path(tmp)
            (area/"waiting-ci").write_text("{}")
            reply=member_request(self.channel,area,self.state,self.lead,dict(operation="dispatch-role",issue=7,
                                                                           role="architect",nonce="n"))
            self.assertFalse((area/"waiting-ci").exists())
        self.assertEqual(reply["assignment"]["outbox"],"/run/team-stage-out/"+"a"*64)

    def test_a_published_security_review_is_fenced_against_a_changed_assignment(self):
        from kit.runtime.issue_team import delegate_security
        self.state["tasks"]={"7":dict(publication=dict(head="h"))}
        live=dict(self.state,tasks={"7":dict(publication=dict(head="other"))})
        self.channel.store.read.return_value=(0,live)
        def security(cfg,store,capacity,enabled,binding,state,issue,storage,fence):
            fence()
        with patch("kit.runtime.config.project_binding",return_value={}),patch("kit.runtime.reviewer_launch.run_task_security",security):
            # a new published head is dispatched again for that head; a Task that left its stage is refused
            self.assertEqual(delegate_security(self.channel,self.state,7)["head"],"other")
            self.channel.store.read.return_value=(0,dict(self.state,tasks={"7":dict(stage="owner-decision",publication=dict(head="h"))}))
            with self.assertRaisesRegex(Refused,"assignment changed"):
                delegate_security(self.channel,self.state,7)
        # 16:06Z: the process sent the security review a seated lead owed, the review ran and passed, and the log
        # said "answered without a turn (no next step)": the answer did not name the turn it had reserved.
        self.state["stages"]["7/security"]=["old"]
        self.state["actions"]["old"]=dict(id="old",issue=7,stage="security",head="g",status="settled")
        def reserved(cfg,store,capacity,enabled,binding,state,issue,storage,fence):
            live=dict(self.state,stages=dict(self.state["stages"],**{"7/security":["old","new"]}),
                      actions=dict(self.state["actions"],new=dict(id="new",issue=7,stage="security",head="h",status="reserved")))
            self.channel.store.read.return_value=(1,live)
        with patch("kit.runtime.config.project_binding",return_value={}),patch("kit.runtime.reviewer_launch.run_task_security",reserved):
            self.assertEqual(delegate_security(self.channel,self.state,7),dict(issue=7,stage="security",head="h",id="new",sentNow=True))
        self.channel.store.read.return_value=(1,self.state)
        with patch("kit.runtime.config.project_binding",return_value={}),patch("kit.runtime.reviewer_launch.run_task_security",lambda *a:None):
            self.assertNotIn("id",delegate_security(self.channel,self.state,7),"a review that is already out or done reserves nothing")

    def test_a_returning_pr_awaiting_gates_hands_the_architect_its_completion_check(self):
        from kit.runtime.issue_team import team_status
        self.state["migrationInventory"]["7"]["completionCheck"]=dict(next="resolve-existing-pr-gates",pr=8)
        self.state["actions"]["qa"]=dict(issue=7,stage="qa",existingPr=8,inputHead="a"*40,status="settled",
                                         disposition="approved")
        self.assertEqual(team_status(self.channel,self.state,7)["nextAction"]["next"],"resolve-existing-pr-gates")

    def test_a_criterion_rejection_published_by_the_architect_returns_that_review(self):
        from kit.runtime.issue_team import rejected_criterion
        self.state["actions"]["review"]=dict(id="review",issue=7)
        self.lead.update(criterionRejection="review",reviewVerdict=dict(action="review",pr=8,head="a"*40))
        pull=self.state["migrationInventory"]["7"]
        self.assertEqual(rejected_criterion(self.state,7,pull)["id"],"review")
        self.lead["reviewVerdict"]["head"]="b"*40
        self.assertIsNone(rejected_criterion(self.state,7,pull))


class TeamWatchTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.area=Path(self.tmp.name)
        self.state=new_state("org/repo")
        self.state.update(epoch=2,owner=dict(machine="local",terminal="director"),
                          migrationInventory={"7":dict(next="resume-existing-pr",pr=8,head="a"*40)})
        self.cfg=dict(machine="local",project="org/repo",worktree="/work",checkoutRoot=self.tmp.name)
        self.channel=SimpleNamespace(cfg=self.cfg,enabled=lambda:True,broker=SimpleNamespace(capacity=None),
                                     store=Mock(),mailbox_jobs={},assign_team=Mock(),mailboxes=Mock())
        self.lead=admit_team(self.channel,self.state,7,2)
        self.lead.update(status="acknowledged",terminal="lead",reviewVerdict=dict(action="v"))
        self.channel.store.read.return_value=("tip",self.state)

    def test_ci_is_rechecked_once_a_minute_and_wakes_the_architect_on_green_or_a_moved_head(self):
        import json
        import time
        from kit.runtime.issue_team import ci_wakeup
        from kit.runtime.pull_review import ReviewTargetChanged
        self.assertIsNone(ci_wakeup(self.channel,self.area))
        wait=self.area/"waiting-ci"
        def arm(**extra):
            wait.unlink(missing_ok=True)
            wait.write_text(json.dumps(dict(pr=8,head="a"*40,nonce="n",**extra)))
        arm(checkAt=int(time.time())+100)
        self.assertIsNone(ci_wakeup(self.channel,self.area))
        with patch("kit.runtime.config.project_binding"),patch("kit.runtime.pull_review.inspect_pull") as inspect:
            inspect.return_value=dict(draft=False,checkRollup="PENDING",pendingChecks=["x"])
            arm()
            self.assertIsNone(ci_wakeup(self.channel,self.area))
            self.assertGreater(json.loads(wait.read_text())["checkAt"],time.time())
            inspect.side_effect=ReviewTargetChanged("moved")
            arm()
            self.assertEqual(ci_wakeup(self.channel,self.area),"n")

    def test_the_architect_is_only_woken_by_its_own_live_terminal_and_a_plan_gate_wakes_it_again(self):
        from kit.runtime.issue_team import wake_architect
        import copy
        self.state["migrationInventory"]["7"]["planGate"]=dict(approved=True)
        with patch("kit.runtime.herdr.find_launch",return_value="elsewhere"),patch("kit.runtime.issue_team.subprocess.run") as send:
            wake_architect(self.channel,self.area,self.state,self.lead)
            live=copy.deepcopy(self.state)
            live["actions"][self.lead["id"]]["status"]="settled"
            self.channel.store.read.return_value=("tip",live)
            wake_architect(self.channel,self.area,self.state,self.lead)
            send.assert_not_called()
            self.assertEqual(list(self.area.glob("wake-*")),[])
            live["actions"][self.lead["id"]]["status"]="acknowledged"
            with patch("kit.runtime.herdr.find_launch",return_value="lead"):
                wake_architect(self.channel,self.area,self.state,self.lead)
            send.assert_called_once()

    def test_service_collects_failed_mailbox_jobs_and_submits_one_watcher_per_live_lead(self):
        from kit.runtime.issue_team import service
        failed=Mock(done=Mock(return_value=True),exception=Mock(return_value=RuntimeError("x")))
        self.channel.mailbox_jobs={"old":failed,"busy":Mock(done=Mock(return_value=False))}
        self.channel.mailboxes.submit.return_value=Mock(done=Mock(return_value=False))
        self.state["issueTeams"]={"7":self.lead["id"]}
        with patch("builtins.print") as report:
            service(self.channel)
            service(self.channel)
        # An error that is no refusal is named with its place, never by its bare name.
        self.assertEqual(report.call_args_list[0].args[:3],("Issue architect mailbox","old","RuntimeError at an unknown place"))
        self.assertNotIn("old",self.channel.mailbox_jobs)
        self.channel.mailboxes.submit.assert_called_once()
        self.lead["status"]="settled"
        self.channel.mailbox_jobs.pop(self.lead["id"],None)
        self.lead["disposition"]="interrupted"
        service(self.channel)
        self.assertEqual(self.channel.mailboxes.submit.call_count,2)

    def test_a_parked_leads_terminal_is_closed_before_its_grant_is_released_and_a_failed_close_is_retried(self):
        from kit.runtime.issue_team import service
        self.state["issueTeams"]={"7":self.lead["id"]}
        self.lead.update(status="settled",disposition="owner-decision")
        area=self.area/"lead-area"
        area.mkdir()
        with patch("kit.runtime.issue_team.action_area",return_value=area),\
                patch("kit.runtime.worker_receipts.release_worker_grant") as release,\
                patch("kit.runtime.owner_stop.close_lead",side_effect=[False,True]) as close:
            service(self.channel)
            release.assert_not_called()
            self.assertFalse((area/"received-settle").exists())
            service(self.channel)
            service(self.channel)
        self.assertEqual((close.call_count,release.call_count),(2,1))
        self.assertTrue((area/"received-settle").exists())
        self.channel.mailboxes.submit.assert_not_called()

    def test_a_watcher_replaces_an_interrupted_lead_and_serves_only_an_acknowledged_one(self):
        from kit.runtime.issue_team import service_lead
        with patch("kit.runtime.issue_team.service_request") as request,patch("kit.runtime.issue_team.wake_architect") as wake:
            self.lead.update(status="settled",disposition="interrupted")
            service_lead(self.channel,self.state,self.lead)
            self.channel.assign_team.assert_called_once_with(7,self.state)
            self.lead.update(status="launched",disposition=None)
            self.state["tasks"]={"7":dict(active="busy")}
            service_lead(self.channel,self.state,self.lead)
            request.assert_not_called()
            self.lead["status"]="acknowledged"
            service_lead(self.channel,self.state,self.lead)
            request.assert_called_once()
            wake.assert_called_once()

    def test_a_pull_request_that_takes_no_seat_is_the_answer_and_no_service_fault(self):
        import contextlib,io
        from kit.runtime.issue_team import service_lead
        from kit.runtime.dispatch import NoSeat
        self.lead.update(status="settled",disposition="interrupted")
        self.channel.assign_team.side_effect=NoSeat("the pull request takes no seat: it waits for the train")
        with contextlib.redirect_stderr(io.StringIO()) as said:
            service_lead(self.channel,self.state,self.lead)
        self.assertEqual(said.getvalue(),"")

    def test_a_lead_exit_is_settled_only_while_the_project_still_belongs_to_this_director(self):
        from kit.runtime.issue_team import reconcile_lead_exit
        gone=Mock(return_value=None)
        self.channel.enabled=lambda:False
        self.assertTrue(reconcile_lead_exit(self.channel,self.state,self.lead,observe=gone))
        self.channel.enabled=lambda:True
        self.assertFalse(reconcile_lead_exit(self.channel,self.state,self.lead,observe=Mock(return_value=dict(address="other",state="finished"))))
        moved=dict(self.state,epoch=3)
        self.channel.store.read.return_value=("tip",moved)
        self.assertTrue(reconcile_lead_exit(self.channel,self.state,self.lead,observe=gone))
        self.assertEqual(self.lead["status"],"acknowledged")
        self.channel.assign_team.assert_not_called()

    def test_a_refused_architect_request_is_answered_with_the_stop_guidance_and_removed(self):
        import json
        from uuid import uuid4
        from kit.runtime.issue_team import service_request
        (self.area/"outbox").mkdir()
        (self.area/"grant/team-replies").mkdir(parents=True)
        first,second=str(uuid4()),str(uuid4())
        (self.area/"outbox"/("request-"+first)).write_text(json.dumps(dict(operation="resume",nonce=first)))
        (self.area/"outbox"/"request-wrong").write_text(json.dumps(dict(operation="resume",nonce=second)))
        with patch("kit.runtime.issue_team.member_request",side_effect=Refused("not yours")):
            service_request(self.channel,self.area,self.state,self.lead)
        reply=json.loads((self.area/"grant/team-replies"/first).read_text())
        self.assertEqual((reply["accepted"],reply["stop"]),(False,dict(reason="not yours")))
        self.assertFalse((self.area/"outbox"/("request-"+first)).exists())
        self.assertTrue((self.area/"outbox/request-wrong").exists())

    def test_only_the_current_acknowledged_architect_is_served_and_unpaused_intake_never_blocks(self):
        import json
        from uuid import uuid4
        from kit.runtime.issue_team import intake_blocks_member,service_request
        self.assertFalse(intake_blocks_member(self.state,7))
        packet=dict(operation="resume",issue=7,nonce="n")
        with self.assertRaisesRegex(Refused,"current issue architect"):
            member_request(self.channel,self.area,self.state,dict(self.lead,epoch=1),packet)
        (self.area/"outbox").mkdir()
        (self.area/"grant/team-replies").mkdir(parents=True)
        stale,fresh=str(uuid4()),str(uuid4())
        (self.area/"outbox"/"request-wrong").write_text(json.dumps(dict(operation="resume",nonce=stale)))
        (self.area/"outbox"/("request-"+fresh)).write_text(json.dumps(dict(operation="resume",nonce=fresh)))
        with patch("kit.runtime.issue_team.member_request",return_value={}):
            service_request(self.channel,self.area,self.state,self.lead)
        self.assertEqual(sorted(path.name for path in (self.area/"grant/team-replies").iterdir()),[fresh])
