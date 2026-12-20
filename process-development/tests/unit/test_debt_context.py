import unittest
from unittest.mock import Mock

from kit.runtime.debt_filing import filing_context, reporting_task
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

    def test_a_report_on_a_question_is_filed_under_the_task_that_raised_it_and_uncited_when_none_is_known(self):
        question = dict(number=7, type={"name":"Question"}, title="Sweep")
        task = dict(number=8, type={"name":"Task"}, title="Raising task", labels=[], milestone={"title":"MVP1"})
        rest = [[[]], [[]], [[]]]
        result = filing_context({"slug":"org/glory"}, 7, Mock(side_effect=[question, task, *rest]), reporter=8)
        self.assertEqual(result["source"], dict(number=8,title="Raising task",labels=[],milestone="MVP1",reportedOn=7))
        result = filing_context({"slug":"org/glory"}, 7, Mock(side_effect=[question, *rest]))
        self.assertEqual(result["source"], dict(number=7,title="unknown",labels=[],milestone=None,unknown=True))
        self.assertIsNone(reporting_task(dict(productQuestions={"a":dict(number=7,issue=8),"b":dict(number=9,issue=3)}), 4))
        self.assertEqual(reporting_task(dict(productQuestions={"a":dict(number=7,issue=8)}), 7), 8)
