import contextlib
import io
import itertools
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
HEAD = "a" * 40


def load(root=None):
    with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules), \
            patch.dict(os.environ, {"PROCESS_PROJECT_ROOT": str(root or tempfile.gettempdir())}):
        return runpy.run_path(str(SCRIPTS / "qa-gate-check.py"))


def table(*rows):
    header = ["| Row | Command | Head | Exit | Summary | Result |", "|---|---|---|---|---|---|"]
    return header + ["| " + " | ".join(row) + " |" for row in rows]


def body(head=HEAD, extra=()):
    return "\n".join(["Head: " + head, "Closes #12", "Refs #12", "Lane: fast", ""] + table(
        ["unit", "run", head, "0", "ok", "PASS"], ["G1", "-", head, "0", "ok", "PASS"]) + list(extra))


class Process(subprocess.CompletedProcess):
    pass


class Git:
    """A clone with origin/main, and a PR branch whose head can carry added files."""

    def __init__(self, base):
        self.base = Path(base).resolve()
        self.remote, self.repo = self.base / "remote.git", self.base / "repo"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.remote], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", self.repo], check=True)
        self.git("remote", "add", "origin", str(self.remote))
        self.write("a.txt", "base\n")
        self.commit("base")
        self.git("push", "-q", "origin", "main")
        self.git("fetch", "-q", "origin")

    def git(self, *args):
        done = subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@e.test", *args], cwd=self.repo,
                              capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    def write(self, name, text):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self, message):
        self.git("add", ".")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def branch(self, **files):
        self.git("checkout", "-q", "-b", "pr%d" % len(self.git("branch").splitlines()))
        for name, text in files.items():
            self.write(name.replace("__", "/"), text)
        return self.commit("pr")


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.m = load(self.base)
        self.g = self.m["check"].__globals__

    def patched(self, **values):
        return patch.dict(self.g, values)


class TextChecks(Fixture):
    def test_table_cells_and_body_lines_are_read_the_way_github_renders_them(self):
        cells = self.m["cells"]
        self.assertIsNone(cells("no pipes"))
        self.assertEqual(cells("| a | `b\\|c` | d |"), ["a", "`b\\|c`", "d"])
        self.assertEqual(cells("a | b"), ["a", "b"])
        check_lines = self.m["check_lines"]
        self.assertEqual(check_lines(body(), HEAD), ([], ["12"]))
        text = "Head: %s\nHead: %s\nfixes https://github.com/o/r/issues/4\ncloses #5\n  /Users/me/x\n" % (HEAD, HEAD)
        problems, closed = check_lines(text, HEAD)
        self.assertEqual(closed, ["4", "5"])
        self.assertEqual(problems, ["G20: the body has 2 Head: lines, not 1", "G20: the body has 2 closing lines, not 1",
                                    "G20: the body has no Refs line", "G20: the body has no Lane: line",
                                    "G20: body line 5 names a local path"])
        problems, _ = check_lines("Head: %s\nCloses #1\nRefs #1\nLane: x\n" % ("b" * 40), HEAD)
        self.assertEqual(problems, ["G1: Head: %s is not the PR head %s" % ("b" * 40, HEAD)])

    def test_qa_tables_must_name_each_required_row_once_with_the_head_and_a_passing_result(self):
        check = self.m["check_tables"]
        self.assertEqual(check(body().splitlines(), HEAD, ["unit", "G1"]), [])
        short = HEAD[:8]
        lines = table(["unit", "c", short, "0", "s", "PASS"], ["unit", "c", HEAD, "0", "s", "**FAIL** x"],
                      ["G1", "c", "", "0", "s", "maybe"], ["G2", "c", HEAD, "0", "s", "BLOCKED"],
                      ["G3", "c", HEAD, "0", "ruled \"approved by po\"", "EXEMPT"],
                      ["G4", "c", HEAD, "0", "no ruling", "EXEMPT"], ["G5 extra", "c", HEAD, "0", "s", ""]) + ["", "text | not | a row"]
        problems = check(lines, HEAD, ["unit", "G1", "G6"])
        self.assertEqual(problems, [
            "G2: row unit: short SHA %s is not the PR head %s" % (short, HEAD),
            "G13: row unit is FAIL",
            "G2: row G1: Head (empty) is not the PR head %s" % HEAD,
            "G12: row G1: Result maybe isn't one of PASS, FAIL, BLOCKED, EXEMPT",
            "G13: row G2 is BLOCKED",
            "G13: row G4 is EXEMPT without a quoted ruling",
            "G12: row G5: Result (empty) isn't one of PASS, FAIL, BLOCKED, EXEMPT",
            "G12: no QA row for G6", "G12: row unit appears 2 times"])
        self.assertEqual(check(["nothing"], HEAD, []), ["G20: the body has no QA table (Row | Command | Head | Exit | Summary | Result)"])
        self.assertEqual(check(table(["u", "c", HEAD, "0", "s"]), HEAD, []),
                          ["G12: row u: Result (empty) isn't one of PASS, FAIL, BLOCKED, EXEMPT"])


