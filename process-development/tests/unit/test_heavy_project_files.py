import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime.registration import install_tool_protections
from kit.runtime.config import Refused


class HeavyProjectFilesTests(unittest.TestCase):
    def test_registered_worker_paths_require_kernel_readonly_flags(self):
        from kit.runtime.instruction_sources import protected_files
        from kit.runtime.workspace import mount_checkout
        source = Path(__file__).resolve().parents[2] / "kit/scripts/heavy_lane.py"
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            callback = project / "tools/callback.py"
            callback.parent.mkdir()
            callback.touch()
            rules = {"instructionSources":{"rules":{"protectedPaths":{"value":["./tools/callback.py"]}}}}
            args = mount_checkout(["docker","run","image"], "image", project, writable=True,
                                  protected=protected_files(rules))
            self.assertIn(f"type=bind,source={callback},target=/workspace/tools/callback.py,readonly", args)
            with patch.dict(os.environ, {"PROCESS_PROJECT_ROOT": str(project)}):
                fn = runpy.run_path(str(source))["readonly_worker_files"]
            with patch.dict(fn.__globals__, {"SCRIPT_FOLDER":"/run/process-kit/scripts", "KIT":"/workspace/.process",
                             "SCRIPT":"tools/callback.py", "COMMANDS":(), "WRITE_PROTECTED":["./tools/callback.py"],
                             "EXTRA_PROTECTED":()}):
                with patch("os.statvfs", return_value=SimpleNamespace(f_flag=os.ST_RDONLY)):
                    self.assertTrue(fn())
                with patch("os.statvfs", side_effect=lambda path: SimpleNamespace(
                        f_flag=0 if path.endswith("callback.py") else os.ST_RDONLY)):
                    self.assertFalse(fn())

    def test_all_consumers_resolve_the_same_installed_wrapper_or_explicit_override(self):
        scripts = Path(__file__).resolve().parents[2] / "kit/scripts"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project_file = root / ".process/project.json"
            project_file.parent.mkdir()
            lock = runpy.run_path(str(scripts / "heavy-lock.py"))["load_project"]
            rows = runpy.run_path(str(scripts / "row-runner.py"))["read_project"]
            split = runpy.run_path(str(scripts / "suite-split.py"))["read_project"]
            with patch.dict(lock.__globals__, {"project_root": lambda: str(root)}):
                for runs, expected in (({}, str(scripts / "heavy-lane.sh")),
                                       ({"wrapper": "tools/custom.sh"}, "tools/custom.sh")):
                    project_file.write_text(json.dumps({"heavyRuns": runs}))
                    self.assertEqual(lock(str(project_file))["wrapper"], expected)
                    self.assertEqual(rows(str(root))["heavyRuns"]["wrapper"], expected)
                    self.assertEqual(split(str(root))["heavyRuns"]["wrapper"], expected)
                project_file.write_text("{}")
                self.assertNotIn("wrapper", lock(str(project_file)))
                self.assertNotIn("heavyRuns", rows(str(root)))
                self.assertNotIn("heavyRuns", split(str(root)))

    def test_relocated_callback_requires_protected_local_settings_and_exact_file_rules(self):
        source = Path(__file__).resolve().parents[2] / "kit/scripts/heavy_lane.py"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            kit = root / ".process"
            kit.mkdir()
            (root / "tools").mkdir()
            callback = root / "tools/callback.py"
            callback.write_text("MARKER = 47\n")
            command = root / "tools/task.sh"
            command.touch()
            conf = {"heavyRuns": {"projectScript": "tools/callback.py", "commands": [["bash", "tools/task.sh"]]}}
            settings = root / ".claude/settings.json"
            settings.parent.mkdir()
            local = settings.with_name("settings.local.json")
            local.write_text('{"custom": true}')
            with patch.dict("os.environ", {"PROCESS_PROJECT_ROOT": str(root)}):
                api = runpy.run_path(str(source))
            scope = api["protection_refusal"].__globals__
            scope.update(KIT=str(kit), SCRIPT="tools/callback.py", COMMANDS=conf["heavyRuns"]["commands"],
                         WRITE_PROTECTED=[], EXTRA_PROTECTED=[])
            pairs = api["required"]()
            base = {"sandbox": {"enabled": True, "failIfUnavailable": True, "filesystem": {
                "denyWrite": [entry for entry, _ in pairs]}}, "permissions": {"deny": [rule for _,rule in pairs]}}
            settings.write_text(json.dumps(base))
            self.assertTrue(install_tool_protections(root, conf))
            previous = local.read_bytes()
            self.assertTrue(json.loads(previous)["custom"])
            self.assertFalse(install_tool_protections(root, conf))
            self.assertEqual(previous, local.read_bytes())
            self.assertIn("tools/callback.py", api["protection_refusal"]())
            base["sandbox"]["filesystem"]["denyWrite"].append("./.claude/settings.local.json")
            base["permissions"]["deny"].append("Edit(/.claude/settings.local.json)")
            settings.write_text(json.dumps(base))
            self.assertIsNone(api["protection_refusal"]())
            self.assertEqual(api["load_hooks"](api["script_name"]("tools/callback.py"))["MARKER"], 47)
            callback.unlink()
            callback.symlink_to(command)
            with self.assertRaises(api["Failure"]):
                api["load_hooks"]("tools/callback.py")
            with self.assertRaises(Refused):
                install_tool_protections(root, conf)
