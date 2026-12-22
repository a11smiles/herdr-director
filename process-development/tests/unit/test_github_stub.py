"""The GitHub stub (tests/github_stub.py) against the recordings of the real service (tests/fixtures/github).

Each recording keeps only the key structure of a real answer. Every answer the stub gives for the same call must have
exactly that structure, so a test that passes against the stub is a test against GitHub's shapes; the failure answers
(404, 422, rate limits, GraphQL errors with partial data) and the switches (stale read after a write, slash policy) are
checked here once so the end-to-end tests can rely on them."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from kit.runtime import backlog_structure, review_threads, tracker
from tests import github_stub as stub


def shape(value, path="", out=None):
    """{path: type name} of a JSON value; a null is the wildcard type and a list is one path with its element paths."""
    out = {} if out is None else out
    if isinstance(value, dict):
        out[path or "."] = "object"
        for key, item in value.items():
            shape(item, path + "." + key, out)
    elif isinstance(value, list):
        out[path or "."] = "list"
        for item in value:
            shape(item, path + "[]", out)
    else:
        out[path or "."] = "null" if value is None else type(value).__name__
    return out


def same_structure(case, got, recorded):
    a, b = shape(got), shape(recorded)
    # a list with no element on one side has nothing to compare below it
    for key in [k for k in a if a[k] == "list"] + [k for k in b if b[k] == "list"]:
        if (key + "[]" not in a) or (key + "[]" not in b):
            for side in (a, b):
                for below in [k for k in side if k.startswith(key + "[]")]:
                    del side[below]
    for key in [k for k in a if "null" in (a[k], b.get(k))]:
        for side in (a, b):
            for below in [k for k in side if k.startswith(key + ".") or k.startswith(key + "[]")]:
                del side[below]
    case.assertEqual(sorted(a), sorted(b))
    for key in a:
        if "null" not in (a[key], b[key]) and {a[key], b[key]} != {"int", "float"}:
            case.assertEqual(a[key], b[key], key)


class GitHubStubTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.gh = stub.GitHub(self._tmp.name)
        self.addCleanup(self.gh.patch_environment())
        self.gh.branch("work")
        self.gh.commit("work", "change", files=[dict(filename="a.py", status="modified", additions=1, deletions=0, changes=1,
                                                      patch="@@ -1 +1 @@\n-a\n+b", sha="0" * 40, blob_url="u", raw_url="u",
                                                      contents_url="u")])
        self.pr = self.gh.pull("work", title="t", body="b")
        self.gh.issue(5, kind="Feature", status="Ready")
        self.gh.issue(6, kind="Requirement", parent=5, status="Todo")
        self.gh.issue(7, kind="Task", parent=6, blocked_by=[6], status="Todo")

    def call(self, *argv, stdin=None):
        done = subprocess.run(["gh", *argv], capture_output=True, text=True, input=stdin)
        return done.returncode, (json.loads(done.stdout) if done.stdout.strip() else None), done.stderr

    def get(self, path):
        code, body, error = self.call("api", "repos/o/r/" + path)
        self.assertEqual(code, 0, error)
        return body

    def recorded(self, name):
        return stub.fixture(name)

    # -- the answers have the recorded structure ---------------------------------------------------------------------
    def test_rest_answers_have_the_recorded_structure(self):
        sha = self.gh.model()["branches"]["work"]["sha"]
        self.gh.checks(sha, [dict(id=9, name="build")])
        self.gh.release("v1", sha)
        self.gh.tag("v0", sha)
        pairs = {"rest-pull": "pulls/%d" % self.pr, "rest-issue": "issues/7", "rest-issue-parent": "issues/7/parent",
                 "rest-branch": "branches/work", "rest-git-ref": "git/ref/heads/work", "rest-git-ref-tag": "git/ref/tags/v0",
                 "rest-release-latest": "releases/latest", "rest-check-runs": "commits/%s/check-runs" % sha,
                 "rest-compare": "compare/main...work"}
        for name, path in pairs.items():
            with self.subTest(name):
                same_structure(self, self.get(path), self.recorded(name))
        for name, path in {"rest-pull-list": "pulls?state=all", "rest-sub-issues": "issues/6/sub_issues"}.items():
            with self.subTest(name):
                same_structure(self, self.get(path)[0], self.recorded(name)[0])
        self.gh.mutate(lambda m: m["comments"].__setitem__("7", [dict(id=3, body="x", user="bot")]))
        same_structure(self, self.get("issues/7/comments")[0], self.recorded("rest-issue-comments")[0])

    def test_graphql_answers_have_the_recorded_structure(self):
        self.gh.mutate(lambda m: m["project"].update(iterations=[dict(id="i1", title="MVP1", startDate="2026-01-01", duration=14)],
                                                     options={"Todo": "o1", "Ready": "o2"}))
        self.gh.mutate(lambda m: m["project"]["items"]["7"].update(iteration="i1"))
        self.gh.thread(self.pr, line=20, start=15, original=20, body="x")
        self.gh.thread(self.pr, outdated=True, original=9)
        def graph(query, *fields):
            args = ["api", "graphql", "-f", "query=" + query]
            for f in fields:
                args += ["-F" if f.startswith("number=") else "-f", f]
            code, body, error = self.call(*args)
            self.assertEqual(code, 0, error)
            return body
        same_structure(self, graph(tracker.ITEMS, "project=PVT_1", "field=Status"), self.recorded("gq-project-items"))
        same_structure(self, graph(tracker.SELECTION, "project=PVT_1", "field=Status", "iteration=Iteration"),
                       self.recorded("gq-project-selection"))
        same_structure(self, graph(backlog_structure.QUERY, "owner=o", "name=r"), self.recorded("gq-backlog-graph"))
        threads = graph(review_threads.THREADS, "owner=o", "repo=r", "number=%d" % self.pr)
        same_structure(self, threads, self.recorded("gq-review-threads"))
        nodes = threads["data"]["repository"]["pullRequest"]["reviewThreads"]["nodes"]
        self.assertEqual([(n["isOutdated"], n["startLine"], n["line"], n["originalLine"]) for n in nodes],
                         [(False, 15, 20, 20), (True, None, None, 9)])
        # the recorded multi-line and outdated threads have the same keys as a thread of a pull without them
        same_structure(self, nodes[0], self.recorded("gq-review-threads-multiline")["data"]["repository"]["pullRequest"]["reviewThreads"]["nodes"][0])
        same_structure(self, nodes[1], self.recorded("gq-review-threads-outdated")["data"]["repository"]["pullRequest"]["reviewThreads"]["nodes"][0])

    def test_reviews_diffside_and_pr_checks_have_the_recorded_structure(self):
        pr = self.pr
        self.gh.review(pr, author="rev", state="COMMENTED")
        self.gh.review(pr, author="boss", state="APPROVED")
        self.gh.thread(pr, path="a.py", line=1, side="LEFT")
        sha = self.gh.model()["branches"]["work"]["sha"]
        self.gh.checks(sha, [dict(id=7, name="build", conclusion="success"), dict(id=8, name="lint", conclusion="skipped")])
        query = ("query($owner:String!,$repo:String!,$number:Int!){repository(owner:$owner,name:$repo){pullRequest(number:$number){"
                 "reviews(first:5){totalCount pageInfo{hasNextPage endCursor} nodes{id state body submittedAt author{login} "
                 "commit{oid} authorAssociation url}} reviewThreads(first:5){nodes{id diffSide isOutdated path line startLine "
                 "originalLine startDiffSide originalStartLine}}}}}")
        code, body, error = self.call("api", "graphql", "-f", "query=" + query, "-f", "owner=o", "-f", "repo=r", "-F", "number=%d" % pr)
        self.assertEqual(code, 0, error)
        got = body["data"]["repository"]["pullRequest"]
        recorded = self.recorded("gq-pull-reviews")["data"]["repository"]["pullRequest"]["reviews"]
        same_structure(self, got["reviews"], recorded)
        self.assertEqual([r["state"] for r in got["reviews"]["nodes"]], ["COMMENTED", "APPROVED"])
        self.assertEqual(got["reviews"]["nodes"][0]["commit"]["oid"], sha)
        same_structure(self, got["reviewThreads"]["nodes"][0],
                       self.recorded("gq-thread-diffside")["data"]["repository"]["pullRequest"]["reviewThreads"]["nodes"][0])
        self.assertEqual(got["reviewThreads"]["nodes"][0]["diffSide"], "LEFT")
        done = subprocess.run(["gh", "pr", "checks", str(pr), "--repo", "o/r", "--json",
                               "name,state,link,bucket,workflow,event,description,startedAt,completedAt"], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0)
        same_structure(self, json.loads(done.stdout)[0], self.recorded("cli-pr-checks")[0])
        self.gh.checks(sha, [dict(id=9, name="x", conclusion="failure")])
        self.assertEqual(subprocess.run(["gh", "pr", "checks", str(pr), "--repo", "o/r"], capture_output=True).returncode, 1)
        self.gh.checks(sha, [dict(id=9, name="x", status="in_progress")])
        self.assertEqual(subprocess.run(["gh", "pr", "checks", str(pr), "--repo", "o/r"], capture_output=True).returncode, 8)
        self.gh.checks(sha, [])
        none = subprocess.run(["gh", "pr", "checks", str(pr), "--repo", "o/r"], capture_output=True, text=True)
        self.assertEqual((none.returncode, none.stderr.strip()), (1, "no checks reported on the 'work' branch"))

    def test_project_view_and_error_answers_have_the_recorded_structure(self):
        code, body, _ = self.call("project", "view", "1", "--owner", "org", "--format", "json")
        same_structure(self, body, self.recorded("cli-project-view"))
        code, body, error = self.call("api", "graphql", "-f", 'query=query{repository(owner:"o",name:"r"){nonexistentField}}')
        self.assertEqual(code, 1)
        same_structure(self, body, self.recorded("gq-error"))
        self.assertTrue(error.startswith("gh: Field 'nonexistentField'"))
        code, body, error = self.call("api", "graphql", "-f", 'query=query{repository(owner:"o",name:"r"){name} missing:node(id:"BAD"){id}}')
        self.assertEqual(code, 1)
        self.assertEqual(body["data"], {"repository": {"name": "r"}, "missing": None})
        same_structure(self, body["errors"], self.recorded("gq-partial")["errors"])
        code, body, error = self.call("api", "repos/o/r/pulls/9999")
        self.assertEqual((code, error), (1, "gh: Not Found (HTTP 404)\n"))
        same_structure(self, body, self.recorded("rest-404"))

    # -- the failure answers and switches ----------------------------------------------------------------------------
    def test_rename_answers_as_documented_and_moves_the_open_pull(self):
        self.gh.branch("train/2026-01-01-0100")
        self.gh.pull("train/2026-01-01-0100", draft=True, title="old")
        rename = lambda old, new: self.call("api", "--method", "POST", "repos/o/r/branches/%s/rename" % old, "-f", "new_name=" + new)
        code, body, error = rename("train/2026-01-01-0100", "work")
        self.assertEqual((code, body["message"], error), (1, "Validation Failed", "gh: Validation Failed (HTTP 422)\n"))
        self.assertEqual(rename("nope", "z")[0], 1)
        code, body, error = rename("train/2026-01-01-0100", "train/2026-01-01-0030")
        self.assertEqual((code, body["name"]), (0, "train/2026-01-01-0030"))
        self.assertEqual(self.get("pulls?head=o:train/2026-01-01-0030&state=open")[0]["head"]["ref"], "train/2026-01-01-0030")
        self.gh.switch(slash_policy="encoded")
        self.assertEqual(rename("train/2026-01-01-0030", "train/2026-01-01-0001")[0], 1)
        self.assertEqual(rename("train%2F2026-01-01-0030", "train/2026-01-01-0001")[0], 0)
        self.assertEqual([w[1] for w in self.gh.writes()],
                         ["repos/o/r/branches/train/2026-01-01-0100/rename", "repos/o/r/branches/train%2F2026-01-01-0030/rename"])

    def test_rate_limits_faults_and_stale_reads(self):
        self.gh.fault(r"GET repos/o/r/pulls", body=stub.primary_limit().body, status=403, times=1)
        self.gh.fault(r"GET repos/o/r/issues", body=stub.secondary_limit().body, status=403, times=1)
        code, body, error = self.call("api", "repos/o/r/pulls/%d" % self.pr)
        self.assertEqual((code, body["message"][:14]), (1, "API rate limit"))
        code, body, error = self.call("api", "repos/o/r/issues/7")
        self.assertIn("secondary rate limit", body["message"])
        self.assertEqual(self.call("api", "repos/o/r/pulls/%d" % self.pr)[0], 0)
        self.gh.fault(r"GET repos/o/r/pulls", transport=True)
        self.assertEqual(self.call("api", "repos/o/r/pulls/%d" % self.pr)[1:], (None, "error connecting to api.github.com\ncheck your internet connection or https://githubstatus.com\n"))
        self.gh.switch(eventual_consistency=True)
        self.call("api", "--method", "PATCH", "repos/o/r/pulls/%d" % self.pr, "-f", "title=new")
        self.assertEqual(self.get("pulls/%d" % self.pr)["title"], "t")
        self.assertEqual(self.get("pulls/%d" % self.pr)["title"], "new")

    def test_graphql_writes_are_logged_and_a_done_status_keeps_its_first_writer(self):
        self.gh.mutate(lambda m: m["project"].update(options={"Todo": "o1", "Ready": "o2", "Done": "o3"}))
        self.gh.mutate(lambda m: m["project"]["items"]["7"].update(status="Done", status_by="owner"))
        tid = self.gh.thread(self.pr)
        code, body, error = self.call("api", "graphql", "-f", "query=mutation($id:ID!){resolveReviewThread(input:{threadId:$id}){thread{isResolved}}}", "-f", "id=" + tid)
        self.assertEqual(body["data"]["resolveReviewThread"]["thread"], {"isResolved": True})
        write = "mutation($project:ID!,$item:ID!,$field:ID!,$option:String!){updateProjectV2ItemFieldValue(input:{projectId:$project,itemId:$item,fieldId:$field,value:{singleSelectOptionId:$option}}){projectV2Item{id}}}"
        code, body, error = self.call("api", "graphql", "-f", "query=" + write, "-f", "project=PVT_1", "-f", "item=PVTI_7", "-f", "field=F", "-f", "option=o2")
        self.assertEqual(self.gh.model()["project"]["items"]["7"]["status"], "Ready")
        self.assertEqual(self.gh.model()["project"]["items"]["7"]["status_by"], "owner")
        self.assertEqual([w[1] for w in self.gh.writes()], ["resolveReviewThread", "updateProjectV2ItemFieldValue"])

    def test_an_override_of_a_key_the_recording_lacks_is_refused(self):
        with self.assertRaises(stub.ShapeError):
            stub.expand(self.recorded("rest-pull"), dict(invented=1))


if __name__ == "__main__":
    unittest.main()
