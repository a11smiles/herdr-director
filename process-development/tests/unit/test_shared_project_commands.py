"""Run the shared tools against a checkout holding only its project-specific configuration."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

KIT = Path(__file__).resolve().parents[2] / "kit"
SCRIPTS = KIT / "scripts"


class SharedCommandsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.project = self.root / "project with spaces"
        subprocess.run(["git", "init", "-qb", "main", self.project], check=True)
        self.config = self.project / ".process/project.json"
        self.config.parent.mkdir()
        self.config.write_text("{}")
        self.env = dict(os.environ, PROCESS_PROJECT_ROOT=str(self.project), PROCESS_STATE_DIR=str(self.root / "state"))

    def run_tool(self, name, *args, cwd=None):
        return subprocess.run([SCRIPTS / name, *args], cwd=cwd or self.root, env=self.env,
                              capture_output=True, text=True, timeout=20)

    def api(self, name, expression):
        code = "import runpy,sys; api=runpy.run_path(sys.argv[1]); " + expression
        done = subprocess.run([sys.executable, "-IB", "-c", code, SCRIPTS / name], cwd=self.root,
                              env=self.env, capture_output=True, text=True, timeout=20)
        self.assertEqual(0, done.returncode, done.stderr)
        return done.stdout.strip()

    def test_commit_checker_uses_the_installed_sha_rule(self):
        self.assertEqual("True False", self.api("commit-check.py",
            "print(bool(api['SHA'].fullmatch('a1b2c3d')), bool(api['SHA'].fullmatch('task-a1b2c3d')))"))

    def test_readiness_parser_uses_the_owning_project(self):
        self.config.write_text('{"repository":{"slug":"fixture/ready"}}')
        self.assertIn("fixture/ready", self.api("ready-check.py", "print(api['project']())"))

    def test_train_record_renders_the_owning_projects_train(self):
        self.config.write_text('{"repository":{"slug":"example/project"}, "train":{"branchPrefix":"batch/"}}')
        record = dict(train="batch/one", base="a"*40, head="b"*40, included=[], dropped=[], runs=[], matrix=None)
        source, out = self.root / "record.json", self.root / "rendered.md"
        source.write_text(json.dumps(record))
        run = self.run_tool("train-record", "render", source, "--out", out)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual(record, json.loads(out.read_text().split("<!-- train-record v1\n")[1].split("\n-->")[0]))

    def test_train_delivery_uses_the_selected_checkout(self):
        self.config.write_text('{"repository":{"slug":"example/project","defaultBranch":"main"}}')
        promote = self.run_tool("train-promote", "12")
        self.assertEqual(1, promote.returncode)
        self.assertIn("tracker in project.json", promote.stderr)
        publish = self.run_tool("train-publish", "12")
        self.assertEqual(0, publish.returncode, publish.stderr)
        self.assertIn("off", publish.stdout)

    def test_agent_note_accepts_only_a_configured_role(self):
        self.config.write_text('{"codex":{"agents":{"fixture-reviewer":"Registered project reviewer"}}}')
        self.env["CODEX_THREAD_ID"] = "fixture-thread"
        passed = self.run_tool("agent-note", "declare", "fixture-reviewer")
        self.assertEqual(0, passed.returncode, passed.stderr)
        refused = self.run_tool("agent-note", "declare", "absent-role")
        self.assertEqual(2, refused.returncode)
        self.assertIn("fixture-reviewer", refused.stderr)

    def test_queue_sim_requires_project_configuration(self):
        self.config.unlink()
        run = self.run_tool("queue-sim", cwd=self.project)
        self.assertEqual(2, run.returncode)
        self.assertIn(str(self.project), run.stderr)

    def test_qa_gate_exports_the_required_check_and_thread_helpers(self):
        self.assertEqual("True [] []", self.api("qa-gate-check.py",
            "print(bool(api['SCANNING'].fullmatch('Analyze (python)')), api['thread_problems']([]), api['alert_problems']([]))"))

    def test_merge_replay_uses_the_selected_repository(self):
        subprocess.run(["git", "-C", self.project, "-c", "user.name=fixture", "-c", "user.email=fixture@localhost",
                        "commit", "-q", "--allow-empty", "-m", "base"], check=True)
        run = self.run_tool("merge-replay", "--base", "HEAD", "--main", "main", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("summary: 0 applied, 0 skipped", run.stdout)

    def test_train_assembly_respects_opt_in(self):
        run = self.run_tool("train-assemble")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("train assembly is off", run.stdout)

    def test_baseline_tools_respect_opt_in(self):
        for tool, option in (("baseline-compare", "--evidence"), ("baseline-bugs", "--detail")):
            with self.subTest(tool=tool):
                run = self.run_tool(tool, option, "unused")
                self.assertEqual(0, run.returncode, run.stderr)
                self.assertIn("off", run.stdout)

    def test_launch_rules_use_the_registered_checkout(self):
        run = self.run_tool("launch-rules", "17")
        self.assertEqual((0, ""), (run.returncode, run.stdout), run.stderr)

    def test_hot_file_claim_belongs_to_the_calling_worktree(self):
        self.config.write_text('{"hotFiles":["shared.txt"]}')
        (self.project / "shared.txt").touch()
        run = self.run_tool("hot-files", "claim", "shared.txt", "--task", "17", "--session", "test", cwd=self.project)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("shared.txt", (self.project / ".git/hot-files.json").read_text())

    def test_review_queue_respects_a_disabled_project(self):
        run = self.run_tool("review-queue")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("off", run.stdout)

    def test_complete_check_rejects_invalid_configuration_before_tracker_access(self):
        self.config.write_text("invalid fixture JSON")
        fake = self.root / "gh"
        fake.write_text('#!/bin/sh\ntouch "$PWD/tracker-called"\nexit 99\n')
        fake.chmod(0o755)
        self.env["PATH"] = str(self.root) + os.pathsep + self.env["PATH"]
        run = self.run_tool("complete-check", "1", "2")
        self.assertEqual(2, run.returncode)
        self.assertIn("project.json", run.stderr)
        self.assertFalse(list(self.root.rglob("tracker-called")))

    def test_done_guard_runs_from_the_owning_checkout(self):
        run = self.run_tool("done-guard", cwd=self.project)
        self.assertEqual((0, "", ""), (run.returncode, run.stdout, run.stderr))

    def test_manual_audit_reads_relocated_project_records(self):
        config = self.project / ".process-records/notes/manual-ops.json"
        config.parent.mkdir(parents=True)
        config.write_text('{"folders":["rules"],"covered":[]}')
        rules = self.project / "rules"
        rules.mkdir()
        (rules / "clean.md").write_text("Read the project guide.\n")
        subprocess.run(["git", "-C", self.project, "add", "."], check=True)
        run = self.run_tool("manual-ops-audit", "scan")
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("1 files scanned, 0 binary not scanned", run.stdout)


if __name__ == "__main__":
    unittest.main()
