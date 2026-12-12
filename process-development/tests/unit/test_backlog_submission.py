import json
import os
import shutil
from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.worker_receipts import action_area, issue_grant


def _area_of(cfg, action):
    return action_area(cfg, action)


class BacklogSubmissionTests(unittest.TestCase):
    def test_hosted_settlement_collects_both_samples_for_an_implicit_ack(self):
        import hashlib
        with tempfile.TemporaryDirectory() as temp:
            cfg=dict(project="fixture/project",checkoutRoot=temp,workerImage="fixture")
            action=dict(issue=9,epoch=1,id="b"*64,stage="backlog-filing")
            area=_area_of(cfg,action["id"])
            area.mkdir()
            issue_grant(cfg,action,["docker","run","fixture","claude"])
            grant,out=area/"grant",area/"outbox"
            (grant/"hosted-interactive").touch()
            samples={phase:json.dumps({"harness":"claude","sessions":[phase]}).encode() for phase in ("ack","settle")}
            for phase,data in samples.items():
                (grant/f"hosted-coaching-{phase}.json").write_bytes(data)
            report=Path(temp)/"assessment.json"
            row=dict(title="Record disposition",body="Source #9\n### Acceptance criteria\n- [ ] 1. Name the disposition.")
            report.write_text(json.dumps(dict(feature=3,finding="b"*64,milestone="Later",labels=["debt"],
                                              requirement=row,tasks=[row])))
            env=dict(os.environ,PROCESS_COACHING_HOME=temp,HC_TERMINAL_ID="t93",
                     PROCESS_WORKER_GRANT=str(grant),PROCESS_WORKER_OUTBOX=str(out))
            subprocess.run([grant/"process-worker","settle","approved",report],env=env,check=True,capture_output=True)
            for phase,data in samples.items():
                self.assertTrue((out/f"coaching-request-{phase}").is_file(),phase)
                receipt=json.loads((out/f"{phase}.json").read_bytes())["request"]
                self.assertEqual(receipt["coaching"],hashlib.sha256(data).hexdigest())

    def test_unprivileged_workers_can_read_submission_formats_under_private_host_umask(self):
        with tempfile.TemporaryDirectory() as temp:
            for stage,filename in (("refinement","scope-format.json"),("backlog-filing","filing-format.json")):
                with self.subTest(stage=stage):
                    cfg=dict(project="fixture/project",checkoutRoot=temp,workerImage="fixture")
                    action=dict(issue=9,epoch=1,id=("a" if stage=="refinement" else "b")*64,stage=stage)
                    area=_area_of(cfg,action["id"])
                    area.mkdir()
                    old=os.umask(0o077)
                    try:
                        issue_grant(cfg,action,["docker","run","fixture","worker"])
                    finally:
                        os.umask(old)
                    self.assertEqual((area/"grant"/filename).stat().st_mode & 0o777,0o444)

    def test_architect_can_split_a_compounded_finding_before_signing_its_filing(self):
        with tempfile.TemporaryDirectory() as temp:
            cfg = dict(project="fixture/project",checkoutRoot=temp,workerImage="fixture")
            action = dict(issue=9,epoch=1,id="a"*64,stage="backlog-filing")
            area = _area_of(cfg,action["id"])
            area.mkdir()
            issue_grant(cfg,action,["docker","run","fixture","worker"])
            grant, out = area/"grant", area/"outbox"
            tools = Path(temp)/"tools"
            tools.mkdir()
            for tool in ("node","ssh-keygen"):
                (tools/tool).symlink_to(shutil.which(tool))
            def row(title, criterion):
                return dict(title=title,body="Source #9\n### Acceptance criteria\n- [ ] 1. "+criterion+"\n")
            report = dict(feature=3, finding="b"*64, milestone="Later", labels=["debt"],
                          requirement=row("Document worker settlement","The guide names the disposition."),
                          tasks=[row("Name the disposition","The guide names the disposition and documents QA.")])
            path = Path(temp)/"proposal.json"
            def submit():
                path.write_text(json.dumps(report))
                return subprocess.run([grant/"process-worker","settle","approved",path],
                    env=dict(os.environ,PATH=str(tools),HC_TERMINAL_ID="t93",PROCESS_WORKER_GRANT=str(grant),PROCESS_WORKER_OUTBOX=str(out)),
                    text=True,capture_output=True)
            rejected=submit()
            self.assertNotEqual(rejected.returncode,0)
            self.assertIn("compounded",rejected.stderr)
            self.assertFalse((out/"settle.json").exists())
            report["tasks"]=[row("Name the disposition","The guide names the disposition.")]
            accepted=submit()
            self.assertEqual(accepted.returncode,0,accepted.stderr)
            self.assertTrue((out/"settle.json").is_file())
