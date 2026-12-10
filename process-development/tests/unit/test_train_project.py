import json
import os
from pathlib import Path
import runpy
import shutil
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"


class TrainProjectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()

    def install(self, kit, shared=False, manifest=False):
        """A copy of train_project.py in <kit>/scripts, optionally with the files that make the kit a shared release."""
        (kit / "scripts").mkdir(parents=True)
        shutil.copy2(SCRIPTS / "train_project.py", kit / "scripts/train_project.py")
        if shared:
            (kit / "runtime").mkdir()
            (kit / "config.json").write_text("{}")
            (kit / "runtime/settings.py").write_text(
                "def project_settings(value):\n    return dict(value, shared=True)\n")
        if manifest:
            (kit / "release-manifest.json").write_text("{}")
        return runpy.run_path(str(kit / "scripts/train_project.py"))

    def test_effective_project_uses_shared_settings_hosted_defaults_or_the_value_unchanged(self):
        shared = self.install(self.root / "shared", shared=True)
        self.assertEqual(shared["effective_project"]({"a": 1}), {"a": 1, "shared": True})
        local = self.install(self.root / "local")
        value = {"train": {"branchPrefix": "own/"}, "repository": {"slug": "own/x"}}
        self.assertIs(local["effective_project"](value), value)
        hosted = self.install(self.root / "hosted-source")
        hosted["effective_project"].__globals__.update(HOSTED_TRAIN_PREFIX="host/", HOSTED_REPOSITORY={
            "slug": "host/x", "defaultBranch": "main"})
        self.assertEqual(hosted["effective_project"](value),
                         {"train": {"branchPrefix": "own/"}, "repository": {"slug": "own/x", "defaultBranch": "main"}})
        self.assertEqual(hosted["effective_project"]({"repository": "text"}),
                         {"train": {"branchPrefix": "host/"}, "repository": "text"})
        outside = self.root / "outside"
        outside.mkdir()
        shutil.copy2(SCRIPTS / "train_project.py", outside / "train_project.py")
        moved = runpy.run_path(str(outside / "train_project.py"))
        moved["effective_project"].__globals__["HOSTED_TRAIN_PREFIX"] = "host/"
        self.assertEqual(moved["effective_project"]({}), {"train": {"branchPrefix": "host/"}})

    def test_project_file_selects_the_override_the_kit_project_or_the_working_checkout(self):
        kit = self.root / ".process"
        module = self.install(kit)
        project_file = module["project_file"]
        with patch.dict(os.environ, {"PROCESS_PROJECT_ROOT": str(self.root / "elsewhere")}):
            self.assertEqual(project_file(), str(self.root / "elsewhere/.process/project.json"))
        with patch.dict(os.environ, {"PROCESS_PROJECT_ROOT": "relative"}), self.assertRaises(ValueError):
            project_file()
        with patch.dict(os.environ, clear=True):
            self.assertEqual(project_file(kit / "scripts"), str(kit / "project.json"))
            shared = self.root / "shared"
            self.install(shared, shared=True)
            checkout = self.root / "checkout/deep"
            checkout.mkdir(parents=True)
            (self.root / "checkout/.git").mkdir()
            with patch("pathlib.Path.cwd", return_value=checkout):
                self.assertEqual(project_file(shared / "scripts"),
                                 str(self.root / "checkout/.process/project.json"))
            nowhere = self.root / "nowhere"
            nowhere.mkdir()
            with patch("pathlib.Path.cwd", return_value=nowhere):
                self.assertEqual(project_file(shared / "scripts"), str(shared / "project.json"))

    def test_checkout_for_keeps_a_local_kit_and_lets_a_release_select_the_project(self):
        local = self.root / "repo/.process"
        module = self.install(local)
        self.assertEqual(module["checkout_for"](local / "scripts"), str(self.root / "repo"))
        released = self.root / "release/.process"
        module = self.install(released, manifest=True)
        with patch.dict(os.environ, {"PROCESS_PROJECT_ROOT": str(self.root / "target")}):
            self.assertEqual(module["checkout_for"](released / "scripts"), str(self.root / "target"))

    def test_metadata_policy_reads_the_kit_config_unless_a_hosted_policy_is_set(self):
        kit = self.root / "kit"
        module = self.install(kit)
        (kit / "config.json").write_text(json.dumps({"prMetadataPolicy": {"limit": 3}, "stageDefaults": {"security": "high"}}))
        self.assertEqual(module["metadata_policy"](), {"limit": 3, "securityTarget": "high"})
        module["metadata_policy"].__globals__["HOSTED_PR_POLICY"] = {"hosted": True}
        self.assertEqual(module["metadata_policy"](), {"hosted": True})

    def test_shared_argument_refuses_a_marker_outside_an_installed_scripts_folder_or_naming_no_file(self):
        module = self.install(self.root / "kit")
        argument = module["shared_argument"]
        for word in ("@process/scripts/absent.sh", "@process/other/x", "@process/scripts/a b"):
            with self.subTest(word), self.assertRaises(ValueError):
                argument(word)
