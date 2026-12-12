import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.settings import project_settings


class ProjectBoardDefaultsTests(unittest.TestCase):
    def test_board_defaults_enable_selected_requirement_checks_keep_acknowledgment_opt_in_and_reach_status_command_and_mirror_and_inherited_policy_come_only_from_configuration(self):
        for choice in ({}, {"requirementSizing": True}, {"requirementCoverage": True}):
            settings = project_settings({"tracker": {"owner": "example", "number": 1, **choice}})["tracker"]
            self.assertEqual({key: settings[key] for key in ("requirementSizing", "requirementCoverage")
                              if key in settings}, choice)

        # inheriting the watchdog interval keeps acknowledgment opt in
        self.assertNotIn("director", project_settings({}))
        inherited = project_settings({"director": {}})["director"]["settings"]
        self.assertEqual(inherited["stallMinutes"], 30)
        self.assertNotIn("acknowledgmentDeadlineSeconds", inherited)
        explicit = project_settings({"director": {"settings": {"stallMinutes": 10}}})
        self.assertEqual(explicit["director"]["settings"]["acknowledgmentDeadlineSeconds"], 600)

        # project board overrides and shared authority reach the status command
        owners = ["product-owner", "project-manager", "business-analyst", "application-architect"]
        statuses = ["Complete", "Ready", "Merged", "Done", "Asked", "Resolved"]
        project = {"repository": {"slug": "fixture/sample"}, "owners": dict.fromkeys(owners, []),
                   "tracker": {"owner": "fixture", "number": 1, "iterationField": "Sprint",
                               "statuses": [{"name": name, "setBy": ["product-owner"]} for name in statuses]}}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / ".process/project.json"
            path.parent.mkdir()
            path.write_text(json.dumps(project))
            with patch.dict(os.environ, PROCESS_PROJECT_ROOT=str(root)):
                script = Path(__file__).resolve().parents[2] / "kit/scripts/set_status.py"
                command = runpy.run_path(str(script))
            self.assertIsNone(command["PROJECT_ERROR"])
            self.assertEqual(command["TRACKER"]["iteration_field"], "Sprint")
            self.assertEqual(command["TRACKER"]["field"], "Status")
            self.assertEqual(command["TRACKER"]["acting"], ["application-architect", "project-manager", "business-analyst"])
        self.assertNotIn("tracker", project_settings({"repository": {"slug": "fixture/other"}}))

        # mirror and inherited policy come only from configuration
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