class Processes(Fixture):
    def test_subprocess_results_are_text_or_bad_input_naming_the_command_without_the_checkout(self):
        run = self.m["run"]
        code, out, err = run(["sh", "-c", "echo out; echo err >&2; exit 1"], codes=(0, 1))
        self.assertEqual((code, out, err), (1, "out\n", "err\n"))
        self.assertEqual(run(["printf", "x"], raw=True)[1], b"x")
        for args, text in ((["sh", "-c", "echo oops >&2; exit 3"], "sh -c echo oops >&2; exit 3 exited 3: oops"),
                           (["git", "-C", "/secret/checkout", "no-such-command"], "git no-such-command exited"),
                           (["no-such-program-xyz"], "no-such-program-xyz can't be run")):
            with self.subTest(args=args), self.assertRaises(self.m["BadInput"]) as caught:
                run(args)
            self.assertIn(text, str(caught.exception))
        self.assertEqual(self.m["first_line"]("\n\n"), "no output")
        self.assertEqual(self.m["first_line"]("a\nb"), "a")
        self.assertEqual(self.m["parse"]('{"a": 1}', "x"), {"a": 1})
        with self.assertRaises(self.m["BadInput"]) as caught:
            self.m["parse"]("{", "gh pr view")
        self.assertEqual(str(caught.exception), "gh pr view isn't JSON")
        with self.patched(run=lambda args: (0, '[1, 2]', "")):
            self.assertEqual(self.m["gh"]("pr", "view", "1"), [1, 2])
        need = self.m["need"]
        self.assertEqual(need({}, dict, "x"), {})
        for value, kind, text in ((True, str, "isn't text"), ([], dict, "isn't an object"), ({}, list, "isn't a list")):
            with self.assertRaises(self.m["BadInput"]) as caught:
                need(value, kind, "thing")
            self.assertEqual(str(caught.exception), "thing " + text)
        with self.assertRaises(self.m["BadInput"]):
            self.m["project_json"]("[]", "p")
        with self.assertRaises(self.m["BadInput"]) as caught:
            self.m["project_json"]("{", "p")
        self.assertIn("p can't be read", str(caught.exception))

    def test_a_stop_signal_is_taken_once_and_names_the_first_signal_sent(self):
        interrupted = self.m["interrupted"]
        with self.patched(STOP_TURNS=itertools.count(), stop_events=None), patch.object(signal, "pthread_sigmask") as mask:
            with self.assertRaises(self.m["Interrupted"]) as caught:
                interrupted(signal.SIGHUP, None)
            self.assertEqual(caught.exception.args[0], signal.SIGHUP)
            self.assertIsNone(interrupted(signal.SIGINT, None))
            mask.assert_called_once()
        events = SimpleNamespace(control=lambda changes, count, timeout: [SimpleNamespace(ident=signal.SIGINT)])
        with self.patched(STOP_TURNS=itertools.count(), stop_events=events), patch.object(signal, "pthread_sigmask"):
            with self.assertRaises(self.m["Interrupted"]) as caught:
                interrupted(signal.SIGTERM, None)
            self.assertEqual(caught.exception.args[0], signal.SIGINT)

    def test_a_runner_group_is_stopped_on_signal_killed_on_timeout_and_left_alone_when_gone(self):
        stoppable = self.m["stoppable"]
        self.assertEqual(stoppable(["sh", "-c", "echo hi; echo no >&2"], 10), (0, b"hi\n", b"no\n"))
        started = []
        original = subprocess.Popen

        def tracked(*args, **kwargs):
            started.append(original(*args, **kwargs))
            return started[-1]
        with patch.object(subprocess, "Popen", tracked), self.assertRaises(subprocess.TimeoutExpired):
            stoppable(["sleep", "30"], 0.2)
        self.assertEqual(started[-1].returncode, -signal.SIGKILL)
        real = original.communicate
        calls = []

        def interrupt_first(self_, *args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise self.m["Interrupted"](signal.SIGTERM)
            return real(self_, *args, **kwargs)
        with patch.object(subprocess, "Popen", tracked), patch.object(original, "communicate", interrupt_first):
            with self.assertRaises(self.m["Interrupted"]):
                stoppable(["sleep", "30"], 10)
        self.assertEqual(started[-1].returncode, -signal.SIGTERM)
        done = original(["true"], start_new_session=True)
        done.wait()
        self.m["group"](done.pid, signal.SIGTERM)  # a group with no member left needs no signal
        with patch.object(os, "killpg", side_effect=PermissionError):
            self.m["group"](1, signal.SIGTERM)
        stubborn = original([sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN);"
                             "print('up', flush=True); time.sleep(30)"], start_new_session=True, stdout=subprocess.PIPE)
        self.assertEqual(stubborn.stdout.readline(), b"up\n")
        with self.patched(STOP_WAIT=0.2):
            self.m["ended"](stubborn, signal.SIGTERM)
        self.assertEqual(stubborn.returncode, -signal.SIGKILL)
        stubborn.stdout.close()


