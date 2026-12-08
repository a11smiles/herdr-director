"""Verify ordinary Claude prompt routing without sending fixture prompts to live projects."""
import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch


class StartPromptTests(unittest.TestCase):
    def test_only_ordinary_sessions_can_fall_back_to_a_shell_on_director_exit(self):
        helper = Path(__file__).resolve().parents[2]/"director/bin/director-session"
        with tempfile.TemporaryDirectory() as folder:
            fake = Path(folder)/"hc"
            fake.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
            fake.chmod(0o700)
            env=dict(os.environ,PATH=folder+os.pathsep+os.defpath)
            def argv(args):
                return subprocess.check_output([helper,*args,"--","worker"],env=env,text=True).splitlines()
            self.assertIn("--keep",argv([]))
            managed=argv(["--receipt","b"*64])
            self.assertNotIn("--keep",managed)
            self.assertIn("process.director="+"b"*64,managed)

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
        self.assertEqual(result,{"hookSpecificOutput":{"hookEventName":"UserPromptSubmit",
                                                      "additionalContext":"delivered /example/project t2"}})
        self.assertEqual(self.prompt("start a discussion",{"HC_TERMINAL_ID":"t2"}),"")
        self.assertEqual(self.prompt("start",{}),"")


if __name__=="__main__":
    unittest.main()
