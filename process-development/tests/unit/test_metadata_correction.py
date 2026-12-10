import json
from pathlib import Path
import tempfile
import unittest
from copy import deepcopy

from kit.runtime.dispatch import Refused
from kit.runtime.metadata_correction import verify_correction
from kit.runtime.plans import save_bytes


class MetadataCorrectionTests(unittest.TestCase):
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
