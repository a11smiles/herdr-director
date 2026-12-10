"""Security threads are replied to and resolved only for verified, unchanged findings by the caller."""
import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.security_threads import resolve_verified

HEAD = "a" * 40
FINDING = dict(path="src/app.py", line=12, level="high", body="Unsafe input")
BODY = "[high] Unsafe input"
ACTION = dict(disposition="approved", head=HEAD, pr=9)
PACKET = dict(rechecks=[dict(id="f1", review=3, head="b" * 40, finding=FINDING)])
REPORT = dict(verdict="pass", head=HEAD, rechecks=[dict(id="f1", fixed=True, evidence="regression test passes")])
BINDING = dict(slug="O/R")
REPLY = f"Verified at {HEAD}. regression test passes"


class FakeGithub:
    """A one-thread GraphQL fake that records reply and resolve mutations."""

    def __init__(self, **kw):
        self.original = dict(fullDatabaseId=55, body=BODY, originalLine=12, originalCommit=dict(oid="b" * 40),
                             author=dict(login="writer"), pullRequestReview=dict(fullDatabaseId=3))
        self.replies = []
        self.resolved = False
        self.requests = []
        self.__dict__.update(kw)

    def node(self, **changes):
        nodes = [self.original, *self.replies]
        node = dict(id="thread", isResolved=self.resolved, path="src/app.py",
                    pullRequest=dict(number=9, headRefOid=HEAD, state="OPEN", repository=dict(nameWithOwner="o/r")),
                    comments=dict(totalCount=len(nodes), nodes=nodes))
        return dict(node, **changes)

    def __call__(self, args):
        self.requests.append(args)
        if args == ["api", "user"]:
            return dict(login="writer")
        if args[:3] == ["api", "--method", "POST"]:
            self.replies.append(dict(author=dict(login="writer"), body=args[-1][5:]))
            return {}
        query = args[3]
        if "resolveReviewThread" in query:
            self.resolved = self.resolve_works if hasattr(self, "resolve_works") else True
            return dict(errors=["denied"]) if getattr(self, "deny", False) else {}
        return dict(data=dict(node=self.node(**getattr(self, "changes", {}))))


class ResolveVerifiedTests(unittest.TestCase):
    def run_resolve(self, github, unresolved=None, action=ACTION, report=REPORT, packet=PACKET):
        fence = Mock()
        resolve_verified(BINDING, action, packet, report,
                         [dict(thread="thread", path="src/app.py")] if unresolved is None else unresolved, fence, read=github)
        return fence

    def test_a_verified_unanswered_thread_gets_one_reply_and_is_resolved_after_readback(self):
        github = FakeGithub()
        fence = self.run_resolve(github)
        self.assertEqual(fence.call_count, 2)
        posts = [r for r in github.requests if r[:3] == ["api", "--method", "POST"]]
        self.assertEqual(len(posts), 1)
        self.assertTrue(posts[0][3].endswith("/pulls/9/comments/55/replies"))
        self.assertEqual(posts[0][-1], "body=" + REPLY)
        self.assertTrue(github.resolved)
        # An answered thread is resolved without a second reply.
        answered = FakeGithub(replies=[dict(author=dict(login="writer"), body=REPLY)])
        self.run_resolve(answered)
        self.assertEqual(len(answered.replies), 1)
        self.assertTrue(answered.resolved)

    def test_unverified_or_foreign_threads_are_left_alone_and_unsafe_ones_refuse(self):
        for kwargs, message in (
                (dict(action=dict(ACTION, disposition="revision-required")), "verified corrected head"),
                (dict(report=dict(REPORT, verdict="fail")), "verified corrected head"),
                (dict(report=dict(REPORT, head="c" * 40)), "verified corrected head"),
                (dict(report=dict(REPORT, rechecks=[dict(id="f1", fixed=False, evidence="x")])), "verify every assigned finding"),
                (dict(report=dict(REPORT, rechecks=[dict(id="other", fixed=True, evidence="x")])), "verify every assigned finding")):
            with self.subTest(message=message), self.assertRaisesRegex(Refused, message):
                self.run_resolve(FakeGithub(), **kwargs)
        for changes in (dict(id="elsewhere"), dict(pullRequest=dict(number=8, headRefOid=HEAD, state="OPEN", repository=dict(nameWithOwner="o/r"))),
                        dict(pullRequest=dict(number=9, headRefOid="c" * 40, state="OPEN", repository=dict(nameWithOwner="o/r"))),
                        dict(pullRequest=dict(number=9, headRefOid=HEAD, state="MERGED", repository=dict(nameWithOwner="o/r"))),
                        dict(pullRequest=dict(number=9, headRefOid=HEAD, state="OPEN", repository=dict(nameWithOwner="x/y")))):
            with self.subTest(changes=changes), self.assertRaisesRegex(Refused, "no longer belongs"):
                self.run_resolve(FakeGithub(changes=changes))
        for label, github, unresolved in (
                ("unrelated path", FakeGithub(), [dict(thread="thread", path="other.py")]),
                ("resolved", FakeGithub(resolved=True), None),
                ("three comments", FakeGithub(replies=[dict(author=dict(login="writer"), body="a"), dict(author=dict(login="writer"), body="b")]), None),
                ("other author", FakeGithub(original=dict(FakeGithub().original, author=None)), None),
                ("changed body", FakeGithub(original=dict(FakeGithub().original, body="[high] Different")), None),
                ("foreign reply", FakeGithub(replies=[dict(author=dict(login="someone"), body=REPLY)]), None),
                ("wrong reply", FakeGithub(replies=[dict(author=dict(login="writer"), body="other")]), None)):
            with self.subTest(label=label):
                fence = self.run_resolve(github, unresolved)
                self.assertFalse([r for r in github.requests if "resolveReviewThread" in " ".join(r)])
                self.assertFalse([r for r in github.requests if r[:3] == ["api", "--method", "POST"]])
        with self.assertRaisesRegex(Refused, "needs readback"):
            self.run_resolve(FakeGithub(resolve_works=False))
        with self.assertRaisesRegex(Refused, "needs readback"):
            self.run_resolve(FakeGithub(deny=True))
        drifting = FakeGithub()
        views = iter([drifting.node(), drifting.node(isResolved=False, path="src/other.py")])
        original = drifting.__call__
        drifting_read = lambda args: dict(data=dict(node=next(views))) if len(args) > 3 and "query=" in args[3] and "thread" in args[-1] and "resolve" not in args[3] else original(args)
        with self.assertRaisesRegex(Refused, "changed before replying"):
            self.run_resolve(drifting_read)


if __name__ == "__main__":
    unittest.main()
