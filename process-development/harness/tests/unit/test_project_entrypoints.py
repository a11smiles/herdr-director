"""Invoke project compatibility hooks in a clean checkout with a private installation."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import sys
import threading
import unittest


SOURCE = Path(__file__).resolve().parents[2]
CONTRACTS = SOURCE / "tests/contracts"


class ProjectHookTests(unittest.TestCase):
    def test_project_forwarder_suites_pass_in_an_account_without_a_release(self):
        project = SOURCE / "integration/multipli/.process"
        with tempfile.TemporaryDirectory() as home:
            for runner in (project/"scripts/tests/run_director_state.py",
                           project/"adapters/herdr/tests/run_director_guards.py",
                           project/"adapters/herdr/tests/run_herdr_adapter.py"):
                with self.subTest(runner=runner.name):
                    result = subprocess.run([sys.executable, "-IB", runner, "-v"], cwd=home,
                                            env=dict(os.environ, HOME=home), capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("test_forwards_arguments_and_exit_status", result.stderr)

    def test_manual_operations_tracker_fixture_only_reads_the_requested_issue(self):
        case = json.loads((CONTRACTS / "T__carried__scripts__tests__fake-gh-manual-ops__gh.json").read_bytes())
        command = SOURCE / "tests/carried" / case["entry"]
        with tempfile.TemporaryDirectory() as tmp:
            tasks, calls = Path(tmp) / "tasks.json", Path(tmp) / "calls"
            record = {"state":"OPEN", "issueType":{"name":"Task"}, "body":"Covers the specified command."}
            tasks.write_text(json.dumps({"7":record}))
            env = dict(PATH=os.environ["PATH"], HOME=tmp, FAKE_GH_LOG=str(calls), FAKE_GH_REPO="Org/repo",
                       FAKE_GH_TASKS=str(tasks))
            reply = subprocess.check_output([command, *case["accepted"]], env=env)
            self.assertEqual(json.loads(reply), record)
            denied = subprocess.run([command, *case["refused"]], env=env, capture_output=True)
            self.assertEqual(denied.returncode, 2)
            self.assertEqual(json.loads(tasks.read_bytes()), {"7":record})
            self.assertEqual([json.loads(line) for line in calls.read_text().splitlines()],
                             [case["accepted"], case["refused"]])

    def test_hosted_manual_operations_commands(self):
        from test_retained_executables import RetainedContractTests
        for name in ("manual-ops-audit", "manual_ops_audit.py"):
            spec = json.loads((CONTRACTS / ("overlay__.process__scripts__" + name + ".json")).read_bytes())
            target = SOURCE / "integration/multipli" / spec["entry"]
            self.assertEqual(target.read_bytes(), (SOURCE / "kit/scripts" / name).read_bytes())
            for case in json.loads((CONTRACTS / spec["contract"]).read_bytes())["cases"]:
                with self.subTest(name=name, case=case["name"]):
                    RetainedContractTests().run_case(target, case)

    def test_report_and_state_entrypoints_preserve_report_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            checkout = Path(tmp).resolve() / "project"
            folder = checkout / ".claude/scripts"
            folder.mkdir(parents=True)
            shutil.copytree(SOURCE / "kit/adapters/claude/hooks/lib", checkout / ".claude/hooks/lib")
            entries = ("state.sh", "state.py", "save-report.sh", "save_report.py",
                       "save-verdict-comment.sh", "save_verdict_comment.py")
            for name in entries:
                shutil.copy2(SOURCE / "integration/multipli/.claude/scripts" / name, folder / name)
            env = dict(HOME=tmp, PATH=os.environ["PATH"], CLAUDE_PROJECT_DIR=str(checkout))
            verdict = "Finding\r\n<!-- review-verdict head=" + "a"*40 + " verdict=Not Ready at=09:00 -->\n"
            (folder / "set_status.py").write_text(
                "REPOSITORY = 'test/project'\nclass Failure(Exception): pass\n"
                "def gh(*args):\n"
                "    assert args == ('api','repos/test/project/issues/7/comments','--paginate','--slurp')\n"
                "    return [[{'body': 'Discussion'}],[{'body': " + repr(verdict) + "}]]\n")
            transcript = Path(tmp) / ".claude/projects/fixture/session/subagents/agent-fixture.jsonl"
            transcript.parent.mkdir(parents=True)
            report = "Report\nwith trailing spaces  \r\n"
            events = [{"type":"user", "message":{"role":"user", "content":"Review"}},
                      {"type":"assistant", "message":{"id":"m1", "role":"assistant", "stop_reason":"end_turn",
                                                     "content":[{"type":"text", "text":report}]}}]
            transcript.write_text("".join(json.dumps(event) + "\n" for event in events))
            subprocess.run([folder / "state.sh", "agent-start", "fixture", "qa", "Review"], env=env,
                           cwd=checkout, capture_output=True, check=True)
            for name in entries:
                contract = CONTRACTS / ("overlay__.claude__scripts__" + name + ".json")
                spec = json.loads(contract.read_bytes())
                entry = checkout / spec["entry"]
                argv = [sys.executable, "-IB", entry] if entry.suffix == ".py" else [entry]
                for case in spec["cases"]:
                    with self.subTest(command=name, args=case["argv"]):
                        run = subprocess.run([*argv, *case["argv"]], cwd=checkout, env=env,
                                             capture_output=True, text=True, timeout=10)
                        self.assertEqual(run.returncode, case["status"], run.stderr)
                        for fragment in case["contains"]:
                            self.assertIn(fragment, run.stdout + run.stderr)
                        if case["argv"] == ["fixture"]:
                            filename, digest = run.stdout.splitlines()
                            saved = Path(filename)
                            self.assertEqual(saved.parent, checkout / ".plans/reports")
                            self.assertEqual(saved.read_bytes(), report.encode())
                            self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
                            self.assertEqual(digest, "sha256 " + hashlib.sha256(report.encode()).hexdigest())
                        if case["argv"] == ["7"]:
                            filename, head, digest = run.stdout.splitlines()
                            self.assertEqual(Path(filename).read_bytes(), verdict.encode())
                            self.assertEqual(head, "head " + "a"*40)
                            self.assertEqual(digest, "sha256 " + hashlib.sha256(verdict.encode()).hexdigest())

    def test_project_director_commands_use_the_selected_private_release_and_owning_mailbox(self):
        with tempfile.TemporaryDirectory() as tmp:
            home=Path(tmp)
            private=home/".process"
            payload=private
            shutil.copytree(SOURCE/"kit",payload,ignore=shutil.ignore_patterns("__pycache__"))
            for relative in ("scripts/director-state.md","adapters/herdr/README.md"):
                project_guide = SOURCE/"integration/multipli/.process"/relative
                self.assertIn("(/run/process-kit/"+relative+")",project_guide.read_text())
                self.assertEqual((payload/relative).read_bytes(),(SOURCE/"kit"/relative).read_bytes())
            checkout=home/"checkout"
            checkout.mkdir()
            (checkout/"task state.json").write_text('{"version":1,"actions":[],"assignments":[]}')
            box=home/"in"
            out=home/"out"
            box.mkdir()
            out.mkdir()
            env=dict(os.environ,HOME=tmp,PROCESS_DIRECTOR_REQUESTS=str(box),PROCESS_DIRECTOR_REPLIES=str(out))
            stop=threading.Event()
            calls=[]
            def relay():
                while not stop.wait(.01):
                    pending=box/"request"
                    if pending.exists():
                        packet=json.loads(pending.read_bytes())
                        pending.unlink()
                        calls.append(packet["operation"])
                        answers = {"sessions":{"live":3,"cap":3}, "session":{"herdr":"live"}}
                        reply=dict(nonce=packet["nonce"],accepted=packet["operation"] in answers,
                                   result=answers.get(packet["operation"]))
                        (out/"tmp").write_text(json.dumps(reply))
                        (out/"tmp").replace(out/"response")
            worker=threading.Thread(target=relay)
            worker.start()
            try:
                specs=sorted(CONTRACTS.glob("overlay__.process__*.json"))
                covered = set()
                for file in specs:
                    spec=json.loads(file.read_bytes())
                    if spec.get("kind") not in {"trace","session","guards"}:continue
                    covered.add(spec["entry"])
                    entry=checkout/spec["entry"]
                    entry.parent.mkdir(parents=True,exist_ok=True)
                    shutil.copy2(SOURCE/"integration/multipli"/spec["entry"],entry)
                    for case in spec["cases"]:
                        with self.subTest(entry=entry.name):
                            cmd=[sys.executable,"-IB",entry] if entry.suffix==".py" else [entry]
                            result=subprocess.run([*cmd,*case["argv"]],cwd=checkout,env=env,timeout=10,text=True,capture_output=True)
                            self.assertEqual(result.returncode,case["status"],result.stderr)
                            if "stdout" in case:self.assertEqual(result.stdout,case["stdout"])
                            if "stderrIncludes" in case:self.assertIn(case["stderrIncludes"],result.stderr)
                self.assertEqual(covered, {
                    ".process/scripts/director-state", ".process/scripts/director-state.py",
                    ".process/adapters/herdr/director-guards", ".process/adapters/herdr/director_guards.py",
                    ".process/adapters/herdr/herdr-adapter", ".process/adapters/herdr/herdr-adapter.py",
                })
                self.assertEqual(calls,["sessions","sessions"])
                spec = json.loads((CONTRACTS/"T__carried__scripts__tests__run_director_state.py.json").read_bytes())
                runner = checkout/".process"/spec["entry"]
                runner.parent.mkdir(parents=True,exist_ok=True)
                shutil.copy2(SOURCE/"integration/multipli/.process"/spec["entry"],runner)
                self.assertEqual(runner.read_bytes(),(SOURCE/"tests/carried"/spec["entry"]).read_bytes())
                folder = Path(".process/adapters/herdr/tests")
                shutil.copytree(SOURCE/"integration/multipli"/folder, checkout/folder)
                suite = subprocess.run([sys.executable,"-IB",runner],env=env,cwd=checkout,
                                       capture_output=True,text=True,timeout=60)
                self.assertEqual(suite.returncode,0,suite.stderr)
                self.assertIn(f"Ran {spec['tests']} tests",suite.stderr)
                self.assertEqual(calls,["sessions","sessions"])
                selector = json.loads((CONTRACTS / "overlay__director-adapter.json").read_bytes())
                for test in ("run_director_guards.py", "run_herdr_adapter.py"):
                    verified = subprocess.run([sys.executable, "-IB", checkout/folder/test],
                                              cwd=checkout, env=env, capture_output=True, text=True, timeout=45)
                    self.assertEqual(verified.returncode, 0, verified.stderr)
                    self.assertIn("Ran 1 test", verified.stderr)
                shim = checkout / selector["entry"]
                shutil.copy2(SOURCE / "integration/multipli" / selector["entry"], shim)
                settings = home / "Director settings.json"
                for case in selector["settings"]:
                    if case["input"] is not None:
                        settings.write_text(json.dumps(case["input"]))
                    before = len(calls)
                    result = subprocess.run([shim,*selector["operation"]],cwd=checkout,
                                            env=dict(env,DIRECTOR_SETTINGS=str(settings)),
                                            capture_output=True,text=True,timeout=10)
                    self.assertEqual(result.returncode, case["status"], result.stderr)
                    if case["status"] == 0:
                        self.assertEqual(calls[before:],["session"])
                        self.assertTrue(json.loads(result.stdout)["alive"])
                    else:
                        self.assertEqual(calls[before:],[])
                        self.assertIn("adapter must be herdr",result.stderr)
                denied=subprocess.run([private/"bin/process","entry","../../bin/process-broker"],env=env,capture_output=True)
                self.assertEqual(denied.returncode,2)
            finally:
                stop.set()
                worker.join()
    def test_installed_hooks_preserve_project_events_and_missing_install_behavior(self):
        for fixture in sorted(CONTRACTS.glob("overlay__.claude__hooks__*.json")):
            case = json.loads(fixture.read_text())
            with self.subTest(entry=case["entry"]), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                project = root / "project"
                entry = project / case["entry"]
                entry.parent.mkdir(parents=True)
                shutil.copy2(SOURCE / "integration/multipli" / case["entry"], entry)
                shadow = project / ".process/adapters/claude/hooks" / entry.name
                shadow.parent.mkdir(parents=True)
                shadow.write_text("exit 77\n")
                (project / ".process/project.json").write_text("{}")
                subprocess.run(["git", "init", "-q", project], check=True)
                subprocess.run(["git", "-C", project, "add", "."], check=True)
                subprocess.run(["git", "-C", project, "-c", "user.name=Test", "-c", "user.email=test@invalid",
                                "commit", "-qm", "fixture"], check=True)
                env = dict(HOME=str(root), PATH=os.environ["PATH"], CLAUDE_PROJECT_DIR=str(project))
                def invoke(executable):
                    return subprocess.run([executable, *case["argv"]], cwd=project, env=env,
                                          input=json.dumps(case["event"]), text=True, capture_output=True, timeout=15)
                absent = invoke(entry)
                self.assertIn(case["missing"], absent.stdout + absent.stderr)
                self.assertEqual(absent.returncode, 2 if case["missing"] == "blocking" else 0)
                if entry.name == "guardrail-integrity.sh":
                    denial = json.loads(absent.stdout)
                    self.assertFalse(denial["continue"])
                    self.assertEqual(denial["hookSpecificOutput"]["permissionDecision"], "deny")
                installed = root / ".process"
                installed.symlink_to(SOURCE / "kit", target_is_directory=True)
                result = invoke(entry)
                direct = invoke(installed / "adapters/claude/hooks" / entry.name)
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (direct.returncode, direct.stdout, direct.stderr))
                self.assertEqual(result.returncode, case["status"], result.stderr)
                self.assertIn(case["contains"], getattr(result, case["stream"]))
