import json
import io
import os
import sys
from contextlib import redirect_stdout
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch


INSTALL = runpy.run_path(str(Path(__file__).resolve().parents[2] / "director/bin/director-automation"))["install_start_hook"]
COMMAND = '"${HERDR_APP_HOME:-$HOME/.config/herdr-app}/director/bin/director-start" --claude-prompt'


class ProjectStartHookTests(unittest.TestCase):
    def test_successful_start_reports_the_receipt_without_a_second_model_turn(self):
        main = runpy.run_path(str(Path(__file__).resolve().parents[2]/"director/bin/director-start"))["main"]
        reply = "Started org/glory in t42."
        event = io.StringIO(json.dumps(dict(prompt="start", cwd="/glory")))
        output = io.StringIO()
        with patch.dict(os.environ, HC_TERMINAL_ID="t42"), patch.object(sys,"argv",["director-start","--claude-prompt"]), \
                patch.object(sys,"stdin",event), patch.dict(main.__globals__,route=lambda cwd, terminal: reply), \
                redirect_stdout(output):
            self.assertEqual(main(), 0)
        self.assertEqual(json.loads(output.getvalue()), {"continue":False,"stopReason":reply})

    def test_updating_an_existing_installation_keeps_one_start_command_and_preserves_other_hooks(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            settings = project / ".claude/settings.local.json"
            settings.parent.mkdir()
            unrelated = {"type": "command", "command": "my-project-helper"}
            settings.write_text(json.dumps({"hooks": {"UserPromptSubmit": [
                {"hooks": [{"type": "command", "command": COMMAND, "timeout": 60}, unrelated]},
            ]}, "env": {"PROJECT": "fixture"}}))
            INSTALL(str(project))
            first = settings.read_bytes()
            config = json.loads(first)
            hooks = [h for g in config["hooks"]["UserPromptSubmit"] for h in g["hooks"]]
            self.assertEqual([h for h in hooks if h["command"] == COMMAND],
                             [{"type": "command", "command": COMMAND, "timeout": 180}])
            self.assertIn(unrelated, hooks)
            self.assertEqual(config["env"], {"PROJECT": "fixture"})
            INSTALL(str(project))
            self.assertEqual(settings.read_bytes(), first)


if __name__ == "__main__":
    unittest.main()
