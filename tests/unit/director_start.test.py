"""Verify ordinary Claude prompt routing without sending fixture prompts to live projects."""
import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch


class StartPromptTests(unittest.TestCase):
    def prompt(self, text, env):
        helper = Path(__file__).resolve().parents[2]/"director/bin/director-start"
        main = runpy.run_path(str(helper))["main"]
        event = json.dumps({"prompt":text,"cwd":"/example/project"})
        with patch.dict(os.environ,env,clear=True), patch.object(sys,"stdin",io.StringIO(event)), \
             patch.object(sys,"argv",[str(helper),"--claude-prompt"]), \
             patch.dict(main.__globals__,route=lambda cwd,term: f"delivered {cwd} {term}"), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(),0)
            return output.getvalue()

    def test_only_an_exact_start_routes_to_the_registered_terminal(self):
        result = json.loads(self.prompt(" Start ",{"HC_TERMINAL_ID":"t2"}))
        self.assertEqual(result,{"decision":"block","reason":"delivered /example/project t2"})
        self.assertEqual(self.prompt("start a discussion",{"HC_TERMINAL_ID":"t2"}),"")
        self.assertEqual(self.prompt("start",{}),"")


if __name__=="__main__":
    unittest.main()
