"""The GitHub stub's answers that the full-pipeline end-to-end test needs, each against a recorded or documented shape (same helpers and
fixture as test_github_stub.py)."""
import json
import subprocess
import unittest
from pathlib import Path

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

    def test_in_progress_items_read_through_the_owner_root_have_the_recorded_structure_and_follow_the_filter(self):
        query = ("query($owner: String!, $number: Int!, $filter: String!, $field: String!, $cursor: String) { %s(login: $owner) { "
                 "projectV2(number: $number) { items(first: 100, after: $cursor, query: $filter) { pageInfo { hasNextPage endCursor } nodes { "
                 "fieldValueByName(name: $field) { ... on ProjectV2ItemFieldSingleSelectValue { name } } content { __typename ... on Issue { "
                 "number title issueType { name } repository { nameWithOwner } } } } } } } }")
        project = self.gh.model()["project"]
        for root in ("organization", "user"):
            with self.subTest(root):
                code, body, error = self.call("api", "graphql", "-f", "query=" + query % root, "-f", "owner=" + project["owner"], "-F",
                                              "number=%d" % project["number"], "-f", 'filter="Status":"In Progress"', "-f", "field=Status")
                self.assertEqual(code, 0, error)
                nodes = body["data"][root]["projectV2"]["items"]["nodes"]
                self.assertEqual(nodes, [])                                    # nothing is In Progress yet
        self.gh.issue(8, title="Eight", kind="Task", parent=6, status="In Progress")
        code, body, error = self.call("api", "graphql", "-f", "query=" + query % "organization", "-f", "owner=" + project["owner"], "-F",
                                      "number=%d" % project["number"], "-f", 'filter="Status":"In Progress"', "-f", "field=Status")
        self.assertEqual(code, 0, error)
        items = body["data"]["organization"]["projectV2"]["items"]
        self.assertEqual([n["content"]["number"] for n in items["nodes"]], [8])
        recorded = self.recorded("gq-in-progress-items")["data"]["user"]["projectV2"]["items"]
        base.same_structure(self, items["nodes"][0], recorded["nodes"][0])
        base.same_structure(self, items["pageInfo"], recorded["pageInfo"])
        code, body, error = self.call("api", "graphql", "-f", "query=" + query % "organization", "-f", "owner=elsewhere", "-F", "number=1",
                                      "-f", 'filter="Status":"In Progress"', "-f", "field=Status")
        self.assertEqual(code, 0, error)
        self.assertIsNone(body["data"]["organization"])                          # as GitHub answers for an unknown owner

    def test_project_item_edit_sets_the_status_option_and_is_logged_as_a_write_and_refuses_a_foreign_item(self):
        # gh project item-edit --format json answers the item {"id", "type"} (https://cli.github.com/manual/gh_project_item-edit)
        project = self.gh.model()["project"]
        self.gh.issue(8, title="Eight", kind="Task", parent=6, status="Planned")
        done = lambda *a: self.call("project", "item-edit", "--id", "PVTI_8", "--project-id", project["id"], "--field-id", "F_Status",
                                    "--single-select-option-id", *a, "--format", "json")
        option = project["options"].get("In Progress") or "o4"
        self.gh.mutate(lambda m: m["project"]["options"].update({"In Progress": option}))
        code, body, error = done(option)
        self.assertEqual(code, 0, error)
        self.assertEqual(body["id"], "PVTI_8")
        self.assertEqual(self.gh.model()["project"]["items"]["8"]["status"], "In Progress")
        self.assertTrue([w for w in self.gh.writes() if w[0].startswith("PROJECT ITEM-EDIT")])
        code, body, error = self.call("project", "item-edit", "--id", "PVTI_404", "--project-id", project["id"], "--field-id", "F_Status",
                                      "--single-select-option-id", option, "--format", "json")
        self.assertEqual(code, 1)
        self.assertIn("Could not resolve to a node", error)

    def test_pr_status_names_the_current_branch_pull_request_only_when_it_has_one_and_stack_view_says_no_stack(self):
        import os, subprocess as sp, tempfile
        with tempfile.TemporaryDirectory() as tmp:
            sp.run(["git", "init", "-q", "-b", "elsewhere", tmp], check=True)
            def status():
                done = sp.run(["gh", "pr", "status", "--json", "number,url,state"], capture_output=True, text=True, cwd=tmp)
                return done.returncode, json.loads(done.stdout)
            code, body = status()
            self.assertEqual(code, 0)
            self.assertNotIn("currentBranch", body)                           # gh leaves the key out for a branch without a pull request
            self.assertEqual(sorted(body), sorted(self.recorded("cli-pr-status")) + [])
            base.same_structure(self, {k: body[k] for k in ("needsReview",)}, {k: self.recorded("cli-pr-status")[k] for k in ("needsReview",)})
            code, body = status()
            self.assertEqual(body["createdBy"][0]["number"], self.pr)           # the stub's pull request was created by the same login
            pr = self.gh.model()["pulls"][str(self.pr)]
            sp.run(["git", "-C", tmp, "checkout", "-q", "-b", pr["head"]], check=True)
            code, body = status()
            self.assertEqual(sorted(body["currentBranch"]), ["number", "state", "url"])
            self.assertEqual((body["currentBranch"]["number"], body["currentBranch"]["state"]), (self.pr, "OPEN"))
            done = sp.run(["gh", "stack", "view", "--json"], capture_output=True, text=True, cwd=tmp)
            self.assertEqual(done.returncode, 1)
            self.assertIn("is not part of a stack", done.stderr)

    def test_a_stub_backed_by_git_follows_pushes_made_after_it_was_attached_when_the_live_git_switch_is_on(self):
        import os, subprocess as sp, tempfile
        with tempfile.TemporaryDirectory() as tmp:
            bare, work = os.path.join(tmp, "o.git"), os.path.join(tmp, "w")
            env = dict(os.environ, GIT_AUTHOR_NAME="x", GIT_AUTHOR_EMAIL="x@x", GIT_COMMITTER_NAME="x", GIT_COMMITTER_EMAIL="x@x")
            run = lambda *a, **k: sp.run(a, check=True, capture_output=True, text=True, env=env, **k).stdout.strip()
            run("git", "init", "-q", "-b", "main", work)
            run("git", "-C", work, "commit", "-q", "--allow-empty", "-m", "base")
            run("git", "clone", "-q", "--bare", work, bare)
            self.gh.attach_git(bare)
            self.gh.switch(live_git=True)
            run("git", "-C", work, "checkout", "-q", "-b", "pushed")
            run("git", "-C", work, "commit", "-q", "--allow-empty", "-m", "later")
            sha = run("git", "-C", work, "rev-parse", "HEAD")
            run("git", "-C", work, "push", "-q", bare, "pushed")
            code, body, error = self.call("api", "repos/o/r/branches/pushed")
            self.assertEqual(code, 0, error)
            self.assertEqual(body["commit"]["sha"], sha)                       # the push is read without an explicit sync
            code, body, error = self.call("api", "repos/o/r/branches/pushed")
            self.assertEqual(body["commit"]["sha"], sha)

    def test_compare_answers_the_messages_of_pushed_commits_when_the_stub_is_backed_by_git(self):
        import os, subprocess as sp, tempfile
        with tempfile.TemporaryDirectory() as tmp:
            bare, work = os.path.join(tmp, "o.git"), os.path.join(tmp, "w")
            env = dict(os.environ, GIT_AUTHOR_NAME="x", GIT_AUTHOR_EMAIL="x@x", GIT_COMMITTER_NAME="x", GIT_COMMITTER_EMAIL="x@x")
            run = lambda *a: sp.run(a, check=True, capture_output=True, text=True, env=env).stdout.strip()
            run("git", "init", "-q", "-b", "main", work)
            run("git", "-C", work, "commit", "-q", "--allow-empty", "-m", "base")
            first = run("git", "-C", work, "rev-parse", "HEAD")
            run("git", "clone", "-q", "--bare", work, bare)
            self.gh.attach_git(bare)
            self.gh.switch(live_git=True)
            run("git", "-C", work, "commit", "-q", "--allow-empty", "-m", "Fix the thing\n\nThread 1: corrected - done")
            run("git", "-C", work, "push", "-q", bare, "main")
            code, body, error = self.call("api", "repos/o/r/compare/%s...main" % first)
            self.assertEqual(code, 0, error)
            self.assertEqual([c["commit"]["message"] for c in body["commits"]], ["Fix the thing\n\nThread 1: corrected - done"])
            self.assertEqual(body["status"], "ahead")

    def test_a_pull_request_lists_the_files_its_pushed_commits_changed_in_the_recorded_connection_shape(self):
        import os, subprocess as sp, tempfile
        with tempfile.TemporaryDirectory() as tmp:
            bare, work = os.path.join(tmp, "o.git"), os.path.join(tmp, "w")
            env = dict(os.environ, GIT_AUTHOR_NAME="x", GIT_AUTHOR_EMAIL="x@x", GIT_COMMITTER_NAME="x", GIT_COMMITTER_EMAIL="x@x")
            run = lambda *a: sp.run(a, check=True, capture_output=True, text=True, env=env).stdout.strip()
            run("git", "init", "-q", "-b", "main", work)
            run("git", "-C", work, "commit", "-q", "--allow-empty", "-m", "base")
            run("git", "clone", "-q", "--bare", work, bare)
            self.gh.attach_git(bare)
            self.gh.switch(live_git=True)
            run("git", "-C", work, "checkout", "-q", "-b", "topic")
            os.makedirs(os.path.join(work, "src"))
            open(os.path.join(work, "src", "a.py"), "w").write("x = 1\n")
            run("git", "-C", work, "add", "-A")
            run("git", "-C", work, "commit", "-q", "-m", "add a")
            run("git", "-C", work, "push", "-q", bare, "topic")
            number = self.gh.pull("topic", title="t", body="b")
            query = ("query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { pullRequest(number: %d) { "
                     "files(first: 100) { totalCount pageInfo { hasNextPage endCursor } nodes { path } } } } }" % number)
            code, body, error = self.call("api", "graphql", "-f", "query=" + query, "-f", "owner=o", "-f", "name=r")
            self.assertEqual(code, 0, error)
            files = body["data"]["repository"]["pullRequest"]["files"]
            self.assertEqual((files["totalCount"], [n["path"] for n in files["nodes"]], files["pageInfo"]["hasNextPage"]), (1, ["src/a.py"], False))

    def test_gh_issue_comment_and_pr_comment_add_a_comment_and_print_its_url_https_cli_github_com_manual_gh_issue_comment(self):
        import tempfile
        gh_run = lambda *a: subprocess.run(["gh", *a], capture_output=True, text=True)
        self.gh.issue(9, title="Nine", body="b")
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as handle:
            handle.write("<!-- review-verdict head=%s verdict=ready at=x -->\n" % ("a" * 40))
        out = gh_run("issue", "comment", "9", "-R", "o/r", "--body-file", handle.name)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertRegex(out.stdout.strip(), r"^https://\S+/issues/9#issuecomment-\d+$")
        code, body, error = self.call("api", "repos/o/r/issues/9/comments")
        self.assertEqual([c["body"] for c in body], ["<!-- review-verdict head=%s verdict=ready at=x -->\n" % ("a" * 40)])
        out = gh_run("pr", "comment", str(self.pr), "--body", "thanks")
        self.assertEqual(out.returncode, 0, out.stderr)
        code, body, error = self.call("api", "repos/o/r/issues/%d/comments" % self.pr)
        self.assertEqual([c["body"] for c in body], ["thanks"])
        refused = gh_run("issue", "comment", "999", "--body", "x")
        self.assertEqual(refused.returncode, 1)
        self.assertIn("Could not resolve to an issue or pull request with the number of 999", refused.stderr)

    def test_reading_the_state_waits_for_a_write_in_progress_instead_of_reading_half_a_file(self):
        import fcntl, threading, time
        text = self.gh.state_path.read_text()
        got = []
        with open(self.gh.state_path, "r+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            handle.seek(0)
            handle.truncate()
            handle.write(text[: len(text) // 2])
            handle.flush()
            reader = threading.Thread(target=lambda: got.append(self.gh.state()))
            reader.start()
            time.sleep(.3)                                                      # the reader is now looking at half a file
            handle.seek(0)
            handle.write(text)
            handle.flush()
            fcntl.flock(handle, fcntl.LOCK_UN)
        reader.join(5)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0], json.loads(text))

    def test_pr_create_opens_a_pull_request_for_the_pushed_current_branch_and_reads_back_its_closing_issues(self):
        import subprocess as sp, tempfile
        # `gh pr create` prints the new pull request's URL (https://cli.github.com/manual/gh_pr_create)
        self.gh.branch("issue-8-thing")
        with tempfile.TemporaryDirectory() as tmp:
            sp.run(["git", "init", "-q", "-b", "issue-8-thing", tmp], check=True)
            body = tempfile.NamedTemporaryFile("w", suffix=".md", delete=False)
            body.write("Does the thing.\n\nCloses #7\n")
            body.close()
            done = sp.run(["gh", "pr", "create", "--base", "main", "--title", "[area] Do the thing", "--body-file", body.name],
                          capture_output=True, text=True, cwd=tmp)
            self.assertEqual(done.returncode, 0, done.stderr)
            number = int(done.stdout.strip().rsplit("/", 1)[1])
            self.assertEqual(done.stdout.strip(), "https://github.com/o/r/pull/%d" % number)
            pull = self.gh.model()["pulls"][str(number)]
            self.assertEqual((pull["head"], pull["base"], pull["title"], pull["state"], pull["draft"]), ("issue-8-thing", "main", "[area] Do the thing", "open", False))
            self.assertEqual(pull["closes"], [7])
            self.assertIn(("PR CREATE", "--base main --title [area] Do the thing --body-file " + body.name, None), [w[:2] + (None,) for w in self.gh.writes() if w[0] == "PR CREATE"])
            view = sp.run(["gh", "pr", "view", done.stdout.strip(), "--json", "number,closingIssuesReferences,baseRefName,mergeable"],
                          capture_output=True, text=True)
            self.assertEqual(view.returncode, 0, view.stderr)
            got = json.loads(view.stdout)
            self.assertEqual((got["number"], got["baseRefName"], got["mergeable"], [r["number"] for r in got["closingIssuesReferences"]]),
                             (number, "main", "MERGEABLE", [7]))
            sp.run(["git", "-C", tmp, "checkout", "-q", "-b", "never-pushed"], check=True)
            done = sp.run(["gh", "pr", "create", "--base", "main", "--title", "t", "--body-file", body.name], capture_output=True, text=True, cwd=tmp)
            self.assertEqual(done.returncode, 1)
            self.assertIn("you must first push the current branch", done.stderr)

    def test_a_pull_request_names_the_stubs_repository_as_its_head_and_base_repository_and_is_found_by_owner_head_filter(self):
        got = self.get("pulls/%d" % self.pr)
        for side in ("head", "base"):
            self.assertEqual((got[side]["repo"]["full_name"], got[side]["repo"]["name"], got[side]["repo"]["owner"]["login"]), ("o/r", "r", "o"))
        code, body, error = self.call("api", "--method", "GET", "repos/o/r/pulls", "-f", "state=all", "-f", "head=o:work", "-F", "per_page=2")
        self.assertEqual(code, 0, error)
        self.assertEqual([p["number"] for p in body], [self.pr])
        code, body, error = self.call("api", "--method", "GET", "repos/o/r/pulls", "-f", "state=all", "-f", "head=o:other", "-F", "per_page=2")
        self.assertEqual(body, [])

    def test_the_delivery_review_query_and_the_task_closing_query_answer_with_the_recorded_structure(self):
        from kit.runtime import pull_review
        sha = self.gh.model()["branches"]["work"]["sha"]
        self.gh.checks(sha, [dict(id=9, name="build"), dict(id=10, name="lint")])
        self.gh.review(self.pr, author="copilot-pull-request-reviewer[bot]", state="COMMENTED")
        self.gh.thread(self.pr, path="a.py", line=1, body="please")
        self.gh.mutate(lambda m: m["pulls"][str(self.pr)].update(closes=[7]))
        code, body, error = self.call("api", "graphql", "-f", "query=" + pull_review.REVIEW, "-f", "owner=o", "-f", "repo=r", "-F", "number=%d" % self.pr,
                                      "-f", "reviewer=copilot-pull-request-reviewer[bot]")
        self.assertEqual(code, 0, error)
        got = body["data"]["repository"]
        recorded = self.recorded("gq-review-state")["data"]["repository"]
        base.same_structure(self, got, recorded)
        pr = got["pullRequest"]
        self.assertEqual(pr["commits"]["nodes"][0]["commit"]["oid"], sha)
        rollup = pr["commits"]["nodes"][0]["commit"]["statusCheckRollup"]
        self.assertEqual((rollup["state"], rollup["contexts"]["totalCount"], [n["name"] for n in rollup["contexts"]["nodes"]]), ("SUCCESS", 2, ["build", "lint"]))
        self.assertEqual(pr["reviews"]["nodes"][0]["commit"]["oid"], sha)
        self.assertEqual([t["isResolved"] for t in pr["reviewThreads"]["nodes"]], [False])
        code, body, error = self.call("api", "graphql", "-f", "query=" + pull_review.REVIEW, "-f", "owner=o", "-f", "repo=r", "-F", "number=%d" % self.pr,
                                      "-f", "reviewer=someone-else")
        self.assertEqual(body["data"]["repository"]["pullRequest"]["reviews"]["nodes"], [])        # reviews(author:) filters by login
        self.gh.checks(sha, [dict(id=9, name="build", conclusion="failure")])
        code, body, error = self.call("api", "graphql", "-f", "query=" + pull_review.REVIEW, "-f", "owner=o", "-f", "repo=r", "-F", "number=%d" % self.pr,
                                      "-f", "reviewer=x")
        self.assertEqual(body["data"]["repository"]["pullRequest"]["commits"]["nodes"][0]["commit"]["statusCheckRollup"]["state"], "FAILURE")
        code, body, error = self.call("api", "graphql", "-f", "query=" + pull_review.TASK, "-f", "owner=o", "-f", "repo=r", "-F", "issue=7")
        self.assertEqual(code, 0, error)
        base.same_structure(self, {k: v for k, v in body["data"]["repository"]["issue"].items() if k != "closedByPullRequestsReferences"},
                            {k: v for k, v in self.recorded("gq-task-closing")["data"]["repository"]["issue"].items() if k != "closedByPullRequestsReferences"})
        links = body["data"]["repository"]["issue"]["closedByPullRequestsReferences"]
        self.assertEqual((links["totalCount"], links["nodes"][0]["number"], links["nodes"][0]["headRefOid"], links["nodes"][0]["baseRef"]["target"]["oid"] is not None),
                         (1, self.pr, sha, True))

    def test_the_train_search_beside_the_metadata_fields_answers_with_the_recorded_structure_and_finds_pulls_by_head_prefix(self):
        import importlib.util
        import kit
        spec = importlib.util.spec_from_file_location("pr_metadata_fields", Path(list(kit.__path__)[0]) / "scripts/pr-metadata.py")
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        self.gh.branch("train/2026-01-01-01")
        train = self.gh.pull("train/2026-01-01-01", title="Train", body="train body")
        self.gh.review(self.pr, author="copilot-pull-request-reviewer[bot]", state="COMMENTED")
        self.gh.mutate(lambda m: m["comments"].setdefault(str(self.pr), []).append(dict(id="IC_1", body="a note", user="bot")))
        query = ("query($owner: String!, $name: String!, $search: String!) { repository(owner: $owner, name: $name) { p%d: pullRequest(number: %d) { %s } } "
                 "trains: search(query: $search, type: ISSUE, first: 50) { nodes { ... on PullRequest { number state headRefName body } } } }") % (
                     self.pr, self.pr, script.FIELDS)
        code, body, error = self.call("api", "graphql", "-f", "query=" + query, "-f", "owner=o", "-f", "name=r", "-f", "search=repo:o/r is:pr head:train/")
        self.assertEqual(code, 0, error)
        recorded = self.recorded("gq-pr-metadata-pulls")["data"]
        got = body["data"]
        base.same_structure(self, got["trains"], recorded["trains"])
        base.same_structure(self, got["repository"]["p%d" % self.pr], recorded["repository"]["p979"])
        self.assertEqual([(n["number"], n["headRefName"], n["state"]) for n in got["trains"]["nodes"]], [(train, "train/2026-01-01-01", "OPEN")])
        code, body, error = self.call("api", "graphql", "-f", "query=" + query, "-f", "owner=o", "-f", "name=r", "-f", "search=repo:o/r is:pr head:nothing/")
        self.assertEqual(body["data"]["trains"]["nodes"], [])

    def test_a_git_backed_stub_keeps_refs_pull_n_head_at_the_head_of_every_open_pull_request(self):
        import os, subprocess as sp, tempfile
        with tempfile.TemporaryDirectory() as tmp:
            bare, work = os.path.join(tmp, "o.git"), os.path.join(tmp, "w")
            env = dict(os.environ, GIT_AUTHOR_NAME="x", GIT_AUTHOR_EMAIL="x@x", GIT_COMMITTER_NAME="x", GIT_COMMITTER_EMAIL="x@x")
            run = lambda *a: sp.run(a, check=True, capture_output=True, text=True, env=env).stdout.strip()
            run("git", "init", "-q", "-b", "main", work)
            run("git", "-C", work, "commit", "-q", "--allow-empty", "-m", "base")
            run("git", "clone", "-q", "--bare", work, bare)
            self.gh.attach_git(bare)
            self.gh.switch(live_git=True)
            run("git", "-C", work, "checkout", "-q", "-b", "feature")
            run("git", "-C", work, "commit", "-q", "--allow-empty", "-m", "one")
            run("git", "-C", work, "push", "-q", bare, "feature")
            number = self.gh.pull("feature", title="t", body="b")
            self.call("api", "repos/o/r/pulls/%d" % number)                        # any request refreshes the model from git
            head = run("git", "-C", work, "rev-parse", "HEAD")
            self.assertEqual(run("git", "--git-dir", bare, "rev-parse", "refs/pull/%d/head" % number), head)
            run("git", "-C", work, "commit", "-q", "--allow-empty", "-m", "two")
            run("git", "-C", work, "push", "-q", bare, "feature")
            self.call("api", "repos/o/r/pulls/%d" % number)
            self.assertEqual(run("git", "--git-dir", bare, "rev-parse", "refs/pull/%d/head" % number), run("git", "-C", work, "rev-parse", "HEAD"))

    def test_issue_or_pull_request_answers_both_kinds_in_a_slurped_page_list_with_the_recorded_structure(self):
        import importlib.util
        import kit
        spec = importlib.util.spec_from_file_location("provenance_query", Path(list(kit.__path__)[0]) / "scripts/provenance-check.py")
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        self.gh.mutate(lambda m: m["pulls"][str(self.pr)].update(closes=[7]))
        self.gh.mutate(lambda m: m["comments"].setdefault("7", []).append(dict(id="IC_7", body="note on seven", user="bot")))
        def ask(number):
            code, body, error = self.call("api", "graphql", "--paginate", "--slurp", "-f", "owner=o", "-f", "name=r", "-F", "number=%d" % number,
                                          "-f", "query=" + script.QUERY)
            self.assertEqual(code, 0, error)
            return body
        recorded = self.recorded("gq-issue-or-pull")
        pull = ask(self.pr)
        base.same_structure(self, pull, recorded["pull"])
        node = pull[0]["data"]["repository"]["issueOrPullRequest"]
        self.assertEqual((node["__typename"], node["headRefOid"], [n["number"] for n in node["closingIssuesReferences"]["nodes"]]),
                         ("PullRequest", self.gh.model()["branches"]["work"]["sha"], [7]))
        issue = ask(7)
        base.same_structure(self, {k: v for k, v in issue[0]["data"]["repository"]["issueOrPullRequest"].items() if k != "comments"},
                            {k: v for k, v in recorded["issue"][0]["data"]["repository"]["issueOrPullRequest"].items() if k != "comments"})
        comment = issue[0]["data"]["repository"]["issueOrPullRequest"]["comments"]["nodes"][0]
        self.assertEqual((comment["body"], sorted(comment)), ("note on seven", ["body", "createdAt", "url"]))
        self.assertEqual(issue[0]["data"]["repository"]["issueOrPullRequest"]["parent"], {"number": 6})
        code, body, error = self.call("api", "graphql", "--paginate", "--slurp", "-f", "owner=o", "-f", "name=r", "-F", "number=404", "-f", "query=" + script.QUERY)
        self.assertEqual(code, 1)
        self.assertIn("Could not resolve to an issue or pull request with the number of 404", error)       # GitHub's NOT_FOUND error

    def test_the_status_writers_own_queries_and_the_delivery_checks_pull_view_are_answered(self):
        import sys
        import kit
        sys.path.insert(0, str(Path(list(kit.__path__)[0]) / "scripts"))
        import set_status
        sha = self.gh.model()["branches"]["work"]["sha"]
        self.gh.review(self.pr, author="copilot-pull-request-reviewer[bot]", state="COMMENTED")
        self.gh.thread(self.pr, path="a.py", line=1, body="please")
        self.gh.mutate(lambda m: m["pulls"][str(self.pr)].update(closes=[7], body="Closes #7"))
        def graph(query, **variables):
            argv = ["api", "graphql", "-f", "query=" + query] + [x for k, v in variables.items() for x in ("-f" if isinstance(v, str) else "-F", "%s=%s" % (k, v))]
            code, body, error = self.call(*argv)
            self.assertEqual(code, 0, error)
            return body["data"]["repository"]
        got = graph(set_status.review_query([self.pr], set_status.REVIEW_FIELDS, "$reviewer: String!"), owner="o", name="r", reviewer="copilot-pull-request-reviewer[bot]")
        pull = got["pr%d" % self.pr]
        self.assertEqual((pull["headRefOid"], len(pull["reviewThreads"]["nodes"]), pull["reviews"]["nodes"][0]["commit"]["oid"]), (sha, 1, sha))
        closing = graph(set_status.CLOSING_QUERY, owner="o", name="r", number=7)
        self.assertEqual([n["number"] for n in closing["issue"]["closedByPullRequestsReferences"]["nodes"]], [self.pr])
        opened = graph(set_status.OPEN_PR_QUERY, owner="o", name="r")["pullRequests"]
        self.assertEqual((opened["totalCount"], opened["nodes"][0]["number"], opened["nodes"][0]["headRefName"]), (1, self.pr, "work"))
        done = subprocess.run(["gh", "pr", "view", str(self.pr), "--repo", "o/r", "--json", "number,body,headRefName,headRefOid,closingIssuesReferences"],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([r["number"] for r in json.loads(done.stdout)["closingIssuesReferences"]], [7])

    def test_requesting_a_reviewer_is_recorded_answers_the_pull_request_and_refuses_a_missing_one(self):
        # https://docs.github.com/rest/pulls/review-requests#request-reviewers-for-a-pull-request : 201 with the pull request
        code, body, error = self.call("api", "--method", "POST", "repos/o/r/pulls/%d/requested_reviewers" % self.pr,
                                      "-f", "reviewers[]=copilot-pull-request-reviewer[bot]", "--silent")
        self.assertEqual(code, 0, error)
        self.assertIsNone(body)                                                 # --silent: nothing printed
        self.assertEqual(self.gh.model()["pulls"][str(self.pr)]["requested_reviewers"], ["copilot-pull-request-reviewer[bot]"])
        self.assertTrue([w for w in self.gh.writes() if w[1].endswith("/requested_reviewers")])
        code, body, error = self.call("api", "--method", "POST", "repos/o/r/pulls/%d/requested_reviewers" % self.pr, "-f", "reviewers[]=someone")
        self.assertEqual(code, 0, error)
        base.same_structure(self, body, self.recorded("rest-pull"))
        self.assertEqual([r["login"] for r in body["requested_reviewers"]], ["copilot-pull-request-reviewer[bot]", "someone"])
        code, body, error = self.call("api", "--method", "POST", "repos/o/r/pulls/9999/requested_reviewers", "-f", "reviewers[]=someone")
        self.assertEqual(code, 1)
        self.assertIn("Not Found", error)

    def test_branch_rules_answer_a_list_and_a_thread_comment_has_its_creation_time(self):
        code, body, error = self.call("api", "repos/o/r/rules/branches/main")
        self.assertEqual(code, 0, error)
        self.assertEqual(body, [])                                              # no ruleset applies to the stub's branches
        self.gh.mutate(lambda m: m.__setitem__("rules", {"main": [dict(type="pull_request", ruleset_source_type="Repository", ruleset_source="o/r", ruleset_id=7)]}))
        code, body, error = self.call("api", "repos/o/r/rules/branches/main")
        base.same_structure(self, body, self.recorded("rest-branch-rules"))
        tid = self.gh.thread(self.pr, path="a.py", line=1, body="please")
        query = "query($id:ID!) { node(id:$id) { ... on PullRequestReviewThread { id isResolved isOutdated path line comments(first:1) { nodes { author { login } body createdAt } } } } }"
        code, body, error = self.call("api", "graphql", "-f", "query=" + query, "-f", "id=" + tid)
        self.assertEqual(code, 0, error)
        node = body["data"]["node"]["comments"]["nodes"][0]
        self.assertEqual((node["body"], node["author"]["login"], sorted(node)), ("please", "rev", ["author", "body", "createdAt"]))

    def test_an_answered_review_thread_is_read_by_the_kits_tail_query_and_resolved_with_a_mutation(self):
        tail = ("query($id:ID!){node(id:$id){... on PullRequestReviewThread{id isResolved\n  pullRequest{number headRefOid state} "
                "first:comments(first:1){nodes{fullDatabaseId}}\n  last:comments(last:1){nodes{body author{login}}}}}}")
        resolve = "mutation($id:ID!){resolveReviewThread(input:{threadId:$id}){thread{id isResolved}}}"
        tid = self.gh.thread(self.pr, path="a.py", line=1, author="rev", body="please")
        code, body, error = self.call("api", "graphql", "-f", "query=" + tail, "-f", "id=" + tid)
        self.assertEqual(code, 0, error)
        node = body["data"]["node"]
        self.assertEqual((node["id"], node["isResolved"], node["pullRequest"]["number"], node["pullRequest"]["state"]), (tid, False, self.pr, "OPEN"))
        self.assertTrue(node["first"]["nodes"][0]["fullDatabaseId"])
        self.assertEqual((node["last"]["nodes"][0]["body"], node["last"]["nodes"][0]["author"]["login"]), ("please", "rev"))
        code, body, error = self.call("api", "graphql", "-f", "query=" + resolve, "-f", "id=" + tid)
        self.assertEqual(code, 0, error)
        self.assertTrue(body["data"]["resolveReviewThread"]["thread"]["isResolved"])
        code, body, error = self.call("api", "graphql", "-f", "query=" + tail, "-f", "id=" + tid)
        self.assertTrue(body["data"]["node"]["isResolved"])


if __name__ == "__main__":
    unittest.main()
