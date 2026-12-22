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


if __name__ == "__main__":
    unittest.main()
