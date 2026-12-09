import unittest
from unittest.mock import Mock, call

from kit.runtime.dispatch import Refused
from kit.runtime.task_links import attach


class NativeChildAttachmentTests(unittest.TestCase):
    def test_parent_receives_the_hosted_task_id_not_its_issue_number(self):
        read = Mock(side_effect=[{"number":13,"id":7024,"type":{"name":"Task"}}, {}])
        attach({"slug":"org/project"},90,13,read=read)
        self.assertEqual(read.call_args_list,[
            call(["api","repos/org/project/issues/13"]),
            call(["api","--method","POST","repos/org/project/issues/90/sub_issues",
                  "-F","sub_issue_id=7024","-F","replace_parent=true"])])

    def test_wrong_issue_or_non_task_never_writes_a_parent_relationship(self):
        for number, kind in ((19,"Task"),(13,"Bug"),(13,"Requirement")):
            read = Mock(return_value={"number":number,"id":7024,"type":{"name":kind}})
            with self.subTest(number=number,kind=kind), self.assertRaises(Refused):
                attach({"slug":"org/project"},90,13,read=read)
            read.assert_called_once_with(["api","repos/org/project/issues/13"])
