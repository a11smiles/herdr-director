import unittest

from kit.runtime.assembly_publish import build_record
from kit.runtime.dispatch import Refused


class TrainBuildRecordTests(unittest.TestCase):
    def setUp(self):
        self.record = dict(included=[{"pr":17}], base="a"*40, head="b"*40, runs=[{"run":"earlier"}])
        self.assembly = dict(record=self.record, run="current")
        check = dict(command=["make", "verify all"], exit=0, seconds=7, log="c"*64)
        self.build = dict(base=self.record["base"], head=self.record["head"], passed=True, checks=[check])

    def test_success_appends_reproducible_build_evidence_to_the_original_history(self):
        result = build_record(self.assembly, self.build, "now")
        self.assertEqual(result["runs"], [
            {"run":"earlier"},
            dict(run="current", at="now", kind="build", head=self.record["head"], result="PASS",
                 commands=[dict(cmd="make 'verify all'", exit=0, seconds=7, log="c"*64)])])
        self.assertEqual(self.record["runs"], [{"run":"earlier"}])

    def test_stale_build_cannot_publish_the_current_assembly(self):
        for field in ("base", "head"):
            with self.subTest(field=field), self.assertRaisesRegex(Refused, "assembled train"):
                build_record(self.assembly, dict(self.build, **{field:"d"*40}), "now")

    def test_draft_requires_an_included_pr_and_measured_passing_checks(self):
        failed = dict(self.build["checks"][0], exit=1)
        for members, checks, passed in (([], self.build["checks"], True), ([17], [], True),
                                        ([17], [failed], True), ([17], self.build["checks"], False)):
            assembly = dict(self.assembly, record=dict(self.record, included=members))
            with self.subTest(members=members, checks=checks, passed=passed), self.assertRaisesRegex(Refused, "green checks"):
                build_record(assembly, dict(self.build, checks=checks, passed=passed), "now")
