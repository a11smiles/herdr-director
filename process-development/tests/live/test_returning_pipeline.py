"""Observe a returning PR in the same disposable project as the three-team desktop test.

DIRECTOR_E2E_RETURNING names a fixture record containing project, task, pr, branch,
head (the deliberately incorrect commit), path and expected (the exact file text).
This observer neither starts the Director nor sends work to any agent.
"""
import base64
import json
import os
from pathlib import Path
import subprocess
import time
import unittest
from urllib.parse import quote


@unittest.skipUnless(os.environ.get("DIRECTOR_E2E_RETURNING"),"requires a disposable returning PR")
class ReturningPipeline(unittest.TestCase):
    def test_architect_returns_rejected_work_to_its_branch_and_independent_qa(self):
        case=json.loads(Path(os.environ["DIRECTOR_E2E_RETURNING"]).read_bytes())
        config=Path(os.environ["DIRECTOR_E2E_CONFIG"])
        project=json.loads(config.read_bytes())["project"]
        self.assertEqual(project,case["project"])
        self.assertTrue(project.split("/")[-1].startswith("herdr-process-vetting-"))
        issue,pr=case["task"],case["pr"]
        broker=config.parent.parent/"bin/process-broker"
        deadline=time.monotonic()+int(os.environ.get("DIRECTOR_E2E_SECONDS","5400"))
        seen=set()
        while time.monotonic()<deadline:
            current=json.loads(subprocess.check_output([broker,"state","--config",config],timeout=90))["state"]
            lead_id=current.get("issueTeams",{}).get(str(issue))
            actions=[a for a in current["actions"].values() if a["issue"]==issue and a["epoch"]==current["epoch"]]
            rejected=next((a for a in actions if a.get("existingPr")==pr and a.get("inputHead")==case["head"]
                           and a["stage"]=="qa" and a.get("disposition")=="revision-required"),None)
            repair=next((a for a in actions if rejected and a.get("qaRejection")==rejected["id"]
                         and a.get("repairPr")==pr and a.get("repairPublication")=="published"),None)
            approved=next((a for a in actions if repair and a.get("existingPr")==pr and a["stage"]=="qa"
                           and a.get("inputHead")==repair["head"] and a.get("disposition")=="approved"),None)
            for a in (rejected,repair,approved):
                if not a or a["id"] in seen:
                    continue
                owner=current["actions"][a["architectRequest"]["lead"]]
                self.assertEqual((owner["stage"],owner["issue"]),("issue-team",issue))
                self.assertEqual(current["workerLaunchParents"][a["id"]],owner["terminal"])
                self.assertNotEqual(a["terminal"],owner["terminal"])
                self.assertEqual(a["status"],"settled")
                print(f"#{issue} {a['stage']} {a['disposition']} in {a['terminal']}",flush=True)
                seen.add(a["id"])
            if approved:
                self.assertIsNotNone(lead_id)
                self.assertEqual(repair["inputHead"],case["head"])
                self.assertNotEqual(repair["head"],case["head"])
                self.assertNotEqual(approved["terminal"],repair["terminal"])
                pull=json.loads(subprocess.check_output(["gh","pr","view",str(pr),"-R",project,
                                                       "--json","headRefName,headRefOid"],timeout=45))
                self.assertEqual(pull,dict(headRefName=case["branch"],headRefOid=repair["head"]))
                path=quote(case["path"],safe="/")
                for head,correct in ((case["head"],False),(repair["head"],True)):
                    blob=json.loads(subprocess.check_output(["gh","api",f"repos/{project}/contents/{path}?ref={head}"],timeout=45))
                    self.assertEqual(base64.b64decode(blob["content"])==case["expected"].encode(),correct)
                return
            time.sleep(15)
        self.fail(f"Returning PR #{pr} did not finish the repair cycle. Observed receipts: {sorted(seen)}")
