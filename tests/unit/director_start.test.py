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
from unittest.mock import Mock, patch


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

    def prompt(self, text, env, mounts=()):
        helper = Path(__file__).resolve().parents[2]/"director/bin/director-start"
        main = runpy.run_path(str(helper))["main"]
        event = json.dumps({"prompt":text,"cwd":"/example/project"})
        route = Mock(return_value="delivered")
        with patch.dict(os.environ,env,clear=True), patch.object(sys,"stdin",io.StringIO(event)), \
             patch.object(sys,"argv",[str(helper),"--claude-prompt"]), \
             patch.object(Path,"is_dir",lambda path:str(path) in mounts), \
             patch.dict(main.__globals__,route=route), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(),0)
            self.assertEqual(output.getvalue(),"")
            return route

    def test_only_an_exact_start_routes_to_the_registered_terminal(self):
        self.prompt(" Start ",{"HC_TERMINAL_ID":"t2"}).assert_called_once_with("/example/project","t2")
        self.prompt("start a discussion",{"HC_TERMINAL_ID":"t2"}).assert_not_called()
        self.prompt("start",{}).assert_not_called()

    def test_managed_director_and_worker_never_route_start_back_to_the_host(self):
        for mount in ("/run/process-requests", "/run/process-grant"):
            with self.subTest(mount=mount):
                self.prompt("start", {"HC_TERMINAL_ID":"t2"}, [mount]).assert_not_called()


if __name__=="__main__":
    unittest.main()
