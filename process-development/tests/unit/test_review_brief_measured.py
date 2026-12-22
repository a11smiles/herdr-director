"""The delivery reviewer is handed, in its brief and in its packet, what the process measured at the head under review."""
import json
import unittest
from unittest.mock import patch

from kit.runtime import reviewer_launch
from kit.runtime.authority import canonical
from kit.runtime.plans import save_bytes
from kit.runtime.measured_facts import SECTION
from kit.runtime.pull_review import review_inputs
import test_launch_reviewer
from test_launch_reviewer import HEAD

SENTENCE = ("A row that says it waits for publication is judged against the section 'Measured by the process at this head' of "
            "your packet: it is not a finding only when the section names the very thing the row waits for and shows it passed at "
            "this head; when the section shows it failed, does not name it, or names only part of what the row requires, the row "
            "is a finding as before.")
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

    def sent(self, **packet_more):
        self.base.state["task"] = dict(self.base.task)
        if packet_more:
            packet = dict(self.base.packet, **packet_more)
            self.base.prepared["evidence"] = save_bytes(self.base.archive, canonical(packet))
        self.base.launch()
        args,_ = self.base.delivered[0]
        with patch.object(reviewer_launch,"send_reviewer",return_value="terminal") as send:
            args[5](dict(id="x"))
        return send.call_args.args[6],send.call_args.args[7]

    def test_the_brief_and_the_packet_carry_the_one_section_of_the_packet_and_the_brief_the_sentence_that_reads_it(self):
        mine = dict(head=HEAD,gates=[dict(name="mergeable",result="passed",when="2026-01-01T00:00:00Z",evidence="GitHub's flag is MERGEABLE"),
                                     dict(name="delivery-check",result="not measured",evidence="could not run")])
        command,files = self.sent(**{SECTION:mine})
        brief = next(part for part in command if "packet.json" in part)
        self.assertIn(SECTION,brief)
        self.assertIn(SENTENCE,brief)
        self.assertIn("mergeable: passed at 2026-01-01T00:00:00Z: GitHub's flag is MERGEABLE",brief)
        self.assertEqual(json.loads(files["packet.json"])[SECTION],mine)

    def test_evidence_prepared_before_the_section_existed_is_given_one_derived_from_its_own_packet_with_nothing_invented(self):
        command,files = self.sent()
        brief = next(part for part in command if "packet.json" in part)
        found = json.loads(files["packet.json"])[SECTION]
        rows = {row["name"]:row["result"] for row in found["gates"]}
        self.assertEqual((found["head"],rows["delivery-check"],rows["security-review"]),(HEAD,"not measured","not measured"))
        self.assertIn("delivery-check: not measured",brief)
        self.assertIn(SENTENCE,brief)

    def test_the_review_inputs_digest_is_the_installed_one_with_or_without_named_checks(self):
        self.assertEqual(review_inputs(packet_of()),INSTALLED_INPUTS)
        named = packet_of(checks=[dict(name="build",conclusion="SUCCESS")])
        self.assertEqual(review_inputs(named),INSTALLED_INPUTS)
        self.assertEqual(review_inputs(dict(named,**{SECTION:dict(head=HEAD,gates=[])})),INSTALLED_INPUTS)
