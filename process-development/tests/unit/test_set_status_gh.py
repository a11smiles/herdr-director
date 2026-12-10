import io
import json
import signal
import subprocess
import unittest
from unittest.mock import patch

from test_set_status_project import load, project


def done(stdout=b"", stderr=b"", code=0):
    return subprocess.CompletedProcess(["gh"], code, stdout, stderr)


class Child:
    def __init__(self, out=b"{}", err=b"", code=0, hang=False):
        self.pid, self.args, self.returncode = 4321, ["gh", "x"], code
        self.stdout, self.stderr = io.BytesIO(), io.BytesIO()
        self.out, self.err, self.hang, self.waits = out, err, hang, []

    def communicate(self, timeout=None):
        if self.hang or isinstance(self.out, BaseException):
            raise self.out if isinstance(self.out, BaseException) else subprocess.TimeoutExpired("gh", timeout)
        return self.out, self.err

    def wait(self, timeout=None):
        self.waits.append(timeout)
        if self.hang and timeout is not None:
            raise subprocess.TimeoutExpired("gh", timeout)


class SetStatusGhTests(unittest.TestCase):
    def setUp(self):
        self.s = load(project())
        self.Failure = self.s["Failure"]

    def patch_globals(self, **values):
        return patch.dict(self.s["gh"].__globals__, values)

    def test_run_starts_gh_in_its_own_session_and_stops_the_group_on_timeout_or_interrupt(self):
        run = self.s["run"]
        with patch("subprocess.Popen", return_value=Child(b"ok")) as popen:
            result = run(["api", "x"], cwd="/work", timeout=3)
        self.assertEqual((result.stdout, result.returncode), (b"ok", 0))
        self.assertEqual(popen.call_args.args[0], ["gh", "api", "x"])
        self.assertTrue(popen.call_args.kwargs["start_new_session"])
        with patch("subprocess.Popen", side_effect=FileNotFoundError("no gh")), \
                self.assertRaisesRegex(self.Failure, "can't run gh"):
            run(["api"])
        for child, error in ((Child(hang=True), self.Failure), (Child(out=KeyboardInterrupt()), KeyboardInterrupt)):
            with self.subTest(error=error.__name__), patch("subprocess.Popen", return_value=child), \
                    patch("os.killpg") as kill, self.assertRaises(error):
                run(["api", "repos"], timeout=1)
            self.assertEqual([c.args[1] for c in kill.call_args_list], [signal.SIGTERM, signal.SIGKILL])

    def test_stop_gh_escalates_to_sigkill_and_tolerates_an_empty_group(self):
        stop, signal_group = self.s["stop_gh"], self.s["signal_group"]
        with patch("os.killpg", side_effect=ProcessLookupError):
            self.assertFalse(signal_group(Child(), signal.SIGTERM))
        with patch("os.killpg") as kill:
            self.assertTrue(signal_group(Child(), signal.SIGTERM))
            child = Child(hang=True)
            stop(child)
        self.assertEqual([c.args for c in kill.call_args_list][-2:],
                         [(4321, signal.SIGTERM), (4321, signal.SIGKILL)])
        self.assertEqual(child.waits, [self.s["STOP_WAIT"], None])
        self.assertTrue(child.stdout.closed and child.stderr.closed)

    def test_failure_kinds_follow_the_gate_status_and_gh_texts(self):
        failure, limited = self.s["failure"], self.s["rate_limited"]
        cases = ((done(code=75), "RateLimited", True), (done(b"", b"API rate limit exceeded", 1), "RateLimited", True),
                 (done(b"", b"gh: Not Found (HTTP 404)", 1), "NotFound", False),
                 (done(b"", b"Could not resolve to an issue or pull request with the number of 5.", 1), "NotFound", False),
                 (done(b"", b"\xff boom", 1), "Failure", False))
        for result, kind, is_limited in cases:
            with self.subTest(kind=kind, stderr=result.stderr):
                error = failure(result, ["api", "repos/x", "extra"])
                self.assertIs(type(error), self.s[kind])
                self.assertIn("gh api repos/x failed (exit %d)" % result.returncode, str(error))
                self.assertEqual(limited(result), is_limited)

    def test_gh_parses_json_and_refuses_failed_or_unparsable_output(self):
        gh = self.s["gh"]
        with self.patch_globals(run=lambda args, cwd, timeout: done(b'{"a": 1}')):
            self.assertEqual(gh("x", "y"), {"a": 1})
        with self.patch_globals(run=lambda args, cwd, timeout: done(b"raw")):
            self.assertEqual(gh("x", parse=False), b"raw")
        with self.patch_globals(run=lambda args, cwd, timeout: done(b"\xff")), \
                self.assertRaisesRegex(self.Failure, "isn't UTF-8 JSON"):
            gh("x", "y")
        with self.patch_globals(run=lambda args, cwd, timeout: done(b"", b"bad", 1)), \
                self.assertRaisesRegex(self.Failure, "failed \\(exit 1\\): bad"):
            gh("x", "y")

    def test_partial_graphql_data_is_returned_only_when_every_error_is_a_missing_alias(self):
        partial = self.s["partial_data"]
        def answer(errors, data={"pr1": None}):
            return done(json.dumps({"data": data, "errors": errors}).encode(), code=1)
        missing = {"type": "NOT_FOUND", "path": ["repository", "pr1"]}
        self.assertEqual(partial(answer([missing]), ("pr1",)), {"pr1": None})
        for result in (done(b"\xff", code=1), done(b"[]", code=1), answer([missing], data=None), answer([]),
                       answer("no"), answer([dict(missing, path=["pr2"])]), answer([dict(missing, type="OTHER")]),
                       answer([dict(missing, path=[])]), answer([3]), answer([missing, {"type": "FORBIDDEN"}])):
            with self.subTest(stdout=result.stdout[:60]):
                self.assertIsNone(partial(result, ("pr1",)))

    def test_graphql_encodes_variables_and_recovers_partial_data_but_never_a_rate_limit(self):
        graphql, seen = self.s["graphql"], []
        def fake(answer):
            def run(args, cwd=None, timeout=None):
                seen.append(args)
                return answer
            return run
        with self.patch_globals(run=fake(done(b'{"data": {"ok": true}}'))):
            self.assertEqual(graphql("query", {"number": 4, "name": "n"}), {"ok": True})
        self.assertEqual(seen[0], ["api", "graphql", "-f", "query=query", "-F", "number=4", "-f", "name=n"])
        partial = done(b'{"data": {"pr1": null}, "errors": [{"type": "NOT_FOUND", "path": ["pr1"]}]}', b"", 1)
        with self.patch_globals(run=fake(partial)):
            self.assertEqual(graphql("q", {}, missing=("pr1",)), {"pr1": None})
            with self.assertRaises(self.Failure):
                graphql("q", {})
        limited = done(partial.stdout, b"secondary rate limit", 1)
        with self.patch_globals(run=fake(limited)), self.assertRaises(self.s["RateLimited"]):
            graphql("q", {}, missing=("pr1",))
        with self.patch_globals(run=fake(done(b"\xff"))), self.assertRaisesRegex(self.Failure, "UTF-8 JSON"):
            graphql("q", {})
        with self.patch_globals(run=fake(done(b"{}"))), self.assertRaises(KeyError):
            graphql("q", {})

    def test_product_owner_login_accepts_a_missing_key_or_a_github_login_only(self):
        login = self.s["product_owner_login"]
        self.assertEqual((login({}), login({"productOwnerLogin": "a-b1"})), (None, "a-b1"))
        for value in ([], {"productOwnerLogin": 3}, {"productOwnerLogin": "-bad"}, {"productOwnerLogin": "a" * 40}):
            with self.subTest(value=value), self.assertRaises(self.Failure):
                login(value)

    def test_listings_and_typed_reads_check_the_shape_of_every_record(self):
        listing = self.s["api_listing"]
        pages = [[{"n": i} for i in range(100)], [{"n": 100}]]
        calls = []
        def fake(*args, **kwargs):
            calls.append(args[1])
            return pages[len(calls) - 1]
        with self.patch_globals(gh=fake):
            self.assertEqual(len(listing("repos/x/issues")), 101)
            pages.append([{"n": 100}])
            self.assertEqual(self.s["sub_issues"](9), [{"n": 100}])
        self.assertEqual(calls[0], "repos/x/issues?per_page=100&page=1")
        self.assertTrue(calls[1].endswith("page=2"))
        self.assertEqual(calls[2], "repos/example/project/issues/9/sub_issues?per_page=100&page=1")
        with self.patch_globals(gh=lambda *a, **k: {"not": "a list"}), self.assertRaises(TypeError):
            listing("repos/x")
        repo = self.s["issue_repository"]
        self.assertEqual(repo({"number": 1, "repository_url": "https://api.github.com/repos/o/n"}), "o/n")
        for url in ("https://example.com/repos/o/n", "https://api.github.com/repos/o", "https://api.github.com/repos/o/n/x",
                    "https://api.github.com/repos//n", 5):
            with self.subTest(url=url), self.assertRaises(self.Failure):
                repo({"number": 1, "repository_url": url})
        kind, labels = self.s["type_name"], self.s["label_names"]
        self.assertEqual((kind({}, 1), kind({"type": None}, 1), kind({"type": {"name": "Task"}}, 1)), (None, None, "Task"))
        for bad in ("Task", {"name": 3}):
            with self.subTest(type=bad), self.assertRaises(TypeError):
                kind({"type": bad}, 1)
        self.assertEqual(labels({"labels": [{"name": "a"}]}, 1), ["a"])
        for bad in ("x", [{"name": 3}]):
            with self.subTest(labels=bad), self.assertRaises(TypeError):
                labels({"labels": bad}, 1)

    def test_a_question_is_recognised_by_issue_type_or_label_and_checked_against_its_statuses(self):
        is_question = self.s["is_question"]
        self.assertTrue(is_question({"number": 1, "type": {"name": "Question"}, "labels": []}))
        self.assertTrue(is_question({"number": 1, "type": None, "labels": [{"name": "question"}]}))
        self.assertFalse(is_question({"number": 1, "type": {"name": "Task"}, "labels": [{"name": "x"}]}))
        refusal = self.s["question_refusal"]
        def record(kind, number=5):
            return lambda n: {"number": number, "type": {"name": kind}, "labels": []}
        for kind, status, expected in (("Question", "Planned", "Refused: #5 is a Question; set Asked."),
                                       ("Task", "Asked", "Refused: #5 isn't a Question; Asked is for Questions."),
                                       ("Question", "Asked", None), ("Task", "Planned", None)):
            with self.subTest(kind=kind, status=status), self.patch_globals(question_record=record(kind)):
                self.assertEqual(refusal(5, status), expected)
        with self.patch_globals(question_record=record("Task", 6)), self.assertRaises(TypeError):
            refusal(5, "Planned")

    def test_question_record_reads_every_label_page_and_refuses_a_missing_cursor(self):
        read = self.s["question_record"]
        def page(nodes, more=False, cursor=None, number=5):
            return {"repository": {"issue": {"number": number, "issueType": {"name": "Task"},
                                             "labels": {"nodes": nodes, "pageInfo": {"hasNextPage": more, "endCursor": cursor}}}}}
        answers, variables = [page([{"name": "a"}], True, "c1"), page([{"name": "b"}])], []
        def fake(query, values, missing=()):
            variables.append(values)
            return answers.pop(0)
        with self.patch_globals(graphql=fake):
            self.assertEqual(read(5), {"number": 5, "type": {"name": "Task"}, "labels": [{"name": "a"}, {"name": "b"}]})
        self.assertEqual((variables[0], variables[1].get("after")), ({"owner": "example", "name": "project", "number": 5}, "c1"))
        with self.patch_globals(graphql=lambda *a, **k: page([], True, "")), self.assertRaisesRegex(self.Failure, "no cursor"):
            read(5)
        with self.patch_globals(graphql=lambda *a, **k: page("x")), self.assertRaises(TypeError):
            read(5)

    def test_closing_prs_requires_a_whole_list_of_pull_requests_in_known_states(self):
        closing = self.s["closing_prs"]
        def answer(nodes, total):
            return {"data": {"repository": {"issue": {"closedByPullRequestsReferences": {"totalCount": total, "nodes": nodes}}}}}
        ok = [{"number": 1, "state": "OPEN"}]
        with self.patch_globals(gh=lambda *a, **k: answer(ok, 1)):
            self.assertEqual(closing(3), ok)
        for nodes, total in ((ok, 2), ("x", 1), ([{"number": 1, "state": "WEIRD"}], 1)):
            with self.subTest(total=total), self.patch_globals(gh=lambda *a, **k: answer(nodes, total)), \
                    self.assertRaises(self.Failure):
                closing(3)
