import hashlib
import json
import os
import shutil
from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.worker_receipts import action_area, issue_grant


class ArchitectSubmissionTests(unittest.TestCase):
    def test_signed_pr_body_preserves_the_exact_qa_report_once(self):
        evidence = "Criterion 1 passed.\nCriterion 2 passed at the assigned head."
        qa = json.dumps({"report": evidence}).encode()
        for body in ("Closes #635", "Closes #635\n\n" + evidence):
            with self.subTest(body=body), tempfile.TemporaryDirectory() as scratch:
                cfg = dict(project="fixture/palette", checkoutRoot=scratch, workerImage="fixture")
                action = dict(issue=635, epoch=1, id="b"*64, stage="completion")
                area = action_area(cfg, action["id"])
                area.mkdir()
                issue_grant(cfg, action, ["docker", "run", "fixture", "worker"], qa=qa)
                grant, out = area/"grant", area/"outbox"
                packet = dict(issue=635, head="a"*40, qa=hashlib.sha256(qa).hexdigest(),
                              branch="issue-635", title="[data] Supply teal", body=body)
                path = Path(scratch)/"submission.json"
                path.write_text(json.dumps(packet))
                env = dict(os.environ, PROCESS_WORKER_GRANT=str(grant), PROCESS_WORKER_OUTBOX=str(out))
                subprocess.run([grant/"process-worker", "settle", "approved", path], env=env, check=True,
                               capture_output=True)
                receipt = json.loads((out/"settle.json").read_bytes())["request"]
                signed = json.loads((out/(receipt["assessment"]+".assessment")).read_bytes())
                self.assertEqual(signed, dict(packet, body="Closes #635\n\n"+evidence))

    def assert_correctable(self, stage, invalid, valid):
        with tempfile.TemporaryDirectory() as scratch:
            cfg=dict(project="fixture/palette",checkoutRoot=scratch,workerImage="fixture")
            action=dict(issue=635,epoch=1,id="b"*64,stage=stage)
            area=action_area(cfg,action["id"])
            area.mkdir()
            qa = b'{"report":"Verified teal."}' if stage == "completion" else None
            criteria = ["Supply teal."] if stage == "refinement" else []
            issue_grant(cfg,action,["docker","run","fixture","worker"],qa=qa,criteria=criteria)
            grant,out=area/"grant",area/"outbox"
            report=Path(scratch)/"submission.json"
            tools = Path(scratch)/"tools"
            tools.mkdir()
            for tool in ("node","ssh-keygen"):
                (tools/tool).symlink_to(shutil.which(tool))
            env=dict(os.environ,PATH=str(tools),PROCESS_WORKER_GRANT=str(grant),PROCESS_WORKER_OUTBOX=str(out))
            def submit(data):
                report.write_text(json.dumps(dict(data,qa=hashlib.sha256(qa).hexdigest()) if qa else data))
                return subprocess.run([grant/"process-worker","settle","approved",report],env=env,
                                      text=True,capture_output=True)
            rejected=submit(invalid)
            self.assertNotEqual(rejected.returncode,0)
            self.assertFalse((out/"settle.json").exists())
            corrected=submit(valid)
            self.assertEqual(corrected.returncode,0,corrected.stderr)
            self.assertTrue((out/"settle.json").is_file())

    def test_architect_can_remove_reviewer_only_fields_before_signing_the_draft(self):
        draft=dict(issue=635,previous=None,text="## Criterion 1\nSupply teal. Write the file.\n## Scope\n- `teal.txt`",resources=dict(sql=False,heavy=False))
        self.assert_correctable("refinement",dict(draft,resolutions=[]),draft)

    def test_malformed_scope_returns_to_the_same_architect_before_the_receipt_is_signed(self):
        text = "## Criterion 1\nSupply teal. Write the file.\n## Scope\n- `teal.txt`"
        draft = dict(issue=635, previous=None, text=text)
        self.assert_correctable("refinement", dict(draft,text=text+"\nNo other paths change."), draft)

    def test_architect_can_correct_an_unscoped_pr_title_before_signing_the_handoff(self):
        handoff=dict(issue=635,head="a"*40,qa="c"*64,branch="issue-635",title="[data] Supply teal",body="Closes #635")
        self.assert_correctable("completion",dict(handoff,title="Supply teal"),handoff)
