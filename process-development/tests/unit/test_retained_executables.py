import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
ROOT = Path(__file__).resolve().parents[2]


class RetainedContractTests(unittest.TestCase):
    def test_enabled_baseline_uses_shared_matrix_and_project_bug_label(self):
        parser = runpy.run_path(str(ROOT / "kit/scripts/baseline-compare.py"))
        project = {"repository": {"slug": "fixture/project", "defaultBranch": "main"},
                   "labels": {"type": ["bug", "defect"]}, "matrix": [], "baselineCompare": {}}
        config = parser["configure"](project)
        self.assertEqual((config["qa_matrix"], config["bug_label"]), ("@process", "bug"))
        project["baselineCompare"]["bugLabel"] = "defect"
        self.assertEqual(parser["configure"](project)["bug_label"], "defect")
        del project["baselineCompare"]
        with self.assertRaises(parser["Off"]):
            parser["configure"](project)

    def test_review_queue_inherits_status_names_and_preserves_a_board_override(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".process").mkdir()
            config = root / ".process/project.json"
            sample = ROOT / "tests/fixtures/sample-project/.process/project.json"
            values = json.loads(sample.read_bytes())
            del values["review"]["queue"]
            with patch.dict(os.environ, PROCESS_PROJECT_ROOT=directory):
                queue = runpy.run_path(str(ROOT / "kit/scripts/review-queue.py"))
                config.write_text(json.dumps(values))
                self.assertEqual(queue["read_project"]()["needsReviewStatus"], "Needs Review")
                values["tracker"]["statuses"].append({"name": "Triage"})
                values["review"]["queue"] = {"needsReviewStatus": "Triage"}
                config.write_text(json.dumps(values))
                resolved = queue["read_project"]()
                self.assertEqual((resolved["needsReviewStatus"], resolved["notReadyStatus"]),
                                 ("Triage", "Not Ready"))

    def test_shared_delivery_check_runs_without_project_scripts(self):
        scripts = ROOT / "kit/scripts"
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            (project / ".process").mkdir()
            source = ROOT / "tests/fixtures/sample-project/.process/project.json"
            shutil.copy2(source, project / ".process/project.json")
            env = {**os.environ, "PROCESS_PROJECT_ROOT": directory}
            check = subprocess.run([scripts / "delivery-check.sh"], cwd=project, env=env,
                                   capture_output=True, text=True)
            self.assertEqual(check.returncode, 1, check.stderr)
            self.assertTrue(check.stderr.startswith("usage: delivery-check.sh "), check.stderr)
            inspection = subprocess.run([sys.executable, "-B", "-c",
                "import set_status; print(set_status.DELIVERY_CHECK)"],
                env={**env, "PYTHONPATH": str(scripts)}, cwd=project, capture_output=True, text=True)
            self.assertEqual(inspection.returncode, 0, inspection.stderr)
            self.assertEqual(Path(inspection.stdout.strip()), scripts / "delivery-check.sh")

    def test_completion_gate_reads_the_selected_project_at_installed_and_hosted_paths(self):
        portable = ROOT/"kit/scripts"
        hosted = ROOT/"tests/fixtures/sample-project/.process/scripts"
        suite = runpy.run_path(str(ROOT/"tests/carried/scripts/tests/run_complete_check.py"))
        for source in (portable,hosted):
            fixture = suite["CompleteCase"]()
            self.addCleanup(fixture.doCleanups)
            with patch.dict(fixture.setUp.__globals__,SCRIPTS=str(portable)):
                fixture.setUp()
            if source==portable:
                installed = Path(fixture.tmp)/"release/scripts"
                shutil.copytree(fixture.scripts,installed)
                shutil.copy2(portable/"train_project.py",installed)
                fixture.scripts = str(installed)
                fixture.gate["PROCESS_PROJECT_ROOT"] = fixture.root
            for name in ("complete-check","complete-check.py"):
                shutil.copy2(source/name,Path(fixture.scripts)/name)
            for name in ("complete-check","complete-check.py"):
                contracts = ROOT/"tests/contracts"
                export = json.loads((contracts/("overlay__.process__scripts__"+name+".json")).read_bytes())
                self.assertEqual(export,dict(entry=".process/scripts/"+name,uses="K__scripts__"+name+".json"))
                rules = json.loads((contracts/export["uses"]).read_bytes())
                for kind in ("pass","refuse"):
                    with self.subTest(source=source,name=name,kind=kind):
                        case = rules[kind]
                        actual = fixture.run_check(*case["argv"],wrapper=name=="complete-check")
                        self.assertEqual((actual.returncode,actual.stdout,actual.stderr),
                                         (case["status"],case.get("stdout",""),case.get("stderr","")))
            self.assertEqual(fixture.gate_call(),[fixture.root,"7"])

    def test_read_only_command_contracts(self):
        specifications = list((ROOT/"tests/contracts").glob("K__*.json"))
        self.assertTrue(specifications)
        for spec in specifications:
            contract=json.loads(spec.read_bytes())
            with self.subTest(spec=spec.name):
                self.assertEqual(spec.name,contract["path"].replace("/","__")+".json")
                target=ROOT/"kit"/contract["path"].removeprefix("K/")
                self.assertTrue(target.resolve().is_relative_to(ROOT/"kit"))
                self.assertTrue(target.is_file())
                if contract["effects"] == "installed-claude-hook":
                    events = json.loads((spec.parent/contract["events"]).read_bytes())
                    relative = target.relative_to(ROOT/"kit").as_posix()
                    self.assertEqual(events["entry"],".process/"+relative)
                    bindings = json.loads((ROOT/"kit/policy/executables.json").read_bytes())
                    self.assertEqual(contract["unitCases"],bindings[relative])
                    continue  # The project adoption suite executes these events against both hook paths.
                if contract["effects"] == "project-provenance":
                    self.assertIn(target.name, {"provenance-check", "provenance-check.py",
                                                "provenance-locate", "provenance-locate.py"})
                    continue  # ProjectProvenanceTests runs these with the actual project delivery module.
                if contract["effects"] == "project-completion":
                    self.assertIn(target.name,{"complete-check","complete-check.py"})
                    continue  # The completion gate test runs the same contract at both installed locations.
                if contract["effects"] == "pr-metadata":
                    self.assertIn(target.name,{"pr-metadata","pr-metadata.py"})
                    continue  # The PR workflow test validates the reviewed head through both entry points.
                if contract["effects"] in {"project-train","broker-review"}:
                    hosted = ROOT/"tests/fixtures/sample-project/.process/scripts"/target.name
                    self.assertEqual(hosted.read_bytes(),target.read_bytes())
                    reference = json.loads((spec.parent/("overlay__.process__scripts__"+target.name+".json")).read_bytes())
                    self.assertEqual(reference["uses"],spec.name)
                    if contract["effects"] == "project-train":
                        stem = target.name.removesuffix(".py").replace("-","_")
                        self.assertEqual(len(contract["cases"]),2)
                        self.assertTrue(all(case.startswith("run_"+stem+".") for case in contract["cases"]))
                    else:
                        self.assertEqual((contract["operation"],contract["unregisteredExit"],contract["localReviewerCalls"]),
                                         ("submit",5,0))
                    continue  # The adoption tests run the named contracts against the exported and installed commands.
                if contract["effects"] == "project-sql-lease":
                    self.assertIn(target.name, {"sql-lease", "sql-lease.py"})
                    continue  # OrchestrationRuleTests runs the documented lease in a real project checkout.
                if contract["effects"] == "project-test-runner":
                    self.assertIn(target.name, {"heavy_lane.py", "heavy-lane.sh", "run_checks.py", "run-checks.sh"})
                    continue  # MatrixAdoptionTests runs the project suites and both published paths.
                if contract["effects"] in {"project-slot-admission","project-baseline","project-native-suite"}:
                    stem = target.name.removesuffix(".py").removesuffix(".sh").replace("-","_")
                    self.assertEqual(contract["nativeSuite"],"run_"+stem+".py")
                    if stem == "heavy_lock":
                        native = spec.parent/"T__carried__scripts__tests__run_heavy_lock.py.json"
                        self.assertEqual(contract["nativeCases"],json.loads(native.read_bytes())["tests"])
                    else:
                        native = spec.parent/("T__carried__scripts__tests__"+contract["nativeSuite"]+".json")
                        self.assertEqual(contract["nativeCases"],json.loads(native.read_bytes())["tests"])
                    published = ROOT/"tests/fixtures/sample-project/.process/scripts"/target.name
                    self.assertEqual(published.read_bytes(),target.read_bytes())
                    overlay = spec.parent/("overlay__.process__scripts__"+target.name+".json")
                    self.assertEqual(json.loads(overlay.read_bytes())["uses"],spec.name)
                    # Project-dependent exports run in MatrixAdoptionTests with their checkout imports.
                    sources = (target,published) if stem in {"heavy_lock","baseline_compare"} else (target,)
                    for source in sources:
                        command = [sys.executable,"-IB",source] if source.suffix==".py" else [source]
                        with tempfile.TemporaryDirectory() as tmp:
                            subprocess.run(["git","init","-q",tmp],check=True)
                            if stem == "review_queue":
                                config = Path(tmp) / ".process/project.json"
                                config.parent.mkdir()
                                shutil.copyfile(ROOT/"tests/fixtures/sample-project/.process/project.json", config)
                            result = subprocess.run(command+contract["refusal"]["argv"],cwd=tmp,
                                                    env=dict(PATH=os.defpath,HOME=tmp),capture_output=True,text=True)
                        self.assertEqual(result.returncode,contract["refusal"]["status"],result.stderr)
                        self.assertIn(contract["refusal"]["usage"],result.stderr)
                    continue
                if contract["effects"] == "director-mailbox":
                    self.assertEqual(target.parent, ROOT / "kit/adapters/herdr")
                    continue  # HerdrAdapterTests verifies these contracts with the Director mailbox.
                if contract["effects"] == "delegation":
                    self.assertEqual(target.parent, ROOT/"kit/scripts")
                    self.assertIn(target.name, {"delegate", "delegate.py"})
                    self.assertEqual(contract["publishedSuite"], "retained.delegate")
                elif contract["effects"]=="tracker-verdict":
                    self.assertEqual(target.parent,ROOT/"kit/adapters/codex/scripts")
                    self.assertIn(target.name,{"set-verdict","set-verdict.py"})
                    self.assertEqual(contract["publishedSuite"],"retained.set-verdict")
                elif contract["effects"] in {"tracker-status","agent-attribution"}:
                    self.assertIn(target.name,{"set-status.sh","set_status.py","agent-ledger","agent_logs.py","agent-note","agent_note.py"})
                    hosted = ROOT/"tests/fixtures/sample-project/.process/scripts"/target.name
                    self.assertEqual(hosted.read_bytes(),target.read_bytes())
                    if contract["effects"]=="agent-attribution":
                        for case in contract["cases"]:
                            self.run_case(hosted,case)
                else:
                    self.assertEqual(contract["effects"],"read-only")
                expected={case["status"] for case in contract["cases"]}
                self.assertIn(0,expected)
                self.assertTrue(expected-{0})
                for case in contract["cases"]:
                    with self.subTest(case=case["name"]):
                        self.run_case(target,case)

    def run_case(self,target,case):
        with tempfile.TemporaryDirectory() as tmp:
            home=Path(tmp)
            checkout=home/"work tree"
            settings=checkout/".process/project.json"
            settings.parent.mkdir(parents=True)
            settings.write_text(json.dumps(case.get("project",{})))
            for name,content in case.get("files",{}).items():
                path=checkout/name
                self.assertTrue(path.resolve().is_relative_to(checkout.resolve()))
                self.assertFalse(path.exists())
                path.parent.mkdir(parents=True,exist_ok=True)
                path.write_text(content)
            subprocess.run(["git","init","-q",checkout],check=True)
            path=home/"bin"
            path.mkdir()
            sentinel=path/"gh"
            sentinel.write_text('#!/bin/sh\ntouch "$HOME/unexpected-gh"\nexit 97\n')
            sentinel.chmod(0o755)
            env=dict(HOME=tmp,PATH=str(path)+os.pathsep+os.environ["PATH"],CLAUDE_PROJECT_DIR=str(checkout),
                     PROCESS_PROJECT_ROOT=str(checkout),GIT_CONFIG_NOSYSTEM="1",PYTHONDONTWRITEBYTECODE="1")
            def changes():
                return {path.relative_to(checkout):path.read_bytes() for path in checkout.rglob("*")
                        if path.is_file() and ".git" not in path.relative_to(checkout).parts}
            before=changes()
            argv=[sys.executable,"-IB",target] if target.suffix==".py" else [target]
            result=subprocess.run([*argv,*case["argv"]],cwd=checkout,env=env,text=True,
                                  input=case.get("stdin",""),capture_output=True,timeout=15)
            self.assertEqual(result.returncode,case["status"],result.stderr)
            if "stdoutFields" in case:
                report = json.loads(result.stdout)
                self.assertEqual({key:report[key] for key in case["stdoutFields"]},case["stdoutFields"])
                self.assertEqual(Path(report["outDir"]).resolve(),(home/".process/state/ledger").resolve())
                self.assertFalse(Path(report["outDir"]).exists())
            else:
                self.assertEqual(result.stdout,case["stdout"])
            self.assertEqual(result.stderr,case["stderr"])
            self.assertEqual(changes(),before)
            self.assertEqual(settings.read_text(),json.dumps(case.get("project",{})))
            self.assertFalse((home/"unexpected-gh").exists())
