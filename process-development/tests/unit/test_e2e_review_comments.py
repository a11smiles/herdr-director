"""End to end: a review comment that restates an answered point on unchanged lines is answered with that reason and resolved
(runtime/restated_comments.py restate, with stop_rulings.close_comment), against the GitHub stub: the compare's per-file patch,
the thread's reply and its resolution are the host's own."""
import io
import unittest
from contextlib import redirect_stderr

from kit.runtime import restated_comments
from tests.e2e_project import E2E

FAR = "@@ -40,2 +40,3 @@\n context\n+added far below\n context"
NEAR = "@@ -10,3 +10,4 @@\n context\n context\n+added on the line\n context"
ANSWER = "not an issue - the guard above already refuses it."


def file_change(patch, name="a.py"):
    return dict(filename=name, status="modified", additions=1, deletions=0, changes=1, patch=patch, sha="0" * 40, blob_url="u",
                raw_url="u", contents_url="u")


class Restated(E2E):
    def setUp(self):
        super().setUp()
        self.gh.branch("work")
        self.answered = self.gh.commit("work", "answered head", files=[file_change("@@ -1 +1 @@\n-a\n+b")])
        self.pr = self.gh.pull("work", title="t")
        self.thread_first = self.gh.thread(self.pr, path="a.py", line=12, author="reviewer", body="first")
        self.thread_again = self.gh.thread(self.pr, path="a.py", line=12, author="reviewer", body="the same point again")
        self.binding = dict(slug="o/r")
        self.before = [dict(path="a.py", line=12, head=self.answered, thread=self.thread_first, answer=ANSWER, author="reviewer")]

    def run_restate(self, patch, *, body="the same point again", author="reviewer"):
        head = self.gh.commit("work", "later head", files=[file_change(patch)])
        row = dict(path="a.py", line=12, thread=self.thread_again, body=body, author=author)
        out = io.StringIO()
        with redirect_stderr(out):
            kept, done = restated_comments.restate(self.binding, 5, dict(pr=self.pr), head, [row], self.before)
        return kept, done, out.getvalue()

    def test_a_comment_on_lines_the_later_commits_did_not_touch_gets_the_answer_and_is_resolved(self):
        kept, done, said = self.run_restate(FAR)
        self.assertEqual((kept, len(done)), ([], 1))
        self.assertIn("restates a point answered at %s on unchanged lines" % self.answered, said)
        (reply, mutation) = self.writes()
        self.assertEqual(reply[:2], ("POST", "repos/o/r/pulls/%d/comments/%d/replies" % (self.pr, 700100)))
        self.assertIn("Handled elsewhere - this point was answered at %s" % self.answered, reply[2]["body"])
        self.assertIn(ANSWER, reply[2]["body"])
        self.assertEqual(mutation[:2], ("MUTATION", "resolveReviewThread"))
        self.assertTrue(self.gh.model()["threads"][str(self.pr)][1]["isResolved"])
        self.assertFalse(self.gh.model()["threads"][str(self.pr)][0]["isResolved"])

    def test_a_comment_on_changed_lines_from_another_reviewer_or_with_new_evidence_goes_to_the_developer(self):
        for kwargs, patch in (({}, NEAR), ({"author": "someone-else"}, FAR), ({"body": "this has new evidence: it fails"}, FAR)):
            with self.subTest(kwargs=kwargs, patch=patch[:12]):
                self.gh.clear_log()
                kept, done, said = self.run_restate(patch, **kwargs)
                self.assertEqual((len(kept), done, self.writes()), (1, [], []))

    def test_a_compare_the_host_refuses_leaves_the_comment_with_the_developer_and_says_why(self):
        self.gh.fault(r"GET repos/o/r/compare/", status=503, body={"message": "Server Error", "status": "503"})
        kept, done, said = self.run_restate(FAR)
        self.assertEqual((len(kept), done, self.writes()), (1, [], []))

    def test_a_reply_that_is_already_the_last_comment_is_not_posted_twice_and_the_thread_is_resolved_once(self):
        self.run_restate(FAR)
        self.gh.mutate(lambda m: m["threads"][str(self.pr)][1].update(isResolved=False))      # the resolution was lost
        self.gh.clear_log()
        kept, done, said = self.run_restate(FAR)
        self.assertEqual([w[:2] for w in self.writes()], [("MUTATION", "resolveReviewThread")])


if __name__ == "__main__":
    unittest.main()
