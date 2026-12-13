"""Run the original project's matrix suites with the candidate shared commands."""
import ast
import csv
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest


BASELINE = "3080e9df5a8a884809bccf546a71262215c46203"
DEVELOPMENT = Path(__file__).resolve().parents[2]
if not (DEVELOPMENT/"kit").is_dir():
    raise RuntimeError("run these tests from a harness root: python3 process-development/run-tests.py --suite adoption "
                       "(or a root built by process-development/stage-harness.py)")
if not os.environ.get("PROCESS_VETTING_MULTIPLI_CLONE"):
    raise RuntimeError("set PROCESS_VETTING_MULTIPLI_CLONE to a checkout of the sample adopting project "
                       "(the rehearsal fixtures replay its pinned baseline revision)")
from release_snapshot import vetting_dir
import shard_support


class MatrixAdoptionTests(unittest.TestCase):
    def test_worker_installs_offline_and_limits_browser_concurrency(self):
        # The project keeps its worker launcher and this suite under tools/ since the retirement of its local kit.
        suite = Path(os.environ["PROCESS_VETTING_MULTIPLI_CLONE"])/"tools/tests/run_worker_pnpm.py"
        result = subprocess.run([sys.executable,"-IB",suite],capture_output=True,text=True,timeout=45)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertRegex(result.stderr,r"Ran 1 test in [\d.]+s\s+OK\s*$")

    def test_carried_suite_references_resolve_in_the_staged_project(self):
        from release_snapshot import staged_project
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        names = {"check_instructions", "check_test_switches", "plan_tab", "qa_gate_check", "qa_matrix",
                 "row_runner", "run_cleanup", "suite_split", "test_slot", "hot_files", "ready_check",
                 "row_timing", "review_queue"}
        runners = {".process/scripts/tests/run_"+name+".py" for name in names}
        with (DEVELOPMENT/"register/callers.tsv").open() as stream:
            routes = [(r["caller"], r["target"]) for r in csv.DictReader(stream, delimiter="\t") if r["caller"] in runners]
        self.assertEqual({caller for caller, _ in routes}, runners)
        with staged_project(DEVELOPMENT, repository, BASELINE) as checkout:
            for caller in runners:
                shutil.copy2(DEVELOPMENT/"tests/carried"/caller.removeprefix(".process/"), checkout/caller)
            for caller, target in routes:
                with self.subTest(caller=caller, target=target):
                    reference = Path(target).name if target == caller else target
                    self.assertIn(reference, (checkout/caller).read_text())
                    dest = checkout/target
                    self.assertEqual(dest.resolve(), dest)
                    overlay = DEVELOPMENT/"integration/multipli"/target
                    if target in runners:
                        expected = (DEVELOPMENT/"tests/carried"/target.removeprefix(".process/")).read_bytes()
                    elif overlay.is_file():
                        expected = overlay.read_bytes()
                    else:
                        expected = subprocess.check_output(["git", "-C", repository, "show", BASELINE+":"+target])
                    self.assertEqual(dest.read_bytes(), expected)

    def test_published_instruction_and_admission_guides_resolve_their_verification_commands(self):
        from release_snapshot import staged_project
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        guides = {"instruction-checks.md":("check_instructions.py","requirements-instructions.txt"),
                  "launch-rules.md":("launch-rules","tests/run_launch_rules.py"),
                  "qa-slots.md":("tests/run_qa_slots.py",)}
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout:
            scripts = checkout/".process/scripts"
            for guide,entries in guides.items():
                with self.subTest(guide=guide):
                    data = (scripts/guide).read_bytes()
                    self.assertEqual(data,(DEVELOPMENT/"kit/scripts"/guide).read_bytes())
                    for entry in entries:
                        self.assertIn(entry,data.decode())
                        self.assertTrue((scripts/entry).is_file(),entry)
            # The instruction-checks guide no longer names its test runner; the staged runner must still exist.
            self.assertTrue((scripts/"tests/run_check_instructions.py").is_file())

    def test_project_matrix_policies_resolve_the_configured_fixture_and_scoped_result_exemption(self):
        from release_snapshot import staged_project
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout:
            matrix = runpy.run_path(str(DEVELOPMENT/"kit/scripts/qa-matrix.py"))
            project = json.loads((checkout/".process/project.json").read_bytes())
            entries = project["matrix"]
            config = matrix["read_fixture"](project,entries,checkout)
            policy = (checkout/".process/project/matrix-fixture.md").read_text()
            self.assertIn("Thirteen of the 28 matrix rows",policy)
            self.assertEqual((len(config["rows"]),len(entries)),(13,28))
            self.assertIn(config["projectScript"],policy)
            for name in (".process/project.json",".process/project.schema.json",".process/project/matrix_fixture.py",
                         ".process/project/heavy_lane.py",".process/scripts/heavy_lane.py",".process/scripts/qa-matrix.py"):
                self.assertTrue((checkout/name).is_file(),name)
            ids = {row["id"] for row in entries}
            exemptions = matrix["read_exemptions"](checkout,ids)
            exempt = "dotnet-test-payments-controlled-worker"
            self.assertEqual(set(exemptions),{exempt})
            self.assertIn("May be BLOCKED without holding Complete",exemptions[exempt])
            self.assertIn("#1737 and #1741 land",exemptions[exempt])
            with self.assertRaisesRegex(matrix["Failure"],"is not a matrix id"):
                matrix["read_exemptions"](checkout,ids-{exempt})

    def test_matrix_fixture_suites_use_the_distributed_row_runner(self):
        from release_snapshot import staged_project
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout, tempfile.TemporaryDirectory() as home:
            relative = "scripts/tests/run_row_runner.py"
            shutil.copy2(DEVELOPMENT/"tests/carried"/relative,checkout/".process"/relative)
            suites = (("scripts/tests/run_matrix_fixture_adapter.py",52),
                      ("scripts/tests/run_qa_matrix_fixture.py",40),
                      ("project/tests/run_row_runner_fixture.py",8))
            for entry,count in suites:
                with self.subTest(entry=entry):
                    runner = checkout/".process"/entry
                    result = subprocess.run([sys.executable,"-IB",runner],cwd=checkout,
                                            env=dict(PATH=os.defpath,HOME=home,TMPDIR=home),
                                            capture_output=True,text=True,timeout=300)
                    self.assertEqual(result.returncode,0,result.stderr[-2500:])
                    self.assertRegex(result.stderr,rf"Ran {count} tests in [\d.]+s\s+OK\s*$")

    def test_project_delegates_preserve_selected_runners_and_suite_admission(self):
        from release_snapshot import staged_project
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout, tempfile.TemporaryDirectory() as home:
            suites = (("test_runner_delegate.py",3),("test_check_runner_delegate.py",2),("run_suite_guard.py",6))
            for name,count in suites:
                with self.subTest(name=name):
                    runner = checkout/".process/project/tests"/name
                    result = subprocess.run([sys.executable,"-IB",runner],cwd=checkout,
                                            env=dict(PATH=os.defpath,HOME=home,TMPDIR=home),
                                            capture_output=True,text=True,timeout=120)
                    self.assertEqual(result.returncode,0,result.stderr[-2500:])
                    self.assertRegex(result.stderr,rf"Ran {count} tests in [\d.]+s\s+OK\s*$")

    def test_fixture_rows_match_the_project_workloads_in_the_staged_checkout(self):
        from release_snapshot import staged_project
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout, tempfile.TemporaryDirectory() as home:
            relative = ".process/project/tests/run_fixture_rows.py"
            runner = checkout/relative
            self.assertEqual(runner.read_bytes(),subprocess.check_output(["git","-C",repository,"show",BASELINE+":"+relative]))
            result = subprocess.run([sys.executable,"-IB",runner],cwd=checkout,
                                    env=dict(PATH=os.defpath,HOME=home,TMPDIR=home),
                                    capture_output=True,text=True,timeout=300)
            self.assertEqual(result.returncode,0,result.stderr[-2500:])
            self.assertRegex(result.stderr,r"Ran 128 tests in [\d.]+s\s+OK\s*$")

    def test_stream_entry_requires_admission_and_runs_the_project_selection_contract(self):
        from release_snapshot import staged_project
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout, tempfile.TemporaryDirectory() as home:
            env = dict(PATH=os.defpath,HOME=home,TMPDIR=home)
            entry = checkout/".process/project/test-stream.sh"
            instructions = (checkout/".process/project/README.md").read_text()
            project = json.loads((checkout/".process/project.json").read_bytes())
            for row in project["matrix"]:
                if row["id"].startswith("unit-"):
                    self.assertIn(" | `"+row["id"]+"` | `"+" ".join(row["command"])+"` |",instructions)
                    self.assertIn(row["command"],project["heavyRuns"]["commands"])
            for name in (".claude/scripts/heavy-lane.sh",".claude/scripts/run-checks.sh",
                         ".github/workflows/agent-instructions.yml",".process/project/test-stream.sh"):
                self.assertIn(name,instructions)
                self.assertTrue((checkout/name).is_file(),name)
            for arg,diagnostic in (("invalid","usage: test-stream.sh"),("commerce","use the protected heavy-lane wrapper")):
                result = subprocess.run(["bash",entry,arg],cwd=checkout,env=env,capture_output=True,text=True,timeout=10)
                self.assertEqual(result.returncode,2,result.stderr)
                self.assertIn(diagnostic,result.stderr)
            runner = checkout/".process/scripts/tests/run_stream_commands.py"
            result = subprocess.run([sys.executable,"-IB",runner],cwd=checkout,env=env,
                                    capture_output=True,text=True,timeout=300)
            self.assertEqual(result.returncode,0,result.stderr[-2500:])
            self.assertRegex(result.stderr,r"Ran 41 tests in [\d.]+s\s+OK\s*$")

    def test_project_private_recovery_and_capacity_use_the_pinned_project_modules(self):
        from release_snapshot import staged_project
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout, tempfile.TemporaryDirectory() as home:
            shutil.copy2(DEVELOPMENT/"kit/scripts/heavy-lock.py",checkout/".process/scripts/heavy-lock.py")
            suites = (("sql_pair_state","sql_pair_state",52),("sql_pair_capacity","sql_pair_capacity",39),
                      ("sql_cleanup","sql_cleanup",15),("sql_pair","sql_pair",17),
                      ("sql_pair_admission","sql_pair",3),("sql_pair_composition","sql_pair",29),
                      ("sql_pair_lifecycle","sql_pair",28),("sql_pair_wrapper","sql_pair",6))
            for suite,module,expected in suites:
                with self.subTest(suite=suite):
                    runner = "run_" + suite + ".py"
                    for name in (".process/project/"+module+".py",".process/project/tests/"+runner):
                        # This adoption revision includes the isolated SQL lifecycle fixture.
                        revision = "4c3f4cb3fdcb27b6fb99fd5c5a7a6688c4795b96"
                        original = subprocess.check_output(["git","-C",repository,"show",revision+":"+name])
                        self.assertEqual((checkout/name).read_bytes(),original)
                    entry = checkout/".process/scripts/tests"/runner
                    self.assertEqual(entry.read_bytes(),(DEVELOPMENT/"tests/carried/scripts/tests"/runner).read_bytes())
                    result = subprocess.run([sys.executable,"-IB",entry],cwd=checkout,
                                            env=dict(PATH=os.defpath,HOME=home,TMPDIR=home),
                                            capture_output=True,text=True,timeout=300)
                    self.assertEqual(result.returncode,0,result.stderr[-2500:])
                    self.assertRegex(result.stderr,rf"Ran {expected} tests in [\d.]+s\s+OK\s*$")

    def test_registered_controlled_worker_pair_refuses_direct_execution_and_checks_its_matrix_chain(self):
        from release_snapshot import staged_project
        source = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT, source, BASELINE) as checkout, tempfile.TemporaryDirectory() as home:
            runner = checkout/".claude/scripts/tests/run_controlled_bff_pair.py"
            controller = checkout/".process/project/pair_control.py"
            for name in (".process/project/paired_web.py",".process/project/test-environment",
                         ".process/scripts/test-slot",".claude/scripts/heavy_lane.py",".process/scripts/row-timing.py"):
                self.assertIn(name,controller.read_text())
                self.assertTrue((checkout/name).is_file())
            result = subprocess.run([sys.executable, "-IB", runner], cwd=checkout,
                                    env=dict(HOME=home, PATH=os.environ["PATH"], TMPDIR=home),
                                    capture_output=True, text=True, timeout=300)
            self.assertEqual(result.returncode, 0, result.stderr[-4000:])
            self.assertRegex(result.stderr, r"Ran 47 tests in [\d.]+s\s+OK\s*$")

    def test_published_run_checks_and_heavy_lane_validate_pool_arguments_before_work(self):
        from release_snapshot import staged_project
        source = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT, source, BASELINE) as checkout, tempfile.TemporaryDirectory() as home:
            project = checkout/".process/project.json"
            config = json.loads(project.read_bytes())
            config["testSuites"]["loadCeiling"] = 1000
            project.write_text(json.dumps(config))
            env = dict(HOME=home, PATH=os.defpath, TEST_SLOT_DIR=home+"/slots", TMPDIR=home,
                       DIRECTOR_SETTINGS_DIR=home+"/settings", PROCESS_PROJECT_ROOT=str(checkout))
            contracts = DEVELOPMENT/"tests/contracts"
            for stem, native, count in (("heavy-lane", "run_heavy_lane.py", 232), ("run-checks", "run_run_checks.py", 102)):
                for name in (stem+".sh", stem.replace("-", "_")+".py"):
                    for folder in (".process", ".claude"):
                        exported = json.loads((contracts/("overlay__"+folder+"__scripts__"+name+".json")).read_bytes())
                        contract = json.loads((contracts/exported["uses"]).read_bytes())
                        self.assertEqual((contract["nativeSuite"], contract["nativeCases"]), (native, count))
                        target = checkout/exported["entry"]
                        original = (DEVELOPMENT/"kit/scripts"/name).read_bytes() if folder == ".process" else subprocess.check_output(
                            ["git", "-C", source, "show", BASELINE+":"+exported["entry"]])
                        self.assertEqual(target.read_bytes(), original)
                        command = [sys.executable, "-IB", target] if name.endswith(".py") else [target]
                        refusal = contract["refusal"]
                        result = subprocess.run([*command, *refusal["argv"]], cwd=checkout, env=env,
                                                capture_output=True, text=True, timeout=25)
                        self.assertEqual((result.returncode, result.stdout), (refusal["status"], ""))
                        self.assertTrue(result.stderr.startswith(refusal["usage"]), result.stderr)

    def test_project_test_environment_runs_its_documented_matrix_and_sql_lease_routes(self):
        from release_snapshot import staged_project
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        guide = ".process/project/test-environment.md"
        with staged_project(DEVELOPMENT, repository, BASELINE) as checkout, tempfile.TemporaryDirectory() as home:
            original = subprocess.check_output(["git", "-C", repository, "show", BASELINE+":"+guide])
            self.assertEqual((checkout/guide).read_bytes(), original)
            with (DEVELOPMENT/"register/callers.tsv").open() as stream:
                routes = [row["target"] for row in csv.DictReader(stream, delimiter="\t") if row["caller"] == guide]
            self.assertEqual(len(routes), 13)
            for target in routes:
                with self.subTest(route=target):
                    self.assertTrue((checkout/target).is_file())
                    self.assertIn(Path(target).name, original.decode())
            supervisor = checkout/".process/project/test_environment.py"
            pair = runpy.run_path(str(checkout/".process/project/sql_pair.py"))
            allocator = pair["allocator"]()
            self.assertEqual(Path(allocator["__file__"]), checkout/".process/scripts/sql-lease.py")
            self.assertTrue(callable(allocator["main"]))
            with (DEVELOPMENT/"register/callers.tsv").open() as stream:
                dependencies = [r["target"] for r in csv.DictReader(stream, delimiter="\t")
                                if r["caller"]==str(supervisor.relative_to(checkout))]
            self.assertEqual(len(dependencies),7)
            for name in dependencies:
                self.assertIn(Path(name).name,supervisor.read_text())
                self.assertTrue((checkout/name).is_file())
            runner = checkout/".process/project/tests/run_test_environment.py"
            result = subprocess.run([sys.executable, "-IB", runner], cwd=checkout,
                                    env=dict(PATH=os.environ["PATH"], HOME=home, GIT_CONFIG_NOSYSTEM="1"),
                                    capture_output=True, text=True, timeout=1200)
            self.assertEqual(result.returncode, 0, result.stderr[-4000:])
            self.assertRegex(result.stderr, r"Ran 161 tests in [\d.]+s\s+OK\s*$")

    def test_native_delegation_uses_machine_endpoints_and_attributes_the_herdr_session(self):
        from release_snapshot import staged_project
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT, repository, BASELINE) as checkout, tempfile.TemporaryDirectory() as home:
            env = dict(HOME=home, PATH=os.defpath, HC_TERMINAL_ID="qualification-terminal",
                       CLAUDE_CODE_SESSION_ID="provider-session", PROCESS_STATE_DIR=home+"/state",
                       PROCESS_MACHINE_JSON=home+"/machine.json")
            for name in ("delegate", "delegate.py"):
                contracts = DEVELOPMENT/"tests/contracts"
                overlay = json.loads((contracts/("overlay__.process__scripts__"+name+".json")).read_bytes())
                command = checkout/overlay["entry"]
                self.assertEqual(command.read_bytes(), (DEVELOPMENT/"kit/scripts"/name).read_bytes())
                argv = [sys.executable, "-IB", command] if name.endswith(".py") else [command]
                for case in json.loads((contracts/overlay["uses"]).read_bytes())["cases"]:
                    result = subprocess.run([*argv, *case["argv"]], cwd=checkout, env=env, capture_output=True, text=True)
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (case["status"], case["stdout"], case["stderr"]))
            result = subprocess.run([checkout/".process/scripts/delegate", "summarize", "-"], input="fixture input",
                                    cwd=checkout, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 4, result.stderr)
            [journal] = (Path(home)/"state/usage").glob("*.jsonl")
            entry = json.loads(journal.read_text())
            self.assertEqual((entry["caller"]["session"], entry["result"]), ("qualification-terminal", "not-run"))
            self.assertNotIn("fixture input", journal.read_text())
            suite = checkout/".process/scripts/tests/run_delegate.py"
            result = subprocess.run([sys.executable, "-IB", suite], cwd=checkout, env=env,
                                    capture_output=True, text=True, timeout=180)
            self.assertEqual(result.returncode, 0, result.stderr[-3000:])
            self.assertRegex(result.stderr, r"Ran 12 tests in [\d.]+s\s+OK\s*$")

    def test_native_verdict_writer_publishes_through_the_project_tracker_and_reads_back_its_status(self):
        from release_snapshot import staged_project
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout,tempfile.TemporaryDirectory() as home:
            runner = checkout/".process/adapters/codex/scripts/tests/run_set_verdict.py"
            fixture = Path(home)/".process/project.json"
            fixture.parent.mkdir()
            env = dict(HOME=home,PATH=os.defpath,PROCESS_PROJECT_ROOT=home)
            for name in ("set-verdict","set-verdict.py"):
                contracts = DEVELOPMENT/"tests/contracts"
                export = json.loads((contracts/("overlay__.process__adapters__codex__scripts__"+name+".json")).read_bytes())
                self.assertEqual(export["entry"],".process/adapters/codex/scripts/"+name)
                self.assertEqual(export["uses"],"K__adapters__codex__scripts__"+name+".json")
                target = checkout/export["entry"]
                self.assertEqual(target.read_bytes(),(DEVELOPMENT/"kit/adapters/codex/scripts"/name).read_bytes())
                cmd = [sys.executable,"-IB",target] if name.endswith(".py") else [target]
                for case in json.loads((contracts/export["uses"]).read_bytes())["cases"]:
                    fixture.write_text(json.dumps(case.get("project",{})))
                    probe = subprocess.run([*cmd,*case["argv"]],cwd=checkout,env=env,capture_output=True,text=True)
                    self.assertEqual((probe.returncode,probe.stdout,probe.stderr),
                                     (case["status"],case["stdout"],case["stderr"]))
            result = subprocess.run([sys.executable,"-IB",runner],cwd=checkout,
                                    env=dict(os.environ,HOME=home,GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM="1"),
                                    text=True,capture_output=True,timeout=480)
            self.assertEqual(result.returncode,0,result.stderr[-5000:])
            self.assertRegex(result.stderr,r"Ran 75 tests in [\d.]+s\s+OK\s*$")

    def test_native_codex_loop_cost_suite_reads_project_sessions_from_the_documented_paths(self):
        from release_snapshot import staged_project
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout,tempfile.TemporaryDirectory() as home:
            directory = checkout/".process/adapters/codex/scripts"
            runner = directory/"tests/run_loop_usage.py"
            result = subprocess.run([sys.executable,"-IB",runner],cwd=checkout,
                                    env=dict(HOME=home,PATH=os.environ["PATH"]),text=True,capture_output=True,timeout=120)
            self.assertEqual(result.returncode,0,result.stderr[-3000:])
            self.assertRegex(result.stderr,r"Ran 39 tests in [\d.]+s\s+OK\s*$")

    def test_pinned_project_commit_and_done_guards_run_through_the_exported_commands(self):
        from release_snapshot import staged_project
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout,tempfile.TemporaryDirectory() as home:
            env = dict(os.environ,HOME=home,GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM="1")
            for name,count in (("commit-check",72),("done-guard",32)):
                stem = name.replace("-","_")
                runner = checkout/".process/scripts/tests"/("run_"+stem+".py")
                for entry in (name,name+".py"):
                    self.assertEqual((runner.parent.parent/entry).read_bytes(),(DEVELOPMENT/"kit/scripts"/entry).read_bytes())
                with self.subTest(guard=name):
                    result = subprocess.run([sys.executable,"-IB",runner],cwd=checkout,env=env,
                                            capture_output=True,text=True,timeout=300)
                    self.assertEqual(result.returncode,0,result.stderr[-4000:])
                    self.assertRegex(result.stderr,rf"Ran {count} tests in [\d.]+s\s+OK\s*$")

    def test_retained_suites_preserve_the_pinned_project_assertions(self):
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        names = ("agent_ledger","agent_note","commit_check","delegate","done_guard","hot_files",
                 "ready_check","train_promote","train_publish","train_record")
        def methods(source):
            return {(cls.name,method.name):ast.dump(method) for cls in ast.parse(source).body if isinstance(cls,ast.ClassDef)
                    for method in cls.body if isinstance(method,ast.FunctionDef) and method.name.startswith("test_")}
        for name in names:
            with self.subTest(name=name):
                path = f"scripts/tests/run_{name}.py"
                original = subprocess.check_output(["git","-C",repository,"show",BASELINE+":.process/"+path])
                before = methods(original)
                after = methods((DEVELOPMENT/"tests/carried"/path).read_bytes())
                suite = json.loads((DEVELOPMENT/"tests/contracts"/("T__carried__"+path.replace("/","__")+".json")).read_bytes())
                self.assertEqual(suite["entry"],path)
                self.assertTrue(before)
                self.assertEqual({k:after.get(k) for k in before},before)
                discover = """import os,sys,runpy,types,unittest
path=sys.argv[1]
sys.path.insert(0,os.path.dirname(path))
module=types.ModuleType("retained")
module.__dict__.update(runpy.run_path(path,run_name="retained"))
print(unittest.defaultTestLoader.loadTestsFromModule(module).countTestCases())"""
                measured = subprocess.check_output([sys.executable,"-IB","-c",discover,str(DEVELOPMENT/"tests/carried"/path)])
                self.assertEqual(int(measured),suite["tests"])

    def test_metadata_risk_floor_and_exemption_help_use_the_registered_project_rules(self):
        from release_snapshot import staged_project
        runner=DEVELOPMENT/"tests/carried/scripts/tests/run_pr_metadata.py"
        repository=os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout:
            config=json.loads((checkout/".process/project.json").read_bytes())
            rule_fixture=json.loads((DEVELOPMENT/"tests/fixtures/multipli-risk-rules.json").read_bytes())
            self.assertEqual(rule_fixture["prMetadata"]["riskRules"],config["prMetadata"]["riskRules"])
            self.assertIn("See the project delivery-exemption procedure.",runner.read_text())
            self.assertTrue((checkout/".process/project/delivery-exemptions.md").is_file())
            result=subprocess.run([sys.executable,"-IB",runner,"ProjectRiskRules","Validate.test_rejects"],
                                  capture_output=True,text=True,timeout=240)
            self.assertEqual(result.returncode,0,result.stderr[-3000:])
            self.assertRegex(result.stderr,r"Ran 2 tests in [\d.]+s\s+OK\s*$")

    def test_project_pr_metadata_workflow_validates_the_packaged_command_at_the_reviewed_head(self):
        from release_snapshot import staged_project
        from unittest.mock import patch
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as project,tempfile.TemporaryDirectory() as tmp:
            workflow = ".github/workflows/pr-metadata.yml"
            self.assertEqual((project/workflow).read_bytes(),subprocess.check_output(["git","-C",repository,"show",BASELINE+":"+workflow]))
            read_steps = 'puts JSON.generate(YAML.safe_load(File.read(ARGV.fetch(0))).fetch("jobs").fetch("validate").fetch("steps"))'
            steps = json.loads(subprocess.check_output(["ruby","-ryaml","-rjson","-e",read_steps,str(project/workflow)]))
            scripts = {s["name"]:s["run"] for s in steps if "run" in s}
            fixture = DEVELOPMENT/"tests/carried/scripts/tests/run_pr_metadata.py"
            with patch.object(sys,"path",sys.path.copy()):
                native = runpy.run_path(str(fixture))
            case = native["Validate"]()
            case.setUp()
            self.addCleanup(case.tearDown)
            hosted = Path(".github/process-validator")
            (Path(case.repo)/hosted).mkdir(parents=True, exist_ok=True)
            for name in ("agent_logs.py", "train_project.py", "pr-metadata.py"):
                # The hosted validator is installed from the kit by registration, so the staged project at the
                # audited revision does not carry it. Use the packaged files the hosted workflow would run.
                shutil.copy2(DEVELOPMENT/"kit/scripts"/name, Path(case.repo)/hosted/name)
            for name in ("pr-metadata", "pr-metadata.py"):
                shutil.copy2(project/".process/scripts"/name, Path(case.scripts)/name)
            for name in ("pr-metadata","pr-metadata.py"):
                script = project/".process/scripts"/name
                contracts = DEVELOPMENT/"tests/contracts"
                overlay = json.loads((contracts/("overlay__.process__scripts__"+name+".json")).read_bytes())
                self.assertEqual(project/overlay["entry"],script)
                spec = json.loads((contracts/overlay["uses"]).read_bytes())
                entry = Path(case.scripts)/name
                invoke = [sys.executable,"-IB",entry] if name.endswith(".py") else [entry]
                for block,expected in ((None,spec["missingBlock"]),(case.valid(),spec["validBlock"])):
                    pull = case.pr(head=case.auth,body=case.body(block,"High"),reviews=[native["security_review"](case.auth)])
                    result = case.run_tool([], [pull],command=invoke+spec["argv"])
                    self.assertEqual(result.returncode,expected,result.stderr)
                    self.assertIn("pr-metadata:",result.stdout)
            for meta,wanted in ((None,1),(case.valid(),0)):
                output = Path(tmp)/"step-output"
                output.write_text("")
                pull = case.pr(head=case.auth,body=case.body(meta,"High"),reviews=[native["security_review"](case.auth)])
                command = ["env","PR=12","GITHUB_OUTPUT="+str(output),"bash","-eo","pipefail","-c",
                           scripts["Validate the pr-metadata block"]]
                result = case.run_tool([], [pull],command=command)
                self.assertEqual(result.returncode,0,result.stderr)
                self.assertEqual(output.read_text().strip(),f"code={wanted}")
                self.assertIn("pr-metadata:",result.stdout)
                gh_fixture = """gh() {
    case "$1 $2" in
        "api repos/example-org/example-repo/issues/12/comments") echo "$EXISTING" ;;
        "api -X"|"pr comment") printf '%s\\n' "$*" >> calls ;;
        *) return 17 ;;
    esac
}
"""
                for existing in ("","949"):
                    calls = Path(case.repo)/"calls"
                    calls.write_text("")
                    posted = subprocess.run(["bash","-eo","pipefail","-c",gh_fixture+scripts["Update the sticky comment"]],
                                            cwd=case.repo,env=dict(PATH=os.defpath,EXISTING=existing,PR="12",
                                                                  REPO="example-org/example-repo",CODE=str(wanted)),
                                            capture_output=True,text=True)
                    self.assertEqual(posted.returncode,0,posted.stderr)
                    expected = ("api -X PATCH repos/example-org/example-repo/issues/comments/949 -F body=@comment.md"
                                if existing else "pr comment 12 --repo example-org/example-repo --body-file comment.md" if wanted else "")
                    self.assertEqual(calls.read_text().strip(),expected)
                    comment = (Path(case.repo)/"comment.md").read_text()
                    self.assertTrue(comment.startswith("<!-- pr-metadata-validate -->\n"))
                    self.assertIn((Path(case.repo)/"validate.txt").read_text(),comment)
                for draft in (True,False):
                    result = subprocess.run(["bash","-eo","pipefail","-c",scripts["Warn on drafts, fail when ready"]],
                                            env=dict(PATH=os.defpath,DRAFT=str(draft).lower(),CODE=str(wanted)),
                                            capture_output=True,text=True,check=False)
                    self.assertEqual(result.returncode,0 if draft else wanted)
                    if wanted:
                        self.assertIn("::warning::" if draft else "::error::",result.stdout)

    def test_preflight_dispatches_registered_runners_to_their_exact_project_paths(self):
        from release_snapshot import staged_project
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout, tempfile.TemporaryDirectory() as tmp:
            with (DEVELOPMENT/"register/callers.tsv").open() as stream:
                targets = {row["target"] for row in csv.DictReader(stream,delimiter="\t")
                           if row["caller"]==".claude/scripts/preflight.py" and "/tests/run" in row["target"]}
            # Record the exact command at the process boundary. The runner bodies have separate suites.
            probe = """import contextlib,io,json,os,runpy,sys
from pathlib import Path
from unittest.mock import patch
module=runpy.run_path(sys.argv[1])
dispatch=module["run_runners"]
targets=set(json.loads(sys.stdin.read()))
commands={}
def record(command,log,**kwargs):
    entry=Path(command[-1])
    relative=str(entry.relative_to(Path.cwd()))
    assert entry.is_file() and Path(command[0]).name=="test-slot" and command[1]=="--same-group",command
    Path(log).write_text("")
    commands[relative]=command
    return True
def selected(change):
    commands.clear()
    with contextlib.redirect_stdout(io.StringIO()),patch.dict(dispatch.__globals__,run_step=record):
        assert not any(dispatch(sys.argv[2],[change]))
    return set(commands)
assert targets <= selected(".process/project.json"),sorted(targets-set(commands))
assert not targets & selected("unrelated-fixture.txt"),sorted(targets & set(commands))
for path,runner in {
    ".github/skills/provenance-check/SKILL.md": ".process/scripts/tests/run_provenance_review_step.py",
    ".github/skills/team-orchestration/SKILL.md": ".claude/scripts/tests/run_rate_limit_wakeup.py",
    ".github/skills/team-performance-review/SKILL.md": ".claude/scripts/tests/run_stage_hook_build.py",
    ".githooks/pre-push": ".process/scripts/tests/run_commit_check.py",
    ".process/scripts/requirements-instructions.txt": ".process/scripts/tests/run_check_instructions.py",
}.items():
    assert Path(path).is_file(),path
    assert runner in selected(path),(runner,path)
print(len(targets))
"""
            env = dict(HOME=tmp,PATH=os.environ["PATH"],PROCESS_PROJECT_ROOT=str(checkout))
            result = subprocess.run([sys.executable,"-IB","-c",probe,DEVELOPMENT/"kit/scripts/run_checks.py",tmp],
                                    cwd=checkout,env=env,input=json.dumps(sorted(targets)),text=True,capture_output=True,timeout=90)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(int(result.stdout),len(targets))

    def test_project_preflight_and_commit_hooks_follow_the_registered_gate_and_mirrors(self):
        from release_snapshot import staged_project
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        cases = {"run_preflight.py": ("source_file_kinds","train_exemption_and_promotion_runners_are_registered"),
                 "run_githooks.py": ("real_mirror_disagreement_refuses_commit_without_mutating_decisions",
                                     "git_keeps_a_clean_commit_and_refuses_a_closing_one")}
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout, tempfile.TemporaryDirectory() as home:
            env = dict(HOME=home, PATH=os.environ["PATH"], GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            for name, methods in cases.items():
                runner = checkout/".claude/scripts/tests"/name
                flags = [arg for method in methods for arg in ("-k","test_"+method)]
                result = subprocess.run([sys.executable,"-IB",runner,"-v",*flags],cwd=checkout,env=env,
                                        capture_output=True,text=True,timeout=180)
                self.assertEqual(result.returncode,0,result.stderr[-4000:])
                for method in methods:
                    self.assertIn("test_"+method,result.stderr)
                self.assertRegex(result.stderr,r"Ran 2 tests in [\d.]+s\s+OK\s*$")

    def test_registered_forwarders_reach_project_owned_test_cases(self):
        from release_snapshot import staged_project
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout, tempfile.TemporaryDirectory() as tmp:
            env = dict(HOME=tmp,PATH=os.environ["PATH"],TEST_SLOT_DIR=tmp,TEST_SLOT_LOAD="0")
            selection = """import json,runpy
p=runpy.run_path(".claude/scripts/preflight.py")
folder=".process/scripts/tests"
print(json.dumps([folder+"/"+name for name in p["runner_names"](".",folder) if folder+"/"+name in p["RUNNER_INPUTS"]]))
"""
            selected = json.loads(subprocess.check_output([sys.executable,"-IB","-c",selection],cwd=checkout,env=env))
            for spec in sorted((DEVELOPMENT/"tests/contracts").glob("T__carried__scripts__tests__run_*.json")):
                case = json.loads(spec.read_bytes())
                if "projectRunner" not in case:
                    continue
                with self.subTest(runner=case["entry"]):
                    entry = ".process/"+case["entry"]
                    self.assertIn(entry,selected)
                    self.assertTrue((checkout/case["projectRunner"]).is_file())
                    shutil.copy2(DEVELOPMENT/"tests/carried"/case["entry"],checkout/entry)
                    project_source = DEVELOPMENT/"tests/carried"/case["projectRunner"].removeprefix(".process/")
                    if project_source.is_file():
                        shutil.copy2(project_source,checkout/case["projectRunner"])
                    result = subprocess.run([sys.executable,"-IB",checkout/entry,"-v",case["projectCase"]],
                                            cwd=checkout,env=env,capture_output=True,text=True,timeout=120)
                    self.assertEqual(result.returncode,0,result.stderr[-1800:])
                    self.assertIn(case["projectCase"].split(".")[-1]+" (",result.stderr)
                    self.assertRegex(result.stderr,r"(?m)^Ran 1 test in [\d.]+s\n\nOK$")

    def test_legacy_claude_test_commands_run_the_selected_case_through_the_moved_runner(self):
        from release_snapshot import staged_project
        source = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        cases = {
            "run_check_mirrors": "ArgumentTests.test_bad_arguments_print_the_usage_and_exit_2",
            "run_set_status": "ArgumentTests.test_done_ready_and_not_ready_are_refused_in_any_case_without_gh_calls",
            "run_heavy_lane": "AdmitTests.test_a_freed_slot_is_the_one_the_next_holder_takes",
            "run_run_checks": "ProjectChecksTests.test_custom_gate_command_and_working_folder_are_used",
        }
        with staged_project(DEVELOPMENT,source,BASELINE) as checkout, tempfile.TemporaryDirectory() as tmp:
            env = dict(HOME=tmp,PATH=os.environ["PATH"],TEST_SLOT_DIR=tmp,TEST_SLOT_LOAD="0")
            for name,case in cases.items():
                with self.subTest(name=name):
                    wrapper = checkout/".claude/scripts/tests"/(name+".py")
                    target = checkout/".process/scripts/tests"/wrapper.name
                    run = subprocess.run([sys.executable,"-IB",wrapper,"-v",case],cwd=checkout,env=env,
                                         capture_output=True,text=True,timeout=120)
                    self.assertEqual(run.returncode,0,run.stderr)
                    self.assertIn(case.split(".")[-1],run.stderr)
                    self.assertRegex(run.stderr,r"(?m)^Ran 1 test in [\d.]+s\n\nOK$")
                    backup = target.rename(target.with_suffix(".held"))
                    try:
                        absent = subprocess.run([sys.executable,"-IB",wrapper,"-v",case],cwd=checkout,env=env,
                                                capture_output=True,text=True,timeout=15)
                        self.assertNotEqual(absent.returncode,0)
                        self.assertIn(target.name,absent.stderr)
                    finally:
                        backup.rename(target)
            probe = ("import sys;sys.path.insert(0,sys.argv[1]);import run_set_status as f;"
                     "print(f.__file__);assert callable(f.run)")
            location = subprocess.check_output([sys.executable,"-IB","-c",probe,wrapper.parent],env=env,text=True)
            self.assertEqual(Path(location.strip()).resolve(),checkout/".process/scripts/tests/run_set_status.py")

    def run_project_suite(self,filename,expected):
        from release_snapshot import staged_project
        source = Path(os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]).resolve(strict=True)
        with staged_project(DEVELOPMENT,source,BASELINE) as checkout,tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git","init","-q",checkout],check=True)
            scripts = checkout/".process/scripts"
            runner = scripts/"tests"/filename
            carried = DEVELOPMENT/"tests/carried/scripts/tests"/filename
            suite_home = root
            if carried.is_file() and runner.read_bytes() != carried.read_bytes():
                # A portable fixture may use a different installation layout. First
                # exercise the project's own suite with its own helpers and exports.
                suite_home = root / "project-home"
                shutil.copytree(DEVELOPMENT / "kit", suite_home / ".process")
                result = subprocess.run([sys.executable,"-IB",runner],cwd=checkout,
                                        env=dict(os.environ,HOME=str(suite_home),DIRECTOR_SETTINGS_DIR=str(root/"settings")),
                                        capture_output=True,text=True,timeout=900)
                output = result.stdout + result.stderr
                self.assertEqual(result.returncode,0,output[-4000:])
                self.assertRegex(output,r"(?m)^Ran [1-9]\d* tests? in [\d.]+s\s+OK(?: \(skipped=\d+\))?$")
            if filename == "run_set_status.py":
                config = checkout/".process/project.json"
                original = config.read_bytes()
                try:
                    config.write_text("{}")
                    for name in ("set-status.sh","set_status.py"):
                        spec = DEVELOPMENT/"tests/contracts"/("K__scripts__"+name+".json")
                        command = [sys.executable,"-IB",scripts/name] if name.endswith(".py") else [scripts/name]
                        for case in json.loads(spec.read_bytes())["cases"]:
                            result = subprocess.run(command+case["argv"],cwd=checkout,env=dict(PATH=os.defpath,HOME=tmp),
                                                    capture_output=True,text=True,timeout=15)
                            self.assertEqual((result.returncode,result.stdout,result.stderr),
                                             (case["status"],case["stdout"],case["stderr"]))
                finally:
                    config.write_bytes(original)
            for name in ("row-timing","row-timing.py","sql-lease","sql-lease.py","heavy-lock","heavy-lock.py",
                         "row-runner","row-runner.py","qa-matrix.sh","qa-matrix.py","suite-split","suite-split.py",
                         "qa-gate-check","qa-gate-check.py","queue-sim","queue-sim.py",
                         "baseline-compare","baseline-compare.py","baseline-bugs","baseline-bugs.py","set-status.sh","set_status.py",
                         "launch-rules","launch-rules.py","test-slot","test_slot.py",
                         "check-mirrors.sh","check_mirrors.py","check-test-switches.sh","check_test_switches.py",
                         "check-instructions.sh","check_instructions.py","instruction_env.py","requirements-instructions.txt",
                         "complete-check","complete-check.py","run-cleanup","run-cleanup.py","run_resources.py",
                         "manual-ops-audit","manual_ops_audit.py",
                         "plan-tab","plan_tab.py","plan-review","plan_review.py",
                         "heavy-lane.sh","heavy_lane.py","run-checks.sh","run_checks.py",
                         "director_settings.py","task_cap.py","hot-files","hot-files.py","ready-check","ready-check.py",
                         "review-queue","review-queue.py",
                         "merge-replay","merge-replay.py","review-scope","review-scope.py",
                         "gh_process.py","train_project.py","criteria","criteria.py","trunk-check","trunk-check.py",
                         "provenance-claims","provenance-claims.py","provenance-check","provenance-check.py",
                         "provenance-locate","provenance-locate.py"):
                hosted = DEVELOPMENT / "integration/multipli/.process/scripts" / name
                if name in {"check-instructions.sh","check_instructions.py","check-test-switches.sh",
                            "check_test_switches.py","requirements-instructions.txt","instruction_env.py",
                            "complete-check","complete-check.py","heavy-lock","heavy-lock.py",
                            "baseline-compare","baseline-compare.py","baseline-bugs","baseline-bugs.py",
                            "launch-rules","launch-rules.py","merge-replay","merge-replay.py","queue-sim","queue-sim.py",
                            "review-scope","review-scope.py","trunk-check","trunk-check.py",
                            "qa-matrix.sh","qa-matrix.py","plan-tab","plan_tab.py","test-slot","test_slot.py",
                            "row-runner","row-runner.py","suite-split","suite-split.py","run-cleanup","run-cleanup.py",
                            "qa-gate-check","qa-gate-check.py","hot-files","hot-files.py","ready-check","ready-check.py",
                            "row-timing","row-timing.py","review-queue","review-queue.py"}:
                    self.assertEqual(hosted.read_bytes(), (DEVELOPMENT/"kit/scripts"/name).read_bytes())
                    shutil.copy2(hosted, scripts/name)
                else:
                    shutil.copy2(DEVELOPMENT/"kit/scripts"/name,scripts/name)
            stem = filename.removeprefix("run_").removesuffix(".py").replace("_","-")
            if stem in {"check-instructions","check-test-switches"}:
                for name in (stem+".sh",stem.replace("-","_")+".py"):
                    spec = DEVELOPMENT/"tests/contracts"/("overlay__.process__scripts__"+name+".json")
                    case = json.loads(spec.read_bytes())
                    self.assertEqual(case["entry"],".process/scripts/"+name)
                    shared = json.loads((spec.parent/case["uses"]).read_bytes())
                    self.assertEqual(shared["path"],"K/scripts/"+name)
                    command = [sys.executable,"-IB",scripts/name] if name.endswith(".py") else [scripts/name]
                    refused = subprocess.run(command+["extra","extra"],cwd=checkout,capture_output=True,text=True,timeout=15)
                    self.assertEqual(refused.returncode,2,refused.stderr)
                    self.assertIn("usage:", refused.stderr.lower())
            if stem in {"baseline-bugs","baseline-compare","launch-rules","merge-replay","queue-sim","review-scope","trunk-check",
                        "qa-matrix","qa-gate-check","run-cleanup","test-slot","suite-split","row-runner",
                        "hot-files","ready-check","review-queue","row-timing"}:
                wrapper = "qa-matrix.sh" if stem=="qa-matrix" else stem
                body = "test_slot.py" if stem=="test-slot" else stem+".py"
                for name in (wrapper,body):
                    published = scripts/name
                    spec = DEVELOPMENT/"tests/contracts"/("K__scripts__"+name+".json")
                    refusal = json.loads(spec.read_bytes())["refusal"]
                    cli = [sys.executable,"-IB",published] if name.endswith(".py") else [published]
                    refused = subprocess.run(cli+refusal["argv"],cwd=checkout,env=dict(PATH=os.defpath,HOME=tmp),
                                             capture_output=True,text=True,timeout=15)
                    self.assertEqual(refused.returncode,refusal["status"],refused.stderr)
                    self.assertIn(refusal["usage"],refused.stderr)
            if filename=="run_heavy_lane.py":
                self.assertEqual((DEVELOPMENT/"tests/carried/project/tests"/filename).read_bytes(),
                                 (checkout/".process/project/tests"/filename).read_bytes())
            if filename=="run_heavy_lock.py":
                self.assertEqual(carried.read_bytes(),(DEVELOPMENT/"kit/scripts/tests"/filename).read_bytes())
            if filename in {"run_launch_rules.py", "run_plan_tab.py", "run_check_instructions.py", "run_criteria.py",
                            "run_test_slot.py", "run_merge_replay.py", "run_qa_matrix_timing.py",
                            "run_complete_check.py", "run_row_runner.py", "run_review_queue.py", "run_heavy_lock.py",
                            "run_qa_matrix.py", "run_qa_slots.py", "run_suite_split.py", "run_sql_lease.py",
                            "run_check_mirrors.py"}:
                self.assertEqual(runner.read_bytes(),carried.read_bytes(),"installed suite differs from its verified source")
            elif carried.exists():
                shutil.copy2(carried,runner)
            if filename in {"run_trunk_check.py","run_provenance_locate.py"}:
                caller = str(runner.relative_to(checkout))
                with (DEVELOPMENT/"register/callers.tsv").open() as stream:
                    targets = [row["target"] for row in csv.DictReader(stream,delimiter="\t") if row["caller"]==caller]
                self.assertEqual(len(targets),8)
                for name in targets:
                    published = checkout/name
                    source_copy = (carried if name == caller else DEVELOPMENT/"integration/multipli"/name)
                    original = (source_copy.read_bytes() if source_copy.is_file() else
                                subprocess.check_output(["git","-C",source,"show",BASELINE+":"+name]))
                    self.assertEqual(published.read_bytes(),original,name)
            if filename == "run_merge_replay.py":
                for name in ("merge-replay-cases.json","merge-replay-old-step-two.json"):
                    original = runner.parent/"fixtures"/name
                    exported = carried.parent/"fixtures"/name
                    self.assertEqual(original.read_bytes(),exported.read_bytes())
                    shutil.copy2(exported,original)
            if filename == "run_queue_sim.py":
                contract = DEVELOPMENT/"tests/contracts/T__carried__scripts__tests__queue_sim_signal_launcher.py.json"
                values = json.loads(contract.read_bytes())
                self.assertEqual(values["nativeSuite"],filename)
                helper = DEVELOPMENT/"tests/carried"/values["entry"]
                published = runner.parent/helper.name
                self.assertEqual(published.read_bytes(),helper.read_bytes())
                for boundary in values["boundaries"]:
                    self.assertIn('self.assertAllocationInterrupted("'+boundary+'")',runner.read_text())
                shutil.copy2(helper,published)
            contract_file = DEVELOPMENT / "tests/contracts" / ("T__carried__scripts__tests__" + filename + ".json")
            if contract_file.exists():
                suite = json.loads(contract_file.read_bytes())
                self.assertEqual(DEVELOPMENT / "tests/carried" / suite["entry"], carried)
                self.assertEqual(suite["tests"], expected)
            fake = carried.parent/("fake-gh-"+runner.stem.removeprefix("run_").replace("_","-"))
            if fake.is_dir():
                shutil.copytree(fake,runner.parent/fake.name,dirs_exist_ok=True)
            if filename=="run_manual_ops_audit.py":
                fixture = Path(suite["fixture"])
                preserved = DEVELOPMENT / "tests/carried/scripts/tests" / fixture
                self.assertEqual(preserved.read_bytes(), (runner.parent / fixture).read_bytes())
                shutil.copy2(preserved, runner.parent / fixture)
                for name in ("manual-ops-audit", "manual_ops_audit.py"):
                    hosted = DEVELOPMENT / "integration/multipli/.process/scripts" / name
                    self.assertEqual(hosted.read_bytes(), (scripts / name).read_bytes())
                    shutil.copy2(hosted, scripts / name)
                probe = """import runpy
preflight = runpy.run_path(".claude/scripts/preflight.py")
assert "run_manual_ops_audit.py" in preflight["runner_names"](".", ".process/scripts/tests")
"""
                subprocess.run([sys.executable, "-IB", "-c", probe], cwd=checkout, check=True)
                checklist=".process/project/manual-ops-checklist.md"
                self.assertIn(".process/scripts/manual-ops-audit", (checkout/checklist).read_text())
                self.assertFalse((checkout/".process/workflows/task-pane.md").exists())
                self.assertTrue((checkout/".process/workflows/herdr-task-session.md").is_file())
            if filename in {"run_check_mirrors.py","run_manual_ops_audit.py"}:
                # These gates inspect the tracked project inventory or its committed clone.
                subprocess.run(["git","add","."],cwd=checkout,capture_output=True,check=True)
                subprocess.run(["git","-c","core.hooksPath=/dev/null","-c","user.name=Fixture",
                                "-c","user.email=fixture@localhost","commit","-qm","Freeze adopted project"],
                               cwd=checkout,capture_output=True,check=True)
            env = dict(os.environ,HOME=str(suite_home),DIRECTOR_SETTINGS_DIR=str(root/"settings"))
            if filename == "run_review_queue.py":
                env["PROCESS_VETTING_KIT"] = str(DEVELOPMENT/"kit")
            env.pop("PROCESS_PROJECT_ROOT",None)
            reports = vetting_dir(DEVELOPMENT)/"reports/project-adoption"
            reports.mkdir(parents=True,exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=reports,prefix=runner.stem+"-",suffix=".log",
                                             mode="w+",encoding="utf-8",delete=False) as log:
                if contract_file.exists() or filename=="run_heavy_lock.py":
                    probe = """import os,runpy,sys
cmd = runpy.run_path(".process/scripts/run_checks.py")
runner, log = sys.argv[1:]
parent,name = os.path.split(runner)
assert name in cmd["preflight"].runner_names(".",parent)
assert runner in cmd["preflight"].RUNNER_INPUTS
assert cmd["wanted"](runner, [".process/project.json"])
assert not cmd["wanted"](runner, ["unrelated-fixture.txt"])
sys.exit(0 if cmd["run_runner"]("process/"+name,runner,log) else 1)
"""
                    supervised = dict(env, TEST_SLOT_DIR=str(root/"slots"), TEST_SLOT_LOAD="0")
                    run = subprocess.run([sys.executable,"-IB","-c",probe,str(runner.relative_to(checkout)),log.name],
                                         cwd=checkout,env=supervised,stderr=subprocess.PIPE,timeout=900)
                    self.assertEqual(run.returncode, 0, run.stderr.decode() + Path(log.name).read_text()[-4000:])
                else:
                    run = subprocess.run([sys.executable,"-IB",runner,"-v"],cwd=checkout,env=env,
                                         stdout=log,stderr=subprocess.STDOUT,timeout=900)
                log.seek(0)
                output = log.read()
            self.assertEqual(run.returncode,0,output[-8000:])
            self.assertIn(f"Ran {expected} tests in",output)
            self.assertRegex(output,rf"(?m)^Ran {expected} tests in [\d.]+s\n\nOK(?: \(skipped=\d+\))?$",log.name)

    def test_native_test_slot_admission_with_the_packaged_wrapper(self):
        self.run_project_suite("run_test_slot.py",17)

    def test_test_slot_runs_the_documented_criteria_command(self):
        from release_snapshot import staged_project
        with staged_project(DEVELOPMENT, os.environ["PROCESS_VETTING_MULTIPLI_CLONE"], BASELINE) as checkout, tempfile.TemporaryDirectory() as tmp:
            entry = checkout / ".process/scripts/test-slot"
            command = "python3 -I -B .process/scripts/tests/run_criteria.py"
            self.assertIn("test-slot "+command, entry.read_text())
            result = subprocess.run([entry, *command.split()], cwd=checkout, text=True, capture_output=True,
                                    env=dict(PATH=os.environ["PATH"], HOME=tmp, TEST_SLOT_DIR=tmp+"/slots", TEST_SLOT_LOAD="0"),
                                    timeout=90)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertRegex(result.stderr, r"Ran 46 tests in [\d.]+s\s+OK\s*$")

    def test_native_project_mirror_pairs_with_the_packaged_checker(self):
        self.run_project_suite("run_check_mirrors.py",52)

    def test_native_project_test_switches_with_the_packaged_checker(self):
        self.run_project_suite("run_check_test_switches.py",56)

    def test_native_project_instructions_with_the_packaged_checker(self):
        self.run_project_suite("run_check_instructions.py",46)

    def test_native_project_heavy_lane_with_the_packaged_runner(self):
        self.run_project_suite("run_heavy_lane.py",232)

    def test_native_manual_operations_inventory(self):
        self.run_project_suite("run_manual_ops_audit.py",88)

    def test_project_checklist_detects_changed_agent_skill_and_role_files(self):
        from release_snapshot import staged_project
        source = ".process/project/manual-ops-checklist.md"
        overlay = DEVELOPMENT / "integration/multipli"
        with staged_project(DEVELOPMENT, os.environ["PROCESS_VETTING_MULTIPLI_CLONE"], BASELINE) as checkout:
            subprocess.run(["git","init","-q",checkout],check=True)
            subprocess.run(["git","-C",checkout,"add",".claude",".process"],capture_output=True,check=True)
            command = [checkout / ".process/scripts/manual-ops-audit", "checklist", checkout / source,
                       "--root", checkout]
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
            self.assertIn("79 rows, 0 failed", result.stdout)
            checklist = (checkout / source).read_text()
            with (DEVELOPMENT / "register/callers.tsv").open() as stream:
                audited = {r["target"] for r in csv.DictReader(stream,delimiter="\t") if r["caller"]==source}
            targets = {p for p in audited if p.endswith(".md") and "`"+p+"` (" in checklist}
            commands = {p for p in audited if "- script: `"+p+"`" in checklist}
            self.assertGreaterEqual(len(targets), 43)
            for target in targets:
                path = checkout / target
                if (overlay/target).is_file():
                    self.assertEqual(path.read_bytes(), (overlay / target).read_bytes())
                with path.open("a", encoding="utf-8") as stream:
                    stream.write("\nfixture changed the audited file\n")
            self.assertGreaterEqual(len(commands),12)
            for target in commands:
                self.assertTrue(os.access(checkout/target,os.X_OK),target)
                (checkout/target).unlink()
            failed = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(failed.returncode, 1, failed.stderr)
            for target in targets:
                self.assertIn(target + " holds ", failed.stdout)
            for target in commands:
                self.assertIn("script "+target+" does not exist",failed.stdout)

    def test_archived_manual_inventory_paths_resolve_at_its_source_revision(self):
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        revision = "82cc1f5463e73459d3338c2aa71bd2a9521ed90e"
        relative = "scripts/tests/fixtures/manual-ops/inventory-82cc1f546.md"
        original = ".process/" + relative
        evidence = (DEVELOPMENT / "tests/carried" / relative).read_bytes()
        self.assertEqual(evidence, subprocess.check_output(["git", "-C", repository, "show", BASELINE+":"+original]))
        with (DEVELOPMENT / "register/callers.tsv").open() as stream:
            targets = {r["target"] for r in csv.DictReader(stream, delimiter="\t") if r["caller"] == original}
        self.assertEqual(len(targets), 56)
        tree = subprocess.check_output(["git", "-C", repository, "ls-tree", "-r", "-z", "--name-only", revision])
        files = set(tree.decode().split("\0"))
        for name in targets:
            with self.subTest(name=name):
                self.assertIn(name.encode(), evidence)
                self.assertIn(name, files)

    def test_native_herdr_plan_tab(self):
        self.run_project_suite("run_plan_tab.py",62)

    def test_native_project_suite_selection_with_the_packaged_runner(self):
        from release_snapshot import staged_project
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout, tempfile.TemporaryDirectory() as home:
            scripts = checkout/".process/scripts"
            for name in ("run-checks.sh","run_checks.py","heavy-lock","heavy-lock.py","qa-matrix.py","test-slot","test_slot.py"):
                shutil.copy2(DEVELOPMENT/"kit/scripts"/name,scripts/name)
            body = ".process/project/tests/run_run_checks.py"
            self.assertEqual((checkout/body).read_bytes(),subprocess.check_output(["git","-C",repository,"show",BASELINE+":"+body]))
            with (DEVELOPMENT/"register/callers.tsv").open() as stream:
                targets = [row["target"] for row in csv.DictReader(stream,delimiter="\t") if row["caller"]==body]
            for name in targets:
                with self.subTest(target=name):
                    path = checkout/name
                    self.assertTrue(path.is_file(),name)
                    self.assertTrue(path.resolve().is_relative_to(checkout))
                    overlay = DEVELOPMENT/"integration/multipli"/name
                    if overlay.is_file() and name!=".claude/settings.json":
                        self.assertEqual(path.read_bytes(),overlay.read_bytes())
                    elif name==".process/scripts/qa-matrix.py":
                        self.assertEqual(path.read_bytes(),(DEVELOPMENT/"kit/scripts/qa-matrix.py").read_bytes())
                    else:
                        original = subprocess.check_output(["git","-C",repository,"show",BASELINE+":"+name])
                        self.assertEqual(path.read_bytes(),original)
            forwarder = scripts/"tests/run_run_checks.py"
            env = dict(HOME=home,PATH=os.environ["PATH"],GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM="1")
            run = subprocess.run([sys.executable,"-IB",forwarder],cwd=checkout,env=env,
                                 capture_output=True,text=True,timeout=900)
            self.assertEqual(run.returncode,0,run.stderr[-6000:])
            self.assertRegex(run.stderr,r"Ran 102 tests in [\d.]+s\s+OK\s*$")

    def test_native_project_resource_cleanup_with_the_packaged_runner(self):
        self.run_project_suite("run_run_cleanup.py",50)

    def test_native_task_completion_with_the_packaged_checker(self):
        self.run_project_suite("run_complete_check.py",28)

    def test_pinned_project_row_runner_with_shared_timing(self):
        self.run_project_suite("run_row_runner.py",104)

    def test_pinned_project_sql_lease(self):
        self.run_project_suite("run_sql_lease.py",180)

    def test_project_qa_slot_admission(self):
        self.run_project_suite("run_qa_slots.py",30)

    def test_project_sql_allocator_clock(self):
        self.run_project_suite("run_sql_allocator_clock.py",2)

    def test_project_sql_pool_leases(self):
        self.run_project_suite("run_sql_pool_leases.py",7)

    def test_pinned_heavy_admission(self):
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        name = ".process/scripts/tests/run_heavy_lock.py"
        with (DEVELOPMENT/"register/migration.tsv").open() as stream:
            sources = [row for row in csv.DictReader(stream,delimiter="\t") if row["source"]==name]
        self.assertEqual({row["revision"] for row in sources},{"origin/main","checkout HEAD"})
        def cases(data):
            return {(cls.name,node.name):node for cls in ast.parse(data).body if isinstance(cls,ast.ClassDef)
                    for node in cls.body if isinstance(node,ast.FunctionDef) and node.name.startswith("test_")}
        adopted = cases((DEVELOPMENT/"kit/scripts/tests/run_heavy_lock.py").read_bytes())
        for row in sources:
            raw = subprocess.check_output(["git","-C",repository,"show",row["source revision"]+":"+name])
            self.assertEqual(subprocess.check_output(["git","hash-object","--stdin"],input=raw).decode().strip(),row["blob"])
            for key,node in cases(raw).items():
                if key==("FolderTests","test_a_deny_only_acl_needs_no_lookup"):
                    # The owner may belong to this group. Test deny-only ACL lookup without denying directory inspection.
                    updated = ast.unparse(node).replace("GROUP_PRINCIPAL, DENY, LIST","GROUP_PRINCIPAL, DENY, ADD_FILE")
                    self.assertEqual(updated,ast.unparse(adopted[key]))
                else:
                    self.assertEqual(ast.dump(node),ast.dump(adopted[key]),key)
        self.run_project_suite("run_heavy_lock.py",179)

    def test_pinned_heavy_cleanup(self):
        self.run_project_suite("run_heavy_lock_cleanup.py",6)

    def test_pinned_project_matrix(self):
        self.run_project_suite("run_qa_matrix.py",139)

    def test_pinned_project_matrix_timing(self):
        self.run_project_suite("run_qa_matrix_timing.py",17)

    def test_pinned_project_suite_split(self):
        self.run_project_suite("run_suite_split.py",85)

    def test_pinned_qa_gate(self):
        self.run_project_suite("run_qa_gate_check.py",69)

    def test_pinned_queue_simulation(self):
        self.run_project_suite("run_queue_sim.py",44)

    def test_project_hot_file_claims(self):
        self.run_project_suite("run_hot_files.py",54)

    def test_project_ready_check(self):
        self.run_project_suite("run_ready_check.py",39)

    def test_project_review_queue(self):
        self.run_project_suite("run_review_queue.py",101)
        from release_snapshot import staged_project
        with staged_project(DEVELOPMENT, os.environ["PROCESS_VETTING_MULTIPLI_CLONE"], BASELINE) as repo:
            with tempfile.TemporaryDirectory() as home:
                env = dict(os.environ, HOME=home)
                env.pop("PROCESS_VETTING_KIT", None)
                runner = repo/".process/scripts/tests/run_review_queue.py"
                result = subprocess.run([sys.executable, "-IB", runner, "-k", "hourly_job_entry"],
                                        cwd=repo, env=env, text=True, capture_output=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Ran 1 test", result.stderr)

    def test_project_row_timing(self):
        self.run_project_suite("run_row_timing.py",51)

    def test_baseline_comparison(self):
        self.run_project_suite("run_baseline_compare.py",124)

    def test_baseline_filing(self):
        self.run_project_suite("run_baseline_bugs.py",78)

    def test_status_writer(self):
        self.run_project_suite("run_set_status.py",168)

    def test_launch_admission(self):
        self.run_project_suite("run_launch_rules.py",44)

    def test_landed_merge_replay(self):
        self.run_project_suite("run_merge_replay.py",62)

    def test_focused_review_scope(self):
        self.run_project_suite("run_review_scope.py",49)

    def test_criteria_ledger(self):
        self.run_project_suite("run_criteria.py",46)

    def test_trunk_checks(self):
        self.run_project_suite("run_trunk_check.py",81)

    def test_provenance_claims(self):
        self.run_project_suite("run_provenance_claims.py",167)

    def test_provenance_check(self):
        self.run_project_suite("run_provenance_check.py",171)

    def test_provenance_locate(self):
        self.run_project_suite("run_provenance_locate.py",70)


def load_tests(loader, tests, pattern):
    """This module alone outlasts one hosted job; PROCESS_TEST_SHARD=INDEX/TOTAL runs a slice of its cases."""
    return shard_support.select(tests)