class ProjectValues(Fixture):
    def project(self, value):
        folder = self.base / "checkout"
        (folder / ".process").mkdir(parents=True, exist_ok=True)
        path = folder / ".process/project.json"
        path.write_text(value if isinstance(value, str) else json.dumps(value))
        return str(folder)

    def test_repository_comes_from_the_checkout_project_or_from_gh_and_unusable_files_are_refused(self):
        repository = self.m["repository"]
        root = self.project({"repository": {"slug": "o/r", "defaultBranch": "trunk"}})
        self.assertEqual(repository(root), ("o/r", "trunk"))
        root = self.project({})
        view = {"nameWithOwner": "x/y", "defaultBranchRef": {"name": "main"}}
        with self.patched(gh=lambda *args: view):
            self.assertEqual(repository(root), ("x/y", "main"))
        for value, text in (("{", "can't be read"), ("[]", "isn't an object"),
                            ({"repository": {"slug": 1, "defaultBranch": "m"}}, "repository.slug isn't text"),
                            ({"repository": []}, "project.json repository isn't an object")):
            with self.subTest(text=text), self.assertRaises(self.m["BadInput"]) as caught:
                repository(self.project(value))
            self.assertIn(text, str(caught.exception))
        for broken in ({"defaultBranchRef": None}, {"defaultBranchRef": {"name": 3}, "nameWithOwner": "a/b"}):
            with self.patched(gh=lambda *args: broken), self.assertRaises(self.m["BadInput"]):
                repository(self.project({}))
        with self.assertRaises(self.m["BadInput"]) as caught:
            repository(str(self.base / "absent"))
        self.assertIn("can't be read", str(caught.exception))
        project = Path(self.project({})) / ".process/project.json"
        project.unlink()
        os.mkfifo(project)
        with self.assertRaises(self.m["BadInput"]) as caught:
            repository(str(project.parent.parent))
        self.assertIn("not a regular file", str(caught.exception))
        project.unlink()
        project.write_bytes(b"\xff\xfe")
        with self.assertRaises(self.m["BadInput"]):
            repository(str(project.parent.parent))

    def test_required_rows_follow_the_closed_tasks_stream_labels_and_finished_statuses_are_listed(self):
        ids, required = self.m["ids"], self.m["qa_matrix_ids"]
        self.assertEqual(ids({"gate": [{"id": "G1"}]}, "gate"), ["G1"])
        self.assertEqual(ids({}, "gate"), [])
        for project in ({"gate": [{"id": 1}]}, {"gate": [1]}, {"gate": {}}):
            with self.assertRaises(self.m["BadInput"]):
                ids(project, "gate")
        flat = {"matrix": [{"id": "a"}, {"id": "b"}]}
        self.assertEqual(required(flat, [], "o/r"), ["a", "b"])
        streamed = {"matrix": [{"id": "ui", "stream": "web"}, {"id": "api", "stream": "svc"}, {"id": "all"}],
                    "labels": {"stream": ["stream:web", "stream:svc"]}}
        issue = {"labels": [{"name": "stream:web"}, {"name": "bug"}]}
        seen = []
        with self.patched(gh=lambda *args: seen.append(args) or issue):
            self.assertEqual(required(streamed, ["12"], "o/r"), ["ui"])
            self.assertEqual(required(streamed, [], "o/r"), [])
        self.assertEqual(seen, [("api", "repos/o/r/issues/12")])
        with self.patched(gh=lambda *args: {"labels": [1]}), self.assertRaises(self.m["BadInput"]):
            required(streamed, ["12"], "o/r")
        finished = self.m["finished"]
        self.assertEqual(finished({}), [])
        self.assertEqual(finished({"tracker": {"completion": {"finished": ["Done"]}}}), ["Done"])
        with self.assertRaises(self.m["BadInput"]):
            finished({"tracker": {"completion": {"finished": [1]}}})


