import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.task_links import attach


class NativeTaskAttachmentTests(unittest.TestCase):
    def test_attach_uses_the_hosted_task_id_in_the_registered_project(self):
        read = Mock(side_effect=[dict(number=12, id=700, type=dict(name="Task")), {}])
        attach(dict(slug="sample/project"), 11, 12, read)
        self.assertEqual(read.call_args.args[0], ["api","--method","POST",
                         "repos/sample/project/issues/11/sub_issues","-F","sub_issue_id=700","-F","replace_parent=true"])

    def test_bug_cannot_be_attached_as_a_task(self):
        read = Mock(return_value=dict(number=12, id=700, type=dict(name="Bug")))
        with self.assertRaises(Refused):
            attach(dict(slug="sample/project"), 11, 12, read)
        read.assert_called_once()
