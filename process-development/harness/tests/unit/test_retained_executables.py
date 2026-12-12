"""Run the specified public path with isolated project input and verify the observable contract."""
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
    def test_provenance_without_project_helpers_distinguishes_a_main_merge_from_unrelated_commits(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            def git(*args):
                return subprocess.check_output(["git","-c","core.hooksPath=/dev/null","-c","user.name=Fixture",
                    "-c","user.email=fixture@localhost",*args],cwd=root,text=True,stderr=subprocess.PIPE).strip()
            git("init","-q","-b","main")
            (root/".process").mkdir()
            (root/".process/project.json").write_text(json.dumps(dict(repository=dict(slug="fixture/repo",defaultBranch="main"),
                                                                  labels=dict(type=["bug"],question="question"))))
            git("add",".process/project.json")
            git("commit","-qm","baseline")
            baseline=git("rev-parse","HEAD")
            git("switch","-qc","feature")
            git("commit","--allow-empty","-qm","feature")
            feature=git("rev-parse","HEAD")
            git("switch","main")
            git("merge","--no-ff","-m","merge feature","feature")
            merged=git("rev-parse","HEAD")
            git("update-ref","refs/remotes/origin/main",merged)
            git("switch","--detach",baseline)
            git("commit","--allow-empty","-qm","independent work")
            head=git("rev-parse","HEAD")
            claims=[dict(id=str(index),kind="sha",text=sha,sentence=sha,role="other",start=0,end=40,line=index,pr=None)
                    for index,sha in enumerate((baseline,merged,feature),1)]
            file=root/"claims.json"
            file.write_text(json.dumps(dict(pr=None,head=head,body_sha256="0"*64,claims=claims)))
            program=Path(__file__).resolve().parents[2]/"kit/scripts/provenance-check"
            result=subprocess.run([program,"--claims",file,"--json"],cwd=root,text=True,capture_output=True,
                                  env=dict(os.environ,PROCESS_PROJECT_ROOT=str(root)))
            self.assertEqual(result.returncode,2,result.stderr)
            self.assertEqual([r["verdict"] for r in json.loads(result.stdout)["claims"]],["VERIFIED","VERIFIED","FAILED"])

    def test_carried_herdr_runners_exercise_the_installed_adapter_and_guards(self):
        for stem in ("herdr_adapter", "director_guards"):
            name = "run_"+stem+".py"
            contract = ROOT/"tests/contracts"/("T__carried__adapters__herdr__tests__"+name+".json")
            with self.subTest(entry=name), tempfile.TemporaryDirectory() as tmp:
                spec = json.loads(contract.read_bytes())
                entry = ROOT/"tests/carried/adapters/herdr/tests"/name
                self.assertEqual(spec["entry"],entry.relative_to(ROOT/"tests/carried").as_posix())
                command = [sys.executable, "-IB", entry]
                env = dict(PATH=os.pathsep.join([str(Path(shutil.which("node")).parent),os.defpath]), HOME=tmp)
                passed = subprocess.run(command+["-v"],cwd=tmp,env=env,capture_output=True,text=True,timeout=60)
                self.assertEqual(passed.returncode, 0, passed.stderr)
                self.assertIn("Ran "+str(spec["tests"])+" tests", passed.stderr)
                self.assertTrue(passed.stderr.rstrip().endswith("OK"),passed.stderr)
                bad = subprocess.run(command+["unavailable_test"],cwd=tmp,env=env,capture_output=True,text=True,timeout=15)
                self.assertNotEqual(bad.returncode, 0)
                self.assertIn("unavailable_test",bad.stderr)

    def test_completion_gate_reads_the_selected_project_at_installed_and_hosted_paths(self):
        portable = ROOT/"kit/scripts"
        hosted = ROOT/"integration/multipli/.process/scripts"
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

    def test_read_only_project_exports_use_the_installed_command_contract(self):
        for stem in ("scripts/commit-check","scripts/done-guard","adapters/codex/scripts/loop-usage"):
            for name in (stem,stem+".py"):
                with self.subTest(entry=name):
                    contracts = ROOT/"tests/contracts"
                    key = name.replace("/","__")
                    spec = json.loads((contracts/("overlay__.process__"+key+".json")).read_bytes())
                    self.assertEqual(spec["entry"],".process/"+name)
                    self.assertEqual(spec["uses"],"K__"+key+".json")
                    contract = json.loads((contracts/spec["uses"]).read_bytes())
                    target = ROOT/"integration/multipli"/spec["entry"]
                    self.assertEqual(target.read_bytes(),(ROOT/"kit"/name).read_bytes())
                    for case in contract["cases"]:
                        self.run_case(target,case)

    def test_project_runner_forwarders(self):
        probe = ("import json, os, sys\n"
                 "print(json.dumps([__name__, __file__, os.getcwd(), sys.argv[1:]]))\n"
                 "sys.exit(int(sys.argv[1]))\n")
        checked = set()
        with tempfile.TemporaryDirectory() as tmp:
            checkout = Path(tmp).resolve()/"project with spaces"
            for spec in sorted((ROOT/"tests/contracts").glob("T__carried__scripts__tests__run_*.py.json")):
                case = json.loads(spec.read_bytes())
                if "projectRunner" not in case:
                    continue
                with self.subTest(entry=case["entry"]):
                    source = ROOT/"tests/carried"/case["entry"]
                    wrapper = checkout/".process"/case["entry"]
                    project_runner = checkout/case["projectRunner"]
                    wrapper.parent.mkdir(parents=True,exist_ok=True)
                    project_runner.parent.mkdir(parents=True,exist_ok=True)
                    self.assertEqual(project_runner.parent,checkout/".process/project/tests")
                    self.assertEqual(wrapper.name,project_runner.name)
                    shutil.copy2(source,wrapper)
                    env = {"HOME":tmp,"PATH":os.defpath}
                    def invoke(*args):
                        return subprocess.run([sys.executable,"-IB",wrapper,*args],cwd=tmp,env=env,
                                              capture_output=True,text=True,timeout=15)
                    missing = invoke()
                    self.assertEqual(missing.returncode,2,missing.stderr)
                    self.assertIn(str(project_runner),missing.stderr)
                    self.assertEqual(missing.stdout,"")
                    project_runner.write_text(probe)
                    for code in (0,17):
                        args = [str(code),"an argument with spaces"]
                        result = invoke(*args)
                        self.assertEqual(result.returncode,code,result.stderr)
                        self.assertEqual(json.loads(result.stdout),["__main__",str(project_runner),str(Path(tmp).resolve()),args])
                    checked.add(source.relative_to(ROOT).as_posix())
        from distribution_evidence import distribution_cases
        self.assertTrue(checked)
        self.assertEqual(checked,{entry for entry,case_id in distribution_cases().items() if case_id==self.id()})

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
                    hosted = ROOT/"integration/multipli/.process/scripts"/target.name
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
                        self.assertEqual(contract["nativeCases"],179)
                    else:
                        native = spec.parent/("T__carried__scripts__tests__"+contract["nativeSuite"]+".json")
                        self.assertEqual(contract["nativeCases"],json.loads(native.read_bytes())["tests"])
                    published = ROOT/"integration/multipli/.process/scripts"/target.name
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
                                shutil.copyfile(ROOT/"integration/multipli/.process/project.json", config)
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
                    hosted = ROOT/"integration/multipli/.process/scripts"/target.name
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
