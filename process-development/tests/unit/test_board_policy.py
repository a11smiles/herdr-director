import json
import runpy
import subprocess
import tempfile
import unittest
from pathlib import Path

from kit.runtime.config import board_action_enabled, project_binding
from kit.runtime.registration import project_validator_files
from kit.runtime.settings import project_settings, shared_settings


class BoardPolicyTests(unittest.TestCase):
    def test_compact_board_and_legacy_overrides_preserve_writer_authority_duties_and_branches(self):
        kit = Path(__file__).resolve().parents[2] / "kit"
        policy = shared_settings()["boardPolicy"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            subprocess.run(["git", "init", "-q", root], check=True)
            file = root / ".process/project.json"
            file.parent.mkdir()
            file.write_text(json.dumps({"repository": {"slug": "org/demo"},
                "tracker": {"number": 3, "statuses": {
                    "names": {"In Progress": "In progress"}}},
                "owners": {"qa-analyst": [], "product-owner": ["publishes the local wiki"]}}))
            binding = project_binding(root)
            project = binding["project"]
            self.assertTrue(board_action_enabled(project, "setStatus"))
            self.assertEqual(project["repository"], {"host": "github", "slug": "org/demo", "defaultBranch": "main"})
            self.assertEqual(project["tracker"]["openStatuses"], ["In progress", "Not Ready"])
            self.assertTrue(project["tracker"]["requirementSizing"])
            self.assertTrue(project["tracker"]["requirementCoverage"])
            self.assertEqual(project["tracker"]["owner"], "org")
            other = project_settings({"repository": {"slug": "org/demo"}, "tracker": {"statuses": {}, "owner": "other"}})
            self.assertEqual(other["tracker"]["owner"], "other")
            self.assertEqual(project["owners"]["product-owner"], policy["owners"]["product-owner"] + ["publishes the local wiki"])
            self.assertEqual(project["owners"]["qa-analyst"], policy["optionalOwners"]["qa-analyst"])
            writer = runpy.run_path(str(kit / "scripts/tracker_project.py"))["read_project"](file)
            self.assertEqual([(s["name"], list(s["setBy"]), s["refusal"]) for s in writer["tracker"]["statuses"]],
                [(s["name"] if s["name"] != "In Progress" else "In progress", s["setBy"], s.get("refusal")) for s in policy["statuses"]])
            self.assertEqual(project_settings(project)["owners"], project["owners"])

        # legacy policy and branch overrides are preserved
        rows = [{"name": "Custom", "setBy": ["lead"]}]
        raw = {"tracker": {"statuses": rows}, "owners": {"lead": ["decides"]},
               "repository": {"slug": "org/demo", "defaultBranch": "trunk", "host": "internal"}}
        effective = project_settings(raw)
        self.assertEqual(effective["tracker"]["statuses"], rows)
        self.assertNotIn("requirementSizing", effective["tracker"])
        self.assertEqual(effective["owners"], raw["owners"])
        self.assertEqual(effective["repository"], raw["repository"])
        self.assertFalse(board_action_enabled(project_settings({"tracker": {}}), "setStatus"))
        shared = project_settings({"tracker": {"statuses": {}}})
        self.assertEqual(shared["tracker"]["statuses"], shared_settings()["boardPolicy"]["statuses"])
        self.assertNotIn("qa-analyst", shared["owners"])
        with self.assertRaisesRegex(ValueError, "statuses.names"):
            project_settings({"tracker": {"statuses": {"names": {"Done": "Merged"}}}})

    def test_hosted_repository_defaults_match_installed_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            helper = root / ".github/process-validator/train_project.py"
            content = project_validator_files(root)[helper]
            helper.parent.mkdir(parents=True)
            helper.write_bytes(content)
            hosted = runpy.run_path(str(helper))["effective_project"]
            for entry in ({"slug": "org/demo"}, {"slug": "org/demo", "defaultBranch": "development"}):
                data = {"repository": entry}
                self.assertEqual(hosted(data)["repository"], project_settings(data)["repository"])