class GitChecks(Fixture):
    def test_added_lines_closing_issues_and_merge_state_are_read_from_git_and_the_pr(self):
        repo = Git(self.base / "g1")
        head = repo.branch(**{"docs__a.md": "see /Users/me/file\nfine\n", "docs__b.md": "/home/x\n"})
        root = str(repo.repo)
        self.assertEqual(self.m["check_added_paths"](root, "main", head),
                         ["G16: docs/a.md adds a local path", "G16: docs/b.md adds a local path"])
        self.assertEqual(self.m["check_merge"](root, head, "main", "MERGEABLE"), [])
        repo.git("checkout", "-q", "main")
        repo.write("docs/a.md", "main version\n")
        repo.commit("main edits")
        repo.git("push", "-q", "origin", "main")
        repo.git("fetch", "-q", "origin")
        problems = self.m["check_merge"](root, head, "main", "CONFLICTING")
        self.assertEqual(problems, ["G18: GitHub reports CONFLICTING, not MERGEABLE",
                                    "G18: %s doesn't merge into origin/main without conflict" % head])
        closing = self.m["check_closing"]
        pull = {"baseRefName": "main", "closingIssuesReferences": [{"number": 12}]}
        self.assertEqual(closing(pull, ["12"], "main"), [])
        self.assertEqual(closing(pull, ["12", "3"], "main"), ["DoC 9: GitHub closes #12, but the body's closing lines name #12, #3"])
        self.assertEqual(closing(dict(pull, closingIssuesReferences=[]), [], "main"), [])
        self.assertEqual(closing(dict(pull, closingIssuesReferences=[]), ["4"], "main"),
                         ["DoC 9: GitHub closes nothing, but the body's closing lines name #4"])
        self.assertEqual(closing(dict(pull, baseRefName="other"), ["99"], "main"), [])
        with self.assertRaises(self.m["BadInput"]):
            closing({"baseRefName": "main"}, [], "main")

    def test_the_queue_replay_must_merge_this_pr_cleanly_at_its_full_head(self):
        def module(records, heads, fail=None):
            fake = SimpleNamespace()
            fake.replay = lambda scratch, base_name, base, prs, found: "ok"

            def simulate(root):
                if fail:
                    raise fail
                fake.replay(None, "main", "b", [], heads)
                for record in records:
                    fake.print(record)
            fake.simulate = simulate
            return fake
        check = self.m["check_queue"]
        clean = ["#5 aaaaaaa replay=clean"]
        cases = [
            (module(clean, {5: HEAD}), []),
            (module(clean, {6: HEAD}), ["isn't in the replay"]),
            (module([], {5: HEAD}), ["isn't in the replay"]),
            (module(clean, {5: "b" * 40}), ["replayed " + "b" * 40]),
            (module(["#5 aaaaaaa replay=conflict x"], {5: HEAD}), ["replay=conflict x"]),
            (module(clean + clean, {5: HEAD}), ["replay=clean"]),
        ]
        for fake, text in cases:
            with self.subTest(text=text), self.patched(queue_sim=lambda fake=fake: fake):
                found = check("/root", 5, HEAD)
                if text:
                    self.assertEqual(len(found), 1)
                    self.assertIn("G18, DoC 8: queue-sim doesn't merge #5 cleanly at %s (" % HEAD, found[0])
                    self.assertIn(text[0], found[0])
                else:
                    self.assertEqual(found, [])
        for error, text in ((OSError(2, "gone"), "queue-sim: gone"), (RuntimeError("boom"), "queue-sim: boom")):
            with self.patched(queue_sim=lambda error=error: module([], {}, error)), self.assertRaises(self.m["BadInput"]) as caught:
                check("/root", 5, HEAD)
            self.assertEqual(str(caught.exception), text)
        loaded = self.m["queue_sim"]()
        self.assertTrue(callable(loaded.simulate))
        with patch("importlib.util.spec_from_file_location", side_effect=OSError(2, "missing")):
            with self.assertRaises(self.m["BadInput"]) as caught:
                self.m["queue_sim"]()
        self.assertEqual(str(caught.exception), "queue-sim: missing")
        with patch("importlib.util.spec_from_file_location", side_effect=ValueError("bad")):
            with self.assertRaises(self.m["BadInput"]) as caught:
                self.m["queue_sim"]()
        self.assertEqual(str(caught.exception), "queue-sim: can't be loaded: bad")


