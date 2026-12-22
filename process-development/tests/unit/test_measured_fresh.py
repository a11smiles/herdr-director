"""The section of the delivery reviewer's packet is built, at preparation, from the measurements the packet itself carries
for the head under review, plus a real delivery check and the recorded security verdict: one source, never a replay."""
import unittest

from kit.runtime.measured_facts import NOT_MEASURED, SECTION

HEAD = "a" * 40
AT = 1767225600


def packet_of(**pull_more):
    """A realistic fresh review packet: what pull_review.review_packet returns for a published head."""
    pull = dict(repository="o/r", pr=4, head=HEAD, state="OPEN", draft=False, base="main", mergeable="MERGEABLE",
                reviewedHead=True, updatedAt="t", threadCount=2, unresolved=[], checkRollup="SUCCESS", pendingChecks=[],
                checks=[dict(name="build", conclusion="SUCCESS"), dict(name="analyze", conclusion="SUCCESS")])
    pull.update(pull_more)
    return dict(task=dict(issue=7, criteria=[dict(number=1, text="Met")], criterionProblems=[]), pull=pull,
                metadata=dict(current=True, valid=True), scope=None, previousHead=None, exemptions=dict(required=False),
                qaGate=dict(required=True, passed=True, report="r"), trunk=dict(required=False), provenance=dict(exit=0),
                patch=dict(sha256="f" * 64), reviewHistory=dict(last=None))


def rows_of(found):
    return {row["name"]: row for row in found["gates"]}


class FreshSectionTests(unittest.TestCase):
    def build(self, packet, **kwargs):
        from kit.runtime.measured_facts import fresh_section
        return fresh_section(packet, HEAD, clock=lambda: AT, **kwargs)

    def test_hosted_checks_pass_only_on_success_and_none_is_not_measured_and_billing_is_shown_as_what_it_is(self):
        cases = {"success": (dict(), "passed"),
                 "none ran": (dict(checkRollup=None, checks=[]), NOT_MEASURED),
                 "failure": (dict(checkRollup="FAILURE", checks=[dict(name="build", conclusion="FAILURE")]), "failed"),
                 "billing": (dict(checkRollup="FAILURE", verifiedBillingChecks=["build"],
                                  checks=[dict(name="build", conclusion="FAILURE")]), "failed")}
        for name, (more, result) in cases.items():
            with self.subTest(name):
                row = rows_of(self.build(packet_of(**more)))["hosted-checks"]
                self.assertEqual(row["result"], result)
        success = rows_of(self.build(packet_of()))["hosted-checks"]
        self.assertIn("build: SUCCESS", success["evidence"])
        self.assertIn("analyze: SUCCESS", success["evidence"])
        billing = rows_of(self.build(packet_of(checkRollup="FAILURE", verifiedBillingChecks=["build"],
                                               checks=[dict(name="build", conclusion="FAILURE")])))["hosted-checks"]
        self.assertIn("billing", billing["evidence"])
        self.assertIn("verified by the process as not a code failure", billing["evidence"])
        self.assertNotEqual(billing["result"], "passed")

    def test_the_section_and_the_pull_of_the_same_packet_cannot_disagree_about_a_review_thread(self):
        packet = packet_of(unresolved=[dict(thread="t1", path="a.py", line=3)], threadCount=3)
        row = rows_of(self.build(packet))["review-threads"]
        self.assertEqual(row["result"], "failed")
        self.assertIn("1 unresolved", row["evidence"])
        clean = rows_of(self.build(packet_of()))["review-threads"]
        self.assertEqual(clean["result"], "passed")
        drafted = rows_of(self.build(packet_of(draft=True)))
        self.assertEqual((drafted["draft"]["result"], rows_of(self.build(packet_of()))["draft"]["result"]), ("failed", "passed"))

    def test_each_entry_names_exactly_what_it_measured_and_the_security_and_delivery_gates_come_only_from_a_real_measurement(self):
        found = self.build(packet_of())
        self.assertEqual((found["head"], SECTION), (HEAD, "Measured by the process at this head"))
        rows = rows_of(found)
        self.assertEqual(rows["mergeable"]["result"], "passed")
        self.assertIn("merge-tree", rows["qa-gate"]["evidence"])
        self.assertIn("code-scanning", rows["qa-gate"]["evidence"])
        self.assertIn("not git merge-tree", rows["mergeable"]["evidence"])
        for name in ("delivery-check", "security-review"):
            self.assertEqual(rows[name]["result"], NOT_MEASURED)
        measured = rows_of(self.build(packet_of(), delivery=dict(result="passed", evidence="the delivery check printed its pass line for this head"),
                                      security=dict(result="passed", evidence="the recorded security review of this head passed")))
        self.assertEqual((measured["delivery-check"]["result"], measured["security-review"]["result"]), ("passed", "passed"))
        self.assertEqual(measured["delivery-check"]["when"], "2026-01-01T00:00:00Z")
