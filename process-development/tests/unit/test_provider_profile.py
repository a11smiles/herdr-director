import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.hosted_worker import governed_command
from kit.runtime.worker import worker_argv
from kit.runtime.update import export_worker_payload


class ProviderProfileTests(unittest.TestCase):
    def test_codex_qualification_keeps_the_selected_profile_across_the_herdr_terminal_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            profile=root/"selected profile"
            profile.mkdir()
            kit=export_worker_payload(Path(__file__).resolve().parents[2]/"kit",root/"worker-kit")
            image="sha256:"+"a"*64
            grant=root/"grant"
            grant.mkdir()
            worker=worker_argv(image,["codex","--","Read the grant"],terminal=True)
            pos=worker.index(image)
            worker[pos:pos]=["--mount",f"type=bind,source={kit},target=/run/process-kit,readonly"]
            with patch.dict(os.environ,CODEX_HOME=str(profile)):
                launch=governed_command(dict(harness="codex",hostedWorker=True),worker,image,grant)
            supervisor=launch.index(str((kit/"runtime/hosted_worker.py").resolve()))
            command=[*launch[:supervisor-2],"/bin/sh","-c",'printf "%s" "$CODEX_HOME"']
            result=subprocess.run(command,env={"HOME":str(root)},text=True,capture_output=True,check=True)
            self.assertEqual(result.stdout,str(profile.resolve()))
            self.assertFalse(any(str(profile) in option for option in launch[launch.index(image)+1:]))
