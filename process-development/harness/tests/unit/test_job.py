import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime
from unittest.mock import Mock
from kit.runtime.job_cli import collect_due
from test_effects import MemoryStore

D=Path(__file__).resolve().parents[2]


class JobEntryTests(unittest.TestCase):
    def test_coaching_qa_returns_a_signed_verdict_for_one_exact_writer_patch(self):
        from contextlib import nullcontext
        from types import SimpleNamespace
        from unittest.mock import patch
        from kit.runtime.authority import canonical
        from kit.runtime.coaching import launch_coaching_qa, verify_coaching_qa
        from kit.runtime.dispatch import Refused
        from kit.runtime.plans import save_bytes
        from kit.runtime.worker_receipts import action_area,issue_grant,receive
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = dict(project="r/p",worktree=tmp,machine="m",workerImage="fixture",witness=str(root/"head"),
                       checkoutRoot=str(root/"workers"),targets={"qa":dict(harness="codex",model="selected",role="codex-qa-analyst")})
            store = MemoryStore()
            store.state.update(project="r/p",owner=dict(machine="m",terminal="director"))
            director = SimpleNamespace(cfg=cfg,store=store,enabled=lambda:True,broker=SimpleNamespace(capacity=lambda:(3,[])))
            slot = "r/p/coaching/2026-12-04T14:43:00+00:00"
            author = "c"*64
            report = dict(summary="Verified counts",delivery=dict(files=[".coaching/CHANGELOG.md"],patch="sample"))
            assessment = save_bytes(root/"head.coaching-evidence",canonical(report))
            store.state["actions"][author] = dict(id=author,inputHead="a"*40,status="settled",stage="coaching",issue=None,epoch=1)
            job = dict(job="coaching",action=author,assessment=assessment,state="awaiting-qa",coachingOnly=True)
            store.state.setdefault("jobs",{})[slot]=job
            packets = []
            def launch(cfg,store,enabled,source,head,spec,command,files,action,*,writable):
                self.assertEqual(spec,cfg["targets"]["qa"])
                self.assertFalse(writable)
                self.assertEqual(files["changes.patch"],b"sample")
                packets.append(json.loads(files["packet.json"]))
                area = action_area(cfg,action["id"])
                area.mkdir(parents=True)
                issue_grant(cfg,action,["docker","run","fixture"])
                return "independent-qa"
            with patch("kit.runtime.config.project_binding",return_value={"slug":"r/p"}), \
                    patch("kit.runtime.pull_review.review_checkout",return_value=nullcontext(dict(root=tmp))), \
                    patch("kit.runtime.reviewer_launch.send_reviewer",side_effect=launch):
                self.assertIsNone(launch_coaching_qa(director,slot,job,lambda:False))
                for _ in range(2):
                    action = launch_coaching_qa(director,slot,job,lambda:True)
            self.assertEqual(len(packets),1)
            result = dict(slot=slot,assessment=assessment,checks=["Checked the proposed changelog entry."],findings=[])
            cosmetic = dict(result,findings=[dict(path=".coaching/CHANGELOG.md",kind="times",correction="Use UTC.")])
            with self.assertRaises(Refused):
                verify_coaching_qa(packets[0],action,cosmetic,"approved")
            pair_packet = dict(packets[0],coachingOnly=False)
            with self.assertRaises(Refused):
                verify_coaching_qa(pair_packet,action,cosmetic,"approved")
            self.assertEqual(verify_coaching_qa(pair_packet,action,cosmetic,"revision-required"),{"hasFindings":True})
            for change in (dict(assessment=author),dict(checks=[]),dict(findings=[dict(path=".coaching/CHANGELOG.md",
                    kind="substantive",correction="Restore the published rule.")] )):
                with self.assertRaises(Refused):
                    verify_coaching_qa(packets[0],action,dict(result,**change),"approved")
            area = action_area(cfg,action["id"])
            env = dict(os.environ,PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"),
                       HC_TERMINAL_ID="independent-qa")
            file = root/"qa.json"
            file.write_text(json.dumps(result))
            for args in (["ack"],["settle","approved",file]):
                subprocess.run([area/"grant/process-worker",*args],env=env,check=True)
            self.assertEqual(receive(cfg,store,action["id"])["disposition"],"approved")
            self.assertEqual(store.state["jobs"][slot]["state"],"reviewed")
    def test_configured_coach_acknowledges_and_returns_signed_report_through_worker_command(self):
        from contextlib import nullcontext
        from types import SimpleNamespace
        from unittest.mock import patch
        from kit.runtime.coaching import director_report,launch_window,prepare_window
        from kit.runtime.worker_receipts import action_area,issue_grant,receive
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            owner = dict(machine="m",terminal="director")
            store = MemoryStore()
            store.state.update(project="r/p",owner=owner)
            cfg = dict(project="r/p",worktree=tmp,machine="m",workerImage="fixture",witness=str(root/"head"),
                       checkoutRoot=str(root/"workers"),targets={"coaching":dict(harness="codex",model="selected",role="performance-coach")})
            director = SimpleNamespace(cfg=cfg,enabled=lambda:True,store=store,broker=SimpleNamespace(capacity=None))
            slot = "r/p/coaching/2026-12-04T14:43:00+00:00"
            window = prepare_window(cfg,store,1,slot)
            def launch(config,store,enabled,source,head,spec,command,files,action,*,writable):
                self.assertFalse(writable)
                self.assertIn("selected",command)
                self.assertEqual(json.loads(files["packet.json"])["slot"],slot)
                area = action_area(cfg,action["id"])
                area.mkdir(parents=True)
                issue_grant(cfg,action,["docker","run","fixture"])
                return "test-coach"
            with patch("kit.runtime.config.project_binding",return_value={"slug":"r/p"}), \
                    patch("kit.runtime.pull_review.review_checkout",return_value=nullcontext(dict(root=tmp))), \
                    patch("kit.runtime.train_source.git",return_value="a"*40), \
                    patch("kit.runtime.reviewer_launch.send_reviewer",side_effect=launch) as spawned:
                self.assertIsNone(launch_window(director,slot,window,lambda:False))
                for _ in range(2):
                    action = launch_window(director,slot,window,lambda:True)
                spawned.assert_called_once()
            area = action_area(cfg,action["id"])
            cmd = area/"grant/process-worker"
            env = dict(os.environ,PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"),
                       HC_TERMINAL_ID="test-coach")
            report = dict(slot=slot,evidence=window["evidence"],sources=[],findings=[],summary="No recorded worker actions.")
            path = root/"assessment.json"
            path.write_text(json.dumps(report))
            subprocess.run([cmd,"ack"],env=env,check=True)
            subprocess.run([cmd,"settle","approved",path],env=env,check=True)
            self.assertEqual(receive(cfg,store,action["id"])["disposition"],"approved")
            self.assertEqual(director_report(cfg,store,owner,action["id"]),report)
            director_report(cfg,store,owner,action["id"],acknowledge=True)
            next_slot = "r/p/coaching/2026-12-05T14:43:00+00:00"
            following = prepare_window(cfg,store,1,next_slot)
            def next_coach(config, store, enabled, source, head, spec, command, files, action, *, writable):
                self.assertEqual(json.loads(files["previous-report.json"]),report)
                self.assertFalse(writable)
                return "next-coach"
            with patch("kit.runtime.config.project_binding",return_value={"slug":"r/p"}), \
                    patch("kit.runtime.pull_review.review_checkout",return_value=nullcontext(dict(root=tmp))), \
                    patch("kit.runtime.train_source.git",return_value="b"*40), \
                    patch("kit.runtime.reviewer_launch.send_reviewer",side_effect=next_coach):
                launch_window(director,next_slot,following,lambda:True)
    def test_coach_correction_keeps_the_reviewed_base_and_five_writer_slots(self):
        from kit.runtime.coaching import admit_coach
        from kit.runtime.dispatch import Refused
        state = MemoryStore().state
        slot = "scheduled-window"
        head = "a"*40
        job = dict(job="coaching",state="reserved",evidence="packet")
        state["jobs"] = {slot:job}
        def reserve(base):
            return admit_coach(state,None,"coaching",slot,1,slot=slot,evidence="packet",head=base,capacity=None)
        writer = reserve(head)
        for ordinal in range(2,6):
            writer.update(status="settled",disposition="approved")
            job.update(state="correction-required",qaAssessment=f"qa-{ordinal}",qaAction=f"reviewer-{ordinal}")
            with self.assertRaises(Refused):
                reserve("b"*40)
            writer = reserve(head)
            self.assertEqual(writer["ordinal"],ordinal)
            self.assertEqual(writer["feedback"],job["qaAssessment"])
            self.assertEqual(reserve(head),writer)
            self.assertNotIn("qaAction",job)
        job.update(state="correction-required",qaAssessment="sixth")
        with self.assertRaises(Refused):
            reserve(head)
        self.assertEqual(len(state["stages"][slot]),5)

    def test_coach_is_bound_to_one_scheduled_window_and_one_verified_assessment(self):
        from kit.runtime.coaching import admit_coach, verify_report
        from kit.runtime.dispatch import Refused,reserve
        from kit.runtime.context import recovery_brief
        store = MemoryStore()
        state = store.state
        state["owner"] = {"machine":"mine","terminal":"t1"}
        slot = "r/coaching/2026-12-04T14:43:00+00:00"
        state["jobs"] = {slot:{"job":"coaching","state":"reserved","evidence":"e"}}
        reserve(state,1,"plan","task",1)
        with self.assertRaisesRegex(Refused,"scheduled project window"):
            reserve(state,1,"coaching","task",1)
        args = (state,None,"coaching",slot,1)
        options = dict(slot=slot,evidence="e",head="b"*40,capacity=None)
        action = admit_coach(*args,**options)
        self.assertEqual(admit_coach(*args,**options),action)
        self.assertEqual(recovery_brief(state)["open_count"],2)
        packet = {"slot":slot,"actions":[{"receipt":"source"}]}
        report = dict(slot=slot,evidence="e",sources=[dict(receipt="source",coverage="receipt-only",
                      observation="One delivery acknowledged.")],findings=[],summary="One acknowledged delivery.")
        verify_report(packet,action,report,"approved")
        for override in (dict(slot="other"),dict(sources=[]),dict(evidence="other"),
                         dict(sources=[dict(report["sources"][0],coverage="transcript-verified")]),
                         dict(findings=[dict(source="other",role="qa",observation="x",correction="y")])):
            with self.assertRaises(Refused):
                verify_report(packet,action,dict(report,**override),"approved")
    def test_daily_coaching_collects_each_project_window_once_before_review(self):
        from kit.runtime.coaching import prepare_window
        from kit.runtime.dispatch import Refused
        project = "org/project"
        store = MemoryStore()
        store.state.update(project=project,owner={"machine":"mine"})
        prefix = project+"/coaching/"
        first = prefix+"2026-12-03T14:43:00+00:00"
        second = prefix+"2026-12-04T14:43:00+00:00"
        end = int(datetime.fromisoformat(first[len(prefix):]).timestamp())
        store.state["actions"]["owned"] = {"stage":"qa","status":"settled","issue":123,
            "reservedAt":end-90000,"settledAt":end-300,"terminal":"t1","private":"secret"}
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {"project":project,"machine":"mine","witness":str(Path(tmp)/"head")}
            window = prepare_window(cfg,store,1,first)
            self.assertEqual(window,prepare_window(cfg,store,1,first))
            self.assertEqual(window["state"],"reserved")
            evidence = Path(tmp)/"head.coaching-evidence"/window["evidence"]
            packet = json.loads(evidence.read_bytes())
            self.assertEqual((packet["start"],packet["end"]),(end-86400,end))
            self.assertEqual([a["receipt"] for a in packet["actions"]],["owned"])
            self.assertNotIn("secret",evidence.read_text())
            with self.assertRaisesRegex(Refused,"previous coaching"):
                prepare_window(cfg,store,1,second)
            tip,state = store.read()
            state["jobs"][first].update(state="complete",receipt="verified-report")
            store.append(tip,state)
            later = prepare_window(cfg,store,1,second)
            packet = json.loads((evidence.parent/later["evidence"]).read_bytes())
            self.assertEqual(packet["start"],end)
            self.assertEqual(packet["actions"],[])
            self.assertEqual(packet["previousReport"],"verified-report")
    def test_repair_routing_rechecks_one_not_ready_item_and_never_restarts_registered_work(self):
        from types import SimpleNamespace
        from kit.runtime.review_repair import route_existing
        store = MemoryStore()
        store.state.update(owner={"machine":"m","terminal":"t1"},tasks={"5":{"stage":"complete"}})
        items = [{"next":"verify-existing-pr","issue":n,"pulls":[{"pr":n+10}]} for n in (5,6,7)]
        store.state["repairQueue"] = {"slot":"s","epoch":1,"evidence":"e","routes":items}
        store.state["landedTasks"] = {"6":{}}
        channel = SimpleNamespace(enabled=lambda:True,cfg={"automaticSources":True,"machine":"m"},
                                  store=store,broker=SimpleNamespace(capacity=None),
                                  select=Mock(return_value={"next":"verify-existing-pr","issue":7}))
        route_existing(channel)
        route_existing(channel)
        channel.select.assert_called_once_with((),[5],(),1,eligible={7},required_status="Not Ready")
        self.assertEqual(store.state["repairQueue"]["routes"][2]["selection"]["issue"],7)
        self.assertEqual(store.state["actions"],{})

    def test_repair_inventory_reads_all_pages_and_only_pulls_closing_the_selected_task(self):
        from unittest.mock import patch
        from kit.runtime.review_repair import inventory
        binding = {"slug":"org/project"}
        rows = [{"issue":2,"status":"Planned"},{"issue":4,"item":"item-id","status":"Not Ready"}]
        reads = []
        def read(args):
            reads.append(args[-1])
            return [[{"id":1}],[{"id":2}]]
        with patch("kit.runtime.review_repair.selection_queue",autospec=True,
                   return_value={"issues":rows,"iteration":"iteration"}), \
             patch("kit.runtime.review_repair.selected_iteration",return_value="MVP1"), \
             patch("kit.runtime.review_repair.status_queue",autospec=True,return_value={"items":[{"issue":6}]}), \
             patch("kit.runtime.review_repair.linked_pull_inventory",autospec=True,
                   return_value={"pulls":[{"state":"CLOSED","pr":9},{"state":"OPEN","pr":10,"head":"b"*40}]}) as linked:
            result = inventory(binding,datetime.now().date(),read=read)
        linked.assert_called_once_with(binding,4,read=read)
        self.assertEqual(reads,["repos/org/project/issues/4/comments?per_page=100",
                                "repos/org/project/pulls/10/comments?per_page=100",
                                "repos/org/project/pulls/10/reviews?per_page=100"])
        self.assertEqual(result["needsReview"],[6])
        item, = result["items"]
        pr, = item["pulls"]
        self.assertEqual((item["issue"],pr["pr"],pr["head"]),(4,10,"b"*40))
        self.assertEqual(pr["reviews"],[{"id":1},{"id":2}])

    def test_repair_sweep_routes_existing_work_without_creating_an_agent_turn(self):
        from kit.runtime.review_repair import collect,thread_pages
        from kit.runtime.context import recovery_brief
        from kit.runtime.dispatch import Refused
        from datetime import date
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore()
            store.state.update(project="org/project",owner={"machine":"m","terminal":"t1"})
            cfg = {"machine":"m","witness":str(Path(tmp)/"head")}
            binding = {"slug":"org/project"}
            slot = "org/project/review-repair/hour"
            store.state["landedTasks"] = {"6":{"head":"c"*40}}
            subjects = [{"issue":n,"pulls":[{"pr":n+10,"head":"a"*40,"reviews":[],"comments":[]}],
                         "comments":[]} for n in (5,6)]
            read = Mock(return_value={"iteration":"I1","items":subjects,"needsReview":[11]})
            def tick():
                return collect(cfg,store,1,slot,binding,date(2026,12,4),read_inventory=read)
            record = tick()
            route, = record["routes"]
            self.assertEqual((route["issue"],route["next"],route["pulls"]),
                             (5,"verify-existing-pr",[{"pr":15,"head":"a"*40}]))
            self.assertEqual(tick(),record)
            self.assertEqual(recovery_brief(store.state)["repair_routes"],[route])
            self.assertTrue((Path(tmp)/"head.repair-evidence"/record["receipt"]).is_file())
            self.assertEqual(store.state["actions"],{})
            self.assertEqual(record["needsReview"],[11])
            read.assert_called_once()
            selection = {"next":"verify-existing-pr","issue":5,"receipt":"d"*64}
            tip, state = store.read()
            state["repairQueue"]["routes"][0]["selection"] = selection
            store.append(tip,state)
            slot += "-second"
            second = tick()
            self.assertEqual(second["routes"][0]["selection"],selection)
            subjects[0]["comments"].append({"id":42,"body":"Updated feedback"})
            slot += "-third"
            third = tick()
            self.assertNotIn("selection",third["routes"][0])
            self.assertNotEqual(second["receipt"],third["receipt"])
            self.assertEqual(store.state["actions"],{})
            pages = Mock(return_value=[[{"id":1}],[{"id":1}]])
            with self.assertRaisesRegex(Refused,"duplicate comment"):
                thread_pages(binding["slug"],"issues/5/comments",pages)

    def test_progress_retries_a_missing_read_and_reports_each_due_slot_independently_of_train(self):
        from kit.runtime.dispatch import reserve, record_launch, acknowledge
        store = MemoryStore()
        store.state.update(project="r/p",owner=dict(machine="m",terminal="t"))
        when = datetime.fromisoformat("2026-12-03T02:17:00-05:00")
        stamp = int(when.timestamp())
        row = reserve(store.state,8,"plan","one",1)
        record_launch(store.state,row["id"],1,"t2")
        acknowledge(store.state,row["id"],1,"t2")
        row.update(reservedAt=stamp-120,acknowledgedAt=stamp-90,rateHolds={
            "first":dict(observedAt=stamp-70,releasedAt=stamp-40),
            "overlap":dict(observedAt=stamp-55,releasedAt=stamp-35),
            "current":dict(observedAt=stamp-10,wakeAt=stamp+60)})
        observation = dict(notReady=[8],needsReview=[],recentOpen=[])
        read = Mock(side_effect=[OSError("tracker unavailable"),observation])
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git","init","-q",tmp],check=True)
            folder=Path(tmp)/".process"
            folder.mkdir()
            (folder/"project.json").write_text(json.dumps(dict(repository=dict(slug="r/p",defaultBranch="main"))))
            cfg=dict(project="r/p",machine="m",worktree=tmp,trainEnabled=False)
            def tick():
                return collect_due(cfg,store,when,job_name="progress",read_progress=read,
                                   director_window=lambda *_:dict(terminal="t",sinceMs=(stamp-120)*1000))
            self.assertEqual(tick(),[])
            read.assert_not_called()
            cfg["sessionTimersEnabled"]=True
            with self.assertRaisesRegex(OSError,"tracker unavailable"):
                tick()
            record,=tick()
            self.assertEqual(record["report"]["tracker"],observation)
            work,=record["report"]["work"]
            self.assertEqual((work["waitingForAcknowledgmentSeconds"],work["acknowledgedSeconds"]),(30,90))
            self.assertEqual((work["trackerWaitSeconds"],work["acknowledgedOutsideTrackerHoldSeconds"]),(45,45))
            self.assertEqual(tick(),[record])
            self.assertEqual(read.call_count,2)
            self.assertEqual(len(store.state["actions"]),1)

    def test_progress_queries_the_current_iteration_before_reading_review_and_open_issues(self):
        from unittest.mock import patch
        from kit.runtime.job_cli import progress_inventory
        binding = {"slug":"org/project"}
        with patch("kit.runtime.iteration.selected_iteration",return_value="MVP1"), \
             patch("kit.runtime.job_cli.selection_queue",autospec=True,
                   return_value={"issues":[{"status":"Not Ready","issue":7},{"status":"Planned","issue":9}]}) as selected, \
             patch("kit.runtime.job_cli.status_queue",autospec=True,return_value={"items":[{"issue":10}]}) as status, \
             patch("kit.runtime.job_cli.query",autospec=True,return_value=[
                 {"number":12,"title":"Item","author":{"login":"developer"},"createdAt":"2026-12-01"}]) as recent:
            result = progress_inventory(binding)
        self.assertEqual(result,{"notReady":[7],"needsReview":[10],
                                 "recentOpen":[{"issue":12,"title":"Item","author":"developer","createdAt":"2026-12-01"}]})
        self.assertEqual(selected.call_args.args,(binding,datetime.now().date()))
        self.assertEqual(selected.call_args.kwargs,{"selected":"MVP1"})
        status.assert_called_once_with(binding,"Needs Review")
        self.assertIn("org/project",recent.call_args.args[0])

    def test_project_schedule_guidance_matches_every_configured_hour_and_minute(self):
        root = D/"integration/multipli"
        plan = json.loads((root/".process/project/schedules.json").read_bytes())
        text = (root/".claude/scheduled-jobs.md").read_text()
        names = {"Completed-work review":"completed-work-review", "Train assembly":"train-build",
                 "Train promotion":"train-promotion", "Review and repair":"review-repair",
                 "Architect progress":"progress", "Performance coaching":"coaching",
                 "Question sweep":"question-sweep", "Stall watchdog":"stall-watchdog"}
        rows = {}
        for line in text.splitlines():
            if line.startswith("| "):
                cells = [cell.strip() for cell in line.strip("|").split("|")]
                if cells[0] in names:
                    rows[names[cells[0]]] = cells[1]
        self.assertEqual(set(rows),set(plan["jobs"]))
        self.assertIn(plan["timezone"],text)
        for name, spec in plan["jobs"].items():
            if "hours" in spec:
                expected = " and ".join(f"{hour:02d}:{minute:02d}" for hour in spec["hours"] for minute in spec["minutes"])
            else:
                expected = "Every hour at " + " and ".join(f":{minute:02d}" for minute in spec["minutes"])
            self.assertEqual(rows[name],expected,name)

    def test_question_sweep_is_independent_of_train_and_deduplicates_the_hourly_inventory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            subprocess.run(["git","init","-q",root],check=True)
            folder=root/".process/project"
            folder.mkdir(parents=True)
            (folder.parent/"project.json").write_text(json.dumps(dict(repository=dict(slug="r/p",defaultBranch="main"))))
            shutil.copyfile(D/"integration/multipli/.process/project/schedules.json",folder/"schedules.json")
            cfg=dict(worktree=tmp,machine="m",project="r/p",trainEnabled=True)
            store=MemoryStore()
            store.state.update(project="r/p",owner=dict(machine="m",terminal="t"))
            read=Mock(return_value=dict(scanned=1,items=[dict(issue=3)]))
            when=datetime.fromisoformat("2026-12-03T02:53:00-05:00")
            def tick():
                return collect_due(cfg,store,when,job_name="question-sweep",read_questions=read,
                                   director_window=lambda *_:dict(terminal="t",sinceMs=int(when.timestamp()-3600)*1000))
            self.assertEqual(tick(),[])
            cfg.update(trainEnabled=False,sessionTimersEnabled=True)
            record,=tick()
            self.assertEqual((record["issues"],record["job"]),([3],"question-sweep"))
            self.assertEqual(tick(),[record])
            read.assert_called_once()
    def test_supervisor_collects_only_enabled_due_inventory_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git","init","-q",root],check=True)
            config = root/".process/project"
            config.mkdir(parents=True)
            (config.parent/"project.json").write_text(json.dumps(dict(repository=dict(slug="r/p",defaultBranch="main"))))
            shutil.copyfile(D/"integration/multipli/.process/project/schedules.json",config/"schedules.json")
            cfg = dict(worktree=tmp,machine="m",project="r/p")
            when = datetime.fromisoformat("2026-12-03T02:00:00-05:00")
            store = MemoryStore()
            store.state.update(project="r/p",owner=dict(machine="m",terminal="t1"))
            read = Mock(return_value=dict(scanned=18,items=[]))
            window = lambda *_:dict(terminal="t1",sinceMs=int(when.timestamp()-3600)*1000)
            self.assertEqual(collect_due(cfg,store,when,read_reviews=read,director_window=window),[])
            read.assert_not_called()
            cfg["trainEnabled"] = True
            result, = collect_due(cfg,store,when,read_reviews=read,director_window=window)
            self.assertEqual(result["state"],"complete")
            self.assertEqual(collect_due(cfg,store,when,read_reviews=read,director_window=window),[result])
            read.assert_called_once()
    def test_queue_entry_reads_github_without_writing_project_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git","init","-q",root],check=True)
            (root/".process").mkdir()
            config = dict(repository=dict(slug="o/r",defaultBranch="main"),train=dict(readyStatus="Ready"),
                          tracker=dict(kind="github-project",number=2,owner="o",statusField="Status"))
            (root/".process/project.json").write_text(json.dumps(config))
            gh = root/"gh"
            gh.write_text("#!/bin/sh\ncase \"$1 $2\" in\n'project view') echo '{\"id\":\"P\"}';;\n"
                "'api graphql') echo '{\"data\":{\"node\":{\"items\":{\"nodes\":[],\"totalCount\":0,"
                "\"pageInfo\":{\"hasNextPage\":false,\"endCursor\":null}}}}}';;\n*) exit 9;; esac\n")
            gh.chmod(0o755)
            cmd = [D/"kit/bin/process-job","queue","--project",root,"--job","train-build"]
            env = dict(os.environ,PATH=str(root)+os.pathsep+os.environ["PATH"])
            reply = json.loads(subprocess.check_output(cmd,text=True,env=env))
            self.assertEqual(reply,dict(project="P",status="Ready",scanned=0,items=[],candidates=[],excluded=[]))
    def test_project_slots_and_no_dispatch_from_observation(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);subprocess.run(["git","init","-q",d],check=True)
            p=root/".process/project";p.mkdir(parents=True)
            (p.parent/"project.json").write_text('{"repository":{"slug":"o/r","defaultBranch":"main"}}')
            shutil.copyfile(D/"integration/multipli/.process/project/schedules.json",p/"schedules.json")
            cmd=[D/"kit/bin/process-job","due","--project",root,"--at","2026-12-02T01:30:00-05:00"]
            off=subprocess.run(cmd,capture_output=True,text=True)
            self.assertEqual(json.loads(off.stdout),[])
            on=subprocess.run(cmd+["--train-enabled"],capture_output=True,text=True)
            self.assertEqual(json.loads(on.stdout),[{"job":"train-promotion","slot":"o/r/train-promotion/2026-12-02T06:30:00+00:00"}])
            recovered = subprocess.run(cmd+["--train-enabled","--since","2026-12-01T22:17:01-05:00"],
                                       capture_output=True,text=True,check=True)
            self.assertEqual(json.loads(recovered.stdout), [
                {"job":"completed-work-review","slot":"o/r/completed-work-review/2026-12-02T06:00:00+00:00"},
                {"job":"train-build","slot":"o/r/train-build/2026-12-02T06:17:00+00:00"},
                {"job":"train-promotion","slot":"o/r/train-promotion/2026-12-02T06:30:00+00:00"}])
            self.assertNotEqual(subprocess.run(cmd+["--other"],capture_output=True).returncode,0)