class Hosted(Fixture):
    def checks_run(self, out, code=0, err=""):
        return lambda args, codes=(0,), raw=False: (code, out, err)

    def test_scanning_reads_the_checks_alerts_and_threads_and_may_excuse_a_billing_refusal(self):
        passing = [{"name": "CodeQL", "bucket": "pass"}, {"name": "build", "bucket": "pass"}]
        threads = {"data": {"repository": {"pullRequest": {"reviewThreads": {
            "nodes": [{"isResolved": True}], "pageInfo": {"hasNextPage": False, "endCursor": None}}}}}}

        def gh(*args):
            return threads if args[:2] == ("api", "graphql") else []
        with self.patched(run=self.checks_run(json.dumps(passing)), gh=gh):
            self.assertEqual(self.m["check_scanning"]("5", "o/r", HEAD), [])
        with self.patched(run=self.checks_run("", 1, "no checks reported on the 'x' branch"), gh=gh):
            self.assertEqual(self.m["check_scanning"]("5", "o/r"), ["G19: the head has no checks"])
        with self.patched(run=self.checks_run("", 4, "auth needed"), gh=gh), self.assertRaises(self.m["BadInput"]) as caught:
            self.m["check_scanning"]("5", "o/r")
        self.assertEqual(str(caught.exception), "gh pr checks exited 4: auth needed")
        with self.patched(run=self.checks_run("{}"), gh=gh), self.assertRaises(self.m["BadInput"]):
            self.m["check_scanning"]("5", "o/r")
        failing = [{"name": "CodeQL", "bucket": "fail"}, {"name": "build", "bucket": "pass"}]
        alerts = [{"number": 1}]
        pages = {"data": {"repository": {"pullRequest": {"reviewThreads": {
            "nodes": [{"isResolved": False}], "pageInfo": {"hasNextPage": True, "endCursor": "c1"}}}}}}
        last = json.loads(json.dumps(pages))
        last["data"]["repository"]["pullRequest"]["reviewThreads"].update(pageInfo={"hasNextPage": False, "endCursor": None})
        answers = iter([alerts, pages, last])
        with self.patched(gh=lambda *args: next(answers)):
            self.assertEqual(self.m["scanning_problems"]("5", "o/r", HEAD, failing),
                             ["G19: check CodeQL is fail", "G19: 1 code-scanning alerts are open",
                              "G19: 2 review threads are unresolved"])
        with self.patched(gh=lambda *args: alerts):
            self.assertEqual(self.m["scanning_problems"]("5", "o/r", HEAD, failing, threads=False),
                             ["G19: check CodeQL is fail", "G19: 1 code-scanning alerts are open"])
        excused = iter([[], threads])
        with self.patched(billing_disabled=lambda slug, head, names, read: {"CodeQL"}, gh=lambda *args: next(excused)):
            self.assertEqual(self.m["scanning_problems"]("5", "o/r", HEAD, failing, True), [])
        again = json.loads(json.dumps(pages))
        again["data"]["repository"]["pullRequest"]["reviewThreads"]["pageInfo"]["endCursor"] = "c1"
        looping = iter([pages, again, pages])
        with self.patched(gh=lambda *args: next(looping)), self.assertRaises(self.m["BadInput"]) as caught:
            self.m["review_threads"]("5", "o/r")
        self.assertIn("review-thread cursor c1 twice", str(caught.exception))
        with self.patched(gh=lambda *args: {}), self.assertRaises(self.m["BadInput"]):
            self.m["review_threads"]("5", "o/r")

    def test_billing_exemption_walks_pages_and_refuses_an_inventory_that_changes(self):
        refusal = self.m["BILLING_REFUSAL"]

        def check(run_id, **fields):
            return dict({"id": run_id, "head_sha": HEAD, "name": "CodeQL", "status": "completed", "conclusion": "failure",
                         "app": {"slug": "github-advanced-security"}, "output": {"annotations_count": 1}}, **fields)

        def reader(*answers):
            queue = list(answers)
            return lambda *args: queue.pop(0)
        annotation = [{"annotation_level": "failure", "message": refusal + ". Please check the 'Billing & plans' section in your settings."}]
        found = self.m["billing_disabled"]("o/r", HEAD, {"CodeQL"}, reader(
            {"check_runs": [check(1), check(2, name="other", conclusion="success")], "total_count": 2}, annotation))
        self.assertEqual(found, {"CodeQL"})
        full = [check(n, name="x", conclusion="success") for n in range(10, 110)]
        found = self.m["billing_disabled"]("o/r", HEAD, {"CodeQL"}, reader(
            {"check_runs": full, "total_count": 101}, {"check_runs": [check(500)], "total_count": 101}, annotation),
            expected_runs={"CodeQL": {500}})
        self.assertEqual(found, {"CodeQL"})
        for answers in ([{"check_runs": [check(1)], "total_count": 5}],
                        [{"check_runs": [check(0)], "total_count": 1}],
                        [{"check_runs": [check(1), check(1)], "total_count": 2}],
                        [{"check_runs": [check(True)], "total_count": 1}]):
            with self.assertRaises(self.m["BadInput"]):
                self.m["billing_disabled"]("o/r", HEAD, {"CodeQL"}, reader(*answers, annotation))
        wrong = [{"annotation_level": "notice", "message": refusal}]
        self.assertEqual(self.m["billing_disabled"]("o/r", HEAD, {"CodeQL"}, reader(
            {"check_runs": [check(1)], "total_count": 1}, wrong)), set())
        self.assertEqual(self.m["billing_disabled"]("o/r", HEAD, {"CodeQL"}, reader(
            {"check_runs": [check(1)], "total_count": 1}, annotation), expected_runs={"CodeQL": {2}}), set())

    def test_open_blockers_must_have_a_finished_tracker_status_and_the_delivery_check_must_exit_zero(self):
        blockers = [{"number": 1, "state": "closed"}, {"number": 2, "state": "open"}, {"number": 3, "state": "open"},
                    {"number": 4, "state": "open"}]
        views = {"2": {"projectItems": [{"status": {"name": "Done"}}]}, "3": {"projectItems": [{"status": {"name": "Todo"}}]},
                 "4": {"projectItems": None}}

        def gh(*args):
            return blockers if args[0] == "api" else views[args[2]]
        with self.patched(gh=gh):
            self.assertEqual(self.m["check_blockers"](["9"], "o/r", ["Done"]),
                             ["G29: blocker #3 is open with status Todo", "G29: blocker #4 is open with status none"])
            self.assertEqual(self.m["check_blockers"](["9", "8"], "o/r", ["Done"]), [])
        root = self.base / "root"
        (root / ".process/scripts").mkdir(parents=True)
        check = self.m["check_delivery"]
        self.assertEqual(check(str(root), "5", []), ["G17: no delivery check (.process/scripts/delivery-check, "
                                                      ".claude/scripts/delivery-check.sh)"])
        script = root / ".process/scripts/delivery-check"
        script.write_text('echo "$@" > "%s"\nexit "${EXIT:-0}"\n' % (self.base / "args"))
        self.assertEqual(check(str(root), "5", ["--red", "abc1234", "--", "t"]), [])
        self.assertEqual((self.base / "args").read_text(), "5 --red abc1234 -- t\n")
        script.write_text("exit 6\n")
        self.assertEqual(check(str(root), "5", []), ["G17: .process/scripts/delivery-check 5 exited 6"])


