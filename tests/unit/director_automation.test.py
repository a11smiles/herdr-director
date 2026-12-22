"""Run the installed automation helper with local and remote checkouts in its registry."""
import json
import hashlib
import os
from pathlib import Path
import subprocess
import runpy
import tempfile
import unittest
from unittest.mock import Mock, patch


PROGRAM = Path(__file__).resolve().parents[2] / "director/bin/director-automation"


class ManagedRegistrationTests(unittest.TestCase):
    def test_stopped_director_refuses_manual_automation_before_launch(self):
        run_now = runpy.run_path(str(PROGRAM))["run_now"]
        job = dict(id="nightly", repo="owner/project", active=True)
        launch = Mock()
        with patch.dict(run_now.__globals__, automations=lambda: [job],
                        director_window=lambda repo: None, start=launch):
            with self.assertRaisesRegex(SystemExit, "project Director is stopped"):
                run_now(job["id"])
        launch.assert_not_called()

    def test_unattended_model_and_effort_are_passed_to_the_selected_harness(self):
        model_args = runpy.run_path(str(PROGRAM))["model_args"]
        settings = {"model": "chosen-model", "reasoning": "high"}
        expected = {
            "claude": ["--model", "chosen-model", "--effort", "high"],
            "copilot": ["--model", "chosen-model", "--reasoning-effort", "high"],
            "codex": ["-m", "chosen-model", "-c", 'model_reasoning_effort="high"'],
        }
        for harness, flags in expected.items():
            with self.subTest(harness=harness):
                self.assertEqual(model_args(harness, settings), flags)

    def test_scheduler_only_records_receipts_for_its_own_project_and_job(self):
        helper = runpy.run_path(str(PROGRAM))
        dispatch = helper["process_tick"]
        repo, job = "owner/one", "train-promotion"
        config = dict(repo=repo, processJob=job, id=helper["process_job_id"](repo,job))
        for slot in ("owner/two/train-promotion/today", "owner/one/train-build/today"):
            row = dict(job=job, slot=slot, state="complete")
            with self.subTest(slot=slot), patch.dict(dispatch.__globals__, process_clone=lambda *_: "/project",
                    sh=lambda *_, **kw: (0,json.dumps([row]),"")):
                with self.assertRaisesRegex(ValueError, "scheduled broker receipt"):
                    dispatch(config, 100)

    def test_malformed_receipt_is_a_recoverable_scheduler_error(self):
        helper = runpy.run_path(str(PROGRAM))
        dispatch = helper["process_tick"]
        repo, job = "owner/one", "progress"
        config = dict(repo=repo, processJob=job, id=helper["process_job_id"](repo,job))
        for row in (None, dict(job=job), dict(job=job,slot=repo+"/progress/due",state="complete")):
            with self.subTest(row=row), patch.dict(dispatch.__globals__, process_clone=lambda *_: "/project",
                    sh=lambda *_, **kw: (0,json.dumps([row]),"")):
                with self.assertRaisesRegex(ValueError, "scheduled broker receipt"):
                    dispatch(config, 100)

    def test_manual_train_request_asks_the_process_for_one_manual_slot_and_never_runs_the_placeholder(self):
        run_now = runpy.run_path(str(PROGRAM))["run_now"]
        job = dict(id="process-train", repo="owner/project", processJob="train-promotion", active=True, script="exit 3")
        row = dict(job="train-promotion", slot="owner/project/train-promotion/x", state="complete", summary="merged",
                   manual=True, started=True)
        now, since, recorded = Mock(return_value=[row]), Mock(), Mock()
        with patch.dict(run_now.__globals__, automations=lambda: [job],
                        director_window=lambda repo: {"sinceMs":90000}, process_now=now, process_tick=since,
                        follow_slots=Mock(), load_runs=lambda aid: [], save_runs=recorded,
                        start=Mock(side_effect=AssertionError("started a terminal")),
                        sh=Mock(side_effect=AssertionError("ran a script"))), patch("builtins.print") as output:
            run_now(job["id"])
        now.assert_called_once_with(job)
        since.assert_not_called()
        self.assertEqual(json.loads(output.call_args.args[0])["state"], "done")
        self.assertEqual(recorded.call_args.args[1][0]["screen"], "Run now: merged\nowner/project/train-promotion/x")

    def test_manual_train_request_honors_a_paused_schedule(self):
        run_now = runpy.run_path(str(PROGRAM))["run_now"]
        job = dict(id="process-train", repo="owner/project", processJob="train-promotion", active=False)
        tick = Mock()
        with patch.dict(run_now.__globals__, automations=lambda: [job],
                        director_window=lambda repo: {"sinceMs":90000}, process_tick=tick):
            with self.assertRaisesRegex(SystemExit, "managed delivery is paused"):
                run_now(job["id"])
        tick.assert_not_called()

    def test_scheduler_accepts_the_verified_director_on_the_selected_machine(self):
        window = runpy.run_path(str(PROGRAM))["director_window"]
        for terminal in ("t8", "mac-mini-1/t8"):
            expected = {"terminal":terminal,"sinceMs":1500}
            command = Mock(return_value=(0,json.dumps(expected),""))
            with self.subTest(terminal=terminal), patch.dict(window.__globals__,process_clone=lambda _: "/project",sh=command):
                self.assertEqual(window("example/glory"),expected)
                self.assertEqual(command.call_args.args[0][-3:],["automation-status","--project","/project"])

    def test_stopped_project_has_no_automation_window(self):
        window = runpy.run_path(str(PROGRAM))["director_window"]
        with patch.dict(window.__globals__,process_clone=lambda _: "/project",sh=lambda _: (0,"null","")):
            self.assertIsNone(window("example/glory"))

    def test_issue_space_and_each_agents_tab_receive_their_own_names(self):
        name_tabs=runpy.run_path(str(PROGRAM))["name_issue_tabs"]
        project="org/glory"
        space="issue-"+hashlib.sha256(project.encode()).hexdigest()[:32]+"-413"
        roles=["developer","qa-analyst"]
        tabs=[{"id":f"agent-{role}-413-"+str(i)*64,"name":str(i)} for i,role in enumerate(roles)]
        window={"spaces":[dict(id=space,name="glory",tabs=tabs)]}
        commands=[]
        def desktop(argv, **kwargs):
            if argv[1]=="ls":
                return 0,json.dumps(window),""
            commands.append(argv)
            return 0,"",""
        with patch.dict(name_tabs.__globals__,which=lambda _: "herdr-app",sh=desktop):
            name_tabs({project:{"terminal":"t1"}})
        self.assertEqual(name_tabs.__globals__["SESSION_TITLE_OWNER"],"process")
        self.assertEqual(commands,[["herdr-app","do","space.rename","--id",space,"--name","[#413]"],
                                  *[["herdr-app","do","tab.rename","--id",tab["id"],"--name",role+"-413"]
                                    for role,tab in zip(roles,tabs)]])

    def test_tab_naming_leaves_a_stopped_project_and_another_issues_tab_alone(self):
        name_tabs = runpy.run_path(str(PROGRAM))["name_issue_tabs"]
        active, stopped = "org/glory", "org/multipli"
        def space(repo):
            prefix = hashlib.sha256(repo.encode()).hexdigest()[:32]
            # The process wrote this title: the helper never renames a session that already carries its issue.
            return {"id": f"issue-{prefix}-413", "name": "[#413] Send team ids",
                    "tabs": [{"id": "agent-developer-414-" + "a"*64, "name": "personal"}]}
        own, other = space(active), space(stopped)
        other["name"] = "owner-selected"
        desktop = Mock(return_value=(0, json.dumps({"spaces": [own, other]}), ""))
        with patch.dict(name_tabs.__globals__, which=lambda _: "herdr-app", sh=desktop):
            name_tabs({active: {"terminal": "t1"}, stopped: None})
        desktop.assert_called_once_with(["herdr-app", "ls"], timeout=5)

    def test_without_an_active_director_tab_naming_never_contacts_the_desktop(self):
        name_tabs = runpy.run_path(str(PROGRAM))["name_issue_tabs"]
        desktop = Mock()
        with patch.dict(name_tabs.__globals__, which=lambda _: "herdr-app", sh=desktop):
            name_tabs({"org/glory": None})
        desktop.assert_not_called()

    def test_stopped_project_cancels_only_its_recorded_legacy_terminal(self):
        archive=runpy.run_path(str(PROGRAM))["archive_one"]
        job=dict(id="run-1",repo="owner/project",address="t9",state="live",started=1)
        info=dict(address="t9",state="live",labels={"director.automation":"a1","director.run":"run-1"})
        hc=Mock(return_value=(0,json.dumps(info),""))
        with patch.dict(archive.__globals__,hc=hc):
            archive("a1",[job],{"owner/other":None})
            hc.assert_called_once_with("get","t9","--json")
            hc.reset_mock()
            archive("a1",[job],{"owner/project":None})
            hc.assert_called_with("kill","t9")
            hc.reset_mock()
            info["labels"]["director.run"]="another-run"
            hc.return_value=(0,json.dumps(info),"")
            archive("a1",[job],{"owner/project":None})
            hc.assert_called_once_with("get","t9","--json")

    def test_once_schedule_and_cron_skip_time_before_the_director_started(self):
        due=runpy.run_path(str(PROGRAM))["due"]
        now=1800000000000
        for schedule in ({"once":now-60000},{"cron":"* * * * *"}):
            a=dict(id="my-job",directorSince=now-1,schedule=schedule)
            with self.subTest(schedule=schedule),patch.dict(due.__globals__,now_ms=lambda:now-1):
                self.assertFalse(due(a,{}))
        with patch.dict(due.__globals__,now_ms=lambda:now):
            self.assertTrue(due(a,{}))

    def test_finished_script_keeps_its_exit_status_and_last_screen_before_removing_its_terminal(self):
        archive = runpy.run_path(str(PROGRAM))["archive_finished_run"]
        row = dict(id="run", address="t8", state="live", kind="script")
        info = dict(address="t8", state="finished", exit_code=1, finished_ms=55,
                    labels={"director.automation":"job","director.run":"run"})
        screen = "\n".join(str(i) for i in range(305))
        hc = Mock(side_effect=[(0,screen,""), (0,"","")])
        with patch.dict(archive.__globals__, hc=hc):
            archive(row,info)
        self.assertEqual((row["state"],row["exit"],row["ended"]), ("failed",1,55))
        self.assertEqual(row["screen"].splitlines(),screen.splitlines()[-300:])
        self.assertEqual([entry.args for entry in hc.call_args_list],
                         [("read","t8"),("rm","t8")])

    def test_a_missing_terminal_preserves_the_run_checkout_for_recovery(self):
        archive = runpy.run_path(str(PROGRAM))["archive_one"]
        row = dict(id="run",address="t8",state="live",worktree="/private/checkout")
        error = {"error":{"kind":"not_found","message":'no terminal "t8"'}}
        hc = Mock(return_value=(3,"",json.dumps(error)))
        with patch.dict(archive.__globals__,hc=hc,sh=Mock(side_effect=AssertionError("unexpected git cleanup"))):
            self.assertTrue(archive("job",[row]))
        self.assertEqual((row["state"],row["kept"],row["exit"]), ("failed",True,None))
        hc.assert_called_once_with("get","t8","--json")

    def test_tick_displays_the_progress_report_without_repeating_the_slot(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            profile = home / "app/director"
            project = home / "checkout/.process"
            client = home / ".process/bin/process"
            for folder in (profile,project,client.parent):
                folder.mkdir(parents=True)
            slug = "sample/progress"
            identity = "process-"+hashlib.sha256((slug+"/progress").encode()).hexdigest()[:24]
            (profile/"config.json").write_text(json.dumps({"repos":[{"repo":slug,"machines":{
                "":{"clone":str(project.parent)}}}]}))
            (project/"project.json").write_text(json.dumps({"repository":{"slug":slug}}))
            (profile/"automations.json").write_text(json.dumps({"items":[{
                "id":identity,"repo":slug,"processJob":"progress","active":True}]}))
            record = {"job":"progress","state":"complete","slot":slug+"/progress/stable",
                      "report":{"tracker":{"notReady":[8]},"work":[{"acknowledgedSeconds":90}]}}
            client.write_text("#!/bin/sh\nif [ \"$1\" = automation-status ]; then cat \"$HOME/window\"; exit; fi\n"
                              "[ \"$1\" = job-tick ] && [ \"$5\" = progress ] || exit 2\n"
                              + "cat <<'JSON'\n" + json.dumps([record]) + "\nJSON\n")
            client.chmod(0o700)
            env = dict(HOME=str(home),PATH=os.defpath,HERDR_APP_HOME=str(profile.parent))
            (home/"window").write_text("null")
            subprocess.run([PROGRAM,"tick"],env=env,check=True,capture_output=True)
            self.assertFalse((profile/"automations/runs"/(identity+".json")).exists())
            denied=subprocess.run([PROGRAM,"run",identity],env=env,capture_output=True,text=True)
            self.assertNotEqual(denied.returncode,0)
            self.assertIn("Director is stopped",denied.stderr)
            (home/"window").write_text(json.dumps({"terminal":"t1","sinceMs":1}))
            for _ in range(2):
                tick = subprocess.run([PROGRAM,"tick"],env=env,capture_output=True,text=True,timeout=10)
                self.assertEqual(tick.returncode,0,tick.stderr)
            runs = json.loads((profile/"automations/runs"/(identity+".json")).read_bytes())["runs"]
            self.assertEqual([row["processReceipt"] for row in runs],[record["slot"]])
            self.assertEqual(json.loads(runs[0]["screen"].split("\n",1)[1]),record["report"])
            client.write_text(client.read_text().split("cat <<'JSON'")[0]+"echo 'invalid project configuration' >&2; exit 1\n")
            self.assertNotEqual(subprocess.run([PROGRAM,"tick"],env=env,capture_output=True).returncode,0)
            client.write_text(client.read_text().split("echo 'invalid project configuration'")[0]+"echo '[]'\n")
            for _ in range(2):
                subprocess.run([PROGRAM,"tick"],env=env,capture_output=True,check=True)
            history=json.loads((profile/"automations/runs"/(identity+".json")).read_bytes())["runs"]
            self.assertEqual(len(history),2)
            self.assertEqual(history[0]["state"],"failed")
            self.assertGreaterEqual(history[0]["schedulerRecovered"],history[0]["started"])

    def test_registration_uses_only_the_selected_machines_checkout(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            profile = home / "app/director"
            profile.mkdir(parents=True)
            slug = "sample/managed"
            repo = home / "a checkout"
            installed = home / ".process"
            (installed / "runtime").mkdir(parents=True)
            source = PROGRAM.parents[2] / ".process"
            for name in ("config.json", "runtime/settings.py", "runtime/schedule_overrides.py"):
                (installed / name).write_bytes((source / name).read_bytes())
            project = repo / ".process"
            (project / "project").mkdir(parents=True)
            jobs = {"completed-work-review":{"minutes":[0]}, "train-build":{"minutes":[15]},
                    "train-promotion":{"minutes":[30],"hours":[1,13]}}
            (project / "project/schedules.json").write_text(json.dumps({"jobs":jobs}))
            binding = project / "project.json"
            binding.write_text(json.dumps({"repository":{"slug":slug}}))
            registry = profile / "automations.json"
            unrelated = {"id":"unmanaged","name":"Keep my job","active":True}
            registry.write_text(json.dumps({"items":[unrelated]}))
            machines = {"remote":{"clone":str(repo)}}
            env = dict(HOME=str(home), PATH=os.defpath, HERDR_APP_HOME=str(profile.parent))

            def register():
                (profile / "config.json").write_text(json.dumps({"repos":[{"repo":slug,"machines":machines}]}))
                return subprocess.run([PROGRAM,"register-process",slug],env=env,text=True,capture_output=True,timeout=10)

            def items():
                return json.loads(registry.read_bytes())["items"]

            remote = register()
            self.assertNotEqual(remote.returncode,0)
            self.assertIn("no registered local checkout",remote.stderr)
            self.assertEqual(items(),[unrelated])
            machines[""] = {"clone":str(repo)}
            binding.write_text(json.dumps({"repository":{"slug":"other/project"}}))
            wrong = register()
            self.assertNotEqual(wrong.returncode,0)
            self.assertIn("belongs to another project",wrong.stderr)
            self.assertEqual(items(),[unrelated])
            binding.write_text(json.dumps({"repository":{"slug":slug},
                                           "baselineCompare":{"qaMatrix":".process/scripts/qa-matrix.sh","bugLabel":"bug"},
                                           "review":{"queue":{"needsReviewStatus":"Triage","notReadyStatus":"Not Ready"}}}))
            first = register()
            self.assertEqual(first.returncode,0,first.stderr)
            registered = items()
            self.assertEqual(registered[0],unrelated)
            expected = {*jobs, "question-sweep", "progress", "stall-watchdog", "review-repair", "coaching"}
            self.assertEqual({entry["processJob"] for entry in registered[1:]}, expected)
            self.assertTrue(all(entry["active"] for entry in registered[1:]))
            self.assertEqual(json.loads(binding.read_bytes())["schedules"], {"jobs":{"train-build":{"minutes":[15]}}})
            self.assertEqual(json.loads(binding.read_bytes())["review"], {"queue":{"needsReviewStatus":"Triage"}})
            self.assertEqual(json.loads(binding.read_bytes())["baselineCompare"], {})
            self.assertFalse((project/"project/schedules.json").exists())
            self.assertEqual(next(e["schedule"]["cron"] for e in registered[1:] if e["processJob"]=="train-build"),"15 * * * *")
            second = register()
            self.assertEqual(second.returncode,0,second.stderr)
            self.assertEqual(items(),registered)
            settings = json.loads((repo/".claude/settings.local.json").read_text())
            hooks = settings["hooks"]["UserPromptSubmit"]
            self.assertEqual(len(hooks),1)
            self.assertIn("director-start",hooks[0]["hooks"][0]["command"])


if __name__ == "__main__":
    unittest.main()
