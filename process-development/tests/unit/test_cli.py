import json
import os
import runpy
import signal
from datetime import date
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

PROGRAM = Path(__file__).resolve().parents[2] / "kit/bin/process"


class CliTests(unittest.TestCase):
    def test_open_pr_interrupt_before_first_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-q", root], check=True)
            (root / ".process").mkdir()
            (root / ".process/project.json").write_text(json.dumps({"repository": {"slug": "example/project"}}))
            (root / "body").write_text("Review findings\n")
            (root / "python3").symlink_to(sys.executable)
            tracker = root / "gh"
            tracker.write_text('#!/bin/sh\necho "$*" >> requests\n'
                               'case "$1 $2" in "pr status") kill -INT "$PPID";; esac\n')
            tracker.chmod(0o755)
            result = subprocess.run([PROGRAM.parents[1] / "scripts/open-pr.sh", "--review",
                                     "[performance review] fixture", "body"], cwd=root, text=True,
                                    env=dict(os.environ, PATH=str(root) + os.pathsep + os.environ["PATH"],
                                             PROCESS_PROJECT_ROOT=str(root)), capture_output=True, timeout=15,
                                    # A job started with & ignores SIGINT and the child inherits that; the test needs the default.
                                    preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
            self.assertTrue((root / "requests").exists(), result.stderr)
            self.assertEqual((root / "requests").read_text().splitlines(), ["pr status --json number,url,state"])
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual((result.stdout + result.stderr).splitlines(), ["open-pr: interrupted"])

    def test_matrix_restores_the_callers_mask_when_interrupted_at_the_mask_change(self):
        script = PROGRAM.parents[1] / "scripts/qa-matrix.py"
        run = runpy.run_path(str(script))["run"]
        caught = run.__globals__["CAUGHT"]
        mask = signal.pthread_sigmask
        original = mask(signal.SIG_BLOCK, [])
        self.addCleanup(mask, signal.SIG_SETMASK, original)
        for number in caught:
            with self.subTest(number=number), tempfile.TemporaryDirectory() as tmp:
                before = {signal.SIGUSR1}
                mask(signal.SIG_SETMASK, before)
                injected = False

                def interrupt_after_block(action, signals):
                    nonlocal injected
                    result = mask(action, signals)
                    if not injected and action == signal.SIG_BLOCK and set(signals) == set(caught):
                        injected = True
                        run.__globals__["terminated"](number, None)
                    return result

                with patch.dict(run.__globals__, evidence_parent=lambda _: tmp), patch.object(
                        signal, "pthread_sigmask", interrupt_after_block):
                    with self.assertRaises((KeyboardInterrupt, SystemExit)):
                        run(None, {}, ("a" * 40, []))
                self.assertTrue(injected)
                self.assertEqual(mask(signal.SIG_BLOCK, []), before)

    def test_refused_project_lease_folder_leaves_the_filesystem_intact(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-q", root], check=True)
            policy, settings = root / ".process", root / "settings"
            policy.mkdir()
            settings.mkdir()
            unsafe = root / "project-leases"
            unsafe.mkdir()
            unsafe.chmod(0o755)
            (policy / "project.json").write_text(json.dumps({"sqlPools": {
                "variable": "FIXTURE_POOL", "pools": ["one"], "namePattern": "^[a-z]+$",
                "containerPattern": "test-<pool>-<kind>", "sessions": [], "leaseDir": str(unsafe)}}))
            (settings / "sql-lease.json").write_text(json.dumps({"leaseDir": str(root / "absent" / "leases")}))
            (root / "python3").symlink_to(sys.executable)
            env = dict(os.environ, PATH=str(root) + os.pathsep + os.environ["PATH"],
                       DIRECTOR_SETTINGS_DIR=str(settings), PROCESS_PROJECT_ROOT=str(root))
            before = set(root.rglob("*"))
            result = subprocess.run([PROGRAM.parents[1] / "scripts/sql-lease", "free"], env=env, cwd=root,
                                    capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("is open to other users", result.stderr)
            self.assertEqual(set(root.rglob("*")), before)
            nested = root / "absent" / "leases" / "project"
            config = json.loads((policy / "project.json").read_text())
            config["sqlPools"]["leaseDir"] = str(nested)
            (policy / "project.json").write_text(json.dumps(config))
            result = subprocess.run([PROGRAM.parents[1] / "scripts/sql-lease", "free"], env=env, cwd=root,
                                    capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(nested.parent.stat().st_mode & 0o777, 0o700)

    def test_tracker_identifiers_are_bounded_before_the_first_remote_read(self):
        scripts = PROGRAM.parents[1] / "scripts"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-q", root], check=True)
            (root / ".process").mkdir()
            fixture = Path(__file__).resolve().parents[1] / "fixtures/sample-project/.process/project.json"
            (root / ".process/project.json").write_bytes(fixture.read_bytes())
            (root / "python3").symlink_to(sys.executable)
            gh = root / "gh"
            gh.write_text("#!/bin/sh\necho read >> \"$TRACKER_LOG\"\nexit 1\n")
            gh.chmod(0o755)
            log = root / "requests"
            env = dict(os.environ, PATH=str(root) + os.pathsep + os.environ["PATH"],
                       PROCESS_PROJECT_ROOT=str(root), TRACKER_LOG=str(log))
            body = root / "body.md"
            body.write_text("### Outcome\n\nRecord a decision.\n\n### Acceptance criteria\n\n- [ ] 1. The decision can be read.\n")
            new_issue = ["Fixture", str(body), "Todo", "--kind", "Requirement",
                         "--milestone", "MVP", "--label", "tooling", "--parent"]
            for name, flags, bad_exit in (("complete-check", ["1"], 2), ("complete-check", [], 2),
                                          ("qa-gate-check", [], 2), ("delivery-check.sh", [], 1),
                                          ("new-issue.sh", new_issue, 2)):
                for value in ("999999999", "1000000000", "١٢"):
                    with self.subTest(name=name, flags=flags, value=value):
                        log.unlink(missing_ok=True)
                        args = [*flags, value]
                        if name == "complete-check" and not flags:
                            args.append("1")
                        result = subprocess.run([scripts / name, *args], env=env, cwd=root,
                                                capture_output=True, text=True, timeout=15)
                        if value == "999999999":
                            self.assertTrue(log.exists(), result.stderr)
                        else:
                            self.assertEqual(result.returncode, bad_exit)
                            self.assertEqual(len((result.stdout + result.stderr).splitlines()), 1)
                            self.assertFalse(log.exists(), "invalid identifier reached the tracker")

    def test_candidates_reads_configured_project_without_claiming_a_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-q", root], check=True)
            cfg = root / ".process"
            cfg.mkdir()
            tracker = dict(kind="github-project", number=2, owner="owner",
                           statusField="Workflow", iterationField="Sprint")
            (cfg / "project.json").write_text(json.dumps(dict(
                repository=dict(slug="owner/project", defaultBranch="main"), tracker=tracker)))
            iteration = dict(id="current", startDate=date.today().isoformat(), duration=1)
            issue = dict(__typename="Issue", number=13, state="OPEN", createdAt="2026-01-01",
                         repository=dict(nameWithOwner="owner/project"), issueType=dict(name="Task"))
            row = dict(id="item", isArchived=False, content=issue, status=dict(name="Planned"),
                       iteration=dict(iterationId="current"))
            node = dict(iterationField=dict(configuration=dict(iterations=[iteration], completedIterations=[])),
                        items=dict(totalCount=1, nodes=[row], pageInfo=dict(hasNextPage=False)))
            (root / "page.json").write_text(json.dumps(dict(data=dict(node=node))))
            gh = root / "gh"
            gh.write_text("""#!/usr/bin/env python3
import json, sys
from pathlib import Path
args = sys.argv[1:]
if args == ["project", "view", "2", "--owner", "owner", "--format", "json"]:
    print(json.dumps({"id":"project"}))
elif args[:2] == ["api", "graphql"] and {"field=Workflow","iteration=Sprint","project=project"} <= set(args) and "mutation" not in args[3]:
    print(Path(__file__).with_name("page.json").read_text())
else:
    sys.exit(1)
""")
            gh.chmod(0o755)
            result = subprocess.run([PROGRAM, "candidates", "--project", root],
                                    env=dict(os.environ, PATH=str(root)+os.pathsep+os.environ["PATH"]),
                                    check=True, capture_output=True, text=True)
            self.assertEqual(json.loads(result.stdout), dict(project="project", iteration="current",
                             scanned=1, issues=[dict(issue=13, status="Planned", parent=None)]))

    def test_real_entry_accepts_spaced_paths_without_evaluation(self):
        with tempfile.TemporaryDirectory(prefix="example project ") as x:
            root = Path(x).resolve()
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            cfg = root / ".process"
            cfg.mkdir()
            (cfg / "project.json").write_text(
                '{"repository":{"slug":"owner/project","defaultBranch":"main"}}'
            )

            def run(*args):
                return subprocess.run([PROGRAM, *args], capture_output=True, text=True)

            result = run("inspect", "--project", str(cfg))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["root"], str(root))
            self.assertEqual(run("invalid").returncode, 2)
            self.assertEqual(
                run("inspect", "--project", str(root / "absent")).returncode, 3
            )
            remote = root / "remote"
            subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
            status = run(
                "status",
                "--project",
                str(root),
                "--remote",
                str(remote),
                "--cache",
                str(root / "scratch"),
            )
            self.assertEqual(status.returncode, 0, status.stderr)
            self.assertEqual(json.loads(status.stdout)["open_count"], 0)