class Runners(Fixture):
    def test_changed_runners_and_scripts_name_the_runners_to_try_and_unsafe_archives_are_refused(self):
        self.assertEqual(self.m["runners"]([".process/scripts/tests/run_a.py", ".process/scripts/new-thing.py",
                                            ".claude/scripts/other.sh", "docs/x.md", ".process/scripts/new-thing"]),
                         [".process/scripts/tests/run_a.py", ".process/scripts/tests/run_new_thing.py",
                          ".claude/scripts/tests/run_other.py"])
        self.assertTrue(self.m["safe_archive_name"]("a/b"))
        for name in ("", "/abs", "a/../b", "..\\x"):
            self.assertFalse(self.m["safe_archive_name"](name))
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as tar:
            def add(name, data=b"x", kind=tarfile.REGTYPE, link=""):
                info = tarfile.TarInfo(name)
                info.type, info.linkname, info.size = kind, link, len(data) if kind == tarfile.REGTYPE else 0
                tar.addfile(info, io.BytesIO(data) if kind == tarfile.REGTYPE else None)
            add("dir", kind=tarfile.DIRTYPE)
            add("real.txt")
            add("alias", kind=tarfile.SYMTYPE, link="real.txt")
            add("deep/alias", kind=tarfile.SYMTYPE, link="../real.txt")
            add("dangling", kind=tarfile.SYMTYPE, link="nowhere")
            add("absolute", kind=tarfile.SYMTYPE, link="/etc/passwd")
            add("escape/x", kind=tarfile.SYMTYPE, link="../../outside")
            add("../evil")
            add("real.txt")
            add("fifo", kind=tarfile.FIFOTYPE)
        buffer.seek(0)
        with tarfile.open(fileobj=buffer) as tar:
            plan, refused = self.m["archive_members"](tar)
        self.assertEqual([m.name for m in plan], ["dir", "real.txt", "alias", "deep/alias"])
        self.assertTrue(all(m.isreg() for m in plan[1:]))
        self.assertEqual(refused, ["dangling", "absolute", "escape/x", "../evil", "real.txt", "fifo"])

    def test_runner_results_need_exit_zero_and_an_ok_line_and_each_failure_is_named(self):
        repo = Git(self.base / "r1")
        ok = "import sys\nprint('OK')\n"
        head = repo.branch(**{".process__scripts__tests__run_good.py": ok,
                              ".process__scripts__tests__run_bad.py": "print('FAILED')\n",
                              ".process__scripts__tests__run_silent.py": "print('fine')\n",
                              ".process__scripts__tests__run_crash.py": "raise SystemExit(3)\n",
                              ".process__scripts__tool.py": "x = 1\n", "notes.md": "no runner\n"})
        root = str(repo.repo)
        problems = self.m["check_runners"](root, "main", head)
        self.assertEqual(sorted(problems), [
            "G8: runner .process/scripts/tests/run_bad.py failed on python3",
            "G8: runner .process/scripts/tests/run_crash.py failed on python3",
            "G8: runner .process/scripts/tests/run_silent.py failed on python3"])
        self.assertEqual(self.m["check_runners"](root, "main", repo.git("rev-parse", "main")), [])
        with self.patched(INTERPRETERS=("python3",), runs_ok=lambda python, path: False):
            self.assertEqual(len(self.m["check_runners"](root, "main", head)), 4)
        with self.patched(archive_members=lambda tar: ([], ["../evil"])):
            self.assertEqual(self.m["check_runners"](root, "main", head),
                             ["G8: the archive of %s holds an unsafe member ../evil" % head])
        with self.patched(archive_members=lambda tar: (_ for _ in ()).throw(tarfile.TarError("cut"))):
            with self.assertRaises(self.m["BadInput"]) as caught:
                self.m["check_runners"](root, "main", head)
        self.assertIn("can't be unpacked: cut", str(caught.exception))
        runner = self.base / "run.py"
        runner.write_text("print('OK 3 tests')\n")
        self.assertTrue(self.m["runs_ok"]("python3", str(runner)))
        runner.write_text("import time\ntime.sleep(5)\n")
        with self.patched(RUNNER_TIMEOUT=0.2):
            self.assertFalse(self.m["runs_ok"]("python3", str(runner)))
        self.assertFalse(self.m["runs_ok"]("no-such-python-xyz", str(runner)))


