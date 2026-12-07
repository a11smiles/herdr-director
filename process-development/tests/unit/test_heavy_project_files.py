import json
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.registration import install_tool_protections
from kit.runtime.config import Refused


class HeavyProjectFilesTests(unittest.TestCase):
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
