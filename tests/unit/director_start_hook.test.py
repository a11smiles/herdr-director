import json
from pathlib import Path
import runpy
import tempfile
import unittest


INSTALL = runpy.run_path(str(Path(__file__).resolve().parents[2] / "director/bin/director-automation"))["install_start_hook"]
BARE = '"${HERDR_APP_HOME:-$HOME/.config/herdr-app}/director/bin/director-start" --claude-prompt'
COMMAND = "python3 -B " + BARE


class ProjectStartHookTests(unittest.TestCase):
    def test_updating_an_existing_installation_keeps_one_start_command_and_preserves_other_hooks(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            settings = project / ".claude/settings.local.json"
            settings.parent.mkdir()
            unrelated = {"type": "command", "command": "my-project-helper"}
            settings.write_text(json.dumps({"hooks": {"UserPromptSubmit": [
                {"hooks": [{"type": "command", "command": BARE, "timeout": 60}, unrelated]},
            ]}, "env": {"PROJECT": "fixture"}}))
            INSTALL(str(project))
            first = settings.read_bytes()
            config = json.loads(first)
            hooks = [h for g in config["hooks"]["UserPromptSubmit"] for h in g["hooks"]]
            self.assertEqual([h for h in hooks if h["command"] == COMMAND],
                             [{"type": "command", "command": COMMAND, "timeout": 180}])
            self.assertIn(unrelated, hooks)
            self.assertNotIn(BARE, [h["command"] for h in hooks])  # the bare-path command an earlier setup wrote is gone
            self.assertEqual(config["env"], {"PROJECT": "fixture"})
            INSTALL(str(project))
            self.assertEqual(settings.read_bytes(), first)


if __name__ == "__main__":
    unittest.main()
