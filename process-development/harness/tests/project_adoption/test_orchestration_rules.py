"""Follow both published orchestration skills into the project rules and run the documented SQL lease."""
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

from release_snapshot import staged_project
from test_matrix_tools import BASELINE, DEVELOPMENT


class OrchestrationRuleTests(unittest.TestCase):
    def test_project_heavy_and_completion_procedures_resolve_their_audited_routes(self):
        source = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        callers = {".process/project/heavy-runs.md", ".process/project/complete-checks.md"}
        with staged_project(DEVELOPMENT,source,BASELINE) as project:
            with (DEVELOPMENT/"register/callers.tsv").open() as stream:
                routes = [r for r in csv.DictReader(stream,delimiter="\t") if r["caller"] in callers]
            for row in routes:
                doc = project/row["caller"]
                target = project/row["target"]
                with self.subTest(document=doc.name,target=row["target"]):
                    text = doc.read_text()
                    aliases = (row["target"],os.path.relpath(target,doc.parent))
                    self.assertTrue(any(alias in text for alias in aliases),aliases)
                    self.assertTrue(target.is_file(),target)
                    self.assertTrue(target.resolve().is_relative_to(project))
            config = json.loads((project/".process/project.json").read_bytes())
            heavy = (project/".process/project/heavy-runs.md").read_text()
            self.assertIn(config["heavyRuns"]["wrapper"]+" bash .process/project/test-stream.sh task",heavy)
            complete = (project/".process/project/complete-checks.md").read_text()
            self.assertIn(config["scripts"]["openPr"],complete)
            self.assertIn("`delivery-review` stage target",complete)
            self.assertIn("delivery-review",config["stageTargets"])
            schedule = (project/".claude/scheduled-jobs.md").read_text()
            self.assertIn("| Completed-work review | Every hour at :00 |",schedule)

    def test_pinned_preflight_tools_run_only_their_fixture_commands(self):
        source = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        native = ("DockerTests.test_daemon_down_fails", "HomebrewJscpdTests.test_other_jscpd_fails",
                  "RealGitTests.test_unusable_xcrun_fails", "CertificateTests.test_failing_test_fails",
                  "StackTopFailureTests.test_gh_failures", "MainTests.test_main_line_outcomes",
                  "CommandTimeoutTests.test_hung_command_fails")
        directory = Path(".claude/scripts/tests")
        with staged_project(DEVELOPMENT,source,BASELINE) as project, tempfile.TemporaryDirectory() as tmp:
            env = dict(PATH=os.defpath,HOME=tmp,GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL=os.devnull)
            for name in ("brew","docker","dotnet","gh","git","hang","jscpd","pnpm","xcrun"):
                path = directory/"fake-tools"/name
                blob = subprocess.check_output(["git","-C",source,"show",BASELINE+":"+str(path)])
                self.assertEqual((project/path).read_bytes(),blob)
                self.assertTrue(os.access(project/path,os.X_OK))
            runner = project/directory/"run_preflight.py"
            result = subprocess.run([sys.executable,"-IB",runner,project/".claude/scripts/preflight.sh",*native],cwd=project,env=env,
                                    capture_output=True,text=True,timeout=120)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn(f"Ran {len(native)} tests",result.stderr)
            log = Path(tmp)/"tool-log"
            for name,args,status in (("pnpm",["lint"],0),("pnpm",["publish"],3),("jscpd",["--version"],3)):
                run = subprocess.run([project/directory/"fake-tools"/name,*args],cwd=tmp,
                                     env=dict(env,FAKE_TOOLS_LOG=str(log)),capture_output=True)
                self.assertEqual(run.returncode,status,run.stderr)
            self.assertEqual(log.read_text().splitlines(),["pnpm lint in "+str(Path(tmp).resolve()),
                             "pnpm publish in "+str(Path(tmp).resolve()),"jscpd --version"])

    def test_rate_limit_wakeup_preserves_the_capture_and_waits_on_its_assigned_worker(self):
        from datetime import datetime, timezone
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout,tempfile.TemporaryDirectory() as home:
            root = Path(home)
            captured = root/"captured stderr"
            log = root/"worker.json"
            worker = root/"process-worker"
            worker.write_text("#!"+sys.executable+"\nimport json,os,sys\nfrom pathlib import Path\n"
                              "Path(os.environ['LOG']).write_text(json.dumps([sys.argv[1],json.loads(Path(sys.argv[2]).read_bytes())]))\n"
                              "raise SystemExit(int(os.environ.get('RESULT','0')))\n")
            worker.chmod(0o700)
            env = dict(PATH=os.defpath,HOME=home,PROCESS_WORKER_GRANT=home,LOG=str(log),TZ="UTC")
            for name in ("rate-limit-wakeup.sh","rate_limit_wakeup.py"):
                contract = json.loads((DEVELOPMENT/"tests/contracts"/("overlay__.claude__scripts__"+name+".json")).read_bytes())
                entry = checkout/contract["entry"]
                cmd = [sys.executable,"-IB",entry] if name.endswith(".py") else [entry]
                def run(*args,**extra):
                    return subprocess.run(cmd+list(args)+[captured],env=dict(env,**extra),cwd=checkout,
                                          capture_output=True,text=True,timeout=10)
                captured.write_text("gh-gate: GitHub graphql refused until 00:29:59 UTC; retry then.\n")
                saved = datetime(2025,1,5,0,27,tzinfo=timezone.utc).timestamp()
                os.utime(captured,(saved,saved))
                observation = run(contract["observation"])
                self.assertEqual(observation.returncode,0,observation.stderr)
                self.assertEqual(len(observation.stdout.splitlines()),1)
                self.assertFalse(log.exists())
                result = run()
                self.assertEqual(result.returncode,0,result.stderr)
                deadline = int(datetime(2025,1,5,0,31,tzinfo=timezone.utc).timestamp())
                self.assertEqual(json.loads(log.read_bytes()),[contract["workerOperation"],dict(bucket="graphql",wakeAt=deadline)])
                self.assertEqual(run(RESULT="3").returncode,1)
                log.unlink()
                captured.write_text("tracker unavailable\n")
                recovered = run("--bucket","rest")
                self.assertEqual(recovered.returncode,contract["missingTimeStatus"])
                self.assertIn("gh api user",recovered.stdout)
                self.assertEqual(run("--bucket","invalid").returncode,contract["invalidBucketStatus"])
                self.assertFalse(log.exists())
            runner = checkout/".claude/scripts/tests/run_rate_limit_wakeup.py"
            suite = subprocess.run([sys.executable,"-IB",runner],cwd=checkout,env=env,
                                   capture_output=True,text=True,timeout=90)
            self.assertEqual(suite.returncode,0,suite.stderr)
            self.assertRegex(suite.stderr,r"Ran 27 tests in [\d.]+s\s+OK\s*$")

    def test_director_activity_and_log_use_the_checkout_tracker_and_project_event_log(self):
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout,tempfile.TemporaryDirectory() as home:
            fake = Path(home)/"gh"
            fake.write_text("#!/bin/sh\necho 'fixture hold' >&2\nexit 75\n")
            fake.chmod(0o755)
            env = dict(HOME=home,PATH=home+os.pathsep+os.defpath,CLAUDE_PROJECT_DIR=str(checkout))
            for name in ("director-activity.sh","director_activity.py","director-log.sh"):
                case = json.loads((DEVELOPMENT/"tests/contracts"/("overlay__.claude__scripts__"+name+".json")).read_bytes())
                entry = checkout/case["entry"]
                self.assertEqual(entry.read_bytes(),subprocess.check_output(["git","-C",repository,"show",BASELINE+":"+case["entry"]]))
                command = [sys.executable,"-IB",entry] if name.endswith(".py") else [entry]
                if "event" in case:
                    missing = subprocess.run(command+[case["event"]],cwd=checkout,env=env,capture_output=True,text=True)
                    self.assertEqual(missing.returncode,3,missing.stderr)
                    self.assertIn("can't append to the event log",missing.stderr)
                    (checkout/".plans").mkdir()
                    result = subprocess.run(command+[case["event"]],cwd=checkout,env=env,capture_output=True,text=True)
                    self.assertEqual(result.returncode,0,result.stderr)
                    self.assertIn(case["event"],(checkout/".plans/state-events.log").read_text().splitlines()[-1])
                else:
                    result = subprocess.run(command,cwd=checkout,env=env,capture_output=True,text=True)
                    self.assertEqual(result.returncode,case["trackerStatus"],result.stderr)
                    self.assertIn(case["diagnostic"],result.stderr)
                self.assertEqual((case["nativeSuite"],case["nativeCases"]),("run_director_activity.py",18))
            runner = checkout/".claude/scripts/tests/run_director_activity.py"
            result = subprocess.run([sys.executable,"-IB",runner],cwd=checkout,env=env,
                                    capture_output=True,text=True,timeout=240)
            self.assertEqual(result.returncode,0,result.stderr[-2500:])
            self.assertRegex(result.stderr,r"Ran 18 tests in [\d.]+s\s+OK\s*$")

    def test_train_instructions_match_project_promotion_slots_builds_and_generated_index(self):
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout:
            policy = ".process/project/train.md"
            instructions = (checkout/policy).read_bytes()
            self.assertEqual(instructions,subprocess.check_output(["git","-C",repository,"show",BASELINE+":"+policy]))
            body = instructions.decode()
            train = json.loads((checkout/".process/project.json").read_bytes())["train"]
            schedule = json.loads((checkout/".process/project/schedules.json").read_bytes())
            promotion = schedule["jobs"]["train-promotion"]
            slots = [f"{hour:02}:{minute:02}" for hour in promotion["hours"] for minute in promotion["minutes"]]
            self.assertEqual(slots,train["promotions"])
            self.assertEqual(train["timeZone"],schedule["timezone"])
            for slot in slots:
                self.assertIn(slot,body)
            for command in train["buildCommands"]:
                self.assertIn("`"+" ".join(command)+"`",body)
            for generated in train["generatedFiles"]:
                if "command" in generated:
                    self.assertIn(generated["path"],body)
                    self.assertIn(" ".join(generated["command"]),body)
            for script in (".claude/scripts/delivery-check.sh",".claude/scripts/new-issue.sh",train["exemptionVerifier"]):
                self.assertIn(script,body)
                self.assertTrue((checkout/script).is_file(),script)

    def test_exported_exemption_commands_preserve_original_inputs_and_refusal_channels(self):
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout,tempfile.TemporaryDirectory() as home:
            policy = (checkout/".process/project/delivery-exemptions.md").read_text()
            project = json.loads((checkout/".process/project.json").read_bytes())
            self.assertIn(project["productOwnerLogin"],policy)
            for name in (".process/project.json",".claude/scripts/delivery_check.py",".claude/scripts/exemption-wiki-check.sh",
                         ".claude/skills/record-exemption/SKILL.md"):
                self.assertIn(name,policy)
                self.assertTrue((checkout/name).is_file(),name)
            for stem in ("delivery-check","record-exemption","exemption-wiki-check"):
                for name in (stem+".sh",stem.replace("-","_")+".py"):
                    with self.subTest(name=name):
                        data = DEVELOPMENT/"tests/contracts"/("overlay__.claude__scripts__"+name+".json")
                        contract = json.loads(data.read_bytes())
                        entry = contract["entry"]
                        self.assertEqual(entry,".claude/scripts/"+name)
                        source = (DEVELOPMENT/"integration/multipli"/entry).read_bytes()
                        self.assertEqual(source,subprocess.check_output(["git","-C",repository,"show",BASELINE+":"+entry]))
                        target = checkout/entry
                        self.assertEqual(target.read_bytes(),source)
                        cmd = [target] if name.endswith(".sh") else [sys.executable,"-IB",target]
                        result = subprocess.run([*cmd,*contract["argv"]],cwd=checkout,
                                                env=dict(HOME=home,PATH=os.defpath),capture_output=True,text=True,timeout=20)
                        self.assertEqual(result.returncode,contract["status"])
                        self.assertTrue(getattr(result,contract["channel"]).startswith(contract["usage"]))
                        other = result.stderr if contract["channel"]=="stdout" else result.stdout
                        self.assertEqual(other,"")

    def test_archived_exemption_replays_use_original_inputs_and_refuse_the_unapproved_commit(self):
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout,tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            env = dict(os.environ,HOME=tmp,GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM="1")
            subprocess.run(["git","clone","--shared","--no-checkout","-q",repository,home/"history"],env=env,check=True)
            shutil.move(home/"history/.git",checkout/".git")
            subprocess.run(["git","update-ref","--no-deref","HEAD",BASELINE],cwd=checkout,env=env,check=True)
            subprocess.run(["git","add","."],cwd=checkout,env=env,check=True,capture_output=True)
            folder = ".claude/scripts/tests/"
            for name in ("pr-2126-archived.json","pr-2126-comment-before.md","pr-2126-comment.md",
                         "pr-2126-comment-recorded.md"):
                path = folder+"fixtures/"+name
                self.assertEqual((checkout/path).read_bytes(),
                                 subprocess.check_output(["git","-C",repository,"show",BASELINE+":"+path]))
            caller = folder+"fixtures/pr-2126-archived.json"
            archived = (checkout/caller).read_text()
            reviewed = json.loads(archived)["pr"]["headRefOid"]
            guide = (checkout/".process/workflows/historical-archive.md").read_text().split("## PR #2126 exemption replay")[1]
            self.assertIn(caller,guide)
            command = shlex.split(re.search(r"```sh\n([^\n]+)",guide).group(1))
            self.assertEqual(command,["git","show",reviewed+":<path>"])
            recorded = "bb0b67a3a79fe7f5240def8b4b42433fd86bca9f"
            previous = "2ee5580c8981ab6b5cdee26bb2844da7e5656eff"
            for suffix,target,revision in (
                ("-before",".claude/scripts/delivery-check.sh",reviewed),
                ("",".claude/scripts/delivery-check.sh",reviewed),
                ("-recorded",".claude/scripts/record-exemption.sh",recorded),
                ("-recorded",".claude/skills/record-exemption/SKILL.md",recorded),
                ("-recorded",folder+"fixtures/pr-2126-comment.md",previous)):
                comment = (checkout/(folder+"fixtures/pr-2126-comment"+suffix+".md")).read_text()
                self.assertIn(target,comment)
                self.assertIn(revision,guide)
                blob = subprocess.check_output(["git","show",revision+":"+target],cwd=checkout,env=env)
                self.assertTrue(blob)
                if revision==previous:
                    self.assertIn("blob/"+previous+"/"+target,comment)
                    self.assertEqual(blob,(checkout/target).read_bytes())
            with (DEVELOPMENT/"register/callers.tsv").open() as stream:
                for row in csv.DictReader(stream,delimiter="\t"):
                    if row["caller"] == caller:
                        target = row["target"]
                        self.assertIn(target,archived)
                        blob = subprocess.check_output([*command[:-1],command[-1].replace("<path>",target)],cwd=checkout,env=env)
                        observed = subprocess.check_output(["git","-C",repository,"cat-file","blob",reviewed+":"+target])
                        self.assertEqual(blob,observed)
            for name,expected in (("run_pr_2126_replay.py",3),("run_exemption_wiki_check.py",50)):
                with self.subTest(suite=name):
                    result = subprocess.run([sys.executable,"-IB",checkout/folder/name],cwd=checkout,
                                            env=env,capture_output=True,text=True,timeout=300)
                    self.assertEqual(result.returncode,0,result.stderr[-6000:])
                    self.assertRegex(result.stderr,rf"Ran {expected} tests in [\d.]+s\s+OK\s*$")

    def test_registered_exemption_recorder_suite_uses_only_the_authorized_routes(self):
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout,tempfile.TemporaryDirectory() as home:
            env = dict(os.environ,HOME=home,GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM="1")
            subprocess.run(["git","init","-q",checkout],env=env,check=True)
            subprocess.run(["git","add","."],cwd=checkout,env=env,check=True,capture_output=True)
            path = checkout/".claude/scripts/tests/run_record_exemption.py"
            result = subprocess.run([sys.executable,"-IB",path],cwd=checkout,env=env,capture_output=True,
                                    text=True,timeout=1800)
            self.assertEqual(result.returncode,0,result.stderr[-5000:])
            self.assertRegex(result.stderr,r"Ran 122 tests in [\d.]+s\s+OK\s*$")

    def check_project_command_usage(self, checkout, home, stem):
        for name in (stem+".sh", stem.replace("-", "_")+".py"):
            contract = json.loads((DEVELOPMENT/"tests/contracts"/("overlay__.claude__scripts__"+name+".json")).read_bytes())
            target = checkout/contract["entry"]
            command = [sys.executable, "-IB", target] if name.endswith(".py") else [target]
            result = subprocess.run([*command, *contract["argv"]], cwd=checkout, env=dict(HOME=home, PATH=os.defpath),
                                    capture_output=True, text=True)
            self.assertEqual((result.returncode, result.stdout), (contract["status"], ""))
            self.assertIn(contract["usage"], result.stderr)

    def native_project_commands(self, commands, timeout=300):
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT, repository, BASELINE) as checkout, tempfile.TemporaryDirectory() as home:
            for stem, count in commands:
                with self.subTest(command=stem):
                    if stem == "export-tree":
                        subprocess.run(["git", "init", "-q", checkout], check=True)
                    self.check_project_command_usage(checkout, home, stem)
                    runner = checkout/".claude/scripts/tests"/("run_"+stem.replace("-", "_")+".py")
                    result = subprocess.run([sys.executable, "-IB", runner], cwd=checkout,
                                            env=dict(HOME=home, PATH=os.environ["PATH"]),
                                            capture_output=True, text=True, timeout=timeout)
                    self.assertEqual(result.returncode, 0, result.stderr[-5000:])
                    self.assertRegex(result.stderr, rf"Ran {count} tests in [\d.]+s\s+OK\s*$")

    def test_native_iteration_lookup_and_requirement_selection_against_the_disposable_tracker(self):
        self.native_project_commands((("issue-iteration", 11), ("select-requirement", 29)))

    def test_status_report_preserves_queue_sections_and_unchanged_report_state(self):
        self.native_project_commands((("status-report",33),))

    def test_native_resume_check_reads_the_registered_tasks_and_dependency_evidence(self):
        self.native_project_commands((("resume-check",27),))

    def test_native_tree_export_preserves_the_requested_git_contents(self):
        self.native_project_commands((("export-tree", 59),))

    def test_native_preflight_uses_the_project_wrapper_and_disposable_toolchain(self):
        self.native_project_commands((("preflight", 81),), timeout=1500)

    def test_native_iteration_preview_and_plan_status_verify_the_tracker_response(self):
        self.native_project_commands((("iteration-cascade", 20), ("plan-status", 9)))

    def test_project_task_selection_gate_follows_managed_and_standalone_entry_points(self):
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout,tempfile.TemporaryDirectory() as home:
            runner = checkout/".claude/scripts/tests/run_select_next.py"
            self.check_project_command_usage(checkout, home, "select-next")
            result = subprocess.run([sys.executable,"-IB",runner],cwd=checkout,capture_output=True,text=True,
                                    env=dict(os.environ,HOME=home,GIT_CONFIG_GLOBAL=os.devnull,
                                             GIT_CONFIG_NOSYSTEM="1"),timeout=180)
            self.assertEqual(result.returncode,0,result.stderr[-5500:])
            self.assertRegex(result.stderr,r"Ran 44 tests in [\d.]+s\s+OK\s*$")

    def test_both_orchestration_skills_reach_the_original_procedures_in_the_worker_grant(self):
        from kit.runtime.skills import herdr_guidance
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as project,tempfile.TemporaryDirectory() as tmp:
            grant = Path(tmp)/"instructions"
            herdr_guidance(grant,"worker","refinement")
            for adapter in (".claude",".github"):
                name = f"{adapter}/skills/team-orchestration/SKILL.md"
                old = subprocess.check_output(["git","-C",repository,"show",BASELINE+":"+name],text=True)
                required = set(re.findall(r"\.process/((?:roles|definitions|workflows)/[\w-]+\.md)",old))
                self.assertGreaterEqual(len(required),15)
                local = (project/name).read_text()
                entry = re.search(r"\[team orchestration procedure\]\(/run/process-kit/([^ )]+)\)",local).group(1)
                published = (grant/entry).read_text()
                for procedure in (".claude/scripts/state.sh",".claude/scripts/open-pr.sh",
                                  ".claude/scripts/delivery-check.sh",".claude/scripts/timer-plan.sh",
                                  ".process/project/test-stream.sh",".process/project/test-environment"):
                    self.assertIn(procedure,local)
                    if procedure==".process/project/test-stream.sh":
                        self.assertIn("bash "+procedure+" task",local)
                        subprocess.run(["bash","-n",project/procedure],check=True)
                    else:
                        self.assertTrue(os.access(project/procedure,os.X_OK),procedure)
                self.assertIn("(../../../.claude/scheduled-jobs.md)",local)
                schedules=(project/".claude/scheduled-jobs.md").read_text()
                self.assertIn("Architect progress",schedules)
                self.assertIn("records a receipt for its slot",local)
                self.assertIn("(/run/process-kit/roles/director.md)",local)
                self.assertIn("signed journal",(grant/"roles/director.md").read_text())
                self.assertIn("after a context clear",local)
                linked = set(re.findall(r"\]\(/run/process-kit/([^ )]+)\)",published))
                for target in required:
                    with self.subTest(adapter=adapter,target=target):
                        self.assertIn(target,linked)
                        self.assertEqual((grant/target).read_bytes(),(DEVELOPMENT/"kit"/target).read_bytes())

    def test_published_timer_skills_resolve_the_schedule_used_by_process_job(self):
        from datetime import datetime, timedelta, timezone
        from zoneinfo import ZoneInfo
        from kit.runtime.config import project_binding
        from kit.runtime.job_cli import schedules
        from kit.runtime.scheduler import due

        source = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,source,BASELINE) as checkout:
            subprocess.run(["git","init","-q",checkout],check=True)
            binding = project_binding(checkout)
            plan = schedules(binding)
            freeze = (checkout/".process/project/code-freeze.md").read_text()
            self.assertNotIn("codeFreeze", binding["project"])
            self.assertFalse(any("freeze" in job for job in plan["jobs"]))
            self.assertIn("06:00 and 18:00", freeze)
            self.assertIn("one outstanding one-shot", freeze)
            for link in ("schedules.json", "../../.claude/scheduled-jobs.md", "../workflows/code-freeze.md"):
                self.assertIn("("+link+")", freeze)
                self.assertTrue((checkout/".process/project"/link).is_file())
            old = subprocess.check_output(["git", "-C", source, "show", BASELINE+":.process/project/code-freeze.md"], text=True)
            self.assertEqual(old.split("- The product owner,")[1].split("\n\nSource:")[0],
                             freeze.split("- The product owner,")[1].split("\n\nThe original job")[0])
            for adapter in (".claude",".github"):
                guide = (checkout/adapter/"skills/start-timers/SKILL.md").read_text()
                schedule_path = re.search(r"job definitions from `([^`]+)`",guide).group(1)
                self.assertEqual(json.loads((checkout/schedule_path).read_bytes()),plan)
                self.assertIn("/run/process-kit/skills/start-timers/SKILL.md",guide)
                self.assertTrue((DEVELOPMENT/"kit/skills/start-timers/SKILL.md").is_file())
            zone = ZoneInfo("America/New_York")
            start = datetime(2026,12,4,tzinfo=zone)
            train = {"completed-work-review":([0],range(24)), "train-build":([17],range(24)),
                     "train-promotion":([30],[1,13])}
            timers = {"review-repair":([11,41],range(24)), "progress":([17],range(24)),
                      "coaching":([43],[9]), "question-sweep":([53],range(24)),
                      "stall-watchdog":([7,37],range(24))}
            document = checkout/".claude/scheduled-jobs.md"
            guide = document.read_text()
            original = subprocess.check_output(["git","-C",source,"show",BASELINE+":.claude/scheduled-jobs.md"],text=True)
            for target in ("project/code-freeze","roles/architect","roles/director","roles/performance-coach",
                           "workflows/budgets-and-reporting","workflows/issue-lifecycle","workflows/questions"):
                procedure = ".process/"+target+".md"
                self.assertIn(procedure,original)
                self.assertIn("(../"+procedure+")",guide)
            for link in re.findall(r"\[[^\]]+\]\(([^)]+)\)",guide):
                self.assertTrue((document.parent/link).is_file(),link)
            labels = dict(zip((*train,*timers),(
                "Completed-work review","Train assembly","Train promotion","Review and repair",
                "Architect progress","Performance coaching","Question sweep","Stall watchdog")))
            for job,(minutes,hours) in {**train,**timers}.items():
                cadence = ("Every hour at "+" and ".join(f":{m:02d}" for m in minutes)
                           if len(hours)==24 else " and ".join(f"{h:02d}:{m:02d}" for h in hours for m in minutes))
                self.assertIn(f"| {labels[job]} | {cadence} |",guide)
            for enabled,ticking in ((False,False),(True,False),(False,True),(True,True)):
                config = dict(train if enabled else {},**(timers if ticking else {}))
                expected = {(job,start.replace(hour=h,minute=m).astimezone(timezone.utc))
                            for job,(minutes,hours) in config.items() for h in hours for m in minutes}
                actual = []
                for minute in range(1440):
                    instant = start + timedelta(minutes=minute)
                    for job,slot in due(binding["slug"],instant,schedules=plan,train_enabled=enabled,
                                        session_timers=ticking):
                        prefix = binding["slug"]+"/"+job+"/"
                        self.assertTrue(slot.startswith(prefix))
                        actual.append((job,datetime.fromisoformat(slot[len(prefix):])))
                self.assertCountEqual(actual,expected)
                command = [DEVELOPMENT/"kit/bin/process-job","due","--project",checkout,
                           "--since",(start-timedelta(minutes=1)).isoformat(),
                           "--at",(start+timedelta(hours=23,minutes=59)).isoformat()]
                if enabled:
                    command.append("--train-enabled")
                if ticking:
                    command.append("--session-timers")
                rows = json.loads(subprocess.check_output(command))
                latest = {job:max(t for name,t in expected if name==job) for job in config}
                self.assertCountEqual([r["slot"] for r in rows],
                                      [f"{binding['slug']}/{job}/{t.isoformat()}" for job,t in latest.items()])

    def test_native_schedule_suite_rejects_a_missing_watchdog_slot(self):
        source = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,source,BASELINE) as checkout:
            command = [sys.executable, "-I", checkout/".claude/scripts/tests/run_scheduled_jobs.py"]
            subprocess.run(command, check=True, capture_output=True)
            config = checkout/".process/project/schedules.json"
            schedule = json.loads(config.read_bytes())
            schedule["jobs"]["stall-watchdog"]["minutes"].remove(37)
            config.write_text(json.dumps(schedule))
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertIn("FAIL: test_stall_watchdog_has_two_session_slots_and_one_deadline", result.stderr)
            self.assertIn("failures=1", result.stderr)

    def test_registered_train_exemption_boundary_on_the_assembled_project(self):
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout,tempfile.TemporaryDirectory() as home:
            env = dict(PATH=os.environ["PATH"],HOME=home,GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL=os.devnull)
            subprocess.run(["git","init","-q",checkout],env=env,check=True)
            subprocess.run(["git","add","."],cwd=checkout,env=env,check=True,capture_output=True)
            path = ".claude/scripts/tests/run_train_exemption_boundary.py"
            with (DEVELOPMENT/"register/callers.tsv").open() as stream:
                targets = [r["target"] for r in csv.DictReader(stream,delimiter="\t") if r["caller"]==path]
            for name in targets:
                with self.subTest(target=name):
                    self.assertTrue((checkout/name).is_file(),name)
                    self.assertTrue((checkout/name).resolve().is_relative_to(checkout))
            result = subprocess.run([sys.executable,"-IB",checkout/path],cwd=checkout,env=env,timeout=300,
                                    text=True,capture_output=True)
            self.assertEqual(result.returncode,0,result.stderr[-6500:])
            self.assertRegex(result.stderr,r"Ran 58 tests in [\d.]+s\s+OK\s*$")

    def test_registered_project_resolves_the_paths_its_configuration_still_names(self):
        from kit.runtime.config import project_binding
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        caller = ".process/project.json"
        previous = json.loads(subprocess.check_output(["git","-C",repository,"show",BASELINE+":"+caller]))
        with (DEVELOPMENT/"register/callers.tsv").open() as stream:
            audited = {row["target"] for row in csv.DictReader(stream,delimiter="\t") if row["caller"]==caller}
        def fields(value,path=()):
            if isinstance(value,str):
                yield path,value
            elif isinstance(value,dict):
                for key,child in value.items():
                    yield from fields(child,(*path,key))
            elif isinstance(value,list):
                for child in value:
                    yield from fields(child,(*path,"[]"))
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout:
            subprocess.run(["git","init","-q",checkout],check=True)
            current = project_binding(checkout)["project"]
            old_fields,new_fields = list(fields(previous)),list(fields(current))
            retired = {".process/adapters/codex/scripts/loop-usage.py",".process/adapters/pane/pane-adapter.py",
                       ".process/scripts/director-state"}
            for name in sorted(audited-retired):
                with self.subTest(name=name):
                    uses = {path for path,text in old_fields if name in text}
                    retained = {path for path,text in new_fields if name in text}
                    self.assertTrue(uses & retained,(uses,retained))
                    self.assertTrue((checkout/name).is_file(),name)
                    self.assertTrue((checkout/name).resolve().is_relative_to(checkout))
            for name in retired:
                self.assertFalse(any(name in text for path,text in new_fields))
            for key in ("editIssue","newIssue","openPr","setStatus","state","startTask"):
                self.assertTrue(os.access(checkout/current["scripts"][key],os.X_OK),key)
            schema = json.loads((checkout/".process/project.schema.json").read_bytes())["properties"]
            for key in ("editIssue", "newIssue", "openPr", "setStatus", "state"):
                self.assertEqual(schema["scripts"]["properties"][key]["default"], current["scripts"][key])
            for name in (".process/project/delivery-exemptions.md", ".process/scripts/check-test-switches.sh"):
                descriptions = [value["description"] for value in schema.values()
                                if name in value.get("description", "")]
                self.assertEqual(len(descriptions), 1, name)
                self.assertTrue((checkout/name).is_file())
            self.assertEqual(current["director"]["settings"]["adapter"],"herdr")
            self.assertFalse((checkout/".process/adapters/pane/pane-adapter.py").exists())
            loop, = current["loops"]
            self.assertEqual(loop["scheduler"],"Director Automations")
            self.assertEqual(re.search(loop["cwd"],".worktrees/auto-build-20261204t070000")["loop"],"build")
            self.assertIn(".worktrees/auto-",current["sources"]["loops"])
            self.assertIn("one Herdr Director per project",current["sources"]["director"])

    def test_mirrored_skill_routes_and_documented_sql_lease(self):
        source = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT, source, BASELINE) as checkout, tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            expected = {"sql-pools.md", "heavy-runs.md", "qa.md", "issue-tracker.md", "complete-checks.md"}
            for folder in (".claude", ".github"):
                skill = checkout / folder / "skills/team-orchestration/SKILL.md"
                links = re.findall(r"\]\((\.\./[^)]+)\)", skill.read_text())
                routes = {(skill.parent / link).resolve() for link in links}
                schedule = checkout / ".claude/scheduled-jobs.md"
                self.assertEqual(routes, {checkout / ".process/project" / name for name in expected} | {schedule})
                for path in routes:
                    relative = path.relative_to(checkout)
                    if path == schedule or path.name == "complete-checks.md":
                        # These routes have explicit delivery-schedule changes in the project overlay.
                        self.assertEqual(path.read_bytes(), (DEVELOPMENT / "integration/multipli" / relative).read_bytes())
                        continue
                    original = subprocess.check_output(["git", "-C", source, "show", BASELINE + ":" + str(relative)])
                    if path.name == "sql-pools.md":
                        original = original.replace(b"task pane leases a pool for its run instead of owning one",
                                                    b"task session leases a pool for its run")
                    self.assertEqual(hashlib.sha256(original).digest(), hashlib.sha256(path.read_bytes()).digest())
            subprocess.run(["git", "init", "-q", checkout], check=True)
            config = checkout / ".process/project.json"
            settings = json.loads(config.read_bytes())
            settings["sqlPools"]["leaseDir"] = str(home / "leases")
            settings["sqlPools"].pop("server", None)
            config.write_text(json.dumps(settings))
            env = dict(os.environ, HOME=tmp, DIRECTOR_SETTINGS_DIR=str(home / "settings"),
                       PROCESS_PROJECT_ROOT=str(checkout))
            guide = (checkout / ".process/project/sql-pools.md").read_text()
            command = shlex.split(re.search(r"`(\.process/scripts/sql-lease free)`", guide).group(1))
            for executable in (checkout / command[0], DEVELOPMENT / "kit/scripts/sql-lease"):
                for target in (executable, executable.with_suffix(".py")):
                    definitions = DEVELOPMENT / "tests/contracts"
                    spec = json.loads((definitions / f"K__scripts__{target.name}.json").read_bytes())
                    hosted = json.loads((definitions / f"overlay__.process__scripts__{target.name}.json").read_bytes())
                    self.assertEqual(hosted["uses"], f"K__scripts__{target.name}.json")
                    self.assertEqual((checkout / hosted["entry"]).read_bytes(), target.read_bytes())
                    args = [sys.executable, "-IB", target] if target.suffix == ".py" else [target]
                    def invoke(*arguments):
                        return subprocess.run([*args, *arguments], cwd=checkout, env=env,
                                              capture_output=True, text=True, timeout=15)
                    free = invoke(*command[1:])
                    self.assertEqual((spec["free"]["status"], spec["free"]["stdout"]),
                                     (free.returncode, free.stdout), free.stderr)
                    task = invoke(*spec["run"]["argv"], sys.executable, "-Ic",
                                  'import os; print(os.environ["MULTIPLI_SQL_POOL"]); raise SystemExit(19)')
                    self.assertEqual((spec["run"]["status"], spec["run"]["stdout"]),
                                     (task.returncode, task.stdout), task.stderr)
                    self.assertEqual(invoke("free").stdout, free.stdout)
