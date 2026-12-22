"""The GitHub stub's review thread names the pull request it is on (the `pullRequest` field of a PullRequestReviewThread in
GitHub's GraphQL schema: number, headRefOid, state), and a general comment of a pull request can be edited
(https://docs.github.com/en/rest/issues/comments#update-an-issue-comment). The answered-comment resolver's own read of a
thread runs against it."""
import json
import subprocess
import unittest

from kit.runtime import security_threads
from kit.runtime.config import project_binding
from tests.e2e_project import E2E, FILE

TAIL = security_threads.TAIL


class ThreadPull(E2E):
    def setUp(self):
        super().setUp()
        self.gh.branch("m1")
        self.head = self.gh.commit("m1", "member", files=[FILE])
        self.pr = self.gh.pull("m1", title="member", number=456)
        self.thread = self.gh.thread(self.pr, path="a.txt", line=1, author="rev", body="Handle it.")

    def call(self, *argv):
        done = subprocess.run(["gh", "api", *argv], capture_output=True, text=True, env=self.gh.env())
        return done.returncode, (json.loads(done.stdout) if done.stdout.strip() else None)

    def node(self):
        code, reply = self.call("graphql", "-f", "query=" + TAIL, "-f", "id=" + self.thread)
        self.assertEqual(code, 0)
        return reply["data"]["node"]

    def test_a_review_thread_names_its_pull_request_with_the_number_head_and_state_the_graph_gives_the_pull_request(self):
        self.assertEqual(self.node()["pullRequest"], {"number": 456, "headRefOid": self.head, "state": "OPEN"})
        self.gh.close_pull(self.pr)
        self.assertEqual(self.node()["pullRequest"]["state"], "CLOSED")

    def test_an_issue_comment_is_edited_in_place_and_an_unknown_one_is_not_found(self):
        _, made = self.call("--method", "POST", f"repos/o/r/issues/{self.pr}/comments", "-f", "body=first")
        code, edited = self.call("--method", "PATCH", f"repos/o/r/issues/comments/{made['id']}", "-f", "body=second")
        self.assertEqual((code, edited["id"], edited["body"]), (0, made["id"], "second"))
        _, rows = self.call(f"repos/o/r/issues/{self.pr}/comments")
        self.assertEqual([row["body"] for row in rows], ["second"])
        self.assertEqual(self.call("--method", "PATCH", "repos/o/r/issues/comments/99999", "-f", "body=x")[0], 1)

    def test_the_resolver_reads_a_real_thread_of_the_pull_request_replies_with_the_reason_and_resolves_it(self):
        binding = project_binding(self.root)
        row = dict(thread=self.thread, path="a.txt", line=1)
        done = security_threads.resolve_answered(binding, self.pr, self.head, [row], {1: "not an issue - generated"}, lambda: None)
        self.assertEqual(done, [self.thread])
        model, = self.gh.model()["threads"][str(self.pr)]
        self.assertEqual((model["isResolved"], [c["body"] for c in model["comments"]][1:]),
                         (True, [security_threads.ANSWERED % (self.head, "not an issue - generated")]))


if __name__ == "__main__":
    unittest.main()
