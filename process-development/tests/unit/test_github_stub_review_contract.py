"""The GitHub stub answers a pull request's file list, a new review comment, a thread's comment fields and a closed pull
request with the recorded shapes (fixtures/github/rest-pull-files.json, rest-pull-review-comments.json) and GitHub's
documented refusals (https://docs.github.com/en/rest/pulls/comments#create-a-review-comment-for-a-pull-request)."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests import github_stub

PATCH = "@@ -1,3 +1,4 @@\n one\n+two\n three\n four"
HUNK = "@@ -1,3 +1,4 @@\n one\n+two"


def shape(value):
    """The key structure of an answer: dict keys, and the structure of a list's first element."""
    if isinstance(value, dict):
        return {key: shape(item) for key, item in value.items()}
    if isinstance(value, list):
        return [shape(value[0])] if value else []
    return None


def recorded(name):
    return github_stub.fixture(name)


class ReviewContract(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="stub-")
        self.addCleanup(self._tmp.cleanup)
        self.gh = github_stub.GitHub(self._tmp.name)
        self.gh.branch("m1")
        self.head = self.gh.commit("m1", "change", files=[
            dict(filename="a.ts", status="modified", additions=1, deletions=0, changes=1, patch=PATCH),
            dict(filename="big.bin", status="added", additions=0, deletions=0, changes=0)])
        self.pr = self.gh.pull("m1", title="member")

    def call(self, *argv):
        done = subprocess.run(["gh", "api", *argv], capture_output=True, text=True, env=dict(self.gh.env(), PATH=self.gh.env()["PATH"]))
        return done.returncode, (json.loads(done.stdout) if done.stdout.strip() else None)

    def comment(self, **fields):
        flags = []
        for key, value in dict(dict(body="Handle the empty token.", commit_id=self.head, path="a.ts", line=2, side="RIGHT"), **fields).items():
            flags += ["-F" if isinstance(value, int) else "-f", f"{key}={value}"]
        return self.call("--method", "POST", f"repos/o/r/pulls/{self.pr}/comments", *flags)

    def graph(self, text):
        return self.call("graphql", "-f", "query=" + text)[1]

    def test_the_file_list_has_the_recorded_shape_and_omits_the_patch_of_a_file_too_large_to_show(self):
        code, files = self.call(f"repos/o/r/pulls/{self.pr}/files?per_page=100")
        self.assertEqual(code, 0)
        self.assertEqual(shape(files), shape(recorded("rest-pull-files")))
        self.assertEqual([(row["filename"], row.get("patch")) for row in files], [("a.ts", PATCH), ("big.bin", None)])
        self.assertNotIn("patch", files[1])
        code, pages = self.call("--paginate", "--slurp", f"repos/o/r/pulls/{self.pr}/files?per_page=100")
        self.assertEqual((code, [[row["filename"] for row in page] for page in pages]), (0, [["a.ts", "big.bin"]]))

    def test_a_new_review_comment_is_a_thread_with_the_recorded_shape_that_the_graph_shows_with_its_ids(self):
        code, made = self.comment()
        self.assertEqual(code, 0)
        self.assertEqual(shape(made), shape(recorded("rest-pull-review-comments")[0]))
        self.assertEqual((made["path"], made["line"], made["side"], made["subject_type"], made["commit_id"], made["body"]),
                         ("a.ts", 2, "RIGHT", "line", self.head, "Handle the empty token."))
        self.assertEqual(made["diff_hunk"], HUNK)
        nodes = self.graph("""{repository(owner:"o",name:"r"){pullRequest(number:%d){reviewThreads(first:10){nodes{id isResolved path line
            first:comments(first:1){nodes{fullDatabaseId url body diffHunk author{login}}}}}}}}""" % self.pr)
        node, = nodes["data"]["repository"]["pullRequest"]["reviewThreads"]["nodes"]
        first, = node["first"]["nodes"]
        self.assertEqual((node["path"], node["line"], node["isResolved"], first["body"], first["diffHunk"], first["author"]["login"]),
                         ("a.ts", 2, False, "Handle the empty token.", HUNK, "bot"))
        self.assertEqual(first["fullDatabaseId"], str(made["id"]))
        self.assertTrue(first["url"].endswith("/pull/%d#discussion_r%d" % (self.pr, made["id"])))

    def test_a_file_comment_needs_only_the_file_and_a_line_outside_the_diff_is_refused_as_github_refuses_it(self):
        code, made = self.call("--method", "POST", f"repos/o/r/pulls/{self.pr}/comments", "-f", "body=whole file",
                               "-f", "commit_id=" + self.head, "-f", "path=a.ts", "-f", "subject_type=file")
        self.assertEqual((code, made["subject_type"], made["path"]), (0, "file", "a.ts"))
        code, refused = self.comment(line=40)
        self.assertEqual(code, 1)
        self.assertEqual((refused["message"], refused["errors"][0]["code"], refused["errors"][0]["field"]),
                         ("Validation Failed", "custom", "pull_request_review_thread.line"))
        code, refused = self.comment(path="elsewhere.ts")
        self.assertEqual((code, refused["errors"][0]["field"]), (1, "pull_request_review_thread.path"))
        code, refused = self.call("--method", "POST", f"repos/o/r/pulls/{self.pr}/comments", "-f", "body=x", "-f", "commit_id=" + self.head,
                                  "-f", "path=elsewhere.ts", "-f", "subject_type=file")
        self.assertEqual((code, refused["errors"][0]["field"]), (1, "pull_request_review_thread.path"))
        self.assertEqual(len(self.gh.model()["threads"][str(self.pr)]), 1)

    def test_a_general_comment_on_a_pull_request_is_an_issue_comment_the_graph_lists(self):
        code, made = self.call("--method", "POST", f"repos/o/r/issues/{self.pr}/comments", "-f", "body=About b.ts line 3")
        self.assertEqual(code, 0)
        self.assertEqual(shape(made), shape(github_stub.fixture("rest-issue-comments")[0]))
        code, rows = self.call(f"repos/o/r/issues/{self.pr}/comments")
        self.assertEqual([row["body"] for row in rows], ["About b.ts line 3"])

    def test_a_pull_request_closed_without_merging_reads_closed_and_not_merged_and_a_merged_one_reads_merged(self):
        _, open_pull = self.call(f"repos/o/r/pulls/{self.pr}")
        self.gh.close_pull(self.pr)
        _, closed = self.call(f"repos/o/r/pulls/{self.pr}")
        self.assertEqual((open_pull["state"], closed["state"], closed["merged"], closed["merged_at"]), ("open", "closed", False, None))
        other = self.gh.pull("m1", title="merged one", number=2000)
        self.gh.close_pull(other, merged=True)
        _, merged = self.call(f"repos/o/r/pulls/{other}")
        self.assertEqual((merged["state"], merged["merged"], bool(merged["merged_at"])), ("closed", True, True))
        states = self.graph("""{repository(owner:"o",name:"r"){a:pullRequest(number:%d){state} b:pullRequest(number:%d){state}}}""" % (self.pr, other))
        self.assertEqual(states["data"]["repository"], {"a": {"state": "CLOSED"}, "b": {"state": "MERGED"}})

    def test_a_fault_can_name_one_mutation_so_a_reply_succeeds_while_the_resolve_of_the_same_thread_fails(self):
        thread = self.gh.thread(self.pr, path="a.ts", line=2)
        reply = "mutation($id:ID!,$body:String!){addPullRequestReviewThreadReply(input:{pullRequestReviewThreadId:$id,body:$body}){comment{id}}}"
        resolve = "mutation($id:ID!){resolveReviewThread(input:{threadId:$id}){thread{id isResolved}}}"
        self.gh.fault(r"MUTATION resolveReviewThread", status=502)
        say = lambda text, *more: self.call("graphql", "-f", "query=" + text, "-f", "id=" + thread, *more)
        self.assertEqual(say(reply, "-f", "body=carried")[0], 0)
        self.assertEqual(say(resolve)[0], 1)
        self.assertFalse(self.gh.model()["threads"][str(self.pr)][0]["isResolved"])
        self.assertEqual(say(resolve)[0], 0)
        self.assertTrue(self.gh.model()["threads"][str(self.pr)][0]["isResolved"])


if __name__ == "__main__":
    unittest.main()
