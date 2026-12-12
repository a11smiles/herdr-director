import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.settings import project_settings


class ProjectBoardDefaultsTests(unittest.TestCase):
    def test_board_defaults_enable_selected_requirement_checks_keep_acknowledgment_opt_in_and_reach_status_command(self):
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
