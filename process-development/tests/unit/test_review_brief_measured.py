"""The delivery reviewer is handed, in its brief and in its packet, what the process measured at the head under review."""
import json
import unittest
from unittest.mock import patch

from kit.runtime import reviewer_launch
from kit.runtime.measured_facts import SECTION
from kit.runtime.pull_review import review_inputs
import test_launch_reviewer
from test_launch_reviewer import HEAD

SENTENCE = ("A row that says it could only be measured after publication is judged against the section 'Measured by the "
            "process at this head' of your packet: when that section shows the gate it waits for passed at this head, the "
            "row is not a finding; when it shows the gate failed, or does not cover it, it is a finding as before.")
# The digest the installed kit gives this packet; the new section must not move it.
INSTALLED_INPUTS = "d41f716f433be0c3d8100fba8c32b3ae22fac4d8621e31842d755ec49d7b84c8"


def packet_of(**pull_more):
    pull = dict(repository="o/r",pr=4,head=HEAD,state="OPEN",draft=False,base="main",mergeable="MERGEABLE",reviewedHead=True,
                updatedAt="t",threadCount=2,unresolved=[],checkRollup="SUCCESS",pendingChecks=[],**pull_more)
    return dict(task=dict(issue=7,criteria=[dict(number=1,text="Met")],criterionProblems=[]),pull=pull,
                metadata=dict(current=True,valid=True),scope=None,previousHead=None,exemptions=dict(required=False),
                qaGate=dict(required=True,passed=True,report="r"),trunk=dict(required=False),provenance=dict(exit=0),
                patch=dict(sha256="f"*64),reviewHistory=dict(last=None))


class ReviewBriefMeasuredTests(unittest.TestCase):
    def setUp(self):
        self.base = test_launch_reviewer.LaunchReviewerTests("test_a_current_packet_is_delivered_with_its_patch_and_pinned_pull_head")
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)

    def sent(self):
        self.base.state["task"] = dict(self.base.task)
        self.base.store.state["tasks"] = {"7":dict(completionCheck=dict(next="complete",pr=4,head=HEAD,measured=dict(head=HEAD,gates=[
            dict(name="mergeable",result="passed",at=1767225600,evidence="GitHub reports MERGEABLE")])))}
        self.base.launch()
        args,_ = self.base.delivered[0]
        with patch.object(reviewer_launch,"send_reviewer",return_value="terminal") as send:
            args[5](dict(id="x"))
        return send.call_args.args[6],send.call_args.args[7]

    def test_the_brief_and_the_packet_carry_the_section_and_the_brief_the_rule_that_reads_it(self):
        command,files = self.sent()
        brief = next(part for part in command if "packet.json" in part)
        self.assertIn(SECTION,brief)
        self.assertIn(SENTENCE,brief)
        self.assertIn("mergeable: passed at 2026-01-01T00:00:00Z: GitHub reports MERGEABLE",brief)
        self.assertIn("hosted-checks: not measured",brief)
        packet = json.loads(files["packet.json"])
        self.assertEqual({row["name"]:row["result"] for row in packet[SECTION]["gates"]}["mergeable"],"passed")
        self.assertEqual(packet[SECTION]["head"],HEAD)

    def test_the_review_inputs_digest_is_the_installed_one_with_or_without_named_checks(self):
        self.assertEqual(review_inputs(packet_of()),INSTALLED_INPUTS)
        named = packet_of(checks=[dict(name="build",conclusion="SUCCESS")])
        self.assertEqual(review_inputs(named),INSTALLED_INPUTS)
        self.assertEqual(review_inputs(dict(named,**{SECTION:dict(head=HEAD,gates=[])})),INSTALLED_INPUTS)