class WholeRun(Fixture):
    def setUp(self):
        super().setUp()
        self.repo = Git(self.base / "whole")
        self.repo.write(".process/project.json", json.dumps({
            "repository": {"slug": "o/r", "defaultBranch": "main"}, "matrix": [{"id": "unit"}], "gate": [{"id": "G1"}],
            "tracker": {"completion": {"finished": ["Done"]}}}))
        self.repo.commit("project")
        self.repo.git("push", "-q", "origin", "main")
        self.repo.git("fetch", "-q", "origin")
        self.head = self.repo.branch(**{"docs__x.md": "fine\n"})
        self.repo.git("push", "-q", "origin", "HEAD:refs/heads/feature")
        self.root = str(self.repo.repo)
        self.pr = {"headRefOid": self.head, "body": body(self.head), "mergeable": "MERGEABLE", "baseRefName": "main",
                   "closingIssuesReferences": [{"number": 12}]}

    def patches(self, **extra):
        scanning = lambda number, slug, head, billing: []
        values = dict(gh=lambda *args: self.pr if args[:2] == ("pr", "view") else [],
                      check_queue=lambda root, number, head: [], check_scanning=scanning,
                      check_blockers=lambda closed, slug, statuses: [])
        values.update(extra)
        return self.patched(**values)

    def test_a_clean_pr_passes_every_scripted_line_and_a_changed_head_or_body_is_refused(self):
        with self.patches():
            head, problems = self.m["check"]("5", [], self.root, delivery=False)
        self.assertEqual((head, problems), (self.head, []))
        self.pr["body"] = body(self.head).replace("Lane: fast", "") + "\n/Users/me/x"
        with self.patches():
            head, problems = self.m["check"]("5", [], self.root, delivery=False)
        self.assertEqual(problems[:2], ["G20: the body has no Lane: line", "G20: body line 10 names a local path"])
        self.pr["body"] = body(self.head)
        views = []

        def gh(*args):
            views.append(args)
            if len(views) > 1:
                return {"headRefOid": self.head, "body": "changed"}
            return self.pr
        with self.patches(gh=gh), self.assertRaises(self.m["BadInput"]) as caught:
            self.m["check"]("5", [], self.root, delivery=False, expected=self.head)
        self.assertIn("head or body changed during the QA gate check", str(caught.exception))
        for bad, text in (("short", "gave no head SHA"), (None, "gave no head SHA")):
            with self.patches(gh=lambda *args, bad=bad: dict(self.pr, headRefOid=bad)), self.assertRaises(self.m["BadInput"]) as caught:
                self.m["check"]("5", [], self.root, delivery=False)
            self.assertIn(text, str(caught.exception))
        with self.patches(), self.assertRaises(self.m["BadInput"]) as caught:
            self.m["check"]("5", [], self.root, delivery=False, expected="b" * 40)
        self.assertIn("expected head", str(caught.exception))

    def run_checked(self, argv, **extra):
        out, err = io.StringIO(), io.StringIO()
        with self.patches(**extra), patch.object(sys, "stdout", out), patch.object(sys, "stderr", err):
            code = self.m["checked"](argv, self.root)
        return code, out.getvalue(), err.getvalue()

    def test_arguments_decide_the_delivery_check_and_the_exit_code_with_its_report_lines(self):
        code, out, err = self.run_checked(["5", "--no-delivery-check"])
        self.assertEqual((code, err), (0, ""))
        lines = out.splitlines()
        self.assertEqual(lines[0], "PR #5: every scripted gate line passes at %s" % self.head)
        self.assertEqual(lines[1], "G17: off (--no-delivery-check)")
        self.assertTrue(lines[2].startswith("needs QA: G3, G4"))
        self.assertTrue(lines[3].startswith("needs QA (definition of complete): 1, 3"))
        self.pr["mergeable"] = "CONFLICTING"
        code, out, err = self.run_checked(["--expected-head", self.head, "5", "--no-delivery-check"])
        self.assertEqual(code, 1)
        self.assertEqual(out.splitlines()[0], "G18: GitHub reports CONFLICTING, not MERGEABLE")
        for argv in ([], ["x"], ["5", "--red"], ["5", "--red", "zz", "--", "t"], ["5", "--red", "abc1234", "x", "t"],
                     ["5", "--no-delivery-check", "--red", "abc1234", "-- ", "t"]):
            with self.subTest(argv=argv):
                code, out, err = self.run_checked(argv)
                self.assertEqual((code, err), (2, self.m["USAGE"] + "\n"))
        code, out, err = self.run_checked(["--expected-head", "short", "5"])
        self.assertEqual((code, err), (2, "qa-gate-check: --expected-head requires a full SHA and PR number\n"))
        code, out, err = self.run_checked(["5", "--no-delivery-check"], gh=lambda *a: (_ for _ in ()).throw(
            self.m["BadInput"]("gh is down")))
        self.assertEqual((code, err), (2, "qa-gate-check: gh is down\n"))
        self.pr["mergeable"] = "MERGEABLE"
        code, out, err = self.run_checked(["5", "--red", "abc1234", "--", "t"])
        self.assertEqual(code, 1)
        self.assertIn("G17: no delivery check", out)

    def test_leftover_locks_are_reported_and_a_stop_signal_ends_the_run_with_its_exit_code(self):
        folder, found = self.m["earlier_locks"](self.root)
        self.assertEqual(Path(folder), Path(self.root) / ".git/refs/remotes/origin")
        self.assertEqual(found, [])
        lock = Path(folder) / "main.lock"
        lock.write_text("held")
        folder, found = self.m["earlier_locks"](self.root)
        self.assertEqual(found, ["main.lock"])
        err = io.StringIO()
        with patch.object(sys, "stderr", err):
            self.m["report_left"](folder, found + ["gone.lock"])
        self.assertEqual(err.getvalue(), "qa-gate-check: refs/remotes/origin/main.lock was there before this run; left in place\n")
        lock.unlink()

        def main(**extra):
            out, err = io.StringIO(), io.StringIO()
            env = {"PROCESS_PROJECT_ROOT": self.root}
            with self.patches(**extra), patch.object(signal, "signal"), patch.dict(os.environ, env), \
                    patch.object(sys, "stdout", out), patch.object(sys, "stderr", err), \
                    patch.object(self.m["main"].__globals__["select"], "kevent", create=True), \
                    patch.object(self.m["main"].__globals__["select"], "KQ_FILTER_SIGNAL", -6, create=True), \
                    patch.object(self.m["main"].__globals__["select"], "KQ_EV_ADD", 1, create=True), \
                    patch.object(self.m["main"].__globals__["select"], "kqueue", create=True, side_effect=None) as kq:
                kq.return_value.control.return_value = []
                return self.m["main"](["5", "--no-delivery-check"]), out.getvalue(), err.getvalue()
        code, out, err = main()
        self.assertEqual((code, err), (0, ""))
        code, out, err = main(checked=lambda argv, root: (_ for _ in ()).throw(self.m["Interrupted"](signal.SIGTERM)))
        self.assertEqual((code, err), (128 + signal.SIGTERM, "qa-gate-check: interrupted by SIGTERM\n"))
        code, out, err = main(checked=lambda argv, root: (_ for _ in ()).throw(self.m["BadInput"]("nope")))
        self.assertEqual((code, err), (2, "qa-gate-check: nope\n"))
        with patch.dict(os.environ, {"PROCESS_PROJECT_ROOT": "relative"}), patch.object(signal, "signal"):
            with patch.object(sys, "stderr", io.StringIO()) as shown:
                self.assertEqual(self.m["main"]([]), 2)
        self.assertIn("PROCESS_PROJECT_ROOT must name an absolute checkout", shown.getvalue())


if __name__ == "__main__":
    unittest.main()
