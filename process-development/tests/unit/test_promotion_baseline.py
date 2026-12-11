import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from kit.runtime import promotion_baseline as pb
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

    def test_an_unconfigured_project_or_evidence_that_disagrees_with_the_record_stops_the_comparison(self):
        fail = self.matrix(self.train["head"], "FAIL")
        with self.assertRaisesRegex(Refused, "train evidence and recorded matrix rows disagree"):
            self.compare(dict(fail, rows={"unit": "PASS"}), Mock())
        project = dict(repository=dict(slug="example/project", defaultBranch="main"))
        with patch("kit.runtime.promotion_baseline.subprocess.check_output", return_value=json.dumps(project).encode()):
            off = self.compare(fail, Mock())
        self.assertEqual((off["verdict"], off["rows"]), ("blocked", []))
        self.assertIn("baselineCompare", off["reason"])

    def test_a_receipt_for_another_revision_image_or_project_cannot_be_compared(self):
        measured = self.matrix(self.train["head"], "FAIL")
        pb.require_measured_train(measured, self.train, "fixed-image")
        for name, change in (("image", dict(image="other-image")), ("head", dict(head="f" * 40)),
                             ("base", dict(base="f" * 40)), ("pr", dict(pr=18))):
            with self.subTest(name), self.assertRaisesRegex(Refused, "measured train at this base and head"):
                pb.require_measured_train(dict(measured, **change), self.train, "fixed-image")
        config = dict(slug="example/project", branch="main")
        pb.require_project(config, self.binding)
        for name, change in (("slug", dict(slug="another/project")), ("branch", dict(branch="trunk"))):
            with self.subTest(name), self.assertRaisesRegex(Refused, "belongs to another project"):
                pb.require_project(dict(config, **change), self.binding)

    def replay(self, rows, measure, name="base"):
        parser = pb.baseline_parser()
        config = parser["configure"](json.loads(pb.subprocess.check_output()))
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        context = (self.binding, ".", self.train, "fixed-image", self.storage)
        return pb.replay_on_default(parser, config, root, context, rows, measure)

    def test_default_replay_refuses_measurements_for_other_rows_or_unrecorded_evidence(self):
        rows = [dict(id="unit", verdict="COMPARE", tests={"Queue.drains"})]
        ok = self.matrix(self.train["base"], "FAIL")
        for text, measured in (("different rows or source", dict(ok, image="other-image")),
                               ("different rows or source", dict(ok, rows={"other": "FAIL"})),
                               ("different rows or source", dict(ok, pr=18)),
                               ("default branch evidence and recorded matrix rows disagree", dict(ok, rows={"unit": "PASS"}))):
            with self.subTest(text=text, measured=measured["rows"]), self.assertRaisesRegex(Refused, text):
                self.replay(rows, Mock(return_value=measured))

    def test_default_replay_settles_compared_rows_against_the_default_branch_or_skips_the_measurement(self):
        measure = Mock()
        untouched = [dict(id="unit", verdict="TRAIN-ONLY", tests=["Queue.drains"])]
        self.assertIsNone(self.replay(untouched, measure))
        measure.assert_not_called()
        rows = [dict(id="unit", verdict="COMPARE", tests={"Queue.drains"})]
        reference = self.replay(rows, Mock(return_value=self.matrix(self.train["base"], "FAIL")))
        self.assertTrue((self.storage / reference).is_file())
        self.assertEqual((rows[0]["verdict"], set(rows[0]["tests"])), ("BASELINE", {"Queue.drains"}))
        rows = [dict(id="unit", verdict="COMPARE", tests={"Queue.drains"})]
        self.replay(rows, Mock(return_value=self.matrix(self.train["base"], "PASS")))
        self.assertEqual(rows[0]["verdict"], "TRAIN-ONLY")

    def test_the_comparison_verdict_asks_for_bugs_before_blocking_and_passes_only_without_failures(self):
        config = dict(bug_label="bug")
        for verdicts, expected, failures in ((["BASELINE", "TRAIN-ONLY"], "verify-bugs", True),
                                             (["BASELINE", "EXEMPT"], "verify-bugs", False),
                                             (["NEW", "EXEMPT"], "blocked", True), (["EXEMPT"], "passed", False), ([], "passed", False)):
            with self.subTest(verdicts=verdicts):
                rows = [dict(verdict=v) for v in verdicts]
                result = pb.summarize_comparison(config, rows, 3, "ref")
                self.assertEqual((result["verdict"], result["trainFailures"], result["rows"], result["defaultEvidence"],
                                  result["bugLabel"], result["passed"]), (expected, failures, rows, "ref", "bug", 3))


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
