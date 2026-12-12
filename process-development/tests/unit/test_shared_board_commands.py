"""Exercise the shared board commands from a checkout without project scripts."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.config import project_binding, registered_program
from kit.runtime.settings import project_settings


class SharedBoardCommandTests(unittest.TestCase):
    def test_mirror_and_inherited_policy_come_only_from_configuration(self):
        kit = Path(__file__).resolve().parents[2] / "kit"
        slug = {"repository-slug": "team/demo"}
        repo = {"slug": "team/demo"}
        custom = {"pairs": [], "placeholders": slug}
        self.assertEqual(project_settings({"repository": repo, "mirrors": custom})["mirrors"], custom)
        legacy = project_settings({"repository": repo, "mirrors": {"placeholders": slug}})
        self.assertEqual(legacy["mirrors"]["substitutions"], "@process")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / ".process").mkdir()
            pair = {"source": "CLAUDE.md", "mirror": "AGENTS.md", "compare": "title"}
            project = {"mirrors": {"pairs": [pair], "placeholders": slug, "substitutions": "pointer.json"}}
            (root / ".process/project.json").write_text(json.dumps(project))
            (root / "pointer.json").write_text('{"moved":"@process"}')
            (root / "CLAUDE.md").write_text("# CLAUDE.md\nSee `.claude/skills/`.\n")
            (root / "AGENTS.md").write_text("# AGENTS.md\nSee `.github/skills/`.\n")
            cmd = [kit / "scripts/check-mirrors.sh", root]
            good = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(good.returncode, 0, good.stderr + good.stdout)
            (root / "pointer.json").write_text('{"moved":"../external.json"}')
            bad = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(bad.returncode, 2)
            self.assertIn("inside the repository", bad.stderr)

        # opted in project inherits policy and keeps its own overrides
        project = {"repository": {"slug": "example/project"}, "coaching": {"useSharedPolicy": True},
                   "mirrors": {"useSharedPolicy": True}, "testSuites": {"slots": 1}}
        result = project_settings(project)
        self.assertEqual(result["mirrors"]["placeholders"], {"repository-slug": "example/project"})
        self.assertEqual(len(result["mirrors"]["pairs"]), 4)
        self.assertEqual(result["coaching"]["maxInstructionEdits"], 5)
        self.assertEqual(result["testSuites"], {"slots": 1, "loadCeiling": 30})
        other = project_settings({"repository": {"slug": "example/other"}, "coaching": {"folder": "notes/"}})
        self.assertEqual(other["coaching"], {"folder": "notes/"})
        self.assertNotIn("mirrors", other)
        self.assertNotIn("testSuites", other)

    def test_board_commands_resolve_from_the_shared_install_and_validate_their_input(self):
        kit = Path(__file__).resolve().parents[2] / "kit"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q", root], check=True)
            (root / ".process").mkdir()
            config = {"repository": {"host": "github", "slug": "fixture/project", "defaultBranch": "main"}}
            (root / ".process/project.json").write_text(json.dumps(config))
            binding = project_binding(root)
            for role, name in (("state", "state.sh"), ("openPr", "open-pr.sh"),
                               ("newIssue", "new-issue.sh"), ("editIssue", "edit-issue.sh")):
                with self.subTest(role=role):
                    command = registered_program(binding, role)
                    self.assertEqual(command, kit / "scripts" / name)
                    run = subprocess.run([command, "--invalid-argument"], cwd=root, text=True, capture_output=True,
                                         env={**os.environ, "PROCESS_PROJECT_ROOT": str(root)}, timeout=10)
                    self.assertEqual(run.returncode, 1, run.stderr)
                    self.assertNotIn("Traceback", run.stderr)
            result = subprocess.run([registered_program(binding, "state"), "show"], cwd=root,
                                    env={**os.environ, "PROCESS_PROJECT_ROOT": str(root)}, capture_output=True, text=True)
            self.assertNotIn("Traceback", result.stderr)
