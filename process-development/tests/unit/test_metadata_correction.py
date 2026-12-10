import json
from pathlib import Path
import tempfile
import unittest
from copy import deepcopy

from kit.runtime.dispatch import Refused
from kit.runtime.metadata_correction import verify_correction
from kit.runtime.plans import save_bytes


class MetadataCorrectionTests(unittest.TestCase):
    def test_invalid_worker_submission_returns_to_its_architect_without_publishing(self):
        from kit.runtime.metadata_correction import return_invalid_submission
        from kit.runtime.workflow import authorize_stage
        from test_effects import MemoryStore
        s=MemoryStore().state
        head="a"*40
        action=dict(id="attempt",issue=7,stage="completion",status="acknowledged",epoch=1,
                    ordinal=2,metadataEvidence="e"*64,metadataFinding="f"*64,metadataArchitect={"id":"architect"})
        task=dict(stage="completion",active="attempt",artifact="dev",prReceipt="original",
                  publication=dict(pr=42,head=head),completionCheck=dict(head=head,pr=42,digest="e"*64,finding="f"*64))
        s.update(tasks={"7":task},actions={"attempt":action,"dev":dict(head=head)},stages={"7/completion":["attempt"]})
        return_invalid_submission(s,action,"d"*64,"Preserve assessments.confidence.level")
        self.assertEqual((task["prReceipt"],action["disposition"]),("original","revision-required"))
        next_action=authorize_stage(s,7,"completion",1)
        self.assertNotEqual(next_action["id"],"attempt")
        self.assertEqual(next_action["metadataEvidence"],action["metadataEvidence"])
        self.assertEqual(next_action["metadataRefusal"],"Preserve assessments.confidence.level")
    def test_validated_correction_rechecks_only_one_superseded_failure_on_the_same_task_head(self):
        from kit.runtime.metadata_correction import superseded_metadata_run
        head="a"*40
        run=dict(id=10,head_sha=head,event="pull_request",path=".github/workflows/pr-metadata.yml",
                 run_attempt=1,status="completed",conclusion="failure",pull_requests=[{"number":6}])
        passed=dict(run,id=12,conclusion="success")
        self.assertEqual(superseded_metadata_run([run,passed,dict(run,id=9)],6,head),10)
        target=dict(run,event="pull_request_target")
        self.assertEqual(superseded_metadata_run([target,dict(passed,event="pull_request_target")],6,head),10)
        for altered in (dict(run_attempt=2),dict(head_sha="b"*40),dict(pull_requests=[{"number":7}]),
                        dict(path=".github/workflows/build.yml"),dict(status="in_progress")):
            self.assertIsNone(superseded_metadata_run([dict(run,**altered),passed],6,head))
        self.assertIsNone(superseded_metadata_run([run,dict(passed,id=8)],6,head))

    def test_new_assessor_may_report_its_own_receipt_and_zero_code_contribution(self):
        from kit.runtime.metadata_correction import assessor_entry
        identity=dict(id="architect",role="application-architect",model="model",harness="Claude Code")
        receipt="a"*64
        entry=dict(identity,sessions=[receipt],commits=0,lines={"added":0,"removed":0},
                   wallSeconds=None,activeSeconds=None,tokens=None)
        self.assertTrue(assessor_entry(entry,identity,receipt))
        for changes in (dict(sessions=["another"]),dict(commits=1),dict(tokens=123),dict(extra=True)):
            self.assertFalse(assessor_entry(dict(entry,**changes),identity,receipt))

    def test_only_architect_assessment_on_exact_hosted_body_is_editable(self):
        with tempfile.TemporaryDirectory() as scratch:
            store=Path(scratch)
            identity=dict(id="architect",role="application-architect",model="test",harness="Codex")
            block=dict(agents=[identity],
                       assessments=dict(confidence=dict(level="C2",assessor="human:@qa"),
                                        risk=dict(level="R0",assessor="architect",domains=["api-contract"])))
            def render(value):
                return "Owner summary\n<!-- pr-metadata:\n"+json.dumps(value)+"\n-->\nQA evidence"
            details=dict(issue=7,head="a"*40,body=render(block),validator="- assessments.risk.level R0 is below the floor R1")
            digest=save_bytes(store,json.dumps(details).encode())
            action=dict(issue=7,inputHead=details["head"],metadataEvidence=digest,metadataArchitect=identity)
            original=dict(issue=7,head=details["head"],qa="approval",branch="task",title="[api] change",
                          body="Old signed handoff before the owner's summary")
            corrected=deepcopy(block)
            corrected["assessments"]["risk"]["level"]="R1"
            proposed=dict(original,body=render(corrected))
            self.assertEqual(verify_correction(store,action,original,proposed),details)
            for update in (dict(title="[api] something else"),dict(body=proposed["body"]+"extra")):
                with self.assertRaises(Refused):
                    verify_correction(store,action,original,dict(proposed,**update))
            for section,field,value in (("risk","domains",["made-up"]),("confidence","assessor","architect")):
                altered=deepcopy(corrected)
                altered["assessments"][section][field]=value
                with self.assertRaises(Refused):
                    verify_correction(store,action,original,dict(proposed,body=render(altered)))
