"""The real shell wrapper must forward literal arguments and the interpreter's exit status."""
from pathlib import Path
import os
import json
import shutil
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS=Path(__file__).resolve().parents[2]/"kit/scripts"


class WrapperTests(unittest.TestCase):
    def test_project_entries_from_root_and_nested_in_embedded_and_shared_installations(self):
        source = Path(__file__).resolve().parents[2]
        fixture = source/"tests/fixtures/project_entry_matrix.py"
        result = subprocess.run([sys.executable, "-IB", fixture, SCRIPTS.parent],
                                capture_output=True, text=True, timeout=180)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("48 verified entry-point cases", result.stdout)

    def test_row_runner_executes_offline_script_from_the_installed_kit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            checkout = root/"project"
            subprocess.run(["git", "init", "-q", checkout], check=True)
            (checkout/".process").mkdir()
            store = root/"cache"
            for name in ("files", "index"):
                (store/"v10"/name).mkdir(parents=True)
            project = {"matrix":[{"id":"offline","offlineScript":"typecheck"}]}
            (checkout/".process/project.json").write_text(json.dumps(project))
            subprocess.run(["git","-C",checkout,"-c","user.name=fixture","-c","user.email=fixture@example.test",
                            "commit","--allow-empty","-qm","fixture"], check=True)
            pnpm = root/"pnpm"
            pnpm.write_text('#!/bin/sh\nprintf "%s\\n" "$1" >> "$SEEN"\n')
            pnpm.chmod(0o755)
            seen=root/"seen"
            env=dict(os.environ,PATH=str(root)+os.pathsep+os.environ["PATH"],SEEN=str(seen),PROCESS_PNPM_STORE=str(store))
            result=subprocess.run([SCRIPTS/"row-runner","run","--serial","--record",root/"result.jsonl"],
                                  cwd=checkout,env=env,capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,(result.stdout,result.stderr))
            self.assertEqual(seen.read_text().splitlines(),["install","run"])
            from kit.runtime.settings import project_settings
            self.assertEqual(project_settings(project)["matrix"][0]["command"],
                             ["@process/scripts/pnpm-offline-check","typecheck"])

    def test_compact_rows_preserve_ordered_argv_and_explicit_admission(self):
        from kit.runtime.settings import project_settings
        project = {"streamTests": {"command": ["bash", "tools/stream"]}, "offlinePnpmStore": "/offline",
                   "matrix": [{"id": "one", "stream": "unit"}, {"id": "pkg", "offlineScript": "check"},
                              {"id": "inspect", "command": ["inspect"]}],
                   "heavyRuns": {"additionalStreamCommands": ["task"], "commands": [["native"]]}}
        effective = project_settings(project)
        self.assertEqual([r["command"] for r in effective["matrix"]], [
            ["bash", "tools/stream", "unit"], ["@process/scripts/pnpm-offline-check", "check", "/offline"], ["inspect"]])
        self.assertEqual(effective["heavyRuns"]["commands"], [
            ["bash", "tools/stream", "unit"], ["bash", "tools/stream", "task"], ["native"]])
        self.assertEqual(project_settings(effective)["matrix"], effective["matrix"])
        with self.assertRaisesRegex(ValueError, "argv list"):
            project_settings({**project, "heavyRuns": {"additionalStreamCommands": [], "commands": None}})

    def test_constant_load_ceiling_and_machine_overrides_use_the_same_slots(self):
        from datetime import datetime
        scripts = SCRIPTS if SCRIPTS.is_dir() else Path(__file__).resolve().parents[3] / ".process/scripts"
        tool = runpy.run_path(str(scripts / "heavy-lock.py"))
        scalar = {"loadCeiling": 200}
        windows = {"loadCeilings": [{"from":"07:00","to":"23:00","ceiling":60}]}
        self.assertIsNone(tool["check_tuning"](scalar,""))
        self.assertIsNotNone(tool["check_tuning"]({**scalar, **windows},""))
        for hour in (0, 8, 16, 23):
            now = datetime(2026, 1, 1, hour)
            self.assertEqual(tool["ceiling"](tool["tuning"](scalar,windows),now),60)
            self.assertEqual(tool["ceiling"](tool["tuning"](windows,scalar),now),200)

    def test_sql_row_enters_project_environment_using_installed_timing_and_runner(self):
        scripts = SCRIPTS if SCRIPTS.is_dir() else Path(__file__).resolve().parents[3] / ".process/scripts"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            project, run = root / "source", root / "run"
            run.mkdir(mode=0o700)
            subprocess.run(["git", "init", "-q", project], check=True)
            (project / "tools").mkdir()
            config = project / ".process/project.json"
            config.parent.mkdir()
            config.write_text(json.dumps({"name":"fixture", "repository":{"slug":"fixture/project"},
                "matrix":[{"id":"sql", "command":["python3","-c","print('SQL row verified')"], "heavy":True}],
                "heavyRuns":{"wrapper":"tools/wrapper","slots":2}, "testEnvironment":{"supervisor":"tools/test-environment"},
                "matrixFixture":{"projectScript":"tools/fixture.py","rows":["sql"]}}))
            wrapper = project / "tools/wrapper"
            wrapper.write_text('#!/bin/sh\nexec "$@"\n')
            wrapper.chmod(0o755)
            supervisor = project / "tools/test-environment"
            supervisor.write_text("#!/usr/bin/env python3\n"
                "import json,os,pathlib,sys,tempfile\n"
                "from pathlib import Path\n"
                "cwd=Path.cwd(); work=Path(tempfile.mkdtemp(dir=cwd))\n"
                "assert sys.argv[1:3] == ['train','--task'] and sys.argv[3] in ('sql','sql-w1')\n"
                "pathlib.Path(os.environ['SEEN']).write_text(json.dumps(sys.argv[4:]))\n"
                "(work/'clone').symlink_to(cwd); (work/'fixture').mkdir(mode=0o700)\n"
                "env=work/'fixture/environment.json'; env.write_text('{}'); env.chmod(0o600)\n"
                "os.environ['PROCESS_FIXTURE_RUN_DIRECTORY']=str(work); os.execv(sys.argv[4],sys.argv[4:])\n")
            supervisor.chmod(0o755)
            (project / "tools/fixture.py").write_text("pass\n")
            subprocess.run(["git","-C",project,"add","."],check=True)
            subprocess.run(["git","-C",project,"-c","user.name=fixture","-c","user.email=fixture@example.test",
                            "commit","-qm","fixture"],check=True)
            seen = root / "seen.json"
            p = subprocess.run([scripts / "row-runner", "run", "--serial", "--record", run / "timing.jsonl"],
                               cwd=project,env=dict(os.environ,PROCESS_PROJECT_ROOT=str(project),SEEN=str(seen)),
                               capture_output=True,text=True,timeout=30)
            self.assertEqual(0, p.returncode, (p.stdout,p.stderr))
            command = json.loads(seen.read_text())
            self.assertEqual([str(scripts / "row-runner"),"on-fixture","--",str(scripts / "row-timing")],command[:4])
            self.assertIn("SQL row verified", (run / "sql.log").read_text())
            data = json.loads(config.read_text())
            data["codex"] = {"splitRows":{"sql":{"classes":[]}}}
            config.write_text(json.dumps(data))
            builder=root/"dotnet"
            builder.write_text('#!/bin/sh\ntest "$1" = build\n')
            builder.chmod(0o755)
            result=subprocess.run([scripts/"suite-split","run","--row","sql","--record",run/"split.jsonl"],
                                  cwd=project,env=dict(os.environ,PROCESS_PROJECT_ROOT=str(project),SEEN=str(seen),
                                  PATH=str(root)+os.pathsep+os.environ["PATH"]),capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,(result.stdout,result.stderr))
            self.assertEqual(json.loads(seen.read_text())[:4],[str(scripts/"row-runner"),"on-fixture","--in-place","--"])
            self.assertIn("SQL row verified",(run/"sql.w1.log").read_text())


    def test_installed_exemption_commands_and_hosted_script_boundary(self):
        scripts = SCRIPTS if SCRIPTS.is_dir() else Path(__file__).resolve().parents[3] / ".process/scripts"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            subprocess.run(["git", "init", "-q", root], check=True)
            config = root / ".process/project.json"
            config.parent.mkdir()
            config.write_text(json.dumps({"repository": {"slug": "example/second", "defaultBranch": "main"}}))
            env = dict(os.environ, PROCESS_PROJECT_ROOT=str(root))
            for name in ("record-exemption.sh", "exemption-wiki-check.sh"):
                result = subprocess.run([scripts / name], cwd=root, capture_output=True, text=True, env=env)
                self.assertEqual(1, result.returncode, result.stderr)
                self.assertIn("usage:", (result.stderr + result.stdout).lower())
            link = subprocess.check_output(["python3", "-IB", "-c",
                "import runpy,sys; print(runpy.run_path(sys.argv[1])['public_link'](7))",
                str(scripts / "exemption_wiki_check.py")], cwd=root, env=env, text=True).strip()
            self.assertEqual("https://github.com/example/second/wiki/Delivery-Exemptions#de-7", link)
            check = runpy.run_path(str(scripts / "train_project.py"))["shared_argument"]
            self.assertEqual(str(scripts / "delivery-check.sh"), check("@process/scripts/delivery-check.sh"))
            self.assertEqual("tools/own-check", check("tools/own-check"))
            with self.assertRaises(ValueError):
                check("@process/scripts/../outside")
            hosted = root / ".github/process-validator/train_project.py"
            hosted.parent.mkdir(parents=True)
            shutil.copy2(scripts / "train_project.py", hosted)
            with self.assertRaises(ValueError):
                runpy.run_path(str(hosted))["shared_argument"]("@process/scripts/delivery-check.sh")


    def test_matrix_uses_the_selected_checkout_fixture_and_installed_command(self):
        scripts = SCRIPTS if SCRIPTS.is_dir() else Path(__file__).resolve().parents[3] / ".process/scripts"
        matrix = runpy.run_path(str(scripts / "qa-matrix.py"))
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            for relative, expected in (("tools/fixture.py", "tools/fixture.py"),
                                       ("project/fixture.py", ".process/project/fixture.py")):
                source = repo / expected
                source.parent.mkdir(parents=True)
                source.write_text("pass\n")
                fixture = {"rows": ["one"], "projectScript": relative}
                self.assertEqual(fixture, matrix["read_fixture"]({"matrixFixture": fixture}, [{"id": "one"}], str(repo)))
                self.assertEqual(str(source), matrix["fixture_path"](repo, relative))
            (repo / "tools/escape.py").symlink_to(repo / ".process/project/fixture.py")
            for invalid in ("tools/escape.py", "tools/../outside.py", "/outside.py"):
                with self.assertRaises(matrix["Failure"]):
                    matrix["fixture_path"](repo, invalid)
            argv = matrix["row_argv"]({}, ["bash", "@process/scripts/check-test-switches.sh"], str(repo))
            self.assertEqual(["bash", str(scripts / "check-test-switches.sh")], argv)
            with self.assertRaises(matrix["Failure"]):
                matrix["row_argv"]({}, ["bash", "@process/scripts/../secret"], str(repo))
            runner = runpy.run_path(str(scripts / "row-runner.py"))
            for adapter, entry in (("tools/fixture.py", "tools/test-environment"),
                                   ("project/fixture.py", ".process/project/test-environment")):
                policy = {"heavyRuns": {"wrapper": "wrapper"}, "matrixFixture": {"projectScript": adapter},
                          "testEnvironment": {"supervisor": entry}}
                row = runner["Row"](0, {"id": "sql", "command": ["check"]}, True, project=policy)
                self.assertEqual(str(repo / entry), runner["sql_launch"](row, str(repo), [])[1])
            row = runner["Row"](0, {"id": "sql", "command": ["check"]}, True,
                                project={"heavyRuns": {"wrapper": "wrapper"}, "matrixFixture": {"projectScript": "tools/fixture.py"}})
            self.assertEqual(str(scripts / "test-environment"), runner["sql_launch"](row, str(repo), [])[1])

    def test_browser_failure_is_baseline_only_when_both_matrix_reports_name_it(self):
        parser = runpy.run_path(str(SCRIPTS / "baseline-compare.py"))
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp) / "source"
            subprocess.run(["git", "init", "-q", repo], check=True)
            (repo / ".process").mkdir()
            report = {"suites": [{"file": "phone.spec.ts", "title": "", "specs": [
                {"title": "phone layout", "tests": [{"results": [{"status": "failed"}]}]}]}]}
            (repo / "report.json").write_text(json.dumps(report))
            command = ["python3", "-c", "import os, shutil; shutil.copyfile('report.json', os.environ['BROWSER_MANIFEST']); raise SystemExit(1)"]
            row = {"id": "browser", "command": command,
                   "failures": {"parser": "playwright-json", "path": "browser.playwright.json"}}
            project = {"matrix": [row], "director": {"settings": {"memoryFloorGiB": 0}},
                       "codex": {"splitRows": {"browser": {"manifest": "BROWSER_MANIFEST"}}}}
            (repo / ".process/project.json").write_text(json.dumps(project))
            subprocess.run(["git", "-C", repo, "add", "."], check=True)
            subprocess.run(["git", "-C", repo, "remote", "add", "origin", str(repo)], check=True)
            folders = []
            for revision in ("default", "train"):
                subprocess.run(["git", "-C", repo, "-c", "user.name=Test", "-c", "user.email=test@example.test",
                                "commit", "--allow-empty", "-qm", revision], check=True)
                head = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], text=True).strip()
                result = subprocess.run([SCRIPTS / "qa-matrix.sh", "--ref", head, "--rows", "browser"], cwd=repo,
                                        env={**os.environ, "PROCESS_PROJECT_ROOT": str(repo), "TMPDIR": temp},
                                        capture_output=True, text=True, timeout=45)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                folders.append(Path(result.stdout.splitlines()[-1]).parent)
            config = {"ids": {"browser"}, "parsers": parser["parser_map"](project)}
            tests, problem = parser["failing_tests"](config, folders[1], "browser", "train")
            self.assertIsNone(problem)
            self.assertEqual(parser["compare_rows"](config, {"browser": tests}, folders[0])["browser"],
                             ("BASELINE", ["phone.spec.ts > phone layout"], None))

    def test_launch_manual_gets_load_limits_from_the_owning_project(self):
        manual = (SCRIPTS / "launch-rules.md").read_text()
        load_rule = next(line for line in manual.splitlines() if line.startswith("| Load |"))
        self.assertIn("heavyRuns.loadCeilings", load_rule)
        self.assertNotRegex(load_rule, r"\b\d{2}:\d{2}\b")
        self.assertIn("Readiness is checked upstream", manual)
        self.assertNotIn("select-next", manual)

    def test_start_receipt_names_the_approved_criteria_even_if_the_live_issue_changed(self):
        adapter = runpy.run_path(str(SCRIPTS/"plan_review.py"))
        gate = adapter["command_gate"]
        approved = [dict(number=1,text="Keep the original value")]
        record = dict(criteria=approved,approved=dict(version=1))
        from unittest.mock import Mock
        diff = Mock()
        diff.empty.return_value = True
        with patch.dict(gate.__globals__,issue_context=lambda *_:(1,"root","title","different body"),
                        approved_record=lambda *_:("path",record),record_relative=lambda *_:"path",task_diff=lambda *_:diff), \
                patch("builtins.print") as output:
            gate(["1","--for-start"])
            self.assertEqual(json.loads(output.call_args.args[0])["criteria"],approved)

    def test_start_rejects_a_criterion_changed_while_the_gate_runs(self):
        adapter = runpy.run_path(str(SCRIPTS/"set_status.py"))
        start = adapter["start_registered_task"]
        url = "https://api.github.com/repos/example/project"
        task = dict(number=1,state="open",type={"name":"Task"},repository_url=url,
                    body="### Acceptance criteria\n- [ ] 1. Keep the original value")
        def gate(argv, **kwargs):
            task["body"] = "### Acceptance criteria\n- [ ] 1. Replace the original value"
            receipt = dict(issue=1,result="approved",criteria=[dict(number=1,text="Keep the original value")])
            return subprocess.CompletedProcess(argv,0,json.dumps(receipt))
        with patch.dict(start.__globals__,REPOSITORY="example/project",ISSUES={},issue=lambda _:task.copy(),
                        project_item=lambda *_:{"status":"Planned"},cap_refusal=lambda _:None,
                        coverage_refusal=lambda *_:None,set_status=lambda *_:self.fail("stale criteria reached a status write")), \
                patch("subprocess.run",gate), self.assertRaisesRegex(adapter["Failure"],"criteria"):
            start(1)

    def test_start_observes_capacity_and_task_status_after_plan_review(self):
        adapter = runpy.run_path(str(SCRIPTS/"set_status.py"))
        start = adapter["start_registered_task"]
        url = "https://api.github.com/repos/example/project"
        records = {n:dict(number=n,state="open",type={"name":"Task" if n==1 else "Requirement"},
                          repository_url=url,parent_issue_url=url+"/issues/2" if n==1 else None,
                          body="### Acceptance criteria\n- [ ] 1. Keep the value")
                   for n in (1,2)}
        for initial in ("Planned","In progress"):
            with self.subTest(initial=initial):
                statuses = {1:initial,2:"Planned"}
                reviewed = False
                def gate(*args, **kwargs):
                    nonlocal reviewed
                    reviewed = True
                    if initial == "In progress":
                        statuses[1] = "Complete"
                    return subprocess.CompletedProcess(args,0,'{"issue":1,"result":"approved","criteria":[{"number":1,"text":"Keep the value"}]}')
                with patch.dict(start.__globals__,REPOSITORY="example/project",IN_PROGRESS="In progress",
                                ISSUES={},issue=records.__getitem__,project_item=lambda repo,n:{"status":statuses[n]},
                                cap_refusal=lambda n:"capacity reached" if reviewed else None,
                                coverage_refusal=lambda *args:None,set_status=lambda *args:self.fail("unexpected write")), \
                        patch("subprocess.run",gate), self.assertRaises(adapter["Failure"]):
                    start(1)

    def test_gate_refuses_changed_parent_links_before_the_first_write(self):
        adapter = runpy.run_path(str(SCRIPTS/"set_status.py"))
        env = adapter["start_registered_task"].__globals__
        url = "https://api.github.com/repos/example/project"
        for changed in (1,2):
            with self.subTest(changed=changed):
                records = {n:dict(number=n,state="open",type={"name":"Task" if n==1 else "Requirement"},
                                  repository_url=url,parent_issue_url=url+f"/issues/{n+1}" if n<3 else None)
                           for n in (1,2,3)}
                def gate(*args,**kwargs):
                    records[changed]["parent_issue_url"] = url+"/issues/9"
                    return subprocess.CompletedProcess(args,0,'{"issue":1,"result":"approved"}')
                with patch.dict(env,REPOSITORY="example/project",ISSUES={},issue=lambda n:records[n].copy(),
                                project_item=lambda *a:{"status":"Planned"},cap_refusal=lambda n:None,
                                coverage_refusal=lambda n,s:None,set_status=lambda *a:self.fail("stale ancestry write")), \
                        patch("subprocess.run",gate), self.assertRaises(adapter["Failure"]):
                    adapter["start_registered_task"](1)

    def test_gate_cannot_start_a_task_closed_or_retyped_during_review(self):
        adapter = runpy.run_path(str(SCRIPTS/"set_status.py"))
        env = adapter["start_registered_task"].__globals__
        url = "https://api.github.com/repos/example/project"
        for state, kind in (("closed","Task"), ("open","Bug")):
            with self.subTest(state=state,kind=kind):
                issue = dict(number=1,state="open",type={"name":"Task"},repository_url=url)
                def gate(*args, **kwargs):
                    issue.update(state=state,type={"name":kind})
                    return subprocess.CompletedProcess(args,0,'{"issue":1,"result":"approved"}')
                with patch.dict(env,REPOSITORY="example/project",ISSUES={},IN_PROGRESS="In progress",
                                gh=lambda *a,**kw:issue.copy(),project_item=lambda *a:{"status":"Planned"},
                                cap_refusal=lambda n:None,coverage_refusal=lambda n,s:None,
                                set_status=lambda *a:self.fail("unexpected board write")), patch("subprocess.run",gate):
                    with self.assertRaises(adapter["Failure"]):
                        adapter["start_registered_task"](1)

    def test_start_task_resumes_partial_project_status_writes_and_preserves_finished_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            scripts = Path(tmp)/"kit/scripts"
            shutil.copytree(SCRIPTS, scripts)
            adapter = runpy.run_path(str(scripts/"set_status.py"))
            env = adapter["start_registered_task"].__globals__
            slug = "example/project"
            statuses = {1:"Planned", 2:"Planned", 3:"Done"}
            records = {n:dict(number=n,state="open",type={"name":"Task" if n==1 else "Requirement"},
                              repository_url=f"https://api.github.com/repos/{slug}",body="### Acceptance criteria\n- [ ] 1. Keep the value",
                              parent_issue_url=f"https://api.github.com/repos/{slug}/issues/{n+1}" if n<3 else None)
                       for n in statuses}
            writes = []
            def write(number, status):
                writes.append(number)
                if writes == [1,2]:
                    return 3
                statuses[number] = status
                return 0
            with patch.dict(env,REPOSITORY=slug,IN_PROGRESS="In progress",issue=records.__getitem__,
                            project_item=lambda repo,n:{"status":statuses[n]},cap_refusal=lambda number:None,
                            coverage_refusal=lambda n,s:None,set_status=write), patch("subprocess.run") as run:
                run.return_value.returncode = 0
                run.return_value.stdout = '{"issue":1,"result":"approved","version":1,"criteria":[{"number":1,"text":"Keep the value"}]}'
                self.assertEqual(adapter["start_registered_task"](1), 3)
                self.assertEqual(adapter["start_registered_task"](1), 0)
                self.assertEqual(writes,[1,2,2])
                self.assertEqual(statuses,{1:"In progress",2:"In progress",3:"Done"})

    def test_task_start_refuses_before_writing_when_any_gate_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            scripts = Path(tmp)/"kit/scripts"
            shutil.copytree(SCRIPTS, scripts)
            adapter = runpy.run_path(str(scripts/"set_status.py"))
            env = adapter["main"].__globals__
            url = "https://api.github.com/repos/example/project"
            for case in ("closed","wrong type","finished","cycle","foreign parent","capacity","readiness","plan"):
                with self.subTest(case=case):
                    record = dict(number=1,state="closed" if case=="closed" else "open",repository_url=url,
                                  type={"name":"Bug" if case=="wrong type" else "Task"})
                    if case in ("cycle","foreign parent"):
                        parent = url if case=="cycle" else url+"-other"
                        record["parent_issue_url"] = parent+"/issues/1"
                    with patch.dict(env,REPOSITORY="example/project",IN_PROGRESS="In progress",SETTABLE=["In progress"],
                                    PROJECT_ERROR=None,SKIPPED=None,issue=lambda n:record,
                                    project_item=lambda repo,n:{"status":"Merged" if case=="finished" else "Planned"},
                                    cap_refusal=lambda n:"at capacity" if case=="capacity" else None,
                                    coverage_refusal=lambda n,s:"not ready" if case=="readiness" else None,
                                    set_status=lambda *args:self.fail("unexpected board write")), patch("subprocess.run") as run:
                        run.return_value.returncode = 2
                        run.return_value.stderr = "missing approval"
                        self.assertNotEqual(adapter["main"](["--start-task","1"]), 0)
                        self.assertEqual(run.call_count,int(case=="plan"))

    def test_installed_sql_worker_uses_the_registered_checkout_chain(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = Path(tmp)/".process"
            scripts = kit/"scripts"
            scripts.mkdir(parents=True)
            (kit/"release-manifest.json").write_text("{}")
            runner = runpy.run_path(str(shutil.copy2(SCRIPTS/"row-runner.py",scripts)))
        root = "/project"
        cfg = {"heavyRuns":{"wrapper":".claude/scripts/heavy-lane.sh"},"codex":{"checkoutSqlRowTools":True}}
        row = runner["Row"](0,{"id":"sql","command":["check"],"heavy":True},True,project=cfg)
        record = "/scratch/times.jsonl"
        argv = runner["sql_launch"](row,root,runner["timing_words"](row,root,record))
        self.assertEqual(argv[5:9],["/project/.process/scripts/row-runner","on-fixture","--",
                                    "/project/.process/scripts/row-timing"])

    def test_project_provenance_reads_without_project_status_hooks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scripts = root/".process/scripts"
            scripts.mkdir(parents=True)
            for name in ("provenance-check","provenance-check.py","commit-check.py","train_project.py","gh_process.py"):
                shutil.copy2(SCRIPTS/name,scripts/name)
            (scripts.parent/"project.json").write_text(json.dumps(dict(repository=dict(slug="acme/example",defaultBranch="main"),
                                                                    labels=dict(question="question",type=["bug"]))))
            gh = root/"gh"
            gh.write_text("#!/bin/sh\nexit 75\n")
            gh.chmod(0o755)
            env = dict(os.environ,PROCESS_PROJECT_ROOT=tmp,PATH=tmp+os.pathsep+os.environ["PATH"])
            for number,code in ((None,0),(7,75)):
                claims = root/"claims.json"
                claims.write_text(json.dumps(dict(pr=number,head=None,body_sha256="0"*64,claims=[])))
                result = subprocess.run([scripts/"provenance-check","--claims",claims,"--json"],
                                        cwd=root,env=env,capture_output=True,text=True)
                self.assertEqual(result.returncode,code,result.stderr)

            (scripts.parent/"project.json").write_text(json.dumps(dict(repository=dict(slug="acme/example",defaultBranch="main"),
                                                                    tracker=dict(ownerType="User",number=68,statuses={}))))
            claims.write_text(json.dumps(dict(pr=None,head=None,body_sha256="0"*64,claims=[])))
            result=subprocess.run([SCRIPTS/"provenance-check","--claims",claims,"--json"],
                                  cwd=root,env=env,capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)

    def test_plan_tools_require_the_worktree_and_owning_herdr_terminal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            environment = dict(os.environ)
            environment.pop("HC_TERMINAL_ID",None)
            tab = subprocess.run([SCRIPTS/"plan-tab","submit","12"],cwd=root,env=environment,
                                 text=True,capture_output=True)
            self.assertEqual(tab.returncode,0,tab.stderr)
            self.assertIn("not in Herdr",tab.stdout)
            review = subprocess.run([SCRIPTS/"plan-review","store","12"],cwd=root,env=environment,
                                    text=True,capture_output=True)
            self.assertEqual(review.returncode,2)
            self.assertIn("not in a git worktree",review.stderr)
            self.assertEqual(list(root.iterdir()),[])
    def test_audit_reports_the_exact_uncovered_project_instruction(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git","init","-q",root],check=True)
            config = root/".process/project/manual-ops.json"
            config.parent.mkdir(parents=True)
            config.write_text(json.dumps({"folders":["docs"],"covered":[]}))
            (root/"docs").mkdir()
            (root/"docs/tasks.md").write_text("Run `gh issue edit 1`.\n")
            subprocess.run(["git","add","."],cwd=root,check=True)
            result = subprocess.run([SCRIPTS/"manual-ops-audit","scan"],cwd=root,
                                    env=dict(os.environ,PROCESS_PROJECT_ROOT=tmp),capture_output=True,text=True)
            self.assertEqual(result.returncode,1,result.stderr)
            self.assertIn("docs/tasks.md:1: gh issue edit NOT COVERED",result.stdout)
    def test_loop_usage_reads_only_the_selected_project_and_disposable_session_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/".process").mkdir()
            project = root/".process/project.json"
            project.write_text("{}")
            command = SCRIPTS.parent/"adapters/codex/scripts/loop-usage"
            env = dict(os.environ, PROCESS_PROJECT_ROOT=tmp, HOME=tmp)
            def measure():
                return subprocess.run([command], cwd=root, env=env, capture_output=True, text=True, timeout=10)
            absent = measure()
            self.assertEqual(absent.returncode, 0, absent.stderr)
            self.assertIn("nothing to measure", absent.stdout)
            project.write_text(json.dumps({"loops":[{"scheduler":"Herdr","cwd":"(?P<loop>review)"}]}))
            missing = measure()
            self.assertEqual(missing.returncode, 1, missing.stderr)
            sessions = root/".codex/sessions"
            sessions.mkdir(parents=True)
            record = dict(timestamp="2026-01-01T01:00:00Z",type="session_meta",payload={"cwd":"/work/review"})
            (sessions/"example.jsonl").write_text(json.dumps(record)+"\n")
            counted = measure()
            self.assertEqual(counted.returncode, 0, counted.stderr)
            self.assertIn("loop review (Herdr): 1 runs, 1 without token records", counted.stdout)

    def test_installed_cleanup_stays_off_without_the_project_capability(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/".process").mkdir()
            (root/".process/project.json").write_text("{}")
            done=subprocess.run([SCRIPTS/"run-cleanup","start"],cwd=root,env=dict(os.environ,PROCESS_PROJECT_ROOT=tmp),
                                text=True,capture_output=True)
            self.assertEqual(done.returncode,0,done.stderr)
            self.assertIn("cleanup is off",done.stdout)
            self.assertEqual(list(root.iterdir()),[root/".process"])

    def test_shared_heavy_and_complete_gates_reject_unreadable_project_data_before_external_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/".process").mkdir()
            project=root/".process/project.json"
            env=dict(os.environ,PROCESS_PROJECT_ROOT=tmp,TEST_SLOT_DIR=str(root/"slots"),TEST_SLOT_LOAD="0")
            project.write_text("{")
            for command in ([SCRIPTS/"complete-check","12","88"],[SCRIPTS/"heavy-lane.sh","sh","-c","touch executed"]):
                with self.subTest(command=command[0]):
                    done=subprocess.run(command,cwd=root,env=env,text=True,capture_output=True,timeout=20)
                    self.assertEqual(done.returncode,2,done.stderr)
                    self.assertIn("project.json",done.stderr)
                    self.assertFalse((root/"executed").exists())
            project.write_text(json.dumps({"name":"fixture","heavyRuns":"invalid configuration"}))
            invalid=subprocess.run([SCRIPTS/"heavy-lane.sh","sh","-c","touch executed"],cwd=root,env=env,text=True,capture_output=True)
            self.assertNotEqual(invalid.returncode,0)
            self.assertIn("heavyRuns",invalid.stderr)
            self.assertFalse((root/"executed").exists())

    def test_installed_check_runner_resolves_project_callbacks_before_selecting_the_suite(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/".process/project").mkdir(parents=True)
            (root/".process/project.json").write_text("{}")
            (root/".claude/scripts").mkdir(parents=True)
            (root/".claude/scripts/preflight.py").write_text("RUNNERS='scripts/tests'\nHOOK_RUNNER='hooks'\n")
            (root/".process/project/check_runtime.py").write_text(
                "def use_pool(pool, caller):\n    return f'{caller} refused fixture pool {pool}'\n")
            done=subprocess.run([SCRIPTS/"run-checks.sh","--pool","foreign"],cwd=root,env=dict(os.environ,PROCESS_PROJECT_ROOT=tmp),
                                text=True,capture_output=True,timeout=15)
            self.assertEqual(done.returncode,2,done.stderr)
            self.assertIn("run-checks refused fixture pool foreign",done.stderr)
            flat = root/"machine"/".process"
            shutil.copytree(SCRIPTS, flat/"scripts")
            (flat/"release-manifest.json").write_text("{}")
            installed = subprocess.run([flat/"scripts/run-checks.sh","--pool","foreign"],cwd=root,
                                       env=dict(os.environ,PROCESS_PROJECT_ROOT=tmp),text=True,capture_output=True,timeout=15)
            self.assertIn("run-checks refused fixture pool foreign", installed.stderr)
            self.assertEqual(installed.returncode, 2)
            quota = root/"cpu.max"
            quota.write_text("100000 100000")
            with patch.dict(os.environ, PROCESS_PROJECT_ROOT=tmp), patch("os.cpu_count", return_value=24):
                runner = runpy.run_path(str(SCRIPTS/"run_checks.py"))
                self.assertEqual(runner["runner_cpu_count"](quota), 1)

    def test_instruction_checker_uses_the_selected_project_and_reports_its_broken_local_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            scripts=root/".process"
            scripts.mkdir()
            (scripts/"project.json").write_text("{}")
            (scripts/"guide.md").write_text("[Required file](absent.md)\n")
            runtime=runpy.run_path(str(SCRIPTS/"instruction_env.py"))
            interpreter=runtime["parser_python"](root)
            env=dict(os.environ,PROCESS_PROJECT_ROOT=tmp,PATH=str(Path(interpreter).parent)+os.pathsep+os.environ["PATH"])
            result=subprocess.run([SCRIPTS/"check-instructions.sh"],cwd=root,env=env,capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,1,result.stderr)
            self.assertIn("absent.md",result.stdout+result.stderr)

    def test_two_file_project_checks_its_own_instructions_and_the_installed_guides(self):
        scripts = SCRIPTS if SCRIPTS.is_dir() else Path(__file__).resolve().parents[3] / ".process/scripts"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            kit = root / "process-kit"
            shutil.copytree(scripts, kit / "scripts")
            (kit / "definitions").mkdir()
            for name in ("definition-of-ready", "definition-of-complete", "definition-of-done", "risk-lanes", "qa-matrix"):
                (kit / "definitions" / (name + ".md")).write_text("# Fixture\n")
            adapter = kit / "adapters/copilot/copilot-instructions.md"
            adapter.parent.mkdir(parents=True)
            adapter.write_text("# Copilot\n")
            project = root / "checkout"
            (project / ".github").mkdir(parents=True)
            pointer = project / ".github/copilot-instructions.md"
            pointer.write_text("Read the installed Copilot adapter at `~/.process/adapters/copilot/copilot-instructions.md` "
                               "on the host or `/run/process-kit/adapters/copilot/copilot-instructions.md` in a managed worker.\n")
            (project / ".process").mkdir()
            (project / ".process/journal.allowed-signers").touch()
            config = project / ".process/project.json"
            config.write_text('{"repository":{"slug":"example/kit"}}')
            for name in ("AGENTS.md", "CLAUDE.md"):
                (project / name).write_text("[Project settings](.process/project.json)\n")
            interpreter = runpy.run_path(str(scripts / "instruction_env.py"))["parser_python"](root)
            env = dict(os.environ, PROCESS_PROJECT_ROOT=str(project), PATH=str(Path(interpreter).parent) + os.pathsep + os.environ["PATH"])
            def check():
                return subprocess.run([kit / "scripts/check-instructions.sh"], cwd=project, env=env,
                                      capture_output=True, text=True, timeout=30)
            adapter.write_text(f"example/kernel, example/kitten, other-example/kit, example/kit.next, {project}-sibling\n")
            green = check()
            self.assertEqual(green.returncode, 0, green.stderr)
            self.assertNotIn("skipped: optional portability", green.stdout)
            adapter.write_text(f"https://github.com/Example/KIT.git\n`{project.resolve()}/tools`\n")
            identities = check()
            self.assertEqual(identities.returncode, 1)
            for expected in ("example/kit", str(project.resolve())):
                self.assertIn("project-specific identifier: " + expected, identities.stderr)
            config.write_text('{"repository":{"slug":"example/kit"},"portability":{"terms":["fixture-vendor"]}}')
            adapter.write_text("[Missing](absent.md)\nfixture-vendor\n")
            (kit / "scripts/rogue.py").write_text('schedule(cron="0 0 * * *")\n')
            (project / "AGENTS.md").write_text("[Missing](local.md)\n")
            red = check()
            self.assertEqual(red.returncode, 1)
            for expected in ("absent.md", "local.md", "recurring schedule", "project-specific term"):
                self.assertIn(expected, red.stderr)

    def test_shared_source_bundle_selects_the_working_checkout_before_installation(self):
        scripts = SCRIPTS if SCRIPTS.is_dir() else Path(__file__).resolve().parents[3] / ".process/scripts"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            kit = root / "director" / ".process"
            (kit / "scripts").mkdir(parents=True)
            (kit / "runtime").mkdir()
            (kit / "runtime/settings.py").touch()
            (kit / "config.json").write_text("{}")
            project = root / "checkout"
            (project / ".git").mkdir(parents=True)
            helper = runpy.run_path(str(scripts / "train_project.py"))
            with patch.dict(os.environ, clear=True), patch("pathlib.Path.cwd", return_value=project):
                self.assertEqual(Path(helper["project_file"](kit / "scripts")), project / ".process/project.json")

    def test_installed_mirror_and_switch_checkers_read_the_named_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            installed=root/"release/scripts"
            installed.mkdir(parents=True)
            for entry in ("check-mirrors.sh","check_mirrors.py","check-test-switches.sh","check_test_switches.py","train_project.py"):
                shutil.copy2(SCRIPTS/entry,installed/entry)
            (root/".process").mkdir()
            file=root/".process/project.json"
            env=dict(os.environ,PROCESS_PROJECT_ROOT=tmp)
            for name,field in (("check-mirrors.sh","mirrors"),("check-test-switches.sh","testSwitches")):
                with self.subTest(entry=name):
                    file.write_text(json.dumps({field:False}))
                    bad=subprocess.run([installed/name],cwd=root,env=env,capture_output=True,text=True)
                    self.assertEqual(bad.returncode,2,bad.stderr)
                    self.assertIn(field,bad.stderr)
                    file.write_text("{}")
                    good=subprocess.run([installed/name],cwd=root,env=env,capture_output=True,text=True)
                    self.assertEqual(good.returncode,0,good.stderr)
                    self.assertFalse((installed/"__pycache__").exists(),"checker mutated its installed release")

    def test_shared_test_slot_reads_project_admission_and_preserves_argv_and_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/".process").mkdir()
            settings=root/".process/project.json"
            env=dict(os.environ,PROCESS_PROJECT_ROOT=tmp,TEST_SLOT_DIR=str(root/"slots"),TEST_SLOT_LOAD="0")
            args=[SCRIPTS/"test-slot","sh","-c",'echo "$1"; exit 17',"command","argument with spaces"]
            settings.write_text(json.dumps(dict(testSuites=dict(slots=0))))
            refused=subprocess.run(args,cwd=root,env=env,text=True,capture_output=True,timeout=15)
            self.assertEqual(refused.returncode,2)
            self.assertIn("testSuites.slots",refused.stderr)
            self.assertEqual(refused.stdout,"")
            settings.write_text(json.dumps(dict(testSuites=dict(slots=1,loadCeiling=1))))
            ran=subprocess.run(args,cwd=root,env=env,text=True,capture_output=True,timeout=15)
            self.assertEqual((ran.returncode,ran.stdout),(17,"argument with spaces\n"),ran.stderr)

    def test_provenance_entries_use_the_selected_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root/".process"
            folder.mkdir()
            config = folder/"project.json"
            config.write_text(json.dumps(dict(repository=dict(slug="o/r",defaultBranch="main"),
                                              labels=dict(question="question",type=["bug"]))))
            env = dict(os.environ,PROCESS_PROJECT_ROOT=tmp)
            body = root/"body"
            body.write_text("A simple change.\n")
            claims = subprocess.run([SCRIPTS/"provenance-claims","--body-file",body],cwd=root,
                                    env=env,text=True,capture_output=True)
            self.assertEqual(claims.returncode,0,claims.stderr)
            self.assertEqual(json.loads(claims.stdout)["claims"],[])
            config.write_text("{}")
            for name in ("provenance-check","provenance-locate"):
                result = subprocess.run([SCRIPTS/name,"--pr","8","--json"],cwd=root,
                                        env=env,text=True,capture_output=True)
                self.assertEqual(result.returncode,1,result.stderr)
                self.assertIn(str(config),result.stderr)
    def test_shared_trunk_checker_reads_project_opt_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root/".process"
            folder.mkdir()
            (folder/"project.json").write_text(json.dumps({"repository":{"slug":"o/r","defaultBranch":"main"}}))
            run = subprocess.run([SCRIPTS/"trunk-check","17","--json"],cwd=root,
                env=dict(os.environ,PROCESS_PROJECT_ROOT=tmp),capture_output=True,text=True)
            self.assertEqual(run.returncode,0,run.stderr)
            self.assertIn("no review.noStackSince",run.stdout)

    def test_trunk_checker_accepts_empty_generated_files_only_as_a_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / ".process" / "project.json"
            config.parent.mkdir()
            for train, expected in (
                ({"buildCommands": [["true"]]}, "--queue"),
                ({"generatedFiles": {}}, "train.generatedFiles must be"),
                ({"generatedFiles": [""]}, "train.generatedFiles[0] must be"),
            ):
                with self.subTest(train=train):
                    config.write_text(json.dumps({
                        "repository": {"slug": "fixture/project"},
                        "review": {"noStackSince": "2026-01-01T00:00:00Z"},
                        "train": train,
                    }))
                    result = subprocess.run(
                        [SCRIPTS / "trunk-check", "17", "--queue", root / "missing-queue.json"],
                        cwd=root, env=dict(os.environ, PROCESS_PROJECT_ROOT=tmp),
                        capture_output=True, text=True,
                    )
                    self.assertEqual(result.returncode, 1)
                    self.assertIn(expected, result.stderr)

    def test_shared_baseline_filing_respects_project_opt_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/".process").mkdir()
            (root/".process/project.json").write_text("{}")
            result = subprocess.run([SCRIPTS/"baseline-bugs","--detail","absent"],cwd=root,
                                    env=dict(os.environ,PROCESS_PROJECT_ROOT=tmp),capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn("capability is off",result.stdout)

    def test_shared_status_writer_rejects_malformed_project_configuration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/".process").mkdir()
            (root/".process/project.json").write_text("{broken")
            result = subprocess.run([SCRIPTS/"set-status.sh","1","Todo"],cwd=root,
                                    env=dict(os.environ,PROCESS_PROJECT_ROOT=tmp),capture_output=True,text=True)
            self.assertNotEqual(result.returncode,0)
            self.assertIn("project.json",result.stderr)

    def test_personal_board_status_writer_uses_the_registered_owner_and_status_spelling(self):
        statuses = ["In progress", "Complete", "Asked", "Resolved"]
        config = dict(repository=dict(slug="owner/repo"), owners={"architect": []},
                      tracker=dict(kind="github-project", owner="owner", ownerType="User", number=5,
                                   statusField="Status", scriptSetBy=["architect"],
                                   statuses=[dict(name=name, setBy=["architect"]) for name in statuses],
                                   completion=dict(status="Complete", finished=["Complete"]),
                                   questions=dict(type="Question", statuses=["Asked", "Resolved"])))
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)/".process"
            project.mkdir()
            (project/"project.json").write_text(json.dumps(config))
            with patch.dict(os.environ, PROCESS_PROJECT_ROOT=tmp):
                writer = runpy.run_path(str(SCRIPTS/"set_status.py"))
        lookup = writer["project_ids"]
        with patch.dict(lookup.__globals__, graphql=lambda query, args: {"user": {"projectV2": {"id": "board"}}}):
            self.assertIn("user(login: $owner)", writer["PROJECT_QUERY"])
            self.assertEqual(lookup(), {"id": "board"})
        def page(*args, timeout=None):
            self.assertIn('filter="Status":"In progress"', args)
            self.assertIn("user(login: $owner)", args[3])
            return {"data": {"user": {"projectV2": {"items": {"nodes": [], "pageInfo": {"hasNextPage": False}}}}}}
        scan = writer["in_progress_page"]
        with patch.dict(scan.__globals__, gh=page):
            self.assertEqual(scan(None), ([], None))
    def test_installed_status_writer_invokes_its_own_metadata_validator(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)/".process"
            project.mkdir()
            (project/"project.json").write_text(json.dumps({"repository": {"slug": "owner/repo"}}))
            with patch.dict(os.environ, PROCESS_PROJECT_ROOT=tmp):
                writer = runpy.run_path(str(SCRIPTS/"set_status.py"))
                self.assertEqual(Path(writer["PR_METADATA"]), SCRIPTS/"pr-metadata")
                self.assertEqual(writer["metadata_failures"](0), (None, 2))

    def test_shared_criteria_requires_verifiable_qa_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/".process").mkdir()
            (root/".process/project.json").write_text(json.dumps(dict(repository=dict(slug="example/own"))))
            gh = root/"gh"
            gh.write_text('#!/bin/sh\n[ "$*" = "api repos/example/own/issues/39" ] || exit 3\ncat "$PROCESS_PROJECT_ROOT/issue"\n')
            gh.chmod(0o755)
            (root/"issue").write_text(json.dumps(dict(body="### Acceptance criteria\n- [x] 1. Display the report.")))
            env = dict(os.environ,PATH=tmp+os.pathsep+os.environ["PATH"],PROCESS_PROJECT_ROOT=tmp)
            result = subprocess.run([SCRIPTS/"criteria","check","39"],env=env,text=True,capture_output=True)
            self.assertEqual(result.returncode,2,result.stderr)
            self.assertIn("criterion 1",result.stderr)

    def test_shared_review_scope_uses_registered_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/".process").mkdir()
            config = root/".process/project.json"
            config.write_text(json.dumps(dict(repository=dict(slug="fixture/repo",defaultBranch="trunk"))))
            env = dict(os.environ,PROCESS_PROJECT_ROOT=tmp)
            result = subprocess.run([SCRIPTS/"review-scope","7"],env=env,text=True,capture_output=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn("the capability is off",result.stdout)
            config.write_text(json.dumps(dict(review=dict(scopes="invalid"))))
            result = subprocess.run([SCRIPTS/"review-scope","7"],env=env,text=True,capture_output=True)
            self.assertEqual(result.returncode,1,result.stderr)

    def test_shared_merge_replay_leaves_the_base_checkout_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git","init","-qb","main",root],check=True)
            subprocess.run(["git","-C",root,"-c","user.name=fixture","-c","user.email=fixture@example.test",
                            "commit","--allow-empty","-qm","base"],check=True)
            revision = subprocess.check_output(["git","-C",root,"rev-parse","HEAD"],text=True).strip()
            run = subprocess.run([SCRIPTS/"merge-replay","--base",revision,"--main","HEAD"],
                                 cwd=root,text=True,capture_output=True)
            self.assertEqual(run.returncode,0,run.stderr)
            self.assertIn(revision,run.stdout)
            self.assertEqual(subprocess.check_output(["git","-C",root,"status","--porcelain"]),b"")
            self.assertEqual(subprocess.check_output(["git","-C",root,"rev-parse","HEAD"],text=True).strip(),revision)

    def test_shared_launch_rules_read_project_and_enforce_paged_task_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git","init","-q",root],check=True)
            (root/".process").mkdir()
            project = dict(repository=dict(host="github",slug="owner/repo"),
                           tracker=dict(owner="owner",number=4,statusField="Status"),
                           heavyRuns=dict(slots=2,timeZone="America/New_York"),
                           director=dict(settings=dict(memoryFloorGiB=0,apiFloorPoints=0)))
            (root/".process/project.json").write_text(json.dumps(project))
            gh = root/"gh"
            gh.write_text("""#!/usr/bin/env python3
import json, sys
from pathlib import Path
args = sys.argv[1:]
def page(rows, cursor=None):
    return dict(nodes=rows,pageInfo=dict(hasNextPage=cursor is not None,endCursor=cursor))
if args == ["project","view","4","--owner","owner","--format","json"]:
    value = dict(id="P")
elif args == ["api","repos/owner/repo/issues/19"]:
    value = dict(type=dict(name="Task"))
elif args[:2] == ["api","graphql"]:
    query = args[3]
    if "pullRequests(" in query:
        data = dict(repository=dict(pullRequests=page([])))
    elif "projectItems(" in query:
        item = dict(id="I19",isArchived=False,project=dict(id="P"),status=dict(name="Planned"))
        data = dict(repository=dict(issue=dict(projectItems=page([item]))))
    elif "items(first:" in query:
        after = "cursor=second" in args
        count = int(Path(__file__).with_name("count").read_text())
        rows = [dict(id=str(i),isArchived=False,status=dict(name="In Progress"),
                     content=dict(__typename="Issue",issueType=dict(name="Task"),repository=dict(nameWithOwner="owner/repo"),
                                  number=i,title="Synthetic")) for i in (range(5,count) if after else range(5))]
        data = dict(node=dict(items=page(rows,None if after else "second")))
    elif "rateLimit{remaining}" in query:
        data = dict(rateLimit=dict(remaining=5000))
    else:
        sys.exit(2)
    value = dict(data=data)
else:
    sys.exit(2)
print(json.dumps(value))
""")
            gh.chmod(0o755)
            env = dict(os.environ, PROCESS_PROJECT_ROOT=tmp, DIRECTOR_SETTINGS_DIR=tmp,
                       PATH=tmp+os.pathsep+os.environ["PATH"])
            for count,expected in [(9,0),(10,1)]:
                (root/"count").write_text(str(count))
                run = subprocess.run([SCRIPTS/"launch-rules","19"],cwd=root,env=env,
                                     capture_output=True,text=True,timeout=15)
                self.assertEqual(run.returncode,expected,run.stderr)
                if expected:
                    self.assertIn("10 Tasks are In Progress",run.stderr)
                else:
                    self.assertEqual(run.stdout,"launch\n")

    def test_baseline_compare_respects_the_registered_projects_opt_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            subprocess.run(["git","init","-q",repo],check=True)
            (repo/".process").mkdir()
            (repo/".process/project.json").write_text("{}")
            result = subprocess.run([SCRIPTS/"baseline-compare","--evidence",repo],cwd=repo,
                                    env=dict(os.environ,PROCESS_PROJECT_ROOT=tmp),capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn("baselineCompare is missing",result.stdout)

    def test_shared_qa_gate_uses_the_selected_repository(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git","init","-q",root],check=True)
            (root/".process").mkdir()
            (root/".process/project.json").write_text('{"repository":{"slug":17}}')
            run = subprocess.run([SCRIPTS/"qa-gate-check","12","--no-delivery-check"],cwd=root,
                                 env=dict(os.environ,PROCESS_PROJECT_ROOT=tmp),capture_output=True,text=True)
            self.assertEqual(run.returncode,2)
            self.assertIn("repository.slug",run.stderr)
            (root/".process/project.json").write_text('{"repository":{"slug":"example/test","defaultBranch":"main"}}')
            gh = root/"gh"
            gh.write_text("#!/bin/sh\nprintf '%s\\n' '"+json.dumps({"headRefOid":"a"*40})+"'\n")
            gh.chmod(0o755)
            env = dict(os.environ,PROCESS_PROJECT_ROOT=tmp,PATH=tmp+os.pathsep+os.environ["PATH"])
            stale = subprocess.run([SCRIPTS/"qa-gate-check","--expected-head","b"*40,"12","--no-delivery-check"],
                                   cwd=root,env=env,text=True,capture_output=True)
            self.assertEqual(stale.returncode,2)
            self.assertIn("expected head",stale.stderr)
            self.assertFalse((root/".git/FETCH_HEAD").exists())

    def test_queue_sim_leaves_an_empty_project_queue_and_checkout_intact(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root/"source"
            subprocess.run(["git","init","-q","-b","main",repo],check=True)
            (repo/".process").mkdir()
            (repo/".process/project.json").write_text('{"repository":{"slug":"fixture/project","defaultBranch":"main"}}')
            subprocess.run(["git","-C",repo,"add","."],check=True)
            subprocess.run(["git","-C",repo,"-c","user.name=Test","-c","user.email=test@example.test",
                            "commit","-qm","base"],check=True)
            subprocess.run(["git","-C",repo,"remote","add","origin",str(repo)],check=True)
            fake = root/"gh"
            fake.write_text("#!/bin/sh\ntest \"$1 $2\" = 'pr list' || exit 13\necho '[]'\n")
            fake.chmod(0o755)
            env = dict(os.environ,TMPDIR=tmp,PATH=tmp+os.pathsep+os.environ["PATH"])
            before = subprocess.check_output(["git","-C",repo,"show-ref"])
            run = subprocess.run([SCRIPTS/"queue-sim"],cwd=repo,env=env,capture_output=True,text=True)
            self.assertEqual(run.returncode,0,run.stderr)
            self.assertEqual(before,subprocess.check_output(["git","-C",repo,"show-ref"]))
            self.assertFalse(list(root.glob("queue-sim-*")))

    def test_shared_suite_split_refuses_duplicate_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/".process").mkdir()
            (root/".process/project.json").write_text(json.dumps({"matrix":[{"id":"ui"}],
                "codex":{"splitRows":{"ui":{"runner":"browser"}}}}))
            report = root/"report.json"
            spec = dict(title="opens",id="one",file="a",tests=[dict(projectName="ui",results=[dict(status="passed")])])
            report.write_text(json.dumps({"suites":[dict(title="suite",file="a",specs=[spec],suites=[])]}))
            args = [SCRIPTS/"suite-split","check","--row","ui","--before",report,"--worker",report]
            ok = subprocess.run(args,cwd=root,text=True,capture_output=True)
            self.assertEqual(ok.returncode,0,ok.stdout+ok.stderr)
            duplicate = subprocess.run(args+["--worker",report],cwd=root,text=True,capture_output=True)
            self.assertEqual(duplicate.returncode,1,duplicate.stdout+duplicate.stderr)

    def test_shared_qa_matrix_clones_the_requested_commit_from_the_selected_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root/"source"
            subprocess.run(["git","init","-q",repo],check=True)
            (repo/".process").mkdir()
            matrix = [{"id":"alpha","command":["echo","observed"]},
                      {"id":"heavy","command":["echo","leased"],"heavy":True}]
            policy = {"matrix":matrix,"director":{"settings":{"memoryFloorGiB":0}},
                      "heavyRuns":{"lockDir":str(root/"private-slots"),"slots":2}}
            (repo/".process/project.json").write_text(json.dumps(policy))
            subprocess.run(["git","-C",repo,"add","."],check=True)
            subprocess.run(["git","-C",repo,"-c","user.name=Test","-c","user.email=test@example.test",
                            "commit","-qm","matrix"],check=True)
            subprocess.run(["git","-C",repo,"remote","add","origin",str(repo)],check=True)
            head = subprocess.check_output(["git","-C",repo,"rev-parse","HEAD"],text=True).strip()
            result = subprocess.run([SCRIPTS/"qa-matrix.sh","--ref",head,"--rows","alpha,heavy"],cwd=repo,
                                    env=dict(os.environ,PROCESS_PROJECT_ROOT=str(repo),TMPDIR=tmp,
                                             DIRECTOR_SETTINGS_DIR=str(root/"settings")),
                                    capture_output=True,text=True,timeout=45)
            self.assertEqual(result.returncode,0,result.stderr+result.stdout)
            evidence = Path(result.stdout.splitlines()[-1]).read_text()
            self.assertIn(head,evidence)
            self.assertIn("observed",evidence)
            self.assertIn("leased",evidence)
            self.assertTrue((root/"private-slots/slot-1").is_file())
            gh = root/"gh"
            gh.write_text("#!/bin/sh\nprintf '%s\\n' '"+json.dumps({"headRefOid":head,"baseRefOid":head})+"'\n")
            gh.chmod(0o755)
            env = dict(os.environ,PATH=tmp+os.pathsep+os.environ["PATH"],TMPDIR=tmp,
                       PROCESS_PROJECT_ROOT=str(repo),DIRECTOR_SETTINGS_DIR=str(root/"settings"))
            command = [SCRIPTS/"qa-matrix.sh","--expected-head"]
            stale = subprocess.run(command+["f"*40,"12"],cwd=repo,env=env,capture_output=True,text=True,timeout=45)
            self.assertEqual(stale.returncode,2)
            self.assertIn("expected head",stale.stderr)
            self.assertFalse(any(root.rglob("pr-12-*")))
            current = subprocess.run(command+[head,"12"],cwd=repo,env=env,capture_output=True,text=True,timeout=45)
            self.assertEqual(current.returncode,0,current.stdout+current.stderr)
            current_evidence = Path(current.stdout.splitlines()[-1])
            self.assertIn(head,current_evidence.read_text())
            policy.update(repository={"slug":"fixture/test","defaultBranch":"main"},labels={"type":["bug"]},
                          baselineCompare={"qaMatrix":".process/scripts/qa-matrix.sh","bugLabel":"bug"})
            (repo/".process/project.json").write_text(json.dumps(policy))
            report = root/"comparison.json"
            comparison = subprocess.run([SCRIPTS/"baseline-compare","--evidence",current_evidence.parent,
                                         "--json",report],cwd=repo,env=env,capture_output=True,text=True)
            self.assertEqual(comparison.returncode,0,comparison.stdout+comparison.stderr)
            data = json.loads(report.read_text())
            self.assertEqual((data["train_head"],data["passed"],data["rows"]),(head,2,[]))

    def test_shared_runner_records_a_row_from_a_project_without_local_kit_scripts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git","init","-q",root],check=True)
            subprocess.run(["git","-C",root,"-c","user.name=Fixture","-c","user.email=fixture@example.test",
                            "commit","-qm","base","--allow-empty"],check=True)
            head = subprocess.check_output(["git","-C",root,"rev-parse","HEAD"],text=True).strip()
            (root/".process").mkdir()
            (root/".process/project.json").write_text(json.dumps({"matrix":[{"id":"plain","command":["true"]}]}))
            run = root/"results"
            run.mkdir()
            result = subprocess.run([SCRIPTS/"row-runner","run","--record",run/"timing.jsonl"],cwd=root,
                                    env=dict(os.environ,PROCESS_PROJECT_ROOT=tmp,DIRECTOR_SETTINGS_DIR=str(root/"settings")),
                                    capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,result.stderr+result.stdout)
            self.assertIn("plain: PASS",result.stdout)
            self.assertIn(head,(run/"results.json").read_text())

    def test_shared_heavy_lock_runs_only_with_its_callers_project_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root/"repo"
            subprocess.run(["git","init","-q",repo],check=True)
            nested = repo/"nested"
            nested.mkdir()
            (repo/".process").mkdir()
            (repo/".process/project.json").write_text('{"heavyRuns":{"slots":1}}')
            env = dict(os.environ,DIRECTOR_SETTINGS_DIR=str(root/"settings"),TMPDIR=tmp)
            env.pop("PROCESS_PROJECT_ROOT",None)
            command = [SCRIPTS/"heavy-lock","--wait","0","sh","-c","exit 19"]
            result = subprocess.run(command,cwd=nested,env=env,capture_output=True,text=True)
            self.assertIn("slots",result.stderr)
            self.assertEqual(result.returncode,2)
            (repo/".process/project.json").write_text('{"heavyRuns":{}}')
            env["PROCESS_PROJECT_ROOT"] = str(root/"foreign")
            result = subprocess.run(command,cwd=nested,env=env,capture_output=True,text=True)
            self.assertEqual(result.returncode,2)
            self.assertIn("checkout",result.stderr)
            env["PROCESS_PROJECT_ROOT"] = str(repo)
            result = subprocess.run(command,cwd=nested,env=env,capture_output=True,text=True)
            self.assertEqual(result.returncode,19,result.stderr)

    def test_shared_sql_lease_selects_project_before_running_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git","init","-q",root],check=True)
            nested = root/"nested"
            nested.mkdir()
            (root/".process").mkdir()
            (root/".process/project.json").write_text("{}")
            env = dict(os.environ,DIRECTOR_SETTINGS_DIR=str(root/"settings"))
            env.pop("PROCESS_PROJECT_ROOT",None)
            result = subprocess.run([SCRIPTS/"sql-lease","run","sh","-c","exit 19"],
                                    cwd=nested,env=env,capture_output=True,text=True)
            self.assertEqual(result.returncode,19,result.stderr)

    def test_matrix_checkout_can_run_its_timing_wrapper(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scripts = root/".process/scripts"
            scripts.mkdir(parents=True)
            (scripts.parent/"project.json").write_text('{"matrix":[{"id":"row"}]}')
            for name in ("row-timing","row-timing.py"):
                shutil.copy2(SCRIPTS/name,scripts/name)
            record = root/"rows.jsonl"
            env = dict(os.environ,HEAVY_LOCK_HOLDER="unverified")
            result = subprocess.run([scripts/"row-timing","run","--record",record,"--row","row","--","true"],
                                    env=env,cwd=root,capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertTrue(record.is_file())

    def test_shared_metadata_validates_the_callers_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-q", root], check=True)
            (root / ".process").mkdir()
            (root / ".process/project.json").write_text('{"repository":{"slug":"invalid"}}')
            nested = root / "nested"
            nested.mkdir()
            env = os.environ.copy()
            env.pop("PROCESS_PROJECT_ROOT", None)
            result = subprocess.run([SCRIPTS / "pr-metadata", "7", "--validate"], cwd=nested,
                                    env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn("repository.slug must be", result.stderr)

    def test_shared_verdict_uses_the_selected_project_without_an_actor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git","init","-q",root],check=True)
            (root/".process").mkdir()
            (root/".process/project.json").write_text("{}")
            command = SCRIPTS.parent/"adapters/codex/scripts/set-verdict"
            env = dict(os.environ,PROCESS_PROJECT_ROOT=tmp)
            result = subprocess.run([command,"23","Ready"],env=env,cwd=root,capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn("project.json has no codex.reviewer",result.stdout)

    def test_shared_train_assemble_uses_the_callers_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-q", root], check=True)
            (root / ".process").mkdir()
            (root / ".process/project.json").write_text("{}")
            nested = root / "subdirectory"
            nested.mkdir()
            env = os.environ.copy()
            env.pop("PROCESS_PROJECT_ROOT", None)
            command = [SCRIPTS / "train-assemble", "--json"]
            result = subprocess.run(command, cwd=nested, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("train assembly is off", result.stdout)
            env["PROCESS_PROJECT_ROOT"] = "relative"
            result = subprocess.run(command, cwd=nested, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertIn("absolute checkout", result.stdout)

    def test_shared_train_record_selects_the_callers_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git","init","-q",root],check=True)
            (root/".process").mkdir()
            (root/".process/project.json").write_text('{"repository":{"slug":"example/demo"}}')
            nested = root/"nested"
            nested.mkdir()
            env = dict(os.environ)
            env.pop("PROCESS_PROJECT_ROOT",None)
            record=dict(train="train/test",base="a"*40,head="b"*40,included=[],dropped=[],runs=[],matrix=None)
            source=root/"record.json"
            source.write_text(json.dumps(record))
            rendered=subprocess.check_output([SCRIPTS/"train-record","render",source,"--json"],cwd=nested,env=env,text=True)
            payload={"data":{"repository":{"pr":{"headRefName":record["train"],"body":json.loads(rendered)["description"]}}}}
            gh=root/"gh"
            gh.write_text("#!/bin/sh\n"+"""case "$*" in *owner=example*name=demo*) ;; *) exit 1;; esac\n"""+
                          "cat <<'RESPONSE'\n"+json.dumps(payload)+"\nRESPONSE\n")
            gh.chmod(0o755)
            env["PATH"]=str(root)+os.pathsep+env["PATH"]
            result = subprocess.run([SCRIPTS/"train-record","read","1","--json"],cwd=nested,
                                    env=env,capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            self.assertEqual(json.loads(result.stdout),record)
    def test_each_retained_wrapper_forwards_all_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake=Path(tmp)/"python3"
            fake.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\nexit 23\n');fake.chmod(0o755)
            env=dict(os.environ,PATH=tmp+os.pathsep+os.environ["PATH"])
            for wrapper,target in [("agent-note","agent_note.py"),("agent-ledger","agent_logs.py"),("pr-metadata","pr-metadata.py"),
                                   ("train-record","train-record.py"),("train-assemble","train-assemble.py"),
                                   ("train-publish","train-publish.py"),("train-promote","train-promote.py"),
                                   ("commit-check","commit-check.py"),("review-queue","review-queue.py")]:
                with self.subTest(wrapper=wrapper):
                    r=subprocess.run([SCRIPTS/wrapper,"literal a","--not-evaluated=$x"],env=env,text=True,capture_output=True)
                    self.assertEqual(r.returncode,23)
                    args=r.stdout.splitlines()
                    self.assertEqual(args[-2:],["literal a","--not-evaluated=$x"])
                    self.assertIn(str(SCRIPTS/target),args)
