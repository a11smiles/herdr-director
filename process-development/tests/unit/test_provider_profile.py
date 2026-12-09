import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tests.integration.provider_fixture import configure_provider


class ProviderProfileTests(unittest.TestCase):
    def test_codex_qualification_keeps_the_selected_profile_across_the_herdr_terminal_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            native=root/"codex"
            native.write_text('#!/bin/sh\nprintf "%s" "${CODEX_HOME:-missing}"\n')
            native.chmod(0o755)
            profile=root/"selected profile"
            profile.mkdir()
            session={"HOME":str(root)}
            with patch.dict(os.environ,PATH=str(root)+os.pathsep+os.defpath,CODEX_HOME=str(profile)):
                configure_provider(root,session,"codex")
            session.pop("CODEX_HOME",None)
            result=subprocess.run(["codex"],env=session,text=True,capture_output=True,check=True)
            self.assertEqual(result.stdout,str(profile))
