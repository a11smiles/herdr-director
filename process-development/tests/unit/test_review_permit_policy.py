import hashlib
import json
from pathlib import Path
import subprocess
import sys
import unittest
from kit.runtime.dispatch import Refused,reserve
from kit.runtime.native_review_permits import consume,identity,issue_permit
from kit.runtime.plan_history import progress
from test_effects import MemoryStore


class ReviewPermitPolicyTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.state["owner"] = {"machine": "m", "terminal": "t1"}
        self.subject = dict(issue=413, operation="submit", version=1, candidate="a"*64, head="b"*40)

    def attempt(self, phase, subject=None, turns=0):
        return consume(self.store, "m", self.store.state["project"], subject or self.subject, phase,
                       lambda: 10, lambda: True, turns)

    def permit(self, subject):
        request = dict(schema=1, operation="issue-review-permit", project=self.store.state["project"],
                       epoch=1, subject=subject, source="owner decision", reason="Verify the corrected plan.", expires=20)
        return issue_permit(self.store, "m", request["project"], request, lambda: 10)

    def test_five_plan_turns_survive_restart_and_leave_conformance_its_own_budget(self):
        for version in range(1, 6):
            digest = hashlib.sha256(f"plan revision {version}".encode()).hexdigest()
            self.assertEqual(self.attempt("ordinary", dict(self.subject, version=version, candidate=digest))["status"], "charged")
        _, persisted = self.store.read()
        self.store = MemoryStore()
        self.store.state = persisted
        sixth = dict(self.subject, version=6)
        self.permit(sixth)
        with self.assertRaisesRegex(Refused, "stage limit"):
            self.attempt("launch", sixth)
        self.assertEqual(self.attempt("ordinary", dict(self.subject, operation="conform"))["status"], "charged")
        self.assertEqual(self.store.state["nativeReviewCharges"], {"413/plan": 5, "413/conformance": 1})
        # replaying an ordinary request cannot charge the same review twice
        replayed = dict(self.subject, operation="conform")
        prior_tip = self.store.tip
        with self.assertRaisesRegex(Refused, "already charged"):
            self.attempt("ordinary", replayed)
        self.assertEqual(self.store.tip, prior_tip)

    def test_checking_a_permit_preserves_the_turn_until_the_reviewer_launches(self):
        # Criteria 2996/1,3: a file a worker leaves in the Git common directory is not a permit; only the journal is.
        with self.assertRaisesRegex(Refused, "no unspent review exception"):
            self.attempt("hook")
        self.permit(self.subject)
        # Criterion 2996/4: a permit for one candidate digest, version or head admits no other material.
        for other in (dict(self.subject, candidate="c"*64), dict(self.subject, version=2), dict(self.subject, head="d"*40)):
            with self.assertRaisesRegex(Refused, "no unspent review exception"):
                self.attempt("hook", other)
        self.assertEqual(self.store.state["nativeReviewPermits"][identity(self.subject)]["status"], "issued")
        for phase, expected in (("inspect", "eligible"), ("hook", "checked"), ("launch", "spent")):
            self.assertEqual(self.attempt(phase)["status"], expected)
            self.assertEqual(self.store.state.get("nativeReviewCharges", {}).get("413/plan", 0), int(phase=="launch"))
        with self.assertRaisesRegex(Refused, "unspent review exception"):
            self.attempt("launch")
        self.assertEqual(self.store.state["nativeReviewCharges"]["413/plan"], 1)

    def test_identity_binds_every_measured_field_and_refuses_malformed_subjects(self):
        keys={identity(self.subject)}
        for field,value in (("candidate","c"*64),("version",2),("head","d"*40),("operation","conform"),("issue",414)):
            keys.add(identity(dict(self.subject, **{field:value})))
        self.assertEqual(len(keys), 6)
        for bad in (dict(self.subject, candidate="short"), dict(self.subject, operation="approve"), dict(self.subject, extra=1)):
            with self.assertRaisesRegex(Refused, "exact issue"):
                identity(bad)

    def test_hook_leaves_unrelated_commands_alone_and_refuses_invalid_review_input(self):
        root=Path(__file__).resolve().parents[2]
        for directory in (root/"kit",root/"tests/fixtures/sample-project/.process"):
            hook=directory/"adapters/claude/hooks/review-limit.py"
            for raw,code in ((json.dumps(dict(tool_input=dict(command="git status"))),0),("{",2)):
                result=subprocess.run([sys.executable,"-IB",hook],input=raw,capture_output=True,text=True)
                self.assertEqual(result.returncode,code,result.stderr)
