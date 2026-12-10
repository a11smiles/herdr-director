import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.promotion_baseline import baseline_bugs, compare_baseline


class TrainComparisonTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.storage = Path(folder.name) / "evidence"
        self.train = dict(pr=17, base="b"*40, head="a"*40)
        self.binding = dict(slug="example/project", branch="main")
        row = dict(id="unit", failures=dict(parser="junit", path="reports/unit.xml"))
        project = dict(repository=dict(slug=self.binding["slug"], defaultBranch="main"), matrix=[row],
                       baselineCompare=dict(qaMatrix="tools/matrix", bugLabel="bug"), labels=dict(type=["bug"]))
        config = patch("kit.runtime.promotion_baseline.subprocess.check_output", return_value=json.dumps(project).encode())
        config.start()
        self.addCleanup(config.stop)

    def matrix(self, head, outcome):
        document = f"PR 17 at head {head}.\n\n## unit\n- Result: {outcome}\n".encode()
        files = {"evidence.md": save_bytes(self.storage, document)}
        if outcome == "FAIL":
            files["reports/unit.xml"] = save_bytes(self.storage, b'<testsuite><testcase classname="Queue" name="drains"><failure/></testcase></testsuite>')
        return dict(self.train, head=head, image="fixed-image", rows={"unit":outcome}, files=files)

    def compare(self, train_matrix, measure):
        receipt = dict(evidence=save_bytes(self.storage, json.dumps(train_matrix).encode()))
        return compare_baseline(self.binding, ".", self.train, "fixed-image", receipt, self.storage, measure=measure)

    def test_green_train_rows_need_no_default_branch_replay(self):
        measure = Mock()
        result = self.compare(self.matrix(self.train["head"], "PASS"), measure)
        self.assertEqual((result["verdict"], result["passed"], result["rows"]), ("passed", 1, []))
        measure.assert_not_called()

    def test_failure_unique_to_train_blocks_promotion(self):
        measure = Mock(return_value=self.matrix(self.train["base"], "PASS"))
        result = self.compare(self.matrix(self.train["head"], "FAIL"), measure)
        self.assertEqual((result["verdict"], result["trainFailures"], result["rows"][0]["verdict"]), ("blocked", True, "TRAIN-ONLY"))
        self.assertTrue(measure.call_args.kwargs["baseline"])

    def test_same_test_failure_on_default_requires_a_verified_bug(self):
        measure = Mock(return_value=self.matrix(self.train["base"], "FAIL"))
        result = self.compare(self.matrix(self.train["head"], "FAIL"), measure)
        self.assertEqual((result["verdict"], result["trainFailures"], result["rows"][0]["verdict"]), ("verify-bugs", False, "BASELINE"))
        self.assertTrue((self.storage / result["defaultEvidence"]).is_file())

    def test_unmeasured_misconfigured_or_inconsistent_evidence_cannot_be_compared(self):
        fail = self.matrix(self.train["head"], "FAIL")
        ok = self.matrix(self.train["base"], "PASS")
        def refused(text, train_matrix=fail, measure=None, **binding):
            self.binding, original = dict(self.binding, **binding), self.binding
            try:
                with self.assertRaisesRegex(Refused, text):
                    self.compare(train_matrix, measure or Mock(return_value=ok))
            finally:
                self.binding = original
        refused("measured train at this base and head", dict(fail, image="other-image"))
        refused("belongs to another project", slug="another/project")
        refused("train evidence and recorded matrix rows disagree", dict(fail, rows={"unit": "PASS"}))
        refused("different rows or source", measure=Mock(return_value=dict(ok, image="other-image")))
        refused("different rows or source", measure=Mock(return_value=dict(ok, rows={"other": "PASS"})))
        refused("default branch evidence and recorded matrix rows disagree",
                measure=Mock(return_value=dict(ok, rows={"unit": "FAIL"})))
        project = dict(repository=dict(slug="example/project", defaultBranch="main"))
        with patch("kit.runtime.promotion_baseline.subprocess.check_output", return_value=json.dumps(project).encode()):
            off = self.compare(fail, Mock())
        self.assertEqual((off["verdict"], off["rows"]), ("blocked", []))
        self.assertIn("baselineCompare", off["reason"])


class PromotionBaselineTests(unittest.TestCase):
    def test_every_distinct_failing_test_requires_an_open_matching_bug(self):
        names = ["ui.A.test_one","ui.B.test_two"]
        report = dict(verdict="verify-bugs",bugLabel="bug",rows=[dict(verdict="BASELINE",tests=names+names)])
        data = dict(rateLimit=dict(remaining=40),t0=dict(nodes=[dict(number=9,title=names[0]),
                    dict(number=2,body=names[0])]),t1=dict(nodes=[dict(number=5,title="unrelated")]))
        read = Mock(return_value={"data":data})
        def resolve():
            return baseline_bugs({"slug":"example/project"},report,read)
        self.assertEqual(resolve(),dict(verified=False,bugs={names[0]:2,names[1]:None}))
        self.assertIn("repo:example/project is:issue is:open",read.call_args.args[0][-1])
        data["t1"]["nodes"][0]["body"] = names[1]
        self.assertTrue(resolve()["verified"])
        read.return_value["errors"] = [{"message":"partial"}]
        with self.assertRaises(Refused):
            resolve()
        read.return_value.pop("errors")
        for unnamed in (dict(report,rows=[dict(verdict="NEW",tests=names)]),dict(report,verdict="passed")):
            with self.subTest(report=unnamed["verdict"]),self.assertRaisesRegex(Refused,"expected named default-branch failures"):
                baseline_bugs({"slug":"example/project"},unnamed,read)
