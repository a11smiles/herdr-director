import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.review_repair import thread_pages


class RepairCommentInventoryTests(unittest.TestCase):
    def test_repair_sees_comments_from_every_page_in_provider_order(self):
        entries = [{"id": 12}, {"id": 8}, {"id": 23}]
        read = Mock(return_value=[entries[:2], entries[2:]])
        self.assertEqual(thread_pages("owner/project", "issues/413/comments", read), entries)
        read.assert_called_once_with([
            "api", "--paginate", "--slurp", "repos/owner/project/issues/413/comments?per_page=100"
        ])

    def test_repeated_comment_across_pages_refuses_an_inconsistent_inventory(self):
        with self.assertRaisesRegex(Refused, "duplicate comment"):
            thread_pages("owner/project", "pulls/440/comments", lambda _: [[{"id": 12}], [{"id": 12}]])

    def test_incomplete_page_response_cannot_authorize_repair(self):
        with self.assertRaisesRegex(Refused, "complete comment pages"):
            thread_pages("owner/project", "pulls/440/reviews", lambda _: [[{"id": 12}], None])
