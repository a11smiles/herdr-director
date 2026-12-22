"""The section "Measured by the process at this head" of the delivery reviewer's packet: only what was really measured."""
import unittest

from kit.runtime.measured_facts import NOT_MEASURED, SECTION, section

HEAD = "a" * 40
OTHER = "b" * 40
GATES = ("hosted-checks","mergeable","review-threads","security-review","metadata-validation","delivery-check")


def recorded(head=HEAD,**more):
    gates = [dict(name=name,result="passed",at=1767225600,evidence=f"evidence of {name}") for name in GATES]
    return dict(completionCheck=dict(next="complete",pr=77,head=head,measured=dict(head=head,gates=gates)),**more)


class MeasuredSectionTests(unittest.TestCase):
    def test_every_gate_measured_for_the_head_is_listed_with_its_result_time_and_evidence(self):
        found = section(recorded(),HEAD)
        self.assertEqual(found["head"],HEAD)
        rows = {row["name"]:row for row in found["gates"]}
        for name in GATES:
            self.assertEqual((rows[name]["result"],rows[name]["when"],rows[name]["evidence"]),
                             ("passed","2026-01-01T00:00:00Z",f"evidence of {name}"))

    def test_a_gate_recorded_for_another_head_is_not_measured(self):
        found = section(recorded(head=OTHER),HEAD)
        self.assertTrue(found["gates"])
        self.assertEqual({row["result"] for row in found["gates"]},{NOT_MEASURED})
        self.assertTrue(all("evidence" not in row for row in found["gates"]))

    def test_nothing_is_invented_when_the_completion_record_is_absent_or_has_no_measurements(self):
        for holder in ({},dict(completionCheck=None),dict(completionCheck=dict(next="complete",head=HEAD)),
                       dict(completionCheck=dict(next="await-task-checks",head=HEAD,measured=recorded()["completionCheck"]["measured"]))):
            with self.subTest(holder=holder):
                found = section(holder,HEAD)
                self.assertEqual({row["result"] for row in found["gates"]},{NOT_MEASURED})
                self.assertTrue({row["name"] for row in found["gates"]} >= set(GATES))
        self.assertTrue(SECTION.startswith("Measured by the process"))
