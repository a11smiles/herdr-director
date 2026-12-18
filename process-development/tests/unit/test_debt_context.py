import unittest
from unittest.mock import Mock

from kit.runtime.debt_filing import filing_context
from kit.runtime.dispatch import Refused


class DebtContextTests(unittest.TestCase):
    def test_backlog_filing_offers_only_registered_features_labels_and_open_milestones(self):
        source = dict(number=7, type={"name":"Task"}, title="Original task",
                      labels=[{"name":"tools"}], milestone={"title":"MVP1"})
        feature = dict(number=42, title="Process hardening", type={"name":"Feature"})
        filed = dict(number=50, title="Filed before", type={"name":"Requirement"}, labels=[{"name":"debt"}])
        plain = dict(number=51, title="Not debt", type={"name":"Requirement"}, labels=[{"name":"tools"}])
        read = Mock(side_effect=[source, [[source, filed], [feature, plain]], [[{"name":"tools"}], [{"name":"debt"}]],
                                 [[{"title":"MVP1"}], [{"title":"MVP3"}]]])
        result = filing_context({"slug":"org/glory"}, 7, read)
        self.assertEqual(result, dict(source=dict(number=7,title="Original task",labels=["tools"],milestone="MVP1"),
                                      features=[dict(number=42,title="Process hardening")],
                                      openDebt=[dict(number=50,title="Filed before")],
                                      labels=["debt","tools"],milestones=["MVP1","MVP3"]))
        for call in read.call_args_list[1:]:
            self.assertIn("--paginate", call.args[0])
        self.assertIn("state=open", read.call_args_list[-1].args[0][-1])

    def test_filing_refuses_a_different_source_issue_before_reading_the_backlog(self):
        for row in (dict(number=7,type={"name":"Bug"}), dict(number=8,type={"name":"Task"})):
            with self.subTest(row=row):
                read = Mock(return_value=row)
                with self.assertRaisesRegex(Refused, "must cite a Task"):
                    filing_context({"slug":"org/glory"}, 7, read)
                read.assert_called_once_with(["api","repos/org/glory/issues/7"])
