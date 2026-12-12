import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.promotion_baseline import baseline_bugs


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
