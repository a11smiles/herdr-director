import json
from pathlib import Path
import subprocess
import unittest

BIN=Path(__file__).resolve().parents[2]/"kit/bin/process-hook"


class HookCliTests(unittest.TestCase):
    def test_real_hook_recovers_and_fails_closed_on_unadmitted_actions(self):
        def run(event,data):
            return subprocess.run([BIN,"claude",event],input=data,text=True,capture_output=True)
        clear=run("SessionStart",'{"source":"clear","transcript":"private"}')
        self.assertEqual(clear.returncode,0);self.assertNotIn("private",clear.stdout)
        self.assertEqual(json.loads(clear.stdout)["operation"],"recover")
        denied=run("PreToolUse",'{"tool_name":"Bash"}')
        self.assertEqual(denied.returncode,2);self.assertTrue(json.loads(denied.stdout)["requiresBroker"])
        for event,raw in [("invalid","{}"),("Stop","{" ),("Stop","a"*32769)]:
            self.assertEqual(run(event,raw).returncode,2)
