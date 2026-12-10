import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.settings import project_settings


class ProjectBoardDefaultsTests(unittest.TestCase):
    def test_a_connected_tracker_enables_only_the_requirements_checks_selected_by_its_project(self):
        for choice in ({}, {"requirementSizing": True}, {"requirementCoverage": True}):
            settings = project_settings({"tracker": {"owner": "example", "number": 1, **choice}})["tracker"]
            self.assertEqual({key: settings[key] for key in ("requirementSizing", "requirementCoverage")
                              if key in settings}, choice)

    def test_inheriting_the_watchdog_interval_keeps_acknowledgment_opt_in(self):
        self.assertNotIn("director", project_settings({}))
        inherited = project_settings({"director": {}})["director"]["settings"]
        self.assertEqual(inherited["stallMinutes"], 30)
        self.assertNotIn("acknowledgmentDeadlineSeconds", inherited)
        explicit = project_settings({"director": {"settings": {"stallMinutes": 10}}})
        self.assertEqual(explicit["director"]["settings"]["acknowledgmentDeadlineSeconds"], 600)

    def test_project_board_overrides_and_shared_authority_reach_the_status_command(self):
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
