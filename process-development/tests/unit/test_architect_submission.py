import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.worker_receipts import action_area, issue_grant


class ArchitectSubmissionTests(unittest.TestCase):
    def assert_correctable(self, stage, invalid, valid):
        with tempfile.TemporaryDirectory() as scratch:
            cfg=dict(project="fixture/palette",checkoutRoot=scratch,workerImage="fixture")
            action=dict(issue=635,epoch=1,id="b"*64,stage=stage)
            area=action_area(cfg,action["id"])
            area.mkdir()
            issue_grant(cfg,action,["docker","run","fixture","worker"])
            grant,out=area/"grant",area/"outbox"
            report=Path(scratch)/"submission.json"
            env=dict(os.environ,PROCESS_WORKER_GRANT=str(grant),PROCESS_WORKER_OUTBOX=str(out))
            def submit(data):
                report.write_text(json.dumps(data))
                return subprocess.run([grant/"process-worker","settle","approved",report],env=env,
                                      text=True,capture_output=True)
            rejected=submit(invalid)
            self.assertNotEqual(rejected.returncode,0)
            self.assertFalse((out/"settle.json").exists())
            corrected=submit(valid)
            self.assertEqual(corrected.returncode,0,corrected.stderr)
            self.assertTrue((out/"settle.json").is_file())

    def test_architect_can_remove_reviewer_only_fields_before_signing_the_draft(self):
        draft=dict(issue=635,previous=None,text="Plan text",resources=dict(sql=False,heavy=False))
        self.assert_correctable("refinement",dict(draft,resolutions=[]),draft)

    def test_architect_can_correct_an_unscoped_pr_title_before_signing_the_handoff(self):
        handoff=dict(issue=635,head="a"*40,qa="c"*64,branch="issue-635",title="[data] Supply teal",body="Closes #635")
        self.assert_correctable("completion",dict(handoff,title="Supply teal"),handoff)
