import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from kit.runtime import settings

KIT = Path(settings.__file__).resolve().parents[1]
SAMPLE = KIT.parent / "tests/fixtures/sample-project/.process/project.json"
SHA = "a" * 40


def marker(head, verdict="Complete"):
    return "<!-- review-verdict head=%s verdict=%s at=2026-11-20T10:00:00Z -->" % (head, verdict)


def comment(body, created="2026-11-20T10:00:00Z", url="https://x/c"):
    return {"url": url, "createdAt": created, "body": body}


class QueueCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project_root = self.root / "project"
        (self.project_root / ".process").mkdir(parents=True)
        self.values = json.loads(SAMPLE.read_bytes())
        self.write_project()
        self.tmpdir = self.root / "tmp"
        self.tmpdir.mkdir()
        env = patch.dict(os.environ, {"PROCESS_PROJECT_ROOT": str(self.project_root), "TMPDIR": str(self.tmpdir)})
        env.start()
        self.addCleanup(env.stop)
        handlers = {n: signal.getsignal(n) for n in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
        self.addCleanup(lambda: [signal.signal(n, h) for n, h in handlers.items()])
        path, modules = patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules)
        path.start(), modules.start()
        self.addCleanup(modules.stop)
        self.addCleanup(path.stop)
        self.queue = runpy.run_path(str(KIT / "scripts/review-queue.py"))
        self.cwd = os.getcwd()
        self.addCleanup(os.chdir, self.cwd)

    def write_project(self):
        (self.project_root / ".process/project.json").write_text(json.dumps(self.values))

    def project(self):
        self.write_project()
        return self.queue["read_project"]()

    def main(self, *argv):
        """Run main() once; each run's folder is named by the second, so every run here gets a second of its own."""
        out, err = io.StringIO(), io.StringIO()
        self.runs = getattr(self, "runs", 0) + 1
        clock = self.queue["time"]
        real = clock.strftime
        stamp = lambda fmt, *a: "20261120T0000%02dZ" % self.runs if fmt == "%Y%m%dT%H%M%SZ" else real(fmt, *a)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), patch.object(clock, "strftime", stamp):
            code = self.queue["main"](list(argv))
        return code, out.getvalue(), err.getvalue()


class ArgumentAndProjectTests(QueueCase):
    def test_parse_args_accepts_the_documented_forms_and_refuses_the_rest(self):
        parse, Stop = self.queue["parse_args"], self.queue["Stop"]
        self.assertEqual(parse([]), ("list", None, None, False))
        self.assertEqual(parse(["--json", "--first", "7"]), ("list", 7, None, True))
        self.assertEqual(parse(["--claim", "12", SHA]), ("claim", 12, SHA, False))
        self.assertEqual(parse(["--release", "12", SHA])[0], "release")
        for bad in (["--json", "--json"], ["--first"], ["--first", "0"], ["--first", "x"], ["--claim", "1"],
                    ["--claim", "1", "abc"], ["--claim", "1", SHA.upper()], ["--claim", "1", SHA, "--json"],
                    ["--json", "--release", "1", SHA], ["--other"], ["12"]):
            with self.subTest(bad=bad), self.assertRaises(Stop) as caught:
                parse(bad)
            self.assertEqual((caught.exception.code, caught.exception.message), (1, self.queue["USAGE"]))

    def test_named_and_short_validate_values_and_trim_messages(self):
        named, Stop = self.queue["named"], self.queue["Stop"]
        self.assertEqual(named("x", str, "k", "a string"), "x")
        self.assertEqual(named(3, int, "k", "a number"), 3)
        for value, kind in (("", str), (True, int), ([], list), (None, dict), ("x", int)):
            with self.subTest(value=value), self.assertRaisesRegex(Stop, "review-queue: k must be what"):
                named(value, kind, "k", "what")
        self.assertEqual(self.queue["short"]("\n  first line\nsecond"), "first line")
        self.assertEqual(self.queue["short"](""), "")
        self.assertEqual(len(self.queue["short"]("x" * 500)), 300)

    def test_read_project_resolves_names_or_reports_the_missing_key_or_a_bad_shape(self):
        project = self.project()
        self.assertEqual((project["slug"], project["owner"], project["name"], project["tracker"], project["number"]),
                         ("example/project", "example", "project", "example", 1))
        self.assertEqual((project["field"], project["complete"], project["needsReviewStatus"], project["notReadyStatus"],
                          project["default"]), ("Status", "Complete", "Needs Review", "Not Ready", "main"))
        base = json.dumps(self.values)
        for key in ("repository", "tracker"):
            self.values = json.loads(base)
            del self.values[key]
            self.assertEqual(self.project(), key)
        self.values = json.loads(base)
        del self.values["review"]
        self.assertEqual(self.project()["needsReviewStatus"], "Needs Review", "the shared defaults fill review.queue in")
        # Without the shared defaults the project's own keys decide whether the capability is off.
        self.queue["read_project"].__globals__["effective_project"] = lambda value: value
        self.values = json.loads(base)
        del self.values["review"]
        self.assertEqual(self.project(), "review.queue")
        self.values = json.loads(base)
        del self.values["review"]["queue"]
        self.assertEqual(self.project(), "review.queue")
        for key in ("needsReviewStatus", "notReadyStatus"):
            self.values = json.loads(base)
            del self.values["review"]["queue"][key]
            self.assertEqual(self.project(), "review.queue." + key)
        Stop = self.queue["Stop"]
        broken = {
            "review is not an object": lambda v: v.update(review=[]),
            "queue not object": lambda v: v["review"].update(queue=5),
            "slug lacks name": lambda v: v["repository"].update(slug="solo"),
            "slug missing": lambda v: v["repository"].pop("slug"),
            "statuses empty": lambda v: v["tracker"].update(statuses=[]),
            "status not object": lambda v: v["tracker"].update(statuses=["Complete"]),
            "default branch": lambda v: v["repository"].pop("defaultBranch"),
            "tracker owner": lambda v: v["tracker"].pop("owner"),
            "tracker number": lambda v: v["tracker"].update(number="1"),
            "status field": lambda v: v["tracker"].pop("statusField"),
            "completion": lambda v: v["tracker"].pop("completion"),
            "needs review unknown": lambda v: v["review"]["queue"].update(needsReviewStatus="Nowhere"),
            "not ready blank": lambda v: v["review"]["queue"].update(notReadyStatus=""),
        }
        for label, change in broken.items():
            with self.subTest(label):
                self.values = json.loads(base)
                change(self.values)
                with self.assertRaises(Stop) as caught:
                    self.project()
                self.assertEqual(caught.exception.code, 1)
        (self.project_root / ".process/project.json").write_text("[1]")
        with self.assertRaisesRegex(Stop, "must be a JSON object"):
            self.queue["read_project"]()
        (self.project_root / ".process/project.json").write_text("{bad")
        with self.assertRaisesRegex(Stop, "can't be read as JSON"):
            self.queue["read_project"]()
        os.environ["PROCESS_PROJECT_ROOT"] = "relative"
        with self.assertRaisesRegex(Stop, "absolute"):
            self.queue["read_project"]()


