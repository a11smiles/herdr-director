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

    def test_only_the_architect_can_release_a_team_security_assignment(self):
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

    def test_only_the_assigned_architect_can_request_a_specialist_for_its_own_issue(self):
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

    def test_architect_receives_development_as_next_role_after_qa_rejects_the_delivered_head(self):
        from kit.runtime.issue_team import team_status
        head="a"*40
        self.state["tasks"]={"413":dict(stage="qa",artifact="artifact",criteria=["works"])}
        self.state["stages"]["413/qa"]=["verdict"]
        self.state["actions"].update(artifact=dict(issue=413,stage="development",head=head),
                                    verdict=dict(issue=413,stage="qa",inputHead=head,disposition="revision-required"))
        self.channel.cfg["targets"]={"qa":{"role":"qa-analyst"},"development":{"role":"developer"}}
        self.assertEqual(team_status(self.channel,self.state,413)["role"],"developer")

    def test_signed_settlement_wakes_only_its_current_architect_once(self):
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

    def test_unverified_delivery_authorizes_one_qa_recheck_at_the_same_head(self):
        from kit.runtime.task_publication import provenance_handoff
        provenance=provenance_handoff(dict(stages={"7/completion":["final"]},actions={}),
            dict(qaReceipt="qa",historyBaseline=dict(remaining={"completion":1})),7,dict(digest="p",head="h"))
        self.assertEqual((provenance["stage"],provenance["gateDecision"]["exhausted"]),
                         ("adjudicate-delivery-gate",["completion"]))
        from kit.runtime.broker import admitted_stage
        from kit.runtime.delivery_publish import route_rejected_delivery
        head="a"*40
        s=new_state("test/project")
        s.update(epoch=1,tasks={"7":dict(stage="complete",active=None,artifact="dev",approvedPlan="plan",
                                       publication=dict(pr=8,head=head),criteria=["correct bytes"])})
        s["actions"].update(dev=dict(head=head),previous=dict(status="settled",disposition="approved",
                            inputHead=head,plan="plan",id="previous"))
        s["stages"]["7/qa"]=["previous"]
        route_rejected_delivery(s,dict(issue=7,head=head,pr=8,action="review"),
                                dict(criteria=[dict(result="unverified")]),None)
        row=admitted_stage(s,7,"qa","architect",1,require_plan=True)
        self.assertEqual((row["cause"],row["inputHead"]),("recheck/review",head))
        self.assertNotIn("qa",s["tasks"]["7"]["rechecks"])
        from kit.runtime.effects import NotDelivered,send_reserved
        from test_effects import MemoryStore
        store=MemoryStore()
        row["transport"]="not-sent"
        store.append(0,s)
        with self.assertRaises(NotDelivered):
            send_reserved(store,row["id"],1,Mock(side_effect=NotDelivered("exec refused")))
        retry=admitted_stage(store.state,7,"qa","retry",1,require_plan=True)
        self.assertEqual((retry["inputHead"],retry["plan"],retry["cause"]),(head,"plan","transport-retry/"+row["id"]))
        self.assertNotIn("qa",store.state["tasks"]["7"]["rechecks"])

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
            route_rejected_delivery(state,dict(receipt,head="c"*40),answer,Path(folder))
            self.assertEqual(task["stage"],"complete")
            route_rejected_delivery(state,receipt,answer,Path(folder))
            self.assertEqual(task["stage"],"development")
            self.assertEqual(task["gateCorrection"]["head"],head)
            packet=json.loads(read_plan(Path(folder),task["correction"]))
            self.assertEqual((packet["pr"],packet["head"],packet["criteria"]),(8,head,answer["criteria"]))
            for kind in ("failed","unverified"):
                task.update(stage="complete",historyBaseline=dict(remaining=dict(completion=1)))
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
