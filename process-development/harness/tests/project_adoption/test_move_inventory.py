"""Verify the project's retained move inventory against its original Git objects."""
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import runpy
import subprocess
import sys
import tempfile
import unittest

from test_matrix_tools import BASELINE,DEVELOPMENT
from release_snapshot import staged_project


class MoveInventoryTests(unittest.TestCase):
    def test_project_write_guard_and_native_process_profile_keep_their_public_checks(self):
        folder = Path(".claude/scripts/tests")
        with staged_project(DEVELOPMENT, self.root, BASELINE) as checkout, tempfile.TemporaryDirectory() as tmp:
            env = dict(HOME=tmp,PATH=os.defpath,GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM="1")
            for path in (folder/"kit-process-inspection.sb", folder/"probe_write_protection.py",
                         folder/"run_write_protection.py",folder.parent/"write_protection.py"):
                self.assertEqual((checkout/path).read_bytes(),subprocess.check_output(
                    ["git","-C",self.root,"show",BASELINE+":"+str(path)]))
            result = subprocess.run([sys.executable,"-IB",folder/"probe_write_protection.py",checkout],
                                    cwd=checkout,env=env,text=True,capture_output=True)
            self.assertEqual(result.returncode,2,result.stderr)
            self.assertIn("SANDBOX_RUNTIME is unset",result.stdout)
            policy=json.loads((checkout/".process/project.json").read_bytes())["sandbox"]
            settings=json.loads((checkout/policy["settings"]).read_bytes())
            for path in (".process/project/test-stream.sh",".process/scripts/heavy-lock",".process/scripts/test-slot"):
                self.assertTrue((checkout/path).is_file())
                protected_folder="./"+str(Path(path).parent)
                self.assertIn(protected_folder,policy["writeProtected"])
                self.assertIn(protected_folder,settings["sandbox"]["filesystem"]["denyWrite"])
            checks = [(sys.executable,"-IB",folder/"run_write_protection.py","-k","complete_settings_have_no_gaps")]
            for name in ("the_kit_scripts_entry_and_rule_are_these","the_project_json_entry_and_rule_are_these",
                         "the_folder_holds_every_file_the_scripts_import_load_or_run_and_the_runners_test",
                         "the_legacy_check_entry_runs_its_shim_with_heavy_lane_sh_s_flags",
                         "a_writable_file_in_a_subfolder_alone_fails_the_probe_naming_only_it"):
                checks.append((sys.executable,"-IB",folder/"run_write_protection.py","-k",name))
            if sys.platform=="darwin":
                checks.append(("sandbox-exec","-f",folder/"kit-process-inspection.sb",sys.executable,
                               "-IB",folder/"run_heavy_lane_kit.py","-k","same_sandbox_ancestor_needs_no_ps_execution"))
            for command in checks:
                result = subprocess.run(command,cwd=checkout,env=env,text=True,capture_output=True,timeout=60)
                self.assertEqual(result.returncode,0,result.stderr)
                self.assertRegex(result.stderr,r"Ran 1 test in [\d.]+s\s+OK\s*$")

    def test_project_pipeline_resolves_the_original_ddl_entry_for_both_branch_and_pr(self):
        with staged_project(DEVELOPMENT, self.root, BASELINE) as checkout:
            for name in ("branches", "pr"):
                pipeline = checkout/"shared/.azuredevops/pipelines"/(name+".yml")
                entries = re.findall(r"(?m)^\s*filePath: '\$\(Build.SourcesDirectory\)/([^']+)'",pipeline.read_text())
                script, = [p for p in entries if p.endswith("deployDDL.ps1")]
                self.assertEqual(script,"shared/tools/deployDDL.ps1")
                self.assertEqual((checkout/script).read_bytes(),subprocess.check_output(
                    ["git","-C",self.root,"show",BASELINE+":"+script]))
                self.assertFalse((DEVELOPMENT/"kit"/script).exists())

    def test_identity_bootstrap_build_and_validation_follow_the_project_readme(self):
        with staged_project(DEVELOPMENT, self.root, BASELINE) as checkout, tempfile.TemporaryDirectory() as tmp:
            folder = checkout/"shared/tools/identity-worker-bootstrap"
            readme = (folder/"README.md").read_text()
            lines = re.findall(r"^`{3}sh\n(.*?)\n`{3}", readme, re.S | re.M)[0].splitlines()
            immutable = {
                "/absolute/immutable/shared/src/Shared/Shared.csproj": checkout/"shared/src/Shared/Shared.csproj",
                "/absolute/reviewed/api/test/Api.Payments.Tests/ControlledWorkers/Assets/identity":
                    checkout/"api/test/Api.Payments.Tests/ControlledWorkers/Assets/identity",
                "/absolute/reviewed/shared/test/Shared.Tests/Infrastructure": checkout/"shared/test/Shared.Tests/Infrastructure",
            }
            build = shlex.split(lines[0])
            for index, argument in enumerate(build):
                key, sep, value = argument.partition("=")
                if value in immutable:
                    build[index] = key + sep + str(immutable[value])
            self.assertFalse(any("/absolute/" in arg for arg in build))
            env = dict(os.environ, DOTNET_CLI_HOME=tmp, DOTNET_CLI_TELEMETRY_OPTOUT="1", DOTNET_NOLOGO="1",
                       NUGET_PACKAGES=str(Path(tmp)/"packages"))
            cache = Path.home()/".nuget/packages"
            if cache.is_dir():
                build.extend(["--source", str(cache)])
            built = subprocess.run(build, cwd=checkout, env=env, text=True, capture_output=True, timeout=240)
            self.assertEqual(built.returncode, 0, built.stdout[-3000:]+built.stderr)
            validate = shlex.split(lines[1])
            self.assertEqual(validate[:2], ["python3", "shared/tools/identity-worker-bootstrap/validation_tests.py"])
            report = Path(tmp)/"validation-results.json"
            dll = folder/"bin/Debug/net10.0/IdentityWorkerBootstrap.dll"
            run = subprocess.run([sys.executable, "-IB", validate[1], dll, report], cwd=checkout,
                                 env=env, text=True, capture_output=True, timeout=240)
            self.assertEqual(run.returncode, 0, run.stderr[-3000:])
            self.assertRegex(run.stderr, r"Ran [1-9]\d+ tests in [\d.]+s\s+OK\s*$")
            self.assertTrue(json.loads(report.read_bytes()))

    def test_retained_delivery_and_train_suites_run_against_the_staged_project(self):
        cases = {
            "check_mirrors_wrappers": "the_shell_wrapper_gives_the_moved_script_result_and_forwards_its_arguments",
            "delivery_check": "a_closing_target_that_is_not_a_task_is_a_problem_naming_the_pr_the_issue_and_its_type",
            "delivery_exemptions": "a_comment_by_another_account_is_ignored_and_reported",
            "new_issue_train_merge": "a_task_criterion_requiring_the_train_merge_is_refused_naming_it_and_the_rule",
            "set_status_users": "fake_tracker_uses_the_project_beside_its_real_path",
            "select_requirement": "a_blocker_and_a_requirement_on_a_second_page_are_read",
            "train_exemption_flow": "the_daily_merge_promotes_an_a_only_train_and_writes_merged_once",
        }
        with staged_project(DEVELOPMENT, self.root, BASELINE) as checkout, tempfile.TemporaryDirectory() as home:
            env = dict(HOME=home, PATH=os.defpath, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            for relative in ("task_only.py", "fake-gh/gh", "fake-select-gh/gh"):
                path = Path(".claude/scripts/tests") / relative
                self.assertEqual((checkout/path).read_bytes(), subprocess.check_output(
                    ["git", "-C", self.root, "show", BASELINE + ":" + str(path)]))
            for name, case in cases.items():
                with self.subTest(suite=name):
                    runner = Path(".claude/scripts/tests") / ("run_" + name + ".py")
                    result = subprocess.run([sys.executable, "-IB", runner, "-v", "-k", "test_" + case],
                                            cwd=checkout, env=env, capture_output=True, text=True, timeout=120)
                    self.assertEqual(result.returncode, 0, result.stderr[-4000:])
                    self.assertIn("test_" + case, result.stderr)
                    self.assertRegex(result.stderr, r"Ran 1 test in [\d.]+s\s+OK\s*$")

    def test_project_heavy_lane_uses_its_own_fixture_kit(self):
        with staged_project(DEVELOPMENT, self.root, BASELINE) as checkout, tempfile.TemporaryDirectory() as home:
            runner = checkout/".claude/scripts/tests/run_heavy_lane_kit.py"
            slot = checkout/".process/scripts/test-slot"
            env = dict(os.environ, HOME=home, TEST_SLOT_DIR=str(Path(home)/"slots"), TEST_SLOT_LOAD="0")
            result = subprocess.run([slot, "--same-group", sys.executable, "-IB", runner], cwd=checkout,
                                    env=env, capture_output=True, text=True, timeout=600)
            self.assertEqual(result.returncode, 0, result.stderr[-4000:])
            self.assertRegex(result.stderr, r"Ran 100 tests in [\d.]+s\s+OK\s*$")

    def test_project_sql_fixture_guards_run_with_their_own_pool_rows_and_placeholder(self):
        inputs = ("sql_fixture.py", "test_sql_fixture.py", "sql_blocking_capture.py",
                  "test_sql_blocking_capture.py", "session_sql_pool_rows.json",
                  "groups-placeholder/ddl/Groups.1.0.0.sql")
        with staged_project(DEVELOPMENT, self.root, BASELINE) as checkout, tempfile.TemporaryDirectory() as home:
            folder = checkout / "shared/tools"
            for name in inputs:
                path = "shared/tools/" + name
                self.assertEqual((folder / name).read_bytes(), subprocess.check_output(
                    ["git", "-C", self.root, "show", BASELINE + ":" + path]))
            env = dict(HOME=home, PATH=os.defpath)
            result = subprocess.run([sys.executable, "-EB", "-m", "unittest", "-v",
                                     "test_sql_fixture", "test_sql_blocking_capture"], cwd=folder,
                                    env=env, capture_output=True, text=True, timeout=90)
            self.assertEqual(result.returncode, 0, result.stderr[-4000:])
            self.assertRegex(result.stderr, r"Ran [1-9]\d+ tests in [\d.]+s\s+OK\s*$")
            self.assertIn("test_sql_blocking_capture.", result.stderr)
            self.assertIn("test_sql_fixture.", result.stderr)
            for name in ("test_media_authority", "test_media_authority_strength"):
                path = "shared/tools/" + name + ".py"
                self.assertEqual((checkout/path).read_bytes(), subprocess.check_output(
                    ["git", "-C", self.root, "show", BASELINE+":"+path]))
                # A fresh adopted project has no private SQL suite. Both SQL entry points must refuse it.
                case = "MediaAuthoritySqlTests" if name=="test_media_authority" else "MediaRecoveryStrengthTests"
                result = subprocess.run([sys.executable,"-EB","-m","unittest",name+"."+case],
                                        cwd=folder,env=env,capture_output=True,text=True,timeout=30)
                self.assertEqual(result.returncode,1)
                self.assertIn("MULTIPLI_MEDIA_AUTHORITY_SUITE must name the suite.json",result.stderr)
                self.assertIn("Ran 0 tests",result.stderr)
            guards = subprocess.run([sys.executable,"-EB","-m","unittest","test_media_authority.MediaActorGuardTests"],cwd=folder,env=env,
                                    capture_output=True,text=True,timeout=30)
            self.assertEqual(guards.returncode,0,guards.stderr)
            self.assertRegex(guards.stderr,r"Ran 6 tests in [\d.]+s\s+OK\s*$")

    def test_project_web_launchers_keep_their_native_tests_and_package_entry_points(self):
        with staged_project(DEVELOPMENT,self.root,BASELINE) as checkout, tempfile.TemporaryDirectory() as tmp:
            web = checkout/"web"
            project_scripts = ("clock-lint-cold-start.test.mjs","local-development-packet.d.mts",
                               "local-development-packet.mjs","local-development.mjs","local-development.test.mjs",
                               "playwright.d.mts","playwright.mjs")
            for name in ("package.json","app/package.json","web/package.json",*("web/scripts/"+n for n in project_scripts)):
                self.assertEqual((checkout/name).read_bytes(),subprocess.check_output(["git","-C",self.root,"show",BASELINE+":"+name]))
                self.assertFalse((DEVELOPMENT/"kit"/name).exists())
            scripts = json.loads((checkout/"package.json").read_bytes())["scripts"]
            self.assertEqual(scripts["dev:local:web"],"node web/scripts/local-development.mjs")
            settings = json.loads((checkout/".claude/settings.json").read_bytes())
            self.assertEqual(settings["env"]["DOTNET_SYSTEM_NET_DISABLEIPV6"], "1")
            self.assertIn("node scripts/playwright.mjs",json.loads((web/"package.json").read_bytes())["scripts"]["test:e2e"])
            self.assertEqual(json.loads((checkout/"app/package.json").read_bytes())["scripts"]["test"],"vitest run")
            # Use private dependencies so Vitest and its bundler can safely write caches.
            # On prepared machines a filesystem clone avoids downloading the same lockfile twice.
            env = dict(os.environ,HOME=tmp,CI="1",NEXT_TELEMETRY_DISABLED="1")
            source = Path(self.root)
            if (source/"pnpm-lock.yaml").read_bytes()==(checkout/"pnpm-lock.yaml").read_bytes() and all(
                    (source/p).is_dir() for p in ("node_modules/.pnpm","web/node_modules")):
                for path in ("node_modules","web/node_modules"):
                    flags = ["-cR"] if sys.platform=="darwin" else ["-a","--reflink=auto"]
                    subprocess.run(["cp",*flags,source/path,checkout/path],check=True)
            else:
                subprocess.run(["pnpm","install","--frozen-lockfile","--ignore-scripts","--store-dir",Path(tmp)/"store"],
                               cwd=checkout,env=env,timeout=600,check=True,capture_output=True)
            for name in ("local-development.test.mjs","clock-lint-cold-start.test.mjs"):
                result = subprocess.run(["node","--test","--test-reporter=tap","scripts/"+name],cwd=web,env=env,
                                        capture_output=True,text=True,timeout=100)
                self.assertEqual(result.returncode,0,result.stdout[-3000:]+result.stderr)
                self.assertRegex(result.stdout,r"(?m)^# pass [1-9]\d*$")
                self.assertIn("# skipped 0",result.stdout.splitlines())
            contracts = """import {absoluteManifest,matrixOutputDirectory} from './scripts/playwright.mjs';
import assert from 'node:assert/strict';
assert.throws(()=>absoluteManifest('relative'));
assert.equal(matrixOutputDirectory('/tmp/fixture',['--list']),undefined);
const first=matrixOutputDirectory('/tmp/fixture',[]);
assert.notEqual(first,matrixOutputDirectory('/tmp/fixture',[]));"""
            subprocess.run(["node","--input-type=module","-e",contracts],cwd=web,env=env,check=True,capture_output=True)
            types = """import {absoluteManifest,matrixOutputDirectory} from './scripts/playwright.mjs';
import {originPortOffset,localOrigin,readLocalDevelopmentPacket} from './scripts/local-development-packet.mjs';
const directory: string | undefined = matrixOutputDirectory(absoluteManifest('/tmp/fixture'),[]);
const offset: number | undefined = originPortOffset(localOrigin(44443));
const packet: unknown = readLocalDevelopmentPacket('fixture');"""
            (web/"fixture-contract.mts").write_text(types)
            subprocess.run([web/"node_modules/.bin/tsc","--noEmit","--skipLibCheck","--strict","--module","nodenext",
                            "--ignoreConfig","fixture-contract.mts"],cwd=web,env=env,check=True,capture_output=True)
            # Reuse the installed Playwright browser binary with a private browser profile.
            browser_path = subprocess.check_output(
                ["node","-p","require('@playwright/test').chromium.executablePath()"],
                cwd=web, text=True).strip()
            registry = next(p.parent for p in Path(browser_path).parents if p.name.startswith("chromium-"))
            browser_env = dict(env, PLAYWRIGHT_BROWSERS_PATH=str(registry), TMPDIR=tmp)
            result = subprocess.run([sys.executable, "-IB", ".claude/scripts/tests/integration_capture_screens.py"],
                                    cwd=checkout, env=browser_env, capture_output=True, text=True, timeout=360)
            self.assertEqual(result.returncode, 0, result.stderr[-4000:])
            self.assertRegex(result.stderr, r"Ran 9 tests in [\d.]+s\s+OK\s*$")

    def test_historical_herdr_contracts_replay_only_in_their_disposable_source_revision(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snapshot = root/"source"
            snapshot.mkdir()
            archive = root/"source.tar"
            subprocess.run(["git","-C",self.root,"archive","--output="+str(archive),BASELINE],check=True)
            subprocess.run(["tar","-xf",archive,"-C",snapshot],check=True)
            env = dict(HOME=tmp,PATH=os.defpath,GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM="1")
            native = (("adapters/herdr/tests/run_herdr_adapter.py",47),("adapters/herdr/tests/run_director_guards.py",44),
                      ("scripts/tests/run_director_state.py",113),("scripts/tests/run_plan_review.py",167))
            for path, count in native:
                name = Path(path).name
                with self.subTest(suite=name):
                    runner = snapshot/".process"/path
                    if name == "run_herdr_adapter.py":
                        for relative in (".claude/scripts/state.sh", ".process/scripts/plan-review"):
                            self.assertIn(relative,runner.read_text())
                            self.assertTrue((snapshot/relative).is_file())
                    result = subprocess.run([sys.executable,"-IB",runner],cwd=snapshot,env=env,
                                            text=True,capture_output=True,timeout=900)
                    self.assertEqual(result.returncode,0,result.stderr[-3500:])
                    self.assertRegex(result.stderr,rf"Ran {count} tests in [\d.]+s\s+OK\s*$")

    def test_pinned_web_build_files_remain_with_the_project_and_keep_the_native_check(self):
        names = ("package.json","scripts/build-process.js","scripts/prerender.js","scripts/scripts.js",
                 "scripts/remove-script-references.js","scripts/tests/remove-script-references.node-test.js")
        with staged_project(DEVELOPMENT,self.root,BASELINE) as checkout:
            folder = checkout/"web.pinned"
            for name in names:
                original = subprocess.check_output(["git","-C",self.root,"show",BASELINE+":web.pinned/"+name])
                self.assertEqual((folder/name).read_bytes(),original)
                self.assertFalse((DEVELOPMENT/"kit/web.pinned"/name).exists())
                if name.endswith(".js"):
                    subprocess.run(["node","--check",name],cwd=folder,capture_output=True,check=True)
            commands = json.loads((folder/"package.json").read_bytes())["scripts"]
            self.assertIn("node scripts/prerender.js && node scripts/build-process.js",commands["build:static"])
            result = subprocess.run(["node","--test","--test-reporter=tap",names[-1]],cwd=folder,
                                    capture_output=True,text=True,timeout=60)
            self.assertEqual(result.returncode,0,result.stderr+result.stdout[-1000:])
            self.assertRegex(result.stdout,r"(?m)^# pass [1-9][0-9]*$")
            self.assertIn("# fail 0",result.stdout.splitlines())
            self.assertIn("# skipped 0",result.stdout.splitlines())

    def test_sql_pair_history_retains_its_receipts_and_resolves_its_recovery_instructions(self):
        folder = ".process/project/sql-pair"
        original = subprocess.check_output(["git", "-C", self.root, "ls-tree", "-r", "--name-only",
                                            BASELINE, "--", folder], text=True).splitlines()
        self.assertEqual(len(original), 12)
        with staged_project(DEVELOPMENT, self.root, BASELINE) as checkout:
            for name in original:
                record = checkout/name
                self.assertEqual(record.read_bytes(), subprocess.check_output(
                    ["git", "-C", self.root, "show", BASELINE+":"+name]))
                if record.suffix == ".json":
                    self.assertIsInstance(json.loads(record.read_bytes()), dict)
                else:
                    for link in re.findall(r"\]\(([^()]+)\)", record.read_text()):
                        target = link.partition("#")[0]
                        if target and "://" not in target:
                            resolved = (record.parent/target).resolve()
                            self.assertTrue(resolved.is_relative_to(checkout))
                            self.assertTrue(resolved.is_file(), (name, target))
            historical = json.loads((checkout/folder/"2201-quality-provenance.json").read_bytes())
            self.assertIn("historical G8 remains FAIL", historical["classification"])
            guide = (checkout/".process/workflows/historical-archive.md").read_text()
            regression = json.loads((checkout/folder/"2201-volume-regression-evidence.json").read_bytes())
            for field, route, revision in (
                ("runtime_sha256", "mutant_edit", regression["reviewed_head"]),
                ("test_sha256", "test_edit", "715b80718295b5323e1979cc0c429e4e8d95ca39"),
            ):
                name = regression[route]["path"]
                blob = subprocess.check_output(["git", "-C", self.root, "show", revision+":"+name])
                self.assertEqual(hashlib.sha256(blob).hexdigest(), regression[field], name)
            portability = json.loads((checkout/folder/"2201-portability-evidence.json").read_bytes())
            self.assertIn("earlier working tree",guide)
            self.assertEqual(set(portability["files"]),{
                ".process/project/tests/run_sql_pair_state.py",".process/scripts/tests/run_sql_pair_state.py",
                ".process/project/sql_pair_state.py",".claude/scripts/preflight.py",folder+"/recovery.md"})
            for digest in portability["files"].values():
                self.assertRegex(digest,r"^[0-9a-f]{64}$")
            inventory = json.loads((checkout/folder/"2201-historical-inventory.json").read_bytes())
            self.assertEqual(set(inventory["sources"]),{".process/project/sql_pair.py",".process/project/heavy_lane.py"})
            self.assertEqual({row["file"] for row in inventory["rows"] if row["file"].endswith(".py")},
                             set(inventory["sources"]))
            self.assertTrue(any(".process/scripts/sql-lease.py" in row["expression"] for row in inventory["rows"]))
            self.assertEqual(len(inventory["rows"]),inventory["count"])
            for name, field, revision in (
                ("source-fix-evidence", "files", "e0e583796e816ff956b134eaa85233bebd8723ec"),
                ("publication-provenance", "approved_hashes", "e0e583796e816ff956b134eaa85233bebd8723ec"),
                ("quality-provenance", "hashes", "01c1ffbf6104b681d1e1eae4d216a50debf8d569"),
            ):
                receipt = json.loads((checkout/folder/("2201-"+name+".json")).read_bytes())
                self.assertIn(revision, guide)
                self.assertEqual(len(receipt[field]), 5)
                for target, digest in receipt[field].items():
                    blob = subprocess.check_output(["git", "-C", self.root, "show", revision+":"+target])
                    self.assertEqual(hashlib.sha256(blob).hexdigest(), digest, target)

    def test_hosted_issue_forms_preserve_the_required_fields_and_process_template_routes(self):
        with staged_project(DEVELOPMENT, self.root, BASELINE) as project:
            folder = project/".github/ISSUE_TEMPLATE"
            def form(name):
                path = folder/(name+".yml")
                self.assertEqual(path.read_bytes(), subprocess.check_output(
                    ["git", "-C", self.root, "show", BASELINE+":"+path.relative_to(project).as_posix()]))
                return json.loads(subprocess.check_output(["ruby", "-ryaml", "-rjson", "-e",
                    "puts JSON.generate(YAML.safe_load(File.read(ARGV.fetch(0))))", path]))
            self.assertEqual(form("config"), {"blank_issues_enabled": True})
            for kind, label, required in (("bug", "bug", ["summary","steps","expected","actual"]),
                                          ("feature", "enhancement", ["outcome","acceptance"])):
                data = form(kind)
                self.assertEqual(data["labels"], [label])
                self.assertEqual([f["id"] for f in data["body"] if f.get("validations", {}).get("required")], required)
            for kind in ("bug", "feature", "requirement"):
                template = project/".process/templates"/(kind+"-issue.md")
                target = ".github/ISSUE_TEMPLATE/"+("bug" if kind == "bug" else "feature")+".yml"
                if kind != "feature":  # main's Feature template points at the installed kit, not the form
                    self.assertIn(target, template.read_text())
                self.assertTrue((project/target).is_file())
            task = ".process/templates/task-issue.md"
            self.assertIn(task, (folder/"feature.yml").read_text())
            self.assertIn("### Acceptance criteria", (project/task).read_text())

    def test_project_context_index_preserves_its_links_and_excludes_ignored_material(self):
        with staged_project(DEVELOPMENT, self.root, BASELINE) as project:
            expected = subprocess.check_output(["git", "-C", self.root, "ls-tree", "-r", "--name-only",
                                                BASELINE, "--", "context"], text=True).splitlines()
            context = project/"context"
            self.assertEqual({path.relative_to(project).as_posix() for path in context.rglob("*") if path.is_file()},
                             set(expected))
            for name in expected:
                original = subprocess.check_output(["git", "-C", self.root, "show", BASELINE+":"+name])
                self.assertEqual((project/name).read_bytes(), original, name)
            index = (context/"README.md").read_text()
            self.assertIn("ignore all files in the `./context/ignore/` folder", index)
            references = re.findall(r"\]\(\./([^()#]+\.md)\)", index)
            self.assertIn("PROJECT_OVERVIEW.md", references)
            for target in references:
                self.assertEqual((context/target).resolve().parent, context)
                self.assertTrue((context/target).is_file(), target)
            self.assertFalse((DEVELOPMENT/"kit/context/MULTIPLI_VISION.md").exists())

    def test_project_tool_keeps_its_sql_upgrades_and_test_sources_in_the_project(self):
        project = "api/tools/local-development/LocalDevelopment.csproj"
        folder = Path(project).parent
        with staged_project(DEVELOPMENT,self.root,BASELINE) as checkout,tempfile.TemporaryDirectory() as home:
            def inputs():
                result = subprocess.check_output(["dotnet","msbuild",project,"-nologo","-getItem:None"],
                    cwd=checkout,env=dict(os.environ,DOTNET_CLI_HOME=home,DOTNET_NOLOGO="1",
                                          DOTNET_CLI_TELEMETRY_OPTOUT="1"))
                return {Path(row["FullPath"]).relative_to(checkout).as_posix()
                        for row in json.loads(result)["Items"]["None"]
                        if Path(row["FullPath"]).suffix in {".py",".sql"}}
            baseline = subprocess.check_output(["git","-C",self.root,"ls-tree","-r","--name-only",
                                              BASELINE,"--",str(folder)],text=True).splitlines()
            expected = {p for p in baseline if p.endswith((".sql",".py"))}
            self.assertEqual(inputs(),expected)
            for target in sorted(expected):
                self.assertEqual((checkout/target).read_bytes(),
                                 subprocess.check_output(["git","-C",self.root,"show",BASELINE+":"+target]))
                self.assertFalse((DEVELOPMENT/"kit"/target).exists(),target)
            removed = next(p for p in sorted(expected) if p.endswith(".sql"))
            (checkout/removed).unlink()
            self.assertEqual(inputs(),expected-{removed})

    def test_project_owned_dotnet_tools_retain_their_pinned_compile_inputs(self):
        projects = ("api/tools/local-development/LocalDevelopment.csproj",
                    "shared/tools/identity-worker-bootstrap/IdentityWorkerBootstrap.csproj")
        with staged_project(DEVELOPMENT,self.root,BASELINE) as checkout, tempfile.TemporaryDirectory() as tmp:
            env = dict(HOME=tmp,PATH=os.environ["PATH"],DOTNET_CLI_HOME=tmp,DOTNET_NOLOGO="1",
                       DOTNET_CLI_TELEMETRY_OPTOUT="1",NUGET_PACKAGES=str(Path(tmp)/"packages"))
            def compile_items(project):
                result = subprocess.check_output(["dotnet","msbuild",project,"-nologo","-getItem:Compile",
                                                  "-getProperty:TargetFramework,OutputType"],cwd=checkout,env=env,text=True)
                evaluation = json.loads(result)
                self.assertEqual(evaluation["Properties"],{"TargetFramework":"net10.0","OutputType":"Exe"})
                return {Path(item["FullPath"]).relative_to(checkout).as_posix() for item in evaluation["Items"]["Compile"]}
            for project in projects:
                with self.subTest(project=project):
                    directory = str(Path(project).parent)
                    tree = subprocess.check_output(["git","-C",self.root,"ls-tree","-r","--name-only",BASELINE,"--",directory],
                                                   text=True).splitlines()
                    expected = {name for name in tree if Path(name).suffix==".cs"}
                    self.assertTrue(expected)
                    for name in expected|{project}:
                        self.assertFalse((DEVELOPMENT/"kit"/name).exists())
                        self.assertEqual((checkout/name).read_bytes(),subprocess.check_output(
                            ["git","-C",self.root,"show",BASELINE+":"+name]))
                    self.assertEqual(compile_items(project),expected)
                    missing = sorted(expected)[0]
                    (checkout/missing).unlink()
                    self.assertEqual(compile_items(project),expected-{missing})

    def test_adopted_project_has_only_the_herdr_session_backend(self):
        with staged_project(DEVELOPMENT,self.root,BASELINE) as project:
            adapters = project / ".process/adapters"
            self.assertFalse(any(path.is_file() for path in (adapters/"pane").rglob("*")))
            for name in ("director-adapter.py","tests/run_director_adapter.py"):
                self.assertFalse((adapters/name).exists(),name)
            self.assertTrue(os.access(adapters/"director-adapter",os.X_OK))
            self.assertTrue(os.access(adapters/"herdr/herdr-adapter",os.X_OK))
            self.assertFalse((project/".process/workflows/task-pane.md").exists())
            self.assertTrue((project/".process/workflows/herdr-task-session.md").is_file())
            for name in ("README.md","director-adapter","herdr/herdr-adapter","herdr/herdr-adapter.py"):
                text = (adapters/name).read_text()
                self.assertNotRegex(text,r"(?i)runpane|adapters/pane|PANE_SESSION_(?:ID|DIR)")

    def test_assembled_project_retains_each_registered_archive_blob_and_mode(self):
        with (DEVELOPMENT / "register/migration.tsv").open() as stream:
            records = [row for row in csv.DictReader(stream, delimiter="\t") if row["action"] == "archive"]
        self.assertTrue(records)
        original = subprocess.check_output(["git","-C",self.root,"ls-tree","-rz",BASELINE])
        objects = {}
        for line in original.split(b"\0"):
            if line:
                prefix, name = line.split(b"\t",1)
                mode, kind, blob = prefix.decode().split()
                objects[name.decode()] = (mode,kind,blob)
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            checkout = base / "archive consumer"
            checkout.mkdir()
            archive = base / "baseline.tar"
            subprocess.run(["git","-C",self.root,"archive","--output="+str(archive),BASELINE],check=True)
            subprocess.run(["tar","-xf",archive,"-C",checkout],check=True)
            shutil.copytree(DEVELOPMENT/"integration/multipli",checkout,dirs_exist_ok=True)

            def verify(row):
                self.assertEqual(row["source revision"], BASELINE)
                mode, kind, blob = objects[row["source"]]
                self.assertEqual((kind,blob),("blob",row["blob"]))
                relative = Path(row["destination"])
                dest = (DEVELOPMENT if relative.parts[:2]==("tests","carried") else checkout)/relative
                self.assertTrue(dest.is_file() and not dest.is_symlink())
                self.assertEqual(bool(dest.stat().st_mode & 0o111),mode=="100755")
                data = dest.read_bytes()
                content = b"blob " + str(len(data)).encode() + b"\0" + data
                self.assertEqual(hashlib.sha1(content).hexdigest(),blob)

            for row in records:
                with self.subTest(source=row["source"]):
                    verify(row)
            damaged = next(r for r in records if r["destination"]==r["source"])
            (checkout / damaged["destination"]).write_bytes(b"altered evidence")
            with self.assertRaises(AssertionError):
                verify(damaged)

    @classmethod
    def setUpClass(cls):
        temp=tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root=Path(temp.name)/"consumer"
        clone=os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        subprocess.run(["git","-c","core.hooksPath=/dev/null","clone","-q","--shared","--no-checkout",
                        clone,cls.root],check=True)
        def git(*args):
            subprocess.run(["git","-C",cls.root,"-c","core.hooksPath=/dev/null",*args],check=True,capture_output=True)
        git("sparse-checkout","set","tools",".process-records/sql-pair/evidence")
        git("checkout","--detach",BASELINE)

    def test_documented_extraction_selects_the_original_member_and_checks_its_bytes(self):
        policy=Path("integration/multipli/.process/workflows/historical-archive.md")
        text=(DEVELOPMENT/policy).read_text()
        cmd=shlex.split(re.search(r"```sh\n(tar [^\n]+)\n```",text)[1])
        self.assertEqual(cmd[:2],["tar","-xzOf"])
        _,_,archive,member=cmd
        original=".process/project/sql-pair/evidence/2198/2198-cli-volume-red-source.tar.gz"
        pin="2fd0860b50ef7c4eb92ca510ffab31abfe5d7ef3"
        historical=subprocess.check_output(["git","show",pin+":"+original],cwd=self.root)
        self.assertEqual((self.root/archive).read_bytes(),historical)
        extracted=subprocess.check_output(cmd,cwd=self.root)
        self.assertIn(hashlib.sha256(extracted).hexdigest(),text)
        self.assertEqual(extracted,subprocess.check_output(["tar","-xzOf","-",member],input=historical))
        wrong=subprocess.run([*cmd[:-1],"tools/sql_pair.py"],cwd=self.root,capture_output=True)
        self.assertNotEqual(wrong.returncode,0)
        self.assertFalse(wrong.stdout)

    def test_published_changelog_citations_resolve_to_the_audited_git_objects(self):
        caller = ".coaching/CHANGELOG.md"
        with (DEVELOPMENT/"register/callers.tsv").open() as stream:
            targets = {row["target"] for row in csv.DictReader(stream,delimiter="\t") if row["caller"]==caller}
        self.assertTrue(targets)
        with staged_project(DEVELOPMENT,self.root,BASELINE) as project:
            history = (project/caller).read_text()
            guide = (project/".process/workflows/historical-archive.md").read_text()
            command = shlex.split(re.search(r"```sh\n(git show [^\n]+)\n```",guide)[1])
            for target in targets:
                with self.subTest(target=target):
                    self.assertIn(target,history)
                    args = [arg.replace("<path>",target) for arg in command]
                    data = subprocess.check_output(args,cwd=self.root)
                    observed = hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest()
                    pinned = subprocess.check_output(["git","ls-tree",BASELINE,"--",target],cwd=self.root,text=True)
                    self.assertEqual(pinned.split()[2],observed)

    def test_architecture_decisions_keep_current_project_routes_and_resolve_their_historical_sources(self):
        guide_path = ".process/workflows/historical-archive.md"
        callers = ("wiki/decisions/ADR-0001-Repository-Structure.md","wiki/decisions/ADR-0015-Reusable-Process-Kit.md")
        with staged_project(DEVELOPMENT,self.root,BASELINE) as project:
            guide = (project/guide_path).read_text()
            command = shlex.split(next(line for line in guide.splitlines() if line.startswith("git show ")))
            with (DEVELOPMENT/"register/callers.tsv").open() as stream:
                rows = list(csv.DictReader(stream,delimiter="\t"))
            for caller in callers:
                self.assertIn("](../../"+caller+")",guide)
                original = subprocess.check_output(["git","-C",self.root,"show",BASELINE+":"+caller])
                self.assertEqual((project/caller).read_bytes(),original)
                decision = original.decode().split("## Current decision",1)[1].split("## Earlier decisions",1)[0]
                for row in rows:
                    if row["caller"]!=caller:
                        continue
                    path = row["target"]
                    with self.subTest(caller=caller,path=path):
                        self.assertIn(path.encode(),original)
                        if path in decision:
                            self.assertTrue((project/path).is_file(),path)
                            self.assertTrue((project/path).resolve().is_relative_to(project))
                        args = [part.replace("<path>",path) for part in command]
                        blob = subprocess.check_output(args,cwd=self.root)
                        expected = subprocess.check_output(["git","-C",self.root,"rev-parse",BASELINE+":"+path]).strip()
                        self.assertEqual(subprocess.check_output(["git","hash-object","--stdin"],input=blob).strip(),expected)

    def test_project_move_map_and_relocated_archives_pass_their_native_checks(self):
        plan_map=DEVELOPMENT/"integration/multipli/.process/project/approved-path-moves.json"
        inventory=json.loads(subprocess.check_output([sys.executable,"-IB","tools/move_map.py","json"],cwd=self.root))
        expected={row["old"]:row["new"] for row in inventory["entries"] if row.get("new") and row["new"]!=row["old"]}
        self.assertEqual(json.loads(plan_map.read_bytes()),dict(pin=inventory["pin"],moves=expected))
        sources = {"tools/move_map.py","tools/move_map_data.json","tools/tests/run_move_map.py",
                   "tools/tests/run_archive_relocation.py"}
        for path in sources:
            self.assertEqual((self.root/path).read_bytes(),subprocess.check_output(["git","show",BASELINE+":"+path],cwd=self.root))
        with (DEVELOPMENT/"register/callers.tsv").open() as stream:
            references = [(row["caller"],row["target"]) for row in csv.DictReader(stream,delimiter="\t")
                          if row["caller"] in sources]
        entries = {row["old"]:row for row in inventory["entries"]}
        for caller,target in references:
            with self.subTest(caller=caller,target=target):
                self.assertIn(target,entries)
                self.assertEqual(subprocess.check_output(["git","cat-file","-t",inventory["pin"]+":"+target],cwd=self.root),b"blob\n")
        for program in ("run_move_map.py","run_archive_relocation.py"):
            with self.subTest(program=program):
                interpreter=sys.executable
                if program=="run_move_map.py" and sys.version_info<(3,12):
                    interpreter=next((path for minor in range(12,16)
                                      if (path:=shutil.which(f"python3.{minor}"))),None)
                    self.assertIsNotNone(interpreter,"The native move-map syntax cases require Python 3.12 or newer.")
                run=subprocess.run([interpreter,"-IB",self.root/"tools/tests"/program],cwd=self.root,
                                   text=True,capture_output=True,timeout=300)
                self.assertEqual(run.returncode,0,run.stderr[-6000:])
                if program=="run_move_map.py":
                    self.assertRegex(run.stderr,r"Ran 28 tests in [\d.]+s\n\nOK\s*$")
                self.assertRegex(run.stderr,r"Ran [1-9]\d* tests in ")
                self.assertTrue(run.stderr.rstrip().endswith("OK"),run.stderr[-6000:])

    def test_old_approval_authorizes_only_the_committed_move_through_conform_gate_and_preflight(self):
        with tempfile.TemporaryDirectory() as tmp:
            source=Path(tmp)
            archive=source/"baseline.tar"
            subprocess.run(["git","-C",self.root,"archive","--output="+str(archive),BASELINE],check=True)
            subprocess.run(["tar","-xf",archive,"-C",source],check=True)
            overlay=DEVELOPMENT/"integration/multipli/.process"
            shutil.copy2(overlay/"scripts/plan_review.py",source/".process/scripts/plan_review.py")
            preflight=runpy.run_path(str(source/".claude/scripts/tests/run_preflight.py"))
            fixture=preflight["plans"]
            repo=fixture.Repository(self)
            from review_account import connect_fixture
            connect_fixture(repo,source/".process/scripts/plan_review.py",source/"account")
            old=".process/project/check_runtime.py"
            new="tools/check_runtime.py"
            table=".process/project/approved-path-moves.json"
            repo.base({old:"original\n",table:(overlay/"project/approved-path-moves.json").read_text()})
            repo.replies(fixture.APPROVED,fixture.CONFORMS)
            plan=fixture.plan(repo.criteria,scope=[old])
            submitted=repo.run("submit",str(repo.number),repo.plan_file(plan))
            self.assertEqual(submitted.code,0,submitted.err)
            original=json.loads(Path(repo.record_file()).read_bytes())["versions"]
            (Path(repo.main)/"tools").mkdir(exist_ok=True)
            repo.git("mv",old,new)
            repo.base({})
            repo.write(new,"corrected\n")
            def measure():
                def layout(case):
                    shutil.copytree(repo.main,case.project,dirs_exist_ok=True)
                    case.env.update(PLAN_REAL_GIT=shutil.which("git"),PLAN_ISSUE=repo.issue_file)
                full,_=preflight["run"](layout,args=("--task",str(repo.number)))
                return full,preflight["plan_lines"](full)
            verified=repo.run("conform",str(repo.number))
            self.assertEqual(verified.code,0,verified.err)
            self.assertEqual(repo.gate().code,0)
            full,lines=measure()
            self.assertEqual((full.code,lines),(0,[f"PASS plan: #{repo.number} version 1 approved"]),full.out)
            repo.write("tools/unrelated.py","extra\n")
            for result in (repo.run("conform",str(repo.number)),repo.gate()):
                self.assertNotEqual(result.code,0)
                self.assertIn("tools/unrelated.py",result.err)
            full,lines=measure()
            self.assertNotEqual(full.code,0)
            self.assertIn("tools/unrelated.py","\n".join(lines))
            self.assertEqual(json.loads(Path(repo.record_file()).read_bytes())["versions"],original)
            repo.git("checkout","--detach","-q","HEAD")
            self.assertIn("detached HEAD",repo.gate().err)
