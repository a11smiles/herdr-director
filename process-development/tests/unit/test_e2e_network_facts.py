"""End to end: action pins and the latest release of each action (runtime/network_facts.py attach), against the GitHub
stub: `releases/latest`, a tag resolved to its commit (annotated tags included), a repository with no release, rate limits."""
import os
import unittest
from pathlib import Path

from kit.runtime import network_facts
from tests.e2e_project import E2E, git

PLAN = "Pin `actions/checkout@v4` and `actions/setup-node@v4.1.0` and `acme/ghost@v1`; the workflow also uses `actions/cache`.\n"
WORKFLOW = "jobs:\n  a:\n    steps:\n      - uses: actions/cache@v4\n      - uses: acme/ghost\n"


class ActionPins(E2E):
    def setUp(self):
        super().setUp()
        network_facts._memo.clear()
        network_facts._latest.clear()
        self.addCleanup(network_facts._memo.clear)
        self.addCleanup(network_facts._latest.clear)
        self.checkout_sha, self.node_sha, self.cache_sha = "1" * 40, "2" * 40, "3" * 40
        self.gh.release("v4.2.2", self.checkout_sha, repo="actions/checkout")
        self.gh.tag("v4", self.checkout_sha, repo="actions/checkout")
        self.gh.tag("v4.1.0", self.node_sha, annotated=True, repo="actions/setup-node")      # a tag object that points at the commit
        self.gh.release("v4.0.2", self.cache_sha, repo="actions/cache")
        self.gh.tag("v4", self.cache_sha, repo="actions/cache")
        workflows = self.root / ".github/workflows"
        workflows.mkdir(parents=True)
        (workflows / "ci.yml").write_text(WORKFLOW)
        self.grant = self.tmp / "grant"
        self.grant.mkdir()

    def attach(self, **limits):
        rows = network_facts.attach(self.grant, PLAN, self.root, pause=0, sleep=lambda seconds: None, **limits)
        return rows, (self.grant / "network/actions.md").read_text()

    def test_each_tag_is_pinned_to_its_commit_the_annotated_one_peeled_and_the_missing_one_said(self):
        rows, text = self.attach()
        self.assertIn("actions/checkout@v4 -> " + self.checkout_sha, text)
        self.assertIn("actions/setup-node@v4.1.0 -> " + self.node_sha, text)           # not the tag object's own sha
        self.assertIn("acme/ghost@v1: unresolved: GitHub did not resolve it", text)
        object_sha = self.gh.model()["others"]["actions/setup-node"]["tags"]["v4.1.0"]["sha"]
        self.assertNotEqual(object_sha, self.node_sha)
        self.assertNotIn(object_sha, text)
        # the latest release of an action a workflow uses is listed so that a new pin has a tag to take
        self.assertIn(network_facts.HEADING, text)
        self.assertIn("actions/cache@v4.0.2 -> " + self.cache_sha, text)
        self.assertEqual(self.writes(), [])
        answers = {row["path"]: row["status"] for row in self.gh.log()}
        self.assertEqual(answers["repos/actions/cache/releases/latest"], 200)
        self.assertEqual(answers["repos/acme/ghost/releases/latest"], 404)         # no release: said, never a stop
        self.assertEqual((self.grant / "network/actions.md").stat().st_mode & 0o777, 0o444)

    def test_one_rate_limited_answer_is_retried_and_a_lasting_one_leaves_the_pin_unresolved_without_stopping_the_dispatch(self):
        self.gh.fault(r"GET repos/actions/checkout/commits/v4", status=403,
                      body={"message": "You have exceeded a secondary rate limit. Please wait a few minutes before you try again.",
                            "documentation_url": "https://docs.github.com/rest", "status": "403"}, times=1)
        rows, text = self.attach()
        self.assertIn("actions/checkout@v4 -> " + self.checkout_sha, text)
        network_facts._memo.clear()
        network_facts._latest.clear()
        self.gh.fault(r"GET repos/actions/checkout/commits/v4", status=403,
                      body={"message": "API rate limit exceeded for user ID 1.", "documentation_url": "https://docs.github.com/rest",
                            "status": "403"}, times=10)
        (self.grant / "network/actions.md").chmod(0o644)
        rows, text = self.attach()
        self.assertIn("actions/checkout@v4: unresolved: GitHub did not resolve it", text)
        self.assertIn("actions/setup-node@v4.1.0 -> " + self.node_sha, text)


if __name__ == "__main__":
    unittest.main()
