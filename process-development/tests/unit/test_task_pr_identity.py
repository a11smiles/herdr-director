import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.task_publication import branch_pull, confirm_issue_target


class TaskPullIdentityTests(unittest.TestCase):
    binding = {"slug":"org/project", "branch":"main"}

    def pull(self):
        return {"number":44, "head":{"ref":"issue-7","sha":"a"*40,"repo":{"full_name":"org/project"}},
                "base":{"ref":"main","repo":{"full_name":"org/project"}}, "state":"open",
                "merged_at":None, "body":"Closes #7"}

    def test_resuming_publication_finds_the_existing_pr_for_the_registered_branch(self):
        row = self.pull()
        read = Mock(return_value=[row])
        result = branch_pull(self.binding,"issue-7",read=read)
        self.assertEqual(result, {"pr":44,"head":"a"*40,"body":"Closes #7","state":"open","merged":False})
        self.assertIn("state=all",read.call_args.args[0])
        self.assertIn("head=org:issue-7",read.call_args.args[0])

    def test_a_branch_on_another_fork_cannot_be_used_to_update_the_project_pr(self):
        row = self.pull()
        row["head"]["repo"]["full_name"] = "fork/project"
        with self.assertRaisesRegex(Refused, "different PR"):
            branch_pull(self.binding,"issue-7",read=Mock(return_value=[row]))

    def test_ambiguous_history_refuses_publication_before_selecting_a_pr(self):
        with self.assertRaisesRegex(Refused, "multiple PRs"):
            branch_pull(self.binding,"issue-7",read=Mock(return_value=[self.pull(),self.pull()]))

    def test_only_the_expected_closing_task_link_can_be_reused(self):
        task = {"number":7,"issueType":{"name":"Task"},
                "closedByPullRequestsReferences":{"totalCount":1,"nodes":[{"number":44}]}}
        read = Mock(return_value={"data":{"repository":{"nameWithOwner":"org/project","issue":task}}})
        confirm_issue_target(self.binding,7,{"pr":44},read=read)
        with self.assertRaisesRegex(Refused,"another closing PR"):
            confirm_issue_target(self.binding,7,{"pr":45},read=read)
        with self.assertRaisesRegex(Refused,"another closing PR"):
            confirm_issue_target(self.binding,7,None,read=read)
