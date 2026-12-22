"""A review comment on a draft train that was closed without merging never holds its member: it is answerable on the member's own pull request, or resolved with its reason."""
import io
import unittest

from kit.runtime import dead_train, review_threads
from test_effects import MemoryStore

HEAD = "a" * 40
BINDING = dict(slug="o/r")
PATCH = "@@ -1,3 +1,6 @@\n a\n+b\n+c\n+d\n e\n f"   # the new side covers lines 1-6


class FakeGitHub:
    """The hosted shapes the process reads and writes: pulls, the files of a pull request with their patch, review threads and
    their replies, thread resolution, and a new review comment."""
    def __init__(self, train_state, files):
        self.pulls = {321: dict(state=train_state, merged=False), 456: dict(state="open", merged=False)}
        self.files = {456: files}
        self.threads = {321: [dict(id="T1", isResolved=False, path="a.ts", line=4, originalLine=4, body="Handle the empty token.")], 456: []}
        self.replies, self.posted, self.unreadable = [], [], set()

    def __call__(self, argv):
        text = " ".join(argv)
        if argv[:2] == ["api", "graphql"]:
            query = next(a[6:] for a in argv if a.startswith("query="))
            args = {a.split("=", 1)[0]: a.split("=", 1)[1] for a in argv if "=" in a and not a.startswith("query=")}
            if "resolveReviewThread" in query:
                for rows in self.threads.values():
                    for row in rows:
                        if row["id"] == args["id"]:
                            row["isResolved"] = True
                return dict(data=dict(resolveReviewThread=dict(thread=dict(id=args["id"], isResolved=True))))
            if "addPullRequestReviewThreadReply" in query:
                self.replies.append((args["id"], args["body"]))
                return dict(data=dict(addPullRequestReviewThreadReply=dict(comment=dict(id="C"))))
            pr = int(args["number"])
            pull = self.pulls[pr]
            c = lambda r: dict(fullDatabaseId='9' + r['id'], url='u', body=r['body'], author=dict(login='reviewer'))
            nodes = [dict(first=dict(nodes=[c(r)]), last=dict(nodes=[c(r)]), id=r["id"], isResolved=r["isResolved"], path=r["path"], line=r["line"], originalLine=r["originalLine"],
                          comments=dict(nodes=[dict(author=dict(login="reviewer"), body=r["body"])])) for r in self.threads[pr]]
            return dict(data=dict(repository=dict(pullRequest=dict(
                headRefOid=HEAD, state=pull["state"].upper(), reviewThreads=dict(pageInfo=dict(hasNextPage=False, endCursor=None), nodes=nodes)))))
        if "--method POST" in text and "/comments" in text:
            fields = {a.split("=", 1)[0]: a.split("=", 1)[1] for a in argv if "=" in a and not a.startswith("api")}
            self.posted.append(fields)
            pr = int(next(a for a in argv if a.startswith("repos/")).split("/")[4])
            self.threads[pr].append(dict(id="N%d" % len(self.threads[pr]), isResolved=False, path=fields["path"], line=int(fields["line"]),
                                         originalLine=int(fields["line"]), body=fields["body"]))
            return dict(id=1)
        if argv[:3] == ["api", "--paginate", "--slurp"]:
            return [self.files[int(argv[3].split("/")[4])]]
        pr = int(argv[1].split("/")[4])
        if pr in self.unreadable:
            raise OSError("502")
        return dict(self.pulls[pr], number=pr)


class DeadTrainTests(unittest.TestCase):
    def observe(self, github, line=4):
        store = MemoryStore()
        row = dict(thread="T1", path="a.ts", line=line, author="reviewer", finding=False, train=dict(pr=321))
        store.state.update(epoch=1, owner=dict(machine="m"), project="o/r", tasks={"123": dict(stage="complete", publication=dict(pr=456, head=HEAD))},
                           reviewThreads={"456": dict(issue=123, head=HEAD, threads=[row], logged=["T1"], at=1)})
        out = io.StringIO()
        read = lambda binding, pr: review_threads.read_threads(binding, pr, read=github)
        review_threads.observe(store, BINDING, store.read()[1], lambda: True, {}, read=read, clock=lambda: 1000, out=out,
                               extra=lambda binding, state: {},
                               settle=lambda b, pr, head, rows: dead_train.settle(b, pr, head, rows, read=github))
        return store.read()[1], out.getvalue()

    def test_a_comment_on_a_train_closed_unmerged_that_is_in_the_members_own_change_is_raised_on_the_members_pull_request(self):
        github = FakeGitHub("closed", [dict(filename="a.ts", patch=PATCH)])
        state, _ = self.observe(github)
        self.assertEqual([(f["path"], f["line"]) for f in github.posted], [("a.ts", "4")])
        self.assertTrue(github.threads[321][0]["isResolved"])
        self.assertEqual([row["path"] for row in review_threads.recorded(state, 456, HEAD)], ["a.ts"])
        self.assertTrue(all(not row.get("train") for row in review_threads.recorded(state, 456, HEAD)))

    def test_a_comment_whose_lines_are_not_in_the_members_diff_is_resolved_with_its_reason_and_holds_nobody(self):
        github = FakeGitHub("closed", [dict(filename="a.ts", patch=PATCH)])
        state, _ = self.observe(github, line=40)
        self.assertEqual(github.posted, [])
        self.assertTrue(github.threads[321][0]["isResolved"])
        self.assertIn("not in", github.replies[0][1])
        self.assertEqual(review_threads.recorded(state, 456, HEAD), [])

    def test_a_dead_train_that_cannot_be_read_keeps_the_comment_owed_instead_of_dropping_it(self):
        github = FakeGitHub("closed", [dict(filename="a.ts", patch=PATCH)])
        github.unreadable = {321}
        state, _ = self.observe(github)
        self.assertEqual([row["thread"] for row in review_threads.recorded(state, 456, HEAD)], ["T1"])