class ClaimTests(QueueCase):
    def setUp(self):
        super().setUp()
        self.values_project = self.project()
        self.folder = Path(self.queue["base_folder"](self.values_project)) / "review-claims"

    def dead_pid(self):
        child = subprocess.Popen([sys.executable, "-c", "pass"], preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
        child.wait()
        return child.pid

    def test_claim_creates_an_exclusive_file_with_the_callers_parent_pid_and_release_removes_it(self):
        code, out, _ = self.main("--claim", "5", SHA)
        self.assertEqual((code, out), (0, "review-queue: claimed PR #5 %s\n" % SHA[:12]))
        content = (self.folder / ("5-" + SHA)).read_text()
        self.assertRegex(content, r"^pid=%d at=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\n$" % os.getppid())
        self.assertEqual((self.folder / ("5-" + SHA)).stat().st_mode & 0o777, 0o600)
        code, out, _ = self.main("--claim", "5", SHA)
        self.assertEqual((code, out), (2, "review-queue: claim for PR #5 %s is held by pid %d\n" % (SHA[:12], os.getppid())))
        self.assertEqual(self.main("--release", "5", SHA), (0, "review-queue: released PR #5 %s\n" % SHA[:12], ""))
        self.assertEqual(self.main("--release", "5", SHA)[1], "review-queue: no claim to release for PR #5 %s\n" % SHA[:12])
        self.assertEqual(self.queue["CREATED"], [])

    def test_a_dead_holder_is_taken_over_and_an_unreadable_claim_counts_as_live(self):
        self.folder.mkdir(parents=True)
        dead = self.dead_pid()
        (self.folder / ("6-" + SHA)).write_text("pid=%d at=then\n" % dead)
        code, out, _ = self.main("--claim", "6", SHA)
        self.assertEqual((code, out.splitlines()[0]), (0, "took over claim from dead pid %d" % dead))
        (self.folder / ("7-" + SHA)).write_text("no pid in here")
        code, out, _ = self.main("--claim", "7", SHA)
        self.assertEqual((code, out), (2, "review-queue: claim for PR #7 %s is held\n" % SHA[:12]))

    def test_three_live_claims_refuse_a_fourth_and_claim_state_reports_each_holder(self):
        self.folder.mkdir(parents=True)
        for number in (1, 2, 3):
            (self.folder / ("%d-%s" % (number, SHA))).write_text("pid=%d at=x\n" % os.getpid())
        (self.folder / ("9-" + SHA)).write_text("pid=%d at=x\n" % self.dead_pid())
        (self.folder / "not-a-claim").write_text("pid=1")
        code, out, _ = self.main("--claim", "4", SHA)
        self.assertEqual((code, out), (2, "review-queue: three reviews active\n"))
        self.assertFalse((self.folder / ("4-" + SHA)).exists())
        live = self.queue["live_claims"](str(self.folder), skip="1-" + SHA)
        self.assertEqual([(name[:2], pid) for name, pid in live], [("2-", os.getpid()), ("3-", os.getpid())])
        self.assertEqual(self.queue["live_claims"](str(self.folder / "nowhere")), [])
        state = self.queue["claim_state"]
        self.assertEqual(state(self.values_project, 1, SHA), "held(%d)" % os.getpid())
        self.assertEqual(state(self.values_project, 9, SHA), "free")
        self.assertEqual(state(self.values_project, 8, SHA), "free")
        (self.folder / ("8-" + SHA)).write_text("garbage")
        self.assertEqual(state(self.values_project, 8, SHA), "held(?)")
        self.assertIsNone(self.queue["claim_pid"](str(self.folder / "absent")))
        self.assertTrue(self.queue["alive"](os.getpid()))
        with patch.object(os, "kill", side_effect=PermissionError):
            self.assertTrue(self.queue["alive"](1))

    def test_interrupt_removes_what_the_run_made_and_exits_130_with_one_line(self):
        made_dir, made_file = self.root / "run", self.root / "claim"
        made_dir.mkdir()
        (made_dir / "x").write_text("x")
        made_file.write_text("pid=1")
        self.queue["CREATED"][:] = [str(made_dir), str(made_file), str(self.root / "gone")]
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as caught:
            self.queue["interrupt"](signal.SIGTERM, None)
        self.assertEqual(caught.exception.code, 130)
        self.assertEqual(err.getvalue(), "review-queue: interrupted by SIGTERM\n")
        self.assertEqual((made_dir.exists(), made_file.exists()), (False, False))
        self.queue["CREATED"][:] = []
        self.queue["install_interrupt"]()
        self.assertIs(signal.getsignal(signal.SIGHUP), self.queue["interrupt"])


class FakeGitHub:
    """A small GitHub: a project board, issues with comments and pull requests, all paged two at a time."""

    def __init__(self):
        self.items, self.issues, self.prs, self.calls = [], {}, {}, []
        self.limit_at = None
        self.raw = {}
        self.owner_missing = False
        self.page = 2

    def issue(self, number, comments=(), prs=(), status="Complete", repo="example/project", kind="Issue"):
        self.items.append({"number": number, "status": status, "repo": repo, "kind": kind})
        self.issues[number] = {"comments": list(comments), "prs": list(prs)}

    def pr(self, number, head, created="2026-11-20T09:00:00Z", paths=("a.py",), comments=(), closes=(), state="OPEN",
           draft=False):
        self.prs[number] = {"head": head, "created": created, "paths": list(paths), "comments": list(comments),
                            "closes": list(closes), "state": state, "draft": draft}

    def connection(self, comments, before=None):
        end = len(comments) if before is None else int(before)
        start = max(0, end - self.page)
        return {"pageInfo": {"hasPreviousPage": start > 0, "startCursor": str(start)}, "nodes": comments[start:end]}

    def files(self, number, after=None):
        paths, start = self.prs[number]["paths"], 0 if after is None else int(after)
        end = start + self.page
        return {"pageInfo": {"hasNextPage": end < len(paths), "endCursor": str(end)},
                "nodes": [{"path": p} for p in paths[start:end]]}

    def pr_node(self, number):
        pr = self.prs[number]
        return {"number": number, "state": pr["state"], "createdAt": pr["created"], "headRefOid": pr["head"],
                "baseRefName": "main", "isDraft": pr["draft"],
                "closingIssuesReferences": {"nodes": [{"number": n} for n in pr["closes"]]},
                "files": self.files(number), "comments": self.connection(pr["comments"])}

    def references(self, issue, after=None):
        numbers, start = self.issues[issue]["prs"], 0 if after is None else int(after)
        end = start + self.page
        return {"pageInfo": {"hasNextPage": end < len(numbers), "endCursor": str(end)},
                "nodes": [self.pr_node(n) for n in numbers[start:end]]}

    def answer(self, query, values):
        import re
        if "repositoryOwner" in query:
            if self.owner_missing:
                return {"repositoryOwner": None}
            start = int(values.get("after", 0))
            nodes = self.items[start:start + self.page]
            return {"repositoryOwner": {"projectV2": {"items": {
                "totalCount": len(self.items), "pageInfo": {"hasNextPage": start + self.page < len(self.items),
                                                            "endCursor": str(start + self.page)},
                "nodes": [{"content": {"__typename": i["kind"], "number": i["number"],
                                       "repository": {"nameWithOwner": i["repo"]}},
                           "status": {"name": i["status"]}} for i in nodes]}}}}
        repository = {}
        for alias, number in re.findall(r"\b(i\d+): issue\(number: (\d+)\)", query):
            number = int(number)
            repository[alias] = {"comments": self.connection(self.issues[number]["comments"]),
                                 "closedByPullRequestsReferences": self.references(number)}
        for alias, number, cursor in re.findall(r"\b(r\d+): issue\(number: (\d+)\) \{ closedByPullRequestsReferences\(first: 10, after: \"(\d+)\"", query):
            repository[alias] = {"closedByPullRequestsReferences": self.references(int(number), cursor)}
        for alias, number, cursor in re.findall(r"\b(p\d+): pullRequest\(number: (\d+)\) \{ files\(first: 100, after: \"(\d+)\"", query):
            repository[alias] = {"files": self.files(int(number), cursor)}
        for alias, kind, number, cursor in re.findall(r"\b(c[ip]\d+): (issue|pullRequest)\(number: (\d+)\) \{ comments\(last: 100, before: \"(\d+)\"", query):
            number = int(number)
            source = self.issues[number]["comments"] if kind == "issue" else self.prs[number]["comments"]
            repository[alias] = {"comments": self.connection(source, cursor)}
        return {"repository": repository}

    def gh(self, *args, **options):
        query = args[3][len("query="):]
        values = {}
        for flag, pair in zip(args[4::2], args[5::2]):
            name, _, value = pair.partition("=")
            values[name] = int(value) if flag == "-F" else value
        self.calls.append((query, values))
        if self.limit_at is not None and len(self.calls) == self.limit_at:
            raise self.RateLimited("rate limited")
        for needle, result in self.raw.items():
            if needle in query:
                if isinstance(result, Exception):
                    raise result
                return result
        return {"data": self.answer(query, values)}


class GhTests(QueueCase):
    def setUp(self):
        super().setUp()
        self.set_status = __import__("gh_process")
        self.hub = FakeGitHub()
        self.hub.RateLimited = self.set_status.RateLimited
        patcher = patch.object(self.set_status, "gh", self.hub.gh)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.project_values = self.project()
        self.run_folder = self.root / "run"
        self.run_folder.mkdir()

    def gh(self):
        return self.queue["Gh"](str(self.run_folder))

    def test_call_saves_each_answer_reuses_identical_calls_and_translates_failures(self):
        gh, Stop, Limited = self.gh(), self.queue["Stop"], self.queue["Limited"]
        self.hub.raw["Q1"] = {"data": {"x": 1}}
        self.assertEqual(gh.call("Q1", owner="o", n=3), {"x": 1})
        self.assertEqual(gh.call("Q1", owner="o", n=3), {"x": 1})
        self.assertEqual((len(self.hub.calls), gh.count), (1, 1))
        self.assertEqual(self.hub.calls[0][1], {"owner": "o", "n": 3})
        self.assertEqual(json.loads((self.run_folder / "gh-1.json").read_text()), {"x": 1})
        failures = {
            "Q2": (self.set_status.RateLimited("slow"), Limited, None),
            "Q3": ({"errors": [{"type": "RATE_LIMITED"}]}, Limited, None),
            "Q4": (self.set_status.Failure("Could not resolve to a User"), Stop, "no such owner"),
            "Q5": (self.set_status.Failure("boom\nsecond line"), Stop, "review-queue: boom"),
            "Q6": ({"errors": [{"type": "OTHER"}], "data": {}}, Stop, "review-queue: gh returned an unexpected shape"),
            "Q7": ({"data": []}, Stop, "review-queue: gh returned an unexpected shape"),
            "Q8": ([1], Stop, "review-queue: gh returned an unexpected shape"),
        }
        for query, (result, kind, message) in failures.items():
            self.hub.raw[query] = result
            with self.subTest(query), self.assertRaises(kind) as caught:
                gh.call(query, missing="no such owner")
            if message:
                self.assertEqual(caught.exception.message, message)
        with self.assertRaises(Stop) as caught:
            self.hub.raw["Q5"] = self.set_status.Failure("Could not resolve to a Project")
            gh.call("Q5")
        self.assertIn("Could not resolve", caught.exception.message)

    def test_answers_are_kept_for_a_rerun_for_thirty_minutes_and_forgotten_on_success(self):
        gh = self.gh()
        self.hub.raw["Q1"] = {"data": {"x": 1}}
        gh.call("Q1")
        resume = Path(gh.keep())
        self.assertEqual(resume, self.root / "resume.json")
        self.assertEqual(len(json.loads(resume.read_text())["saved"]), 1)
        again = self.gh()
        again.call("Q1")
        self.assertEqual(len(self.hub.calls), 1)
        saved = json.loads(resume.read_text())
        for entry in saved["saved"].values():
            entry["at"] = time.time() - 31 * 60
        resume.write_text(json.dumps(saved))
        self.assertEqual(self.gh().saved, {})
        resume.write_text("{bad")
        self.assertEqual(self.gh().saved, {})
        again.forget()
        self.assertFalse(resume.exists())
        again.forget()

    def test_gh_refuses_to_start_when_its_library_cannot_load(self):
        with patch.dict(sys.modules, {"gh_process": None}), self.assertRaisesRegex(self.queue["Stop"], "can't load set_status.py"):
            self.gh()

    def test_shape_turns_wrong_gh_answers_into_exit_3(self):
        self.assertEqual(self.queue["shape"](lambda: 5), 5)
        for error in (KeyError("k"), TypeError("t"), AttributeError("a"), ValueError("v")):
            def broken(error=error):
                raise error
            with self.assertRaisesRegex(self.queue["Stop"], r"unexpected shape \(%s\)" % type(error).__name__):
                self.queue["shape"](broken)


class ListingTests(GhTests):
    def test_list_items_reads_at_most_two_pages_and_keeps_only_unreviewed_issues_of_the_repository(self):
        hub = self.hub
        hub.issue(1)
        hub.issue(2, status="Needs Review")
        hub.issue(3, repo="other/repo")
        hub.issue(4, kind="PullRequest")
        hub.issue(5)
        hub.issue(6)
        hub.issue(7)
        issues, total, read = self.queue["list_items"](self.gh(), self.project_values)
        self.assertEqual((issues, total, read), ([1], 7, 4))
        self.assertEqual(len(hub.calls), 2)
        self.assertEqual([c[1].get("first") for c in hub.calls], [100, 50])
        self.assertEqual(hub.calls[0][1]["filter"], '"Status":"Complete"')
        self.assertNotIn("after", hub.calls[0][1])
        self.assertEqual(hub.calls[1][1]["after"], "2")

    def test_a_missing_owner_or_project_is_exit_3_and_a_wrong_shape_too(self):
        self.hub.owner_missing = True
        with self.assertRaisesRegex(self.queue["Stop"], "no project 1 owned by example"):
            self.queue["list_items"](self.gh(), self.project_values)
        self.hub.owner_missing = False
        self.hub.raw["repositoryOwner"] = {"data": {"repositoryOwner": {"projectV2": None}}}
        with self.assertRaisesRegex(self.queue["Stop"], "no project 1 owned by example"):
            self.queue["list_items"](self.gh(), self.project_values)
        self.hub.raw["repositoryOwner"] = self.set_status.Failure("Could not resolve to a User with the login")
        with self.assertRaisesRegex(self.queue["Stop"], "no project 1 owned by example"):
            self.queue["list_items"](self.gh(), self.project_values)
        self.hub.raw["repositoryOwner"] = {"data": {"repositoryOwner": {"projectV2": {"items": {}}}}}
        with self.assertRaisesRegex(self.queue["Stop"], "unexpected shape"):
            self.queue["list_items"](self.gh(), self.project_values)

    def test_comment_pages_need_boolean_page_info_and_markers_are_whole_lines(self):
        page, Stop = self.queue["comment_page"], self.queue["Stop"]
        self.assertEqual(page({"pageInfo": {"hasPreviousPage": False, "startCursor": None}, "nodes": [1]}, "x"), ([1], None))
        self.assertEqual(page({"pageInfo": {"hasPreviousPage": True, "startCursor": "9"}, "nodes": []}, "x"), ([], "9"))
        for bad in (None, {}, {"nodes": []}, {"pageInfo": {"hasPreviousPage": 1}, "nodes": []},
                    {"pageInfo": {"hasPreviousPage": True, "startCursor": ""}, "nodes": []},
                    {"pageInfo": {"hasPreviousPage": False}, "nodes": "x"}):
            with self.subTest(bad=bad), self.assertRaisesRegex(Stop, "comments without page info for issue #4"):
                page(bad, "issue #4")
        self.assertEqual(self.queue["thread"]("ci1", "issue", 1, {"pageInfo": {"hasPreviousPage": False}, "nodes": [1]}),
                         {"alias": "ci1", "field": "issue", "number": 1, "comments": [1], "cursor": None})
        with self.assertRaisesRegex(Stop, "for pull request #2"):
            self.queue["thread"]("cp2", "pullRequest", 2, None)
        lines = self.queue["marker_lines"]
        self.assertEqual(len(lines("x\r\n%s\r\ny" % marker(SHA))), 1)
        self.assertEqual(lines("see %s here" % marker(SHA)), [])
        self.assertEqual(lines("<!-- review-verdict head=%s verdict=x at=y -->" % ("a" * 39)), [])
        self.assertEqual(lines(None), [])
        self.assertTrue(self.queue["has_marker"](marker(SHA)))


class PullRequestTests(GhTests):
    def test_read_pulls_follows_reference_file_and_comment_pages_until_a_marker_is_seen(self):
        hub = self.hub
        old = [comment("noise %d" % n, "2026-11-0%dT10:00:00Z" % n) for n in range(1, 4)]
        verdict = comment(marker("b" * 40) + "\n- fix a.py:3 now", "2026-11-04T10:00:00Z", "https://x/v")
        newer = [comment("later %d" % n, "2026-11-1%dT10:00:00Z" % n) for n in range(1, 3)]
        hub.pr(30, "c" * 40, paths=["a", "b", "c", "d", "e"], comments=old + [verdict] + newer, closes=[10])
        hub.pr(31, "d" * 40, state="CLOSED")
        hub.pr(32, "e" * 40, created="2026-11-21T09:00:00Z", draft=True)
        hub.issue(10, comments=[comment("c%d" % n) for n in range(5)], prs=[31, 30])
        hub.issue(11, prs=[])
        hub.issue(12, prs=[32, 30, 31, 30])
        found = self.queue["read_pulls"](self.gh(), self.project_values, [10, 11, 12])
        self.assertEqual([p["number"] for p in found[10]["prs"]], [30])
        entry = found[10]["prs"][0]
        self.assertEqual((entry["head"], entry["paths"], entry["closes"], entry["draft"], entry["base"]),
                         ("c" * 40, ["a", "b", "c", "d", "e"], [10], False, "main"))
        self.assertIn(verdict, entry["comments"])
        self.assertNotIn(old[0], entry["comments"], "reading stops at the marker's page")
        self.assertEqual(len(entry["comments"]), 2 + 2, "latest page plus the page holding the marker")
        self.assertEqual(len(found[10]["comments"]), 5, "an issue thread with no marker is read back to its start")
        self.assertEqual(found[11]["prs"], [])
        self.assertEqual([p["number"] for p in found[12]["prs"]], [32, 30, 30])
        self.assertTrue(found[12]["prs"][0]["draft"])

    def test_unexpected_pull_request_data_is_exit_3(self):
        hub, Stop = self.hub, self.queue["Stop"]
        hub.pr(30, "short")
        hub.issue(10, prs=[30])
        with self.assertRaisesRegex(Stop, "unexpected shape"):
            self.queue["read_pulls"](self.gh(), self.project_values, [10])
        hub.prs[30]["head"] = SHA
        hub.raw["i10: issue"] = {"data": {"repository": {"i10": {
            "comments": {"pageInfo": {"hasPreviousPage": False}, "nodes": []},
            "closedByPullRequestsReferences": {"pageInfo": {"hasNextPage": "yes"}, "nodes": []}}}}}
        with self.assertRaisesRegex(Stop, "#10 closing references have no page info"):
            self.queue["read_pulls"](self.gh(), self.project_values, [10])
        hub.raw["i10: issue"] = {"data": {"repository": {"i10": {"comments": None, "closedByPullRequestsReferences": {}}}}}
        with self.assertRaisesRegex(Stop, "comments without page info for issue #10"):
            self.queue["read_pulls"](self.gh(), self.project_values, [10])

    def test_last_review_prefers_the_newest_marker_and_falls_back_to_a_legacy_verdict(self):
        review = self.queue["last_review"]
        comments = [comment("Not Ready: fix it", "2026-11-01T00:00:00Z", "https://x/legacy"),
                    comment(marker("1" * 40, "Complete") + "\n- old finding", "2026-11-02T00:00:00Z"),
                    comment("* Missing check in src/app.py:12\n2. plain\n   - x\n" + marker("2" * 40, "Not Ready")
                            + "\r\n", "2026-11-03T00:00:00Z"),
                    comment(None, "2026-11-04T00:00:00Z"), comment("chat", "2026-11-05T00:00:00Z")]
        best, legacy = review(comments, "Not Ready")
        self.assertEqual((best["head"], best["verdict"], legacy), ("2" * 40, "Not Ready", None))
        self.assertEqual([(f["text"], f["location"]) for f in best["findings"]],
                         [("Missing check in src/app.py:12", "src/app.py:12"), ("plain", None), ("x", None)])
        self.assertEqual(review(comments[:1] + comments[3:], "Not Ready"), (None, "https://x/legacy"))
        self.assertEqual(review([comment("NotReady")], "Not Ready"), (None, None))


class RepositoryFixture:
    """A bare remote with main and a feature branch (f1, f2, then a merge of main), built once per class; each test
    clones it into the folder the process runs in."""

    @staticmethod
    def git(*args, cwd=None):
        done = subprocess.run(["git", "-c", "user.email=t@e", "-c", "user.name=t", "-c", "init.defaultBranch=main",
                               "-c", "commit.gpgsign=false", *args], cwd=cwd, capture_output=True, text=True)
        if done.returncode:
            raise AssertionError(done.stderr)
        return done.stdout.strip()

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        holder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(holder.cleanup)
        cls.remote_root = Path(holder.name).resolve()
        remote, author = cls.remote_root / "remote.git", cls.remote_root / "author"
        cls.git("init", "--bare", "-q", str(remote))
        cls.git("clone", "-q", str(remote), str(author))
        git = lambda *a: cls.git(*a, cwd=str(author))
        (author / "one").write_text("one")
        git("add", "."), git("commit", "-qm", "c1"), git("push", "-q", "origin", "HEAD:main")
        git("checkout", "-q", "-b", "feat")
        (author / "f").write_text("1")
        git("add", "."), git("commit", "-qm", "f1")
        cls.f1 = git("rev-parse", "HEAD")
        (author / "f").write_text("2")
        git("commit", "-qam", "f2")
        cls.f2 = git("rev-parse", "HEAD")
        git("checkout", "-q", "main")
        (author / "m").write_text("m")
        git("add", "."), git("commit", "-qm", "m2"), git("push", "-q", "origin", "main")
        git("checkout", "-q", "feat")
        git("merge", "-q", "--no-ff", "-m", "merge main", "main")
        cls.merged = git("rev-parse", "HEAD")
        git("push", "-q", "origin", "feat")

    def build(self, root, single_branch=False):
        work = root / "work"
        options = ["--single-branch", "--branch", "main"] if single_branch else []
        self.git("clone", "-q", *options, "file://" + str(self.remote_root / "remote.git"), str(work))
        return work


class ModeTests(RepositoryFixture, QueueCase):
    def setUp(self):
        super().setUp()
        self.project_values = self.project()
        self.run_folder = self.root / "run"
        self.run_folder.mkdir()

    def rows(self, *pairs):
        return [{"marked": marked, "head": head} for marked, head in pairs]

    def test_modes_come_from_the_marked_head_and_the_commits_since_it(self):
        work = self.build(self.root)
        os.chdir(work)
        git = self.queue["Git"](str(self.run_folder))
        rows = self.rows((None, self.f2), (self.f2, self.f2), (self.f1, self.f2), (self.f2, self.merged))
        self.queue["settle_modes"](git, self.project_values, rows)
        self.assertEqual([r["mode"] for r in rows], ["first", "unchanged", "re-review", "merge-only"])
        self.assertEqual(rows[2]["delta"], "git diff %s %s" % (self.f1, self.f2))
        self.assertEqual((rows[2]["merges"], rows[3]["merges"]), ([], [self.merged]))
        self.assertNotIn("delta", rows[0])
        log = (self.run_folder / "git.log").read_text()
        self.assertIn("$ git fetch --quiet origin +refs/heads/main:refs/remotes/origin/main (exit 0)", log)

    def test_missing_commits_are_fetched_once_and_an_unfetchable_one_is_exit_3(self):
        work = self.build(self.root, single_branch=True)
        os.chdir(work)
        git = self.queue["Git"](str(self.run_folder))
        self.assertFalse(git.has(self.f2))
        rows = self.rows((self.f1, self.f2))
        self.queue["settle_modes"](git, self.project_values, rows)
        self.assertEqual((rows[0]["mode"], git.has(self.f2)), ("re-review", True))
        self.assertEqual((self.run_folder / "git.log").read_text().count("$ git fetch"), 1)
        with self.assertRaisesRegex(self.queue["Stop"], r"git fetch failed \(exit \d+\)"):
            self.queue["settle_modes"](git, self.project_values, self.rows(("9" * 40, self.f2)))
        class Stubborn:
            def has(self, sha):
                return False
            def out(self, *args):
                return ""
        with self.assertRaisesRegex(self.queue["Stop"], "commit %s is not in this repository, even after the fetch" % min(self.f1, self.f2)[:12]):
            self.queue["settle_modes"](Stubborn(), self.project_values, self.rows((self.f1, self.f2)))

    def test_git_that_cannot_run_is_exit_3(self):
        git = self.queue["Git"](str(self.run_folder))
        with patch.object(subprocess, "run", side_effect=FileNotFoundError("no git")), \
                self.assertRaisesRegex(self.queue["Stop"], "can't run git: no git"):
            git.run("status")


class EndToEndTests(RepositoryFixture, QueueCase):
    def setUp(self):
        super().setUp()
        self.set_status = __import__("gh_process")
        self.hub = FakeGitHub()
        self.hub.RateLimited = self.set_status.RateLimited
        patcher = patch.object(self.set_status, "gh", self.hub.gh)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.work = self.build(self.root)
        os.chdir(self.work)

    def populate(self):
        hub = self.hub
        hub.page = 100
        hub.pr(51, self.f2, created="2026-11-21T09:00:00Z", paths=["a", "b", "c"], comments=[comment(marker(self.f1) + "\n- bug at x.py:4")])
        hub.pr(50, self.f2, created="2026-11-20T09:00:00Z", comments=[comment(marker(self.f2))])
        hub.pr(52, self.merged, created="2026-11-22T09:00:00Z", comments=[comment("Not Ready: legacy", url="https://x/legacy")])
        hub.issue(1, prs=[50])
        hub.issue(2, prs=[51])
        hub.issue(3, prs=[52])
        hub.issue(4, prs=[])
        hub.issue(5, prs=[50, 51])

    def test_the_list_run_prints_one_line_per_item_orders_them_and_writes_the_detail_file(self):
        self.populate()
        code, out, err = self.main("--first", "52")
        self.assertEqual((code, err), (2, ""))
        lines = out.splitlines()
        self.assertEqual(lines[0], "#3 PR #52 %s mode=first last=- findings=0 claim=free paths=1 legacy=https://x/legacy "
                                   "note=read-legacy-verdict" % self.merged[:12])
        self.assertEqual(lines[1], "#1 PR #50 %s mode=unchanged last=%s findings=0 claim=free paths=1" % (self.f2[:12], self.f2[:12]))
        self.assertEqual(lines[2], "#2 PR #51 %s mode=re-review last=%s findings=1 claim=free paths=3" % (self.f2[:12], self.f1[:12]))
        self.assertEqual(lines[3:5], ["#4 reason=no-open-pr", "#5 reason=open-prs=2"])
        self.assertRegex(lines[5], r"^queue: 5 items, 4 need review, left=0, detail %s/.+/queue\.json$" % self.tmpdir)
        detail = json.loads(Path(lines[5].split("detail ")[1]).read_text())
        self.assertEqual(detail["summary"], {"items": 5, "needReview": 4, "left": 0, "folded": 0, "note": None})
        self.assertEqual(detail["items"][2]["delta"], "git diff %s %s" % (self.f1, self.f2))
        run_folder = Path(lines[5].split("detail ")[1]).parent
        self.assertTrue((run_folder / "git.log").exists() and (run_folder / "gh-1.json").exists())
        self.assertEqual(self.queue["CREATED"], [str(run_folder)])
        self.assertFalse((run_folder.parent / "resume.json").exists())

    def test_json_output_a_missing_first_pull_request_and_the_exit_code_when_nothing_needs_review(self):
        self.populate()
        self.hub.items[:] = [i for i in self.hub.items if i["number"] == 1]
        code, out, _ = self.main("--json", "--first", "99")
        self.assertEqual(code, 0)
        document = json.loads(out)
        self.assertEqual((document["summary"]["note"], document["summary"]["needReview"], document["items"][0]["mode"]),
                         ("--first #99 not in queue", 0, "unchanged"))
        self.assertTrue(Path(document["detail"]).exists())
        self.assertNotIn("\n", out.strip())
        self.hub.items[:] = []
        code, out, _ = self.main()
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("queue: 0 items, 0 need review, left=0, detail "))

    def test_more_than_thirty_nine_items_are_folded_and_unlisted_board_items_are_counted_as_left(self):
        hub = self.hub
        hub.page = 100
        for number in range(1, 43):
            hub.pr(100 + number, self.f2, created="2026-11-%02dT09:00:00Z" % (number % 28 + 1))
            hub.issue(number, prs=[100 + number])
        hub.page = 100
        code, out, _ = self.main()
        self.assertEqual(code, 2)
        lines = out.splitlines()
        self.assertEqual(len(lines), 40)
        self.assertIn("queue: 42 items, 42 need review, left=0, folded=3, detail ", lines[-1])

    def test_a_rate_limit_saves_the_answers_and_the_rerun_resumes_without_repeating_them(self):
        self.populate()
        self.hub.limit_at = 2
        code, out, _ = self.main()
        self.assertEqual(code, 75)
        self.assertRegex(out, r"^review-queue: rate limited; answers so far are in .+/review-queue/resume\.json; rerun to resume\n$")
        resume = Path(out.split("are in ")[1].split(";")[0])
        self.assertEqual(len(json.loads(resume.read_text())["saved"]), 1)
        self.hub.limit_at = None
        code, _, _ = self.main()
        self.assertEqual(code, 2)
        self.assertEqual([c[1].get("first") for c in self.hub.calls].count(100), 1, "the saved listing is not read again")
        self.assertFalse(resume.exists())

    def test_failures_keep_the_run_folder_and_name_it_on_the_error_line(self):
        self.hub.owner_missing = True
        code, out, err = self.main()
        self.assertEqual((code, out), (3, ""))
        self.assertRegex(err, r"^review-queue: no project 1 owned by example \(run folder %s/.+\)\n$" % self.tmpdir)
        folder = Path(err.split("(run folder ")[1].rstrip(")\n"))
        self.assertTrue(folder.is_dir())

    def test_off_projects_say_so_before_the_arguments_are_read_and_bad_arguments_exit_1(self):
        del self.values["review"]
        self.write_project()
        self.queue["read_project"].__globals__["effective_project"] = lambda value: value
        code, out, err = self.main("--bogus")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out, "review-queue: off: project.json has no review.queue, so review-queue is off\n")
        self.values = json.loads(SAMPLE.read_bytes())
        self.write_project()
        code, out, err = self.main("--bogus")
        self.assertEqual((code, out, err), (1, "", self.queue["USAGE"] + "\n"))


if __name__ == "__main__":
    unittest.main()
