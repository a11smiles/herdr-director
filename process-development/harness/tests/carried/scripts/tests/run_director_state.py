"""Verify the project Director trace commands against the selected process installation."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parents[1]


class DirectorStateCommands(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        settings = self.root/".process/project.json"
        settings.parent.mkdir()
        settings.write_text(json.dumps({"director":{"settings":{"openPrLimit":2}}}))
        self.env = dict(os.environ,PROCESS_PROJECT_ROOT=scratch.name,DIRECTOR_SETTINGS_DIR=scratch.name,
                        PROCESS_DIRECTOR_REQUESTS=str(self.root/"absent"),PROCESS_DIRECTOR_REPLIES=str(self.root/"absent"))

    def invoke(self,*args,direct=False):
        command = [sys.executable,"-IB",SCRIPTS/"director-state.py"] if direct else [SCRIPTS/"director-state"]
        return subprocess.run([*command,*args],cwd=self.root,env=self.env,capture_output=True,text=True,timeout=10)

    def test_archived_records_require_a_matching_before_and_after(self):
        state = self.root/"state.json"
        state.write_text(json.dumps(dict(version=1,actions=[],assignments=[])))
        flags = ["record","--state",state,"--id","admission"]
        start = self.invoke(*flags,"--phase","before","--task","1804","--action","launch")
        self.assertEqual(start.returncode,0,start.stderr)
        finish = self.invoke(*flags,"--phase","after","--result","acknowledged",direct=True)
        self.assertEqual(finish.returncode,0,finish.stderr)
        saved = state.read_bytes()
        self.assertEqual([r["phase"] for r in json.loads(saved)["actions"]],["before","after"])
        self.assertEqual(self.invoke("check","--state",state).stdout,"ok\n")
        self.assertEqual(self.invoke(*flags,"--phase","after","--result","again").returncode,2)
        self.assertEqual(state.read_bytes(),saved)

    def test_project_admission_threshold_is_read_from_this_checkout(self):
        observed = self.root/"observed.json"
        for count,wanted in ((1,"launch:"),(2,"wait: 2 open PRs")):
            observed.write_text(json.dumps(dict(openPrs=count,load=0,freeMemoryGiB=128,apiPoints=10000)))
            result = self.invoke("decide","--observed",observed,"--at","2026-11-16T14:30:00-05:00")
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertTrue(result.stdout.startswith(wanted),result.stdout)

    def test_resume_without_a_director_mailbox_leaves_legacy_callbacks_unused(self):
        marker = self.root/"unexpected"
        callback = self.root/"callback"
        callback.write_text('#!/bin/sh\ntouch "$(dirname "$0")/unexpected"\n')
        callback.chmod(0o755)
        result = self.invoke("resume","--state",self.root/"unused","--alive",callback,"--relaunch",callback)
        self.assertEqual(result.returncode,2,result.stderr)
        self.assertFalse(marker.exists())


if __name__ == "__main__":
    sys.path.insert(0, str(SCRIPTS.parent/"adapters/herdr/tests"))
    from mailbox_fixture import project_suite
    Selected = project_suite(DirectorStateCommands, [(SCRIPTS/name, ["check", "--state", "state with spaces.json"])
                                                     for name in ("director-state", "director-state.py")])
    unittest.main(defaultTest="Selected")
