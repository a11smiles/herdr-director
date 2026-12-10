import unittest
from unittest.mock import Mock

from kit.runtime.assembly_publish import read_draft
from kit.runtime.dispatch import Refused


class HostedTrainDraftTests(unittest.TestCase):
    def setUp(self):
        self.binding = dict(slug="org/project", branch="main")
        self.head = "a"*40
        self.pull = dict(number=8, state="open", draft=True,
                         head=dict(ref="train/slot", sha=self.head, repo=dict(full_name="Org/Project")),
                         base=dict(ref="main", repo=dict(full_name="org/project")))
        self.read = Mock(return_value=self.pull)

    def read_train(self, **options):
        return read_draft(self.binding, 8, "train/slot", self.head, self.read, **options)

    def test_publication_reads_only_its_draft_and_promotion_can_read_the_open_train(self):
        self.assertEqual(self.read_train(), self.pull)
        self.read.assert_called_once_with(["api","repos/org/project/pulls/8"])
        self.pull["draft"] = False
        with self.assertRaises(Refused):
            self.read_train()
        self.assertEqual(self.read_train(require_draft=False), self.pull)

    def test_head_without_a_current_repository_cannot_confirm_train_publication(self):
        self.pull["head"]["repo"] = None
        with self.assertRaisesRegex(Refused, "published train"):
            self.read_train()

    def test_changed_head_or_base_invalidates_the_metadata_target(self):
        self.pull["head"]["sha"] = "b"*40
        with self.assertRaises(Refused):
            self.read_train()
        self.pull["head"]["sha"] = self.head
        self.pull["base"]["ref"] = "other"
        with self.assertRaises(Refused):
            self.read_train()
