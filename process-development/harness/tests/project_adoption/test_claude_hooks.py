"""Run the originating project's hook contracts against the packaged hook files."""
import os
import json
import importlib.util
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_matrix_tools import BASELINE, DEVELOPMENT, vetting_dir


class ClaudeAdoptionTests(unittest.TestCase):
    def test_project_hook_runners_use_the_shipped_checkout(self):
        from release_snapshot import staged_project
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT, repository, BASELINE) as checkout:
            for name in ("run_project_keys", "run_session_state", "run_hookio", "run_kit_hooks", "run_review_limit"):
                with self.subTest(name=name):
                    runner = checkout / ".claude/hooks/tests" / (name + ".py")
                    run = subprocess.run([sys.executable, "-IB", runner], cwd=checkout,
                                         capture_output=True, text=True, timeout=1800)
                    self.assertEqual(run.returncode, 0, run.stderr[-2000:])
                    self.assertRegex(run.stderr, r"Ran [1-9]\d* tests? in [\d.]+s\s+OK\s*$")

    def test_adopted_hook_stubs_use_the_host_install_and_prefer_the_worker_mount(self):
        from release_snapshot import staged_project
        repo = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT, repo, BASELINE) as checkout, tempfile.TemporaryDirectory() as scratch:
            result = subprocess.run([sys.executable, "-IB", checkout/".claude/hooks/tests/run_stubs.py"],
                                    capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Ran 14 tests", result.stderr)
            hooks = checkout/".claude/hooks"
            names = sorted(p.name for p in hooks.glob("*.sh") if "kit=/run/process-kit" in p.read_text())
            self.assertEqual(len(names), 7)
            scratch = Path(scratch)
            for folder, marker in (("installed", "home"), ("mounted", "worker")):
                target = scratch/folder/"adapters/claude/hooks"
                target.mkdir(parents=True)
                for name in names:
                    (target/name).write_text(f"echo {marker}\nexit 7\n")
            image = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}",
                                             "python:3.14-slim"], text=True).strip()
            for mounted, expected in ((False, "home"), (True, "worker")):
                args = ["docker", "run", "--rm", "--network=none", "--read-only", "-e", "HOME=/home/fixture",
                        "-v", f"{hooks}:/hooks:ro", "-v", f"{scratch}/installed:/home/fixture/.process:ro"]
                if mounted:
                    args.extend(["-v", f"{scratch}/mounted:/run/process-kit:ro"])
                script = 'for name do bash "/hooks/$name"; test "$?" = 7 || exit 1; done'
                result = subprocess.run([*args, image, "bash", "-c", script, "check", *names],
                                        capture_output=True, text=True, check=True, timeout=60)
                self.assertEqual(result.stdout.splitlines(), [expected]*len(names))

    def test_project_gh_budget_gate_uses_only_its_private_path_and_fake_tracker(self):
        from release_snapshot import staged_project
        case = json.loads((DEVELOPMENT/"tests/contracts/overlay__.claude__scripts__gh_gate.py.json").read_bytes())
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout,tempfile.TemporaryDirectory() as home:
            gate = checkout/case["entry"]
            # The installed budget gate runs away from the checkout and carries its own lock.
            rows = DEVELOPMENT/"kit/adapters/claude/hooks/lib/rows.py"
            for implementation in (gate, rows):
                body = implementation.read_text()
                self.assertIn("RETRY = 0.05", body)
                self.assertIn("fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)", body)
            env = dict(HOME=home,PATH=home,GH_GATE_DIR=str(Path(home)/"budget"))
            refused = subprocess.run([sys.executable,"-IB",gate,"issue","list"],env=env,
                                     cwd=checkout,capture_output=True,text=True,timeout=15)
            self.assertEqual(refused.returncode,case["unavailableStatus"],refused.stderr)
            self.assertEqual(refused.stderr.strip(),case["unavailableMessage"])
            suite = gate.parent/"tests"/case["nativeSuite"]
            env.update(PATH=os.environ["PATH"],GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM="1")
            run = subprocess.run([sys.executable,"-IB",suite,gate],cwd=checkout,env=env,
                                 capture_output=True,text=True,timeout=900)
            self.assertEqual(run.returncode,0,run.stderr[-3500:])
            self.assertRegex(run.stderr,rf"Ran {case['nativeCases']} tests in [\d.]+s\s+OK\s*$")

    def test_project_hook_staging_and_install_request_stay_in_disposable_worktrees(self):
        self.run_project_tool_suite(("stage-hook-build.sh","stage_hook_build.py"))

    def test_project_mutation_workspaces_run_their_disposable_build_and_restore_checks(self):
        self.run_project_tool_suite(("mutant-workspace.sh","mutant_workspace.py"))

    def test_project_capture_command_runs_its_viewport_suite(self):
        self.run_project_tool_suite(("capture-screens.sh","capture_screens.py","capture_screens.mjs"))

    def test_timer_comparison_recognizes_archived_listings_without_recreating_session_jobs(self):
        self.run_project_tool_suite(("timer-plan.sh","timer_plan.py"))

    def run_project_tool_suite(self,names):
        from release_snapshot import staged_project
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout,tempfile.TemporaryDirectory() as home:
            env = dict(HOME=home,PATH=os.environ["PATH"],GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM="1")
            subprocess.run(["git","init","-q",checkout],env=env,check=True)
            for name in names:
                spec = DEVELOPMENT/"tests/contracts"/("overlay__.claude__scripts__"+name+".json")
                case = json.loads(spec.read_bytes())
                entry = checkout/case["entry"]
                original = subprocess.check_output(["git","-C",repository,"show",BASELINE+":"+case["entry"]])
                if name == "capture_screens.py":
                    self.assertEqual(original.count(b"PANE_SCRATCH_DIR"),2)
                    original = original.replace(b"PANE_SCRATCH_DIR", b"TMPDIR")
                self.assertEqual(entry.read_bytes(),original)
                interpreter = ["node"] if entry.suffix == ".mjs" else [sys.executable,"-IB"] if entry.suffix == ".py" else []
                bad = subprocess.run([*interpreter,entry],cwd=checkout,env=env,capture_output=True,text=True,timeout=15)
                self.assertEqual(bad.returncode,case["invalidStatus"],bad.stderr)
                self.assertIn(case["usage"],bad.stderr)
                if entry.suffix == ".mjs":
                    web = Path(home)/"scratch web"
                    module = web/"node_modules/@playwright/test/index.js"
                    module.parent.mkdir(parents=True)
                    module.write_text("""const fs = require("node:fs");
exports.chromium = {launch: async () => ({
  newContext: async ({viewport}) => ({
    newPage: async () => ({
      goto: async (url,opts) => {
        if (url !== "http://localhost/example" || opts.waitUntil !== "networkidle") throw Error("navigation");
      },
      waitForFunction: async (ready) => {
        global.document = {querySelector: () => null};
        if (!ready()) throw Error("loading");
      },
      screenshot: async ({path,fullPage}) => {
        if (!fullPage) throw Error("viewport");
        fs.writeFileSync(path, String(viewport.width));
      }
    }), close: async () => {}
  }), close: async () => {}
})};
""")
                    good = subprocess.run(["node",entry,"http://localhost/example",home,"study","loaded",web],
                                          cwd=checkout,env=env,capture_output=True,text=True,timeout=15)
                    self.assertEqual(good.returncode,0,good.stderr)
                    files = [Path(home)/f"study--loaded--{n}.png" for n in (390,768,924,1024,1280)]
                    self.assertEqual(good.stdout.splitlines(),list(map(str,files)))
                    self.assertEqual([path.read_text() for path in files],["390","768","924","1024","1280"])
            suite = checkout/".claude/scripts/tests"/case["nativeSuite"]
            if suite.name == "run_capture_screens.py":
                for name in ("stub_server.py", "stub_capture.py"):
                    stub = suite.parent/"capture-screens-stubs"/name
                    self.assertEqual(stub.read_bytes(), subprocess.check_output(
                        ["git", "-C", repository, "show", BASELINE+":"+str(stub.relative_to(checkout))]))
                    self.assertIn('os.path.join(STUBS, "'+name+'")', suite.read_text())
            if suite.name == "run_timer_plan.py":
                listing = Path(home)/"listing"
                listing.write_text("old-session — Every hour at :17 (recurring), next run tomorrow: Old job\n")
                result = subprocess.run([checkout/".claude/scripts/timer-plan.sh",listing],env=env,
                                        capture_output=True,text=True,check=True)
                self.assertEqual(result.stdout.splitlines(),["old-session not defined"])
                self.assertEqual(list(Path(home).glob("timer-plan-job*.txt")),[])
                old_jobs = subprocess.check_output(["git","-C",repository,"show",BASELINE+":.claude/scheduled-jobs.md"],text=True)
                fixture = (suite.parent/"fixtures/archived-timer-prompts.md").read_text()
                prompts = re.findall(r"^> .*(?:\n> .*)*",fixture,re.M)
                self.assertEqual(len(prompts),7)
                for prompt in prompts:
                    self.assertIn(prompt,old_jobs)
            run = subprocess.run([sys.executable,"-IB",suite],cwd=checkout,env=env,capture_output=True,text=True,timeout=420)
            self.assertEqual(run.returncode,0,run.stderr[-3500:])
            self.assertRegex(run.stderr,rf"Ran {case['nativeCases']} tests in [\d.]+s\s+OK\s*$")

    def test_hosted_hook_entries_execute_their_own_event_contracts(self):
        from release_snapshot import staged_project
        folder = ".process/adapters/claude/hooks"
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout, tempfile.TemporaryDirectory() as tmp:
            dispositions = checkout/".process/project/review-dispositions.json"
            self.assertEqual(json.loads(dispositions.read_bytes()),{"2359":42,"2805":8})
            git = ["git","-C",checkout,"-c","core.hooksPath=/dev/null"]
            subprocess.run([*git,"init","-q"],check=True)
            subprocess.run([*git,"add",".claude",".process",".githooks","AGENTS.md","CLAUDE.md"],check=True,capture_output=True)
            subprocess.run([*git,"-c","user.name=Fixture","-c","user.email=fixture@invalid","commit","-qm","Hook inputs"],
                           check=True,capture_output=True)
            subprocess.run([*git,"update-ref","refs/remotes/origin/main","HEAD"],check=True)
            subprocess.run(["git","-C",checkout,"config","core.hooksPath",".githooks"],check=True)
            env = dict(HOME=tmp,PATH=os.defpath,CLAUDE_PROJECT_DIR=str(checkout))
            installed = Path(tmp)/".process"
            installed.symlink_to(DEVELOPMENT/"kit",target_is_directory=True)
            seen = set()
            for spec in sorted((DEVELOPMENT/"tests/contracts").glob("overlay__.process__adapters__claude__hooks__*.json")):
                contract = json.loads(spec.read_bytes())
                entry = checkout/contract["entry"]
                seen.add(entry.name)
                shared = installed/"adapters/claude/hooks"/entry.name
                self.assertEqual(entry.read_bytes(),shared.read_bytes())
                for case in contract["cases"]:
                    with self.subTest(entry=entry.name,case=case["name"]):
                        event = dict({"hook_event_name":"PreToolUse","cwd":str(checkout)},**case["event"])
                        alteration = case.get("alter")
                        temporary = {"guard":checkout/".claude/hooks/launch.sh","config":checkout/".process/project.json"}.get(alteration)
                        if temporary:
                            previous = temporary.read_bytes()
                            temporary.write_bytes(previous+b"\n# altered fixture\n")
                        try:
                            for program in (entry,shared):
                                command = [sys.executable,"-IB",program] if program.suffix==".py" else [program]
                                result = subprocess.run([*command,*case.get("argv",[])],input=json.dumps(event),env=env,
                                                        cwd=checkout,text=True,capture_output=True,timeout=20)
                                self.assertEqual(result.returncode,case["status"],(program,result.stderr))
                                if case.get("quiet"):
                                    self.assertEqual((result.stdout,result.stderr),("",""))
                                elif "stream" in case:
                                    self.assertIn(case["contains"],getattr(result,case["stream"]))
                                else:
                                    self.assertEqual((result.stdout,result.stderr),(case["stdout"],case["stderr"]))
                        finally:
                            if temporary:
                                temporary.write_bytes(previous)
            shipped = DEVELOPMENT/"integration/multipli"/folder
            self.assertEqual(seen,{f.name for f in shipped.iterdir() if f.is_file()})
            self.assertEqual((shipped/"lib/kit.py").read_bytes(),(DEVELOPMENT/"kit/adapters/claude/hooks/lib/kit.py").read_bytes())

    def test_original_red_stub_fails_the_hook_event_contract(self):
        from release_snapshot import staged_project
        contract = DEVELOPMENT/"tests/contracts/T__carried__adapters__claude__hooks__tests__kit_hook_stub.py.json"
        case = json.loads(contract.read_bytes())
        with staged_project(DEVELOPMENT,os.environ["PROCESS_VETTING_MULTIPLI_CLONE"],BASELINE) as checkout:
            hooks = checkout/".process/adapters/claude/hooks"
            shutil.copytree(DEVELOPMENT/"kit/adapters/claude/hooks",hooks,dirs_exist_ok=True)
            stub = checkout/".process"/case["entry"]
            shutil.copy2(DEVELOPMENT/"tests/carried"/case["entry"],stub)
            suite = stub.with_name("run_kit_hooks.py")
            shutil.copy2(DEVELOPMENT/"tests/carried/adapters/claude/hooks/tests"/suite.name,suite)
            env = {"HOME":str(checkout),"PATH":os.defpath}
            def invoke(*args):
                return subprocess.run([sys.executable,"-IB",*args],cwd=checkout,env=env,text=True,
                                      capture_output=True,timeout=120)
            result = invoke(stub)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(json.loads(result.stdout),case["stdout"])
            green = invoke(suite,case["case"])
            self.assertEqual(green.returncode,0,green.stderr[-1200:])
            red = invoke(suite,"--red-stub",case["case"])
            self.assertEqual(red.returncode,1,red.stderr[-1200:])
            self.assertIn("FAIL: test_event_inputs",red.stderr)
            self.assertIn("unwired",red.stderr)

    def test_project_hook_library_aliases(self):
        from release_snapshot import staged_project
        project = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT, project, BASELINE) as checkout:
            aliases = checkout / ".claude/hooks/lib"
            target = Path(".process/adapters/claude/hooks/lib")
            suite = checkout/".process/adapters/claude/hooks/tests/run_board.py"
            result = subprocess.run([sys.executable,"-IB",suite],cwd=checkout,text=True,capture_output=True,timeout=90)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertRegex(result.stderr,r"Ran 8 tests in [\d.]+s\s+OK\s*$")
            modules = {}
            for name in ("board", "hookio", "library", "rows", "shell", "times"):
                alias = aliases / (name + ".py")
                self.assertTrue(alias.is_symlink(), alias)
                self.assertEqual(alias.resolve(strict=True), checkout / target / alias.name)
                self.assertEqual(alias.read_bytes(), (DEVELOPMENT / "kit" / "adapters/claude/hooks/lib" / alias.name).read_bytes())
                spec = importlib.util.spec_from_file_location(name, alias)
                modules[name] = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(modules[name])
            self.assertTrue(modules["library"].load("times").trigger("received by 12:34"))
            self.assertFalse(modules["times"].trigger("at noon"))
            self.assertEqual(modules["shell"].arguments([("w", "hello"), ("r", ">"), ("w", "log")]), ["hello"])
            state = checkout / "fixture-state.md"
            rows = modules["rows"]
            state.write_text(rows.render(rows.load(state)))
            self.assertEqual(rows.load(state)["queue"], [])
            node = {"id": "item", "project": {"number": 3, "owner": {"login": "org"}},
                    "fieldValueByName": {"name": "Ready"}}
            def query(*args):
                self.assertIn("number=17", args)
                self.assertIn("statusField=Status", args)
                return {"data": {"repository": {"issue": {"projectItems": {"nodes": [node]}}}}}
            self.assertEqual(modules["board"].project_item(query, "org", "3", "org/repo", 17, "Status"),
                             {"id": "item", "status": "Ready"})
            with patch.dict(os.environ, CLAUDE_PROJECT_DIR=str(checkout)):
                config = modules["hookio"].read_project(str(aliases / "hookio.py"), os)
            self.assertEqual(config, json.loads((checkout / ".process/project.json").read_bytes()))

    def test_committed_event_settings_execute_installed_project_hooks(self):
        from release_snapshot import staged_project
        project = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with tempfile.TemporaryDirectory() as tmp, staged_project(DEVELOPMENT, project, BASELINE) as checkout:
            home = Path(tmp)
            (home / ".process").symlink_to(DEVELOPMENT / "kit", target_is_directory=True)
            settings = checkout / ".claude/settings.json"
            original = settings.read_bytes()
            self.assertEqual(original, subprocess.check_output(["git","-C",project,"show",BASELINE+":.claude/settings.json"]))
            reference = DEVELOPMENT/"integration/multipli/.claude/settings.json"
            self.assertEqual(json.loads(reference.read_bytes())["hooks"],json.loads(original)["hooks"])
            subprocess.run(["git","init","-q",checkout],check=True)
            subprocess.run(["git","-C",checkout,"add",".claude",".process","AGENTS.md","CLAUDE.md"],check=True,capture_output=True)
            subprocess.run(["git","-C",checkout,"-c","core.hooksPath=/dev/null","-c","user.name=Fixture",
                            "-c","user.email=fixture@localhost","commit","-qm","Freeze hook inputs"],check=True,capture_output=True)
            hooks = json.loads(original)["hooks"]
            observed = set()
            for spec in sorted((DEVELOPMENT / "tests/contracts").glob("overlay__.claude__hooks__*.json")):
                case = json.loads(spec.read_bytes())
                entry = case["entry"]
                prefix = '"$CLAUDE_PROJECT_DIR"/' + entry
                for event, groups in hooks.items():
                    for group in groups:
                        for hook in group["hooks"]:
                            command = hook["command"]
                            if command.split(" ",1)[0] != prefix:
                                continue
                            data = dict(case["event"],hook_event_name=event,cwd=str(checkout))
                            expected = case["status"]
                            if entry.endswith("/launch.sh"):
                                expected = 0
                                data.update(tool_name="Bash",tool_input={"command":"echo fixture"})
                                if command.endswith("command-guard block"):
                                    data["tool_input"]={"command":"git push --force origin main"}
                                if command.endswith("dispatch-status block"):
                                    data.update(tool_name="Agent",tool_input={"subagent_type":"csharp-api-developer","prompt":"Implement."})
                                    expected = 2
                                if command.endswith("reply-times open"):
                                    data["last_assistant_message"] = "Ended about 12:34."
                            env = dict(HOME=tmp, PATH=os.environ["PATH"], CLAUDE_PROJECT_DIR=str(checkout))
                            run = subprocess.run(["/bin/sh","-c",command],cwd=checkout,env=env,
                                                 input=json.dumps(data),text=True,capture_output=True,timeout=20)
                            self.assertEqual(run.returncode,expected,(command,run.stderr))
                            if command.endswith("command-guard block"):
                                decision=json.loads(run.stdout)["hookSpecificOutput"]
                                self.assertEqual(decision["permissionDecision"],"ask")
                                self.assertIn("force push",decision["permissionDecisionReason"])
                            if command.endswith("dispatch-status block"):
                                self.assertIn("Task: #NNN", run.stderr)
                            if command.endswith("reply-times open"):
                                self.assertEqual(json.loads(run.stdout)["decision"],"block")
                            if not entry.endswith("/launch.sh"):
                                self.assertIn(case["contains"],getattr(run,case["stream"]))
                            observed.add((event,command))
            self.assertEqual(observed, {(event,hook["command"]) for event, groups in hooks.items()
                                        for group in groups for hook in group["hooks"]})
            self.assertEqual(original, settings.read_bytes())

    def test_native_hook_libraries_and_event_contracts(self):
        self.run_suites(("run_board","run_hookio","run_rows","run_shell","run_times",
                         "run_brief_checked","run_message_times","run_reply_times","run_project_keys","run_session_state"))

    def test_native_scripted_edit_matrix(self):
        self.run_suites(("run",))

    def test_native_review_limit_with_registered_hook(self):
        self.run_suites(("run_review_limit",))

    def test_native_hook_command_and_dispatch_controls(self):
        self.run_suites(("run_command_guard","run_dispatch_status","run_guardrail_integrity",
                         "run_registry_reminder"))

    def test_native_hook_adapters_run_through_installed_launcher(self):
        self.run_suites(("run_kit_hooks",))

    def test_native_hook_launch_and_project_configuration(self):
        self.run_suites(("run_launch","run_project_schema","run_readme_cases","run_stubs"))

    def run_suites(self, suites):
        project = Path(os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]).resolve(strict=True)
        reports = vetting_dir(DEVELOPMENT)/"reports/project-adoption"
        reports.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            archive = root/"hooks.tar"
            subprocess.run(["git","-C",project,"archive","--output="+str(archive), BASELINE,
                            ".claude",".process",".github","CLAUDE.md","AGENTS.md"], check=True)
            subprocess.run(["tar","-xf",archive,"-C",root],check=True)
            hooks = root/".process/adapters/claude/hooks"
            original_guide = (hooks/"tests/README.md").read_bytes()
            shutil.copytree(DEVELOPMENT/"kit/adapters/claude/hooks", hooks, dirs_exist_ok=True)
            shutil.copytree(DEVELOPMENT/"tests/carried/adapters/claude/hooks/tests",hooks/"tests",dirs_exist_ok=True)
            self.assertEqual((hooks/"tests/README.md").read_bytes(),original_guide)
            commands = dict((path,flags.split()) for flags,path in re.findall(
                r"^python3 ((?:-[IB] )+)(\.claude/hooks/tests/[\w]+\.py)\b",original_guide.decode(),re.M))
            self.assertEqual(len(commands),15)
            for stub in (DEVELOPMENT/"integration/multipli/.claude/hooks").glob("*.sh"):
                shutil.copy2(stub,root/".claude/hooks"/stub.name)
            shutil.copy2(DEVELOPMENT/"kit/scripts/plan_review.py", root/".process/scripts/plan_review.py")
            preflight = root/".claude/scripts/preflight.py"
            shutil.copy2(DEVELOPMENT/"integration/multipli/.claude/scripts/preflight.py",preflight)
            subprocess.run(["git","init","-q",root],check=True)
            subprocess.run(["git","add","."],cwd=root,check=True,capture_output=True)
            subprocess.run(["git","-c","core.hooksPath=/dev/null","-c","user.name=Fixture",
                            "-c","user.email=fixture@localhost","commit","-qm","Baseline hook contracts"],
                           cwd=root,check=True,capture_output=True)
            for name in suites:
                with self.subTest(suite=name), tempfile.NamedTemporaryFile(
                        dir=reports, prefix="native-claude-"+name+"-", suffix=".log",
                        mode="w+", encoding="utf-8", delete=False) as log:
                    runner = hooks/"tests"/(name+".py")
                    if name == "run_project_keys":
                        guide = hooks/"tests/project-keys.md"
                        self.assertEqual(guide.read_bytes(),subprocess.check_output(
                            ["git","-C",project,"show",BASELINE+":"+str(guide.relative_to(root))]))
                        for script in ("run_project_keys.py", "run_project_schema.py", "run_command_guard.py"):
                            self.assertIn(script,guide.read_text())
                            self.assertTrue((guide.parent/script).is_file())
                    if name == "run_reply_times":
                        library = hooks/"lib/agreement.py"
                        self.assertEqual(library.read_bytes(), (DEVELOPMENT/"kit/adapters/claude/hooks/lib/agreement.py").read_bytes())
                    entry = runner.relative_to(root/".process").as_posix()
                    contract = DEVELOPMENT/"tests/contracts"/("T__carried__"+entry.replace("/","__")+".json")
                    case = json.loads(contract.read_bytes())
                    self.assertEqual(case["entry"], entry)
                    self.assertEqual(runner.read_bytes(), (DEVELOPMENT/"tests/carried"/entry).read_bytes())
                    wrapper = root/".claude/hooks/tests"/runner.name
                    lookup = """import runpy,sys
p=runpy.run_path(".claude/scripts/preflight.py")
assert sys.argv[1] in p["runner_names"](".", ".claude/hooks/tests")
assert ".claude/hooks/tests/"+sys.argv[1] in p["RUNNER_INPUTS"]
"""
                    subprocess.run([sys.executable,"-IB","-c",lookup,wrapper.name],cwd=root,check=True)
                    flags = commands.get(wrapper.relative_to(root).as_posix(),["-IB"])
                    result = subprocess.run([sys.executable,*flags,wrapper], cwd=root,
                                            env=dict(os.environ, HOME=tmp, CLAUDE_PROJECT_DIR=str(root)),
                                            stdout=log,stderr=subprocess.STDOUT,timeout=3600 if name=="run_hookio" else 900)
                    log.seek(0)
                    output = log.read()
                    self.assertEqual(result.returncode,0,log.name+"\n"+output[-2500:])
                    summary = (rf"(?m)^total {case['checks']} checks, 0 mismatches$" if name=="run"
                               else rf"(?m)^Ran {case['tests']} tests? in [\d.]+s\n\nOK$")
                    self.assertRegex(output,summary,log.name)
                    if name == "run":
                        fixtures = hooks/"tests"
                        sources = sorted((*fixtures.glob("cases*.json"), *fixtures.glob("matrix*.json")))
                        for path in sources:
                            published = DEVELOPMENT/"tests/carried"/path.relative_to(root/".process")
                            self.assertEqual(published.read_bytes(),subprocess.check_output(
                                ["git","-C",project,"show",BASELINE+":"+str(path.relative_to(root))]))
                            content = json.loads(published.read_bytes())
                            size = (sum(p+f not in content["omit"] for _,p in content["prefixes"] for f in content["forms"])
                                    if path.name.startswith("matrix") else len(content))
                            self.assertGreater(size,0)
                            self.assertIn(f"{path.name}: {size} cases, 0 mismatches",output.splitlines())
                    runner.unlink()
                    unavailable = subprocess.run([sys.executable,"-IB",wrapper],cwd=root,capture_output=True)
                    self.assertEqual(unavailable.returncode,2)
                    self.assertIn(str(runner).encode(),unavailable.stderr)
                    shutil.copy2(DEVELOPMENT/"tests/carried"/entry,runner)
