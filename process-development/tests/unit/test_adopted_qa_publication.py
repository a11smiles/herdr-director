import unittest
from unittest.mock import patch

from kit.runtime.pull_review import ReviewTargetChanged
from kit.runtime.reviewer_launch import publish_existing_qa


class AdoptedQAPublicationTests(unittest.TestCase):
    def setUp(self):
        self.cfg = {"worktree": "/checkout"}
        self.action = dict(issue=413, existingPr=440, inputHead="a"*40, criteria=["Show team IDs"])
        self.binding = {"slug": "owner/project"}
        for name in ("project_binding", "task_evidence"):
            target = patch("kit.runtime.reviewer_launch." + name)
            setattr(self, name, target.start())
            self.addCleanup(target.stop)
        self.project_binding.return_value = self.binding

    @patch("kit.runtime.task_completion.write_qa")
    def test_repaired_pr_cannot_receive_qa_signed_for_its_previous_commit(self, publish):
        self.task_evidence.side_effect = ReviewTargetChanged("PR head changed")
        publish_existing_qa(self.cfg, self.action)
        self.task_evidence.assert_called_once_with(self.binding, 413, 440, "a"*40)
        publish.assert_not_called()

    @patch("kit.runtime.task_completion.write_qa")
    def test_changed_acceptance_criterion_cannot_inherit_a_previous_approval(self, publish):
        self.task_evidence.return_value = {"criteria": [{"text": "Show verified team IDs"}]}
        publish_existing_qa(self.cfg, self.action)
        publish.assert_not_called()
