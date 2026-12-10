import json
import os
from pathlib import Path
import runpy
import tempfile
import types
import unittest
from unittest.mock import patch

from kit.runtime import settings
from kit.runtime.settings import project_settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"


class TrainProjectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.module = runpy.run_path(str(SCRIPTS / "train_project.py"))

    def placed(self, name, folder):
        """The module's function as if train_project.py sat in `folder` (the same code, so the real one is measured)."""
        function = self.module[name]
        return types.FunctionType(function.__code__, dict(function.__globals__, __file__=str(Path(folder) / "train_project.py")),
                                  name, function.__defaults__)

    def kit(self, path, shared=False, manifest=False):
        """An empty kit folder with its scripts folder; shared kits have the files of a shared release."""
        (path / "scripts").mkdir(parents=True)
        if shared:
            (path / "runtime").mkdir()
            (path / "config.json").write_text("{}")
            (path / "runtime/settings.py").write_text("")
        if manifest:
            (path / "release-manifest.json").write_text("{}")
        return path / "scripts"

    def test_effective_project_uses_shared_settings_hosted_defaults_or_the_value_unchanged(self):
        value = {"train": {"branchPrefix": "own/"}, "repository": {"slug": "own/x"}}
        self.assertEqual(self.module["effective_project"]({"a": 1}), project_settings({"a": 1}))
        local = self.placed("effective_project", self.kit(self.root / "local"))
        self.assertIs(local(value), value)
        hosted = self.placed("effective_project", self.kit(self.root / "hosted"))
        hosted.__globals__.update(HOSTED_TRAIN_PREFIX="host/", HOSTED_REPOSITORY={"slug": "host/x", "defaultBranch": "main"})
        self.assertEqual(hosted(value), {"train": {"branchPrefix": "own/"},
                                         "repository": {"slug": "own/x", "defaultBranch": "main"}})
        self.assertEqual(hosted({"repository": "text"}), {"train": {"branchPrefix": "host/"}, "repository": "text"})
        outside = self.placed("effective_project", self.root / "outside")
        outside.__globals__["HOSTED_TRAIN_PREFIX"] = "host/"
        self.assertEqual(outside({}), {"train": {"branchPrefix": "host/"}})

    def test_project_file_selects_the_override_the_kit_project_or_the_working_checkout(self):
        project_file = self.module["project_file"]
        local = self.kit(self.root / "repo/.process")
        with patch.dict(os.environ, {"PROCESS_PROJECT_ROOT": str(self.root / "elsewhere")}):
            self.assertEqual(project_file(), str(self.root / "elsewhere/.process/project.json"))
        with patch.dict(os.environ, {"PROCESS_PROJECT_ROOT": "relative"}), self.assertRaises(ValueError):
            project_file()
        with patch.dict(os.environ, clear=True):
            self.assertEqual(project_file(local), str(local.parent / "project.json"))
            shared = self.kit(self.root / "shared", shared=True)
            checkout = self.root / "checkout/deep"
            checkout.mkdir(parents=True)
            (self.root / "checkout/.git").mkdir()
            with patch("pathlib.Path.cwd", return_value=checkout):
                self.assertEqual(project_file(shared), str(self.root / "checkout/.process/project.json"))
            nowhere = self.root / "nowhere"
            nowhere.mkdir()
            with patch("pathlib.Path.cwd", return_value=nowhere):
                self.assertEqual(project_file(shared), str(shared.parent / "project.json"))
            self.assertEqual(self.placed("project_file", local)(), str(local.parent / "project.json"))

    def test_checkout_for_keeps_a_local_kit_and_lets_a_release_select_the_project(self):
        checkout_for = self.module["checkout_for"]
        local = self.kit(self.root / "repo/.process")
        self.assertEqual(checkout_for(local), str(self.root / "repo"))
        released = self.kit(self.root / "release/.process", manifest=True)
        with patch.dict(os.environ, {"PROCESS_PROJECT_ROOT": str(self.root / "target")}):
            self.assertEqual(checkout_for(released), str(self.root / "target"))

    def test_metadata_policy_reads_the_kit_config_unless_a_hosted_policy_is_set(self):
        config = json.loads((SCRIPTS.parent / "config.json").read_text())
        policy = self.module["metadata_policy"]
        self.assertEqual(policy(), {**config["prMetadataPolicy"], "securityTarget": config["stageDefaults"]["security"]})
        with patch.dict(policy.__globals__, HOSTED_PR_POLICY={"hosted": True}):
            self.assertEqual(policy(), {"hosted": True})

    def test_shared_argument_resolves_an_installed_marker_and_refuses_anything_else_marked(self):
        argument = self.module["shared_argument"]
        self.assertEqual(argument("tools/own"), "tools/own")
        self.assertEqual(argument("@process/scripts/board.py"), str(SCRIPTS / "board.py"))
        for word in ("@process/scripts/absent.sh", "@process/other/x", "@process/scripts/a b", "@process/scripts/../x"):
            with self.subTest(word), self.assertRaises(ValueError):
                argument(word)
        with self.assertRaises(ValueError):
            self.placed("shared_argument", self.root / "outside")("@process/scripts/board.py")
