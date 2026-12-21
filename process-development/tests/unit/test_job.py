import io
from contextlib import redirect_stderr
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime
from unittest.mock import Mock, patch
from kit.runtime.job_cli import collect_due, ScheduledJournal
from kit.runtime.dispatch import Refused
from test_effects import MemoryStore
D=Path(__file__).resolve().parents[2]


class JobEntryTests(unittest.TestCase):
    def test_progress_queries_the_current_iteration_before_reading_review_and_open_issues(self):
        from kit.runtime.job_cli import progress_inventory
        binding = {"slug":"org/project"}
        issues = [{"number":12,"title":"Item","author":{"login":"developer"},"createdAt":"2026-12-01"},
                  {"number":13,"title":"Older item","author":None,"createdAt":"2026-12-01"}]
        with patch("kit.runtime.iteration.selected_iteration",return_value="MVP1"), \
             patch("kit.runtime.job_cli.selection_queue",autospec=True,
                   return_value={"issues":[{"status":"Not Ready","issue":7},{"status":"Planned","issue":9}]}) as selected, \
             patch("kit.runtime.job_cli.status_queue",return_value={"items":[{"issue":10}]}) as status, \
             patch("kit.runtime.job_cli.query",return_value=issues) as recent:
            report = progress_inventory(binding)
        self.assertEqual(report["notReady"],[7])
        self.assertEqual(report["needsReview"],[10])
        self.assertEqual(report["recentOpen"],[dict(issue=12,title="Item",author="developer",createdAt="2026-12-01"),
                                               dict(issue=13,title="Older item",author=None,createdAt="2026-12-01")])
        selected.assert_called_once_with(binding,datetime.now().date(),selected="MVP1")
        status.assert_called_once_with(binding,"Needs Review")
        self.assertIn("org/project",recent.call_args.args[0])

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
            cfg=dict(project="r/p",machine="m",worktree=tmp,trainEnabled=False,witness=str(Path(tmp)/"head"))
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

    def test_inventory_skips_stopped_window_then_executes_only_newly_due_jobs(self):
        store=MemoryStore()
        store.state["owner"]=dict(machine="m",terminal="t1")
        cfg=dict(project="r",machine="m",worktree="/fixture",trainEnabled=True)
        when=datetime.fromisoformat("2026-12-07T19:20:00+00:00")
        previous=when.replace(hour=18)
        new_start=int(when.replace(minute=18).timestamp()*1000)
        observe=Mock(return_value=dict(terminal="t1",sinceMs=new_start))
        read=Mock(return_value=dict(scanned=0,items=[],candidates=[],excluded=[]))
        policy=dict(timezone="UTC",jobs={"train-build":dict(group="train",minutes=[17,21])})
        binding=dict(slug="r",project=dict(train=dict(readyStatus="Ready")))
        with patch("kit.runtime.job_cli.project_binding",return_value=binding),patch("kit.runtime.job_cli.schedules",return_value=policy), \
                patch("kit.runtime.job_cli.close_emptied_draft_train"):
            self.assertEqual(collect_due(cfg,store,when,read,since=previous,director_window=observe),[])
            observe.return_value=None
            self.assertEqual(collect_due(cfg,store,when.replace(minute=21),read,since=previous,director_window=observe),[])
            read.assert_not_called()
            observe.return_value=dict(terminal="t1",sinceMs=new_start)
            rows=collect_due(cfg,store,when.replace(minute=21),read,since=previous,director_window=observe)
            self.assertEqual([r["slot"] for r in rows],["r/train-build/2026-12-07T19:21:00+00:00"])
        with self.assertRaisesRegex(Refused,"stopped"):
            ScheduledJournal(store,lambda state:False).append(store.tip,store.state)
        # a job that raises never stops the jobs after it, and the tick still fails
        when=datetime.fromisoformat("2026-12-07T19:17:00+00:00")
        policy=dict(timezone="UTC",jobs={"train-build":dict(group="train",minutes=[17]),
                                         "completed-work-review":dict(group="train",minutes=[17])})
        window=Mock(return_value=dict(terminal="t1",sinceMs=int(when.replace(minute=0).timestamp()*1000)))
        ran=[]
        def collect(cfg,store,state,binding,job,slot,now,**options):
            ran.append(job)
            if job=="completed-work-review":
                raise AttributeError("get")
            return dict(job=job,slot=slot)
        with patch("kit.runtime.job_cli.project_binding",return_value=dict(slug="r")),patch("kit.runtime.job_cli.schedules",return_value=policy), \
                patch("kit.runtime.job_cli.collect_job",collect),redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(AttributeError):
                collect_due(cfg,store,when,Mock(),since=when.replace(minute=0),director_window=window)
        self.assertEqual(sorted(ran),["completed-work-review","train-build"])
        self.assertIn("Scheduled completed-work-review pending",err.getvalue())

    def test_a_due_train_build_with_nothing_to_carry_closes_the_draft_it_owns(self):
        store=MemoryStore()
        store.state["owner"]=dict(machine="m",terminal="t1")
        cfg=dict(project="r",machine="m",worktree="/fixture",trainEnabled=True)
        when=datetime.fromisoformat("2026-12-07T19:20:00+00:00")
        from kit.runtime import check_budget
        left=[]
        def answer(*a,**k):
            left.append(check_budget.remaining())
            return dict(scanned=2,items=[dict(issue=1),dict(issue=2)],candidates=[],excluded=[])
        read=Mock(side_effect=answer)
        policy=dict(timezone="UTC",jobs={"train-build":dict(group="train",minutes=[17])})
        binding=dict(slug="r",project=dict(train=dict(readyStatus="Ready")))
        observe=Mock(return_value=dict(terminal="t1",sinceMs=0))
        with patch("kit.runtime.job_cli.project_binding",return_value=binding),patch("kit.runtime.job_cli.schedules",return_value=policy), \
                patch("kit.runtime.job_cli.close_emptied_draft_train") as close:
            rows=collect_due(cfg,store,when,read,since=when.replace(hour=18),director_window=observe)
        self.assertEqual([(r["result"],r["state"]) for r in rows],[("empty-train","complete")])
        # the check timed itself while it read, and no budget outlives it
        self.assertTrue(0 < left[0] <= 300 and check_budget.remaining() is None)
        close.assert_called_once_with(binding,"r/train-build/2026-12-07T19:17:00+00:00")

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
            shutil.copyfile(D/"tests/fixtures/sample-project/.process/project/schedules.json",p/"schedules.json")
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
