"""The GitHub stub's answers that the full-pipeline end-to-end test needs, each against a recorded or documented shape (same helpers and
fixture as test_github_stub.py)."""
import json
import subprocess
import unittest

import test_github_stub as base
from tests import github_stub as stub


class PipelineStubTests(unittest.TestCase):
    setUp, call, get, recorded = (base.GitHubStubTests.setUp, base.GitHubStubTests.call, base.GitHubStubTests.get,
                                  base.GitHubStubTests.recorded)
    def test_the_graphql_rate_limit_answers_with_the_recorded_structure_and_a_full_budget(self):
        code, body, error = self.call("api", "graphql", "-f", "query={rateLimit{limit cost remaining resetAt used nodeCount}}")
        self.assertEqual(code, 0, error)
        base.same_structure(self, body, self.recorded("gq-rate-limit"))
        self.assertGreaterEqual(body["data"]["rateLimit"]["remaining"], 1000)       # the launch rules' floor
        # asked inside another query, as the launch rules do
        code, body, error = self.call("api", "graphql", "-f", "query={rateLimit{remaining} repository(owner:\"o\",name:\"r\"){name}}")
        self.assertEqual(code, 0, error)
        self.assertEqual(body["data"]["repository"]["name"], "r")

    def test_issue_view_answers_the_requested_fields_in_the_recorded_shape_and_refuses_an_unknown_issue(self):
        self.gh.issue(9, title="Nine", body="Body nine", kind="Task", labels=["debt"], status="Todo")
        every = "number,title,body,state,labels,url,author,createdAt,closed,assignees,id,updatedAt,stateReason"
        code, body, error = self.call("issue", "view", "9", "--repo", "o/r", "--json", every)
        self.assertEqual(code, 0, error)
        base.same_structure(self, body, self.recorded("cli-issue-view"))
        self.assertEqual((body["title"], body["body"], body["state"], body["closed"], body["number"]), ("Nine", "Body nine", "OPEN", False, 9))
        self.assertEqual([l["name"] for l in body["labels"]], ["debt"])
        code, body, error = self.call("issue", "view", "9", "--json", "title,body")             # no --repo: the checkout's own
        self.assertEqual((code, sorted(body)), (0, ["body", "title"]))
        code, body, error = self.call("issue", "view", "999", "--repo", "o/r", "--json", "title")
        self.assertEqual(code, 1)
        self.assertIn("Could not resolve to an issue or pull request with the number of 999", error)


if __name__ == "__main__":
    unittest.main()
