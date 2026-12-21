"""launch-rules takes one live admission snapshot of PRs, Tasks, load, SQL, heavy slots, API budget and hot files."""
import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
TRACKER = {"owner": "org", "number": 5, "statusField": "Status"}
PROJECT = {"repository": {"host": "github", "slug": "org/repo"}, "tracker": TRACKER, "director": {}}
LIMITS = {"openPrLimit": 3, "apiFloorPoints": 1000}


from launched import past_interpreter  # noqa: E402


def page(nodes, more=False, cursor=None):
    return {"pageInfo": {"hasNextPage": more, "endCursor": cursor}, "nodes": nodes}


class LaunchRulesBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        (self.tmp / ".process").mkdir()
        (self.tmp / ".process/project.json").write_text(json.dumps(PROJECT))
        with patch.dict(os.environ, PROCESS_PROJECT_ROOT=str(self.tmp)), patch.object(sys, "path", sys.path.copy()), \
                patch.dict(sys.modules):
            self.lr = runpy.run_path(str(SCRIPTS / "launch-rules.py"))
        self.globals = self.lr["main"].__globals__
        self.ready, self.state, self.heavy, self.hot = (self.globals[k] for k in ("READY", "STATE", "HEAVY", "HOT"))
        self.Failure = self.lr["Failure"]

    def patched(self, **values):
        return patch.dict(self.globals, values)

    def graphql(self, prs=(), links=None, items=None, rate=None):
        """A fake gh answering the PR, closing-link, project-item and rate-limit queries; `calls` records each page."""
        self.calls = []
        links, items = links or {}, items or {}

        def gh(*args, timeout=None):
            fields = dict(word.split("=", 1) for word in args if "=" in word and not word.startswith("query="))
            query = next(word for word in args if word.startswith("query="))
            self.calls.append((query[6:20], fields))
            if "rateLimit{remaining}" in query:
                return rate
            if "pullRequests" in query:
                return {"data": {"repository": {"pullRequests": page(list(prs))}}}
            if "closingIssuesReferences" in query:
                return {"data": {"node": {"closingIssuesReferences": page([{"id": i} for i in links.get(fields["id"], [])])}}}
            return {"data": {"node": {"projectItems": page(items.get(fields["id"], []))}}}
        return patch.object(self.ready, "gh", gh)


class GraphqlShapeTests(LaunchRulesBase):
    def test_external_json_is_accepted_only_in_the_expected_shape_without_echoing_it(self):
        need, result, connection, identity = (self.lr[k] for k in ("need", "result", "connection", "identity"))
        self.assertEqual(need({"a": 1}, dict), {"a": 1})
        for value, kind in ((True, int), ("1", int), ([], dict), (None, str), (1, bool)):
            with self.subTest(value=value), self.assertRaisesRegex(self.Failure, "^invalid measurement shape$"):
                need(value, kind)
        self.assertEqual(result({"data": {"x": 1}}), {"x": 1})
        for value, message in (({"errors": [{"message": "secret"}], "data": {}}, "incomplete GraphQL response"),
                               ({"data": []}, "invalid measurement shape"), ([], "invalid measurement shape")):
            with self.subTest(value=value), self.assertRaisesRegex(self.Failure, message):
                result(value)
        self.assertEqual(connection(page([{"id": "a"}], True, "c")), ([{"id": "a"}], True, "c"))
        self.assertEqual(connection(page([])), ([], False, None))
        for value, message in ((page([], True, None), "incomplete GraphQL connection"), (page([], True, ""), "incomplete GraphQL connection"),
                               ({"nodes": {}, "pageInfo": {}}, "invalid measurement shape"),
                               ({"nodes": [], "pageInfo": {"hasNextPage": "yes"}}, "invalid measurement shape"),
                               ({"nodes": []}, "invalid measurement shape")):
            with self.subTest(value=value), self.assertRaisesRegex(self.Failure, message):
                connection(value)
        self.assertEqual(identity({"id": "I"}), "I")
        for node in ({"id": ""}, {"id": 4}, {}):
            with self.subTest(node=node), self.assertRaises(self.Failure):
                identity(node)

    def test_pages_follow_cursors_one_connection_at_a_time_and_refuse_a_repeated_page(self):
        pages = self.lr["pages"]
        answers = [{"data": {"node": {"c": page([{"id": 1}, {"id": 2}], True, "p2")}}},
                   {"data": {"node": {"c": page([{"id": 3}], True, "p3")}}},
                   {"data": {"node": {"c": page([{"id": 4}])}}}]
        seen = []

        def gh(*args, timeout=None):
            seen.append((args, timeout))
            return answers[len(seen) - 1]
        with patch.object(self.ready, "gh", gh):
            self.assertEqual([n["id"] for n in pages("Q", {"id": "X"}, "node", "c")], [1, 2, 3, 4])
        self.assertEqual([any(word.startswith("after=") for word in a[0]) for a in seen], [False, True, True])
        self.assertEqual(seen[0][0][:5], ("api", "graphql", "-f", "query=Q", "-f"))
        self.assertEqual(seen[0][1], self.lr["TIMEOUT"])
        looping = {"data": {"node": {"c": page([{"id": 1}], True, "same")}}}
        with patch.object(self.ready, "gh", lambda *a, **k: looping), self.assertRaisesRegex(self.Failure, "repeated GraphQL page"):
            list(pages("Q", {}, "node", "c"))
        with patch.object(self.ready, "gh", lambda *a, **k: {"data": {"node": {"c": page(["not a node"])}}}), \
                self.assertRaisesRegex(self.Failure, "invalid measurement shape"):
            list(pages("Q", {}, "node", "c"))
        with patch.object(self.ready, "gh", lambda *a, **k: {"data": {}}), self.assertRaisesRegex(self.Failure, "invalid measurement shape"):
            list(pages("Q", {}, "node", "c"))


class PullRequestCountTests(LaunchRulesBase):
    def item(self, name, number=5, owner="org"):
        return {"project": {"number": number, "owner": {"login": owner}},
                "fieldValueByName": None if name is None else {"name": name}}

    def test_an_open_pull_request_counts_unless_every_issue_it_closes_is_ready(self):
        open_prs = self.lr["open_prs"]
        prs = [{"id": "P1", "number": 1, "state": "OPEN"}, {"id": "P2", "number": 2, "state": "OPEN"},
               {"id": "P3", "number": 3, "state": "OPEN"}, {"id": "P4", "number": 4, "state": "OPEN"},
               {"id": "P5", "number": 5, "state": "MERGED"}, {"id": "P6", "number": 6, "state": "CLOSED"}]
        links = {"P1": ["I1"], "P2": ["I1", "I2"], "P4": ["I3", "I4"]}
        items = {"I1": [self.item("Done", number=9), self.item("Ready")],
                 "I2": [self.item("Ready", owner="elsewhere"), self.item("In Progress")],
                 "I3": [self.item(None)], "I4": []}
        with self.graphql(prs, links, items):
            self.assertEqual(open_prs(PROJECT), 3)  # P2 has a not-ready issue, P3 closes nothing, P4's issues aren't Ready
        item_queries = [fields["id"] for name, fields in self.calls if fields.get("field") == "Status"]
        self.assertEqual(item_queries, ["I1", "I2", "I3", "I4"])  # each issue's status is read once

    def test_the_repository_tracker_and_pull_requests_must_be_well_formed(self):
        open_prs = self.lr["open_prs"]
        bad_projects = [dict(PROJECT, repository={"host": "gitlab", "slug": "org/repo"}),
                        dict(PROJECT, repository={"host": "github", "slug": "no-slash"}),
                        dict(PROJECT, tracker=dict(TRACKER, owner="")), dict(PROJECT, tracker=dict(TRACKER, statusField=None)),
                        dict(PROJECT, tracker=dict(TRACKER, number=0)), dict(PROJECT, tracker=dict(TRACKER, number="5")),
                        {"tracker": TRACKER}, {"repository": {}, "tracker": TRACKER}]
        for project in bad_projects:
            with self.subTest(project=project), self.graphql([]), self.assertRaises(self.Failure):
                open_prs(project)
        for prs in ([{"id": "P", "number": 0, "state": "OPEN"}], [{"id": "P", "number": 1, "state": "DRAFT"}],
                    [{"id": "P", "number": 1, "state": "OPEN"}, {"id": "Q", "number": 1, "state": "OPEN"}], [{"id": "", "number": 1, "state": "OPEN"}]):
            with self.subTest(prs=prs), self.graphql(prs), self.assertRaises(self.Failure):
                open_prs(PROJECT)
        with self.graphql([]):
            self.assertEqual(open_prs(PROJECT), 0)


class MeasurementTests(LaunchRulesBase):
    def test_the_task_cap_is_the_start_refusal_and_an_unreadable_policy_is_a_failure(self):
        task_cap, set_status_module = self.lr["task_cap"], self.lr["set_status_module"]

        class Limit:
            def __init__(self, answer):
                self.answer = answer

            def start_refusal(self, task, timeout=None):
                if isinstance(self.answer, Exception):
                    raise self.answer
                return (task, timeout, self.answer)
        for answer, expected in (("too many", (7, self.lr["TIMEOUT"], "too many")), (None, (7, self.lr["TIMEOUT"], None))):
            with self.subTest(answer=answer), self.patched(set_status_module=lambda a=answer: Limit(a)):
                self.assertEqual(task_cap(7), expected)
        for error in (KeyError("k"), TypeError(), AttributeError(), ValueError()):
            with self.subTest(error=error), self.patched(set_status_module=lambda e=error: Limit(e)), \
                    self.assertRaisesRegex(self.Failure, "^In Progress Tasks unreadable$"):
                task_cap(7)
        built = []
        with self.patched(TaskLimit=lambda project, gh: built.append((project, gh)) or "limit"):
            self.assertEqual(set_status_module(), "limit")
        self.assertEqual(built[0][0]["repository"]["slug"], "org/repo")
        self.assertIs(built[0][1], self.ready.gh)

    def test_api_budget_machine_load_and_sql_availability_are_read_and_validated(self):
        api_points, machine_load, sql_free = (self.lr[k] for k in ("api_points", "machine_load", "sql_free"))
        with self.graphql(rate={"data": {"rateLimit": {"remaining": 4321}}}):
            self.assertEqual(api_points(), 4321)
        for rate in ({"data": {"rateLimit": {"remaining": -1}}}, {"data": {"rateLimit": {"remaining": "9"}}}, {"data": {}}):
            with self.subTest(rate=rate), self.graphql(rate=rate), self.assertRaises(self.Failure):
                api_points()
        calls = []
        with patch.object(self.heavy, "load_project", lambda path: calls.append(("project", path)) or "runs"), \
                patch.object(self.heavy, "load_settings", lambda environ: "settings"), \
                patch.object(self.heavy, "tuning", lambda runs, settings: "tuned"), \
                patch.object(self.heavy, "current_time", lambda settings: "now"), \
                patch.object(self.heavy, "ceiling", lambda settings, now: (settings, now)), \
                patch("os.getloadavg", return_value=(2.5, 1.0, 1.0)):
            self.assertEqual(machine_load(), (2.5, ("tuned", "now")))
        self.assertEqual(calls, [("project", self.globals["PROJECT"])])
        done = lambda code, out: subprocess.CompletedProcess([], code, out, "")
        for code, out, expected in ((3, "", (0, None)), (0, "free: no SQL pools configured\n", (None, None)),
                                    (0, "free: 2 of 3 pools\n", (2, 3)), (0, "free: 3 of 3 pools", (3, 3))):
            with self.subTest(code=code, out=out), patch.object(subprocess, "run", return_value=done(code, out)) as run:
                self.assertEqual(sql_free(), expected)
        self.assertEqual(past_interpreter(run.call_args.args[0]), [os.path.join(self.globals["HERE"], "sql-lease"), "free"])
        for code, out, message in ((1, "", "SQL availability probe failed"), (0, "garbage", "invalid SQL availability measurement"),
                                   (0, "free: 0 of 3 pools\n", "invalid SQL availability count"),
                                   (0, "free: 4 of 3 pools\n", "invalid SQL availability count")):
            with self.subTest(code=code, out=out), patch.object(subprocess, "run", return_value=done(code, out)), \
                    self.assertRaisesRegex(self.Failure, message):
                sql_free()

    def test_a_heavy_slot_is_free_only_when_one_can_be_taken_and_it_is_released_untouched(self):
        heavy_free = self.lr["heavy_free"]
        folder, other = os.pipe()
        self.addCleanup(lambda: [os.close(fd) for fd in (other,)])

        class Held:
            closed = False

            def close(self):
                Held.closed = True
        held = Held()
        attempts = []
        with patch.object(self.heavy, "load_project", lambda path: "runs"), patch.object(self.heavy, "load_settings", lambda e: "settings"), \
                patch.object(self.heavy, "tuning", lambda runs, settings: "tuned"), \
                patch.object(self.heavy, "lock_path", lambda runs, settings: "/lock"), \
                patch.object(self.heavy, "open_folder", lambda path: folder), \
                patch.object(self.heavy, "attempt", lambda *a, **k: attempts.append((a, k)) or (held, 1, 2)):
            self.assertEqual(heavy_free(), 1)
        self.assertTrue(Held.closed)
        self.assertEqual(attempts[0], ((folder, "tuned", "/lock"), {"reviewer": False}))
        self.assertRaises(OSError, os.fstat, folder)  # the folder descriptor was closed
        folder, other2 = os.pipe()
        self.addCleanup(os.close, other2)
        with patch.object(self.heavy, "load_project", lambda path: "runs"), patch.object(self.heavy, "load_settings", lambda e: "settings"), \
                patch.object(self.heavy, "tuning", lambda runs, settings: "tuned"), \
                patch.object(self.heavy, "lock_path", lambda runs, settings: "/lock"), \
                patch.object(self.heavy, "open_folder", lambda path: folder), \
                patch.object(self.heavy, "attempt", lambda *a, **k: (None, "heavy-lock: held by secret-command", 0)):
            self.assertEqual(heavy_free(), 0)
        self.assertRaises(OSError, os.fstat, folder)

    def test_hot_file_claims_by_other_tasks_are_reported_without_changing_the_directory(self):
        hot_conflicts, Refused = self.lr["hot_conflicts"], self.hot.Refused
        root = self.globals["ROOT"]
        project = {"hotFiles": ["shared/file", "other"]}
        claims = [{"file": "shared/file", "task": 9, "id": 1}, {"file": "shared/file", "task": 4, "id": 2},
                  {"file": "shared/file", "task": 8, "id": 3}, {"file": "other", "task": 9, "id": 4}]
        self.assertEqual(hot_conflicts(4, ["shared/file"], {}), [])
        for bad in ("shared/file", ["ok", 3]):
            with self.subTest(bad=bad), self.assertRaises(self.Failure):
                hot_conflicts(4, [], {"hotFiles": bad})
        self.assertEqual(hot_conflicts(4, ["not/hot"], project), [])
        before = os.getcwd()
        loaded = []
        with patch.object(self.hot, "git", lambda *a: "../common"), \
                patch.object(self.hot, "load", lambda path: loaded.append(path) or claims), \
                patch.object(self.hot, "describe", lambda claim: "claimed by %s with ghp_abcdefghijklmnopqrstuvwxyz0123456789"
                             % claim["task"]), \
                patch.object(self.hot, "stale", lambda claim: claim["id"] == 3):
            found = hot_conflicts(4, ["shared/file", "./shared/../shared/file"], project)
            self.assertEqual(found, ["shared/file: claimed by 9 with [redacted]"])
            self.assertEqual(hot_conflicts(4, ["other"], project), ["other: claimed by 9 with [redacted]"])
        self.assertEqual(os.getcwd(), before)
        self.assertEqual(os.path.basename(loaded[0]), self.hot.STORE)
        with patch.object(self.hot, "git", side_effect=Refused("no repository", 1)), self.assertRaises(Refused):
            hot_conflicts(4, ["other"], project)
        self.assertEqual(os.getcwd(), before)
        self.assertTrue(os.path.isdir(root))


class InputTests(LaunchRulesBase):
    def test_one_diagnostic_line_has_secrets_and_control_characters_removed(self):
        safe = self.lr["safe"]
        self.assertEqual(safe("plain text"), "plain text")
        self.assertEqual(safe("a\nb\tc"), "a\\nb\\tc")
        self.assertEqual(safe("bell\x07 and \x1b[0m end"), "bell\\u0007 and \\u001b[0m end")
        self.assertEqual(safe("x ghp_abcdefghijklmnopqrstuvwxyz0123456789 y"), "x [redacted] y")

    def test_the_command_line_is_a_task_number_with_flags_and_repository_files(self):
        arguments = self.lr["arguments"]
        root = Path(self.globals["ROOT"])
        (root / "sub").mkdir()
        (root / "outside-link").symlink_to(self.tmp.parent)
        self.assertEqual(arguments(["12"]), (12, False, False, []))
        self.assertEqual(arguments(["987654321", "--sql", "--heavy", "--file", "a.py", "--file", "sub/b.py"]),
                         (987654321, True, True, ["a.py", "sub/b.py"]))
        for argv in ([], ["0"], ["01"], ["x"], ["1234567890"], ["5", "--sql", "--sql"], ["5", "--heavy", "--heavy"], ["5", "--file"],
                     ["5", "extra"], ["5", "--file", ""], ["5", "--file", "/etc/passwd"], ["5", "--file", "../escape"],
                     ["5", "--file", "a\nb"], ["5", "--file", "a\tb"], ["5", "--file", "a\x07"], ["5", "--file", "outside-link/x"],
                     ["5", "--unknown"]):
            with self.subTest(argv=argv), self.assertRaisesRegex(self.Failure, "^usage: launch-rules <task>"):
                arguments(argv)

    def test_settings_validate_their_folder_and_file_before_the_legacy_reader(self):
        settings_of = self.lr["settings"]
        folder = self.tmp / "folder"
        read = []
        with patch.object(self.state, "settings_folder", lambda arg: str(folder)), \
                patch.object(self.state, "read_json", lambda path, what: read.append((path, what))), \
                patch.object(self.state, "read_settings", lambda project: ("limits", project)):
            self.assertEqual(settings_of(), ("limits", self.globals["PROJECT"]))
            self.assertEqual(read, [])
            folder.write_text("")
            with self.assertRaisesRegex(self.Failure, "is not a directory"):
                settings_of()
            folder.unlink()
            folder.mkdir()
            (folder / self.state.SETTINGS_FILE).write_text("{}")
            settings_of()
            self.assertEqual(read, [(str(folder / self.state.SETTINGS_FILE), "settings file")])
        measured = self.lr["measured"]
        self.assertEqual((measured(0), measured(2.5)), (0, 2.5))
        for value in (-1, float("nan"), float("inf"), "3", None, [1]):
            with self.subTest(value=value), self.assertRaisesRegex(self.Failure, "invalid numeric measurement"):
                measured(value)


class DecisionTests(LaunchRulesBase):
    def probes(self, **overrides):
        values = dict(open_prs=lambda project: 1, task_cap=lambda task: None, machine_load=lambda: (1.0, 5.0),
                      sql_free=lambda: (1, 2), heavy_free=lambda: 1, api_points=lambda: 5000, hot_conflicts=lambda *a: [])
        values.update(overrides)
        return self.patched(**values)

    def test_failures_and_unmeasurable_inputs_are_reported_with_their_bounds_and_exit_codes(self):
        decide = self.lr["decide"]
        with self.probes():
            self.assertEqual(decide(7, True, True, [], PROJECT, LIMITS), (0, []))
        failing = dict(open_prs=lambda project: 3, task_cap=lambda task: "In Progress cap reached", machine_load=lambda: (9.0, 9.0),
                       sql_free=lambda: (0, None), heavy_free=lambda: 0, api_points=lambda: 10, hot_conflicts=lambda *a: ["f: held"])
        with self.probes(**failing):
            code, lines = decide(7, True, True, ["f"], PROJECT, LIMITS)
        self.assertEqual(code, 1)
        self.assertEqual(lines, ["PR count: 3; limit < 3", "In Progress Tasks: In Progress cap reached; start-task's Task cap",
                                 "load: 9.0; limit < 9.0", "SQL pools: (0, None); free >= 1 (free, capacity)",
                                 "heavy slots: 0; availability >= 1 development slot", "GraphQL budget: 10; floor >= 1000 points",
                                 "hot files: ['f: held']; overlaps <= 0"])
        with self.probes(sql_free=lambda: (None, None), machine_load=lambda: (50.0, None)):
            self.assertEqual(decide(7, True, False, [], PROJECT, LIMITS), (0, []))

        def broken(error):
            def probe(*args):
                raise error
            return probe
        errors = dict(open_prs=broken(self.Failure("secret token")), task_cap=broken(OSError("disk")), machine_load=broken(ValueError()),
                      sql_free=broken(subprocess.TimeoutExpired("sql-lease", 3)), heavy_free=broken(self.heavy.Failure("x")),
                      api_points=broken(RecursionError()), hot_conflicts=broken(self.hot.Refused("held by secret", 1)))
        with self.probes(**errors):
            code, lines = decide(7, True, True, ["f"], PROJECT, LIMITS)
        self.assertEqual(code, 2)
        self.assertEqual([line.split(":")[0] for line in lines], ["PR count", "In Progress Tasks", "load", "SQL pools", "heavy slots",
                                                                   "GraphQL budget", "hot files"])
        self.assertTrue(all("secret" not in line and "disk" not in line for line in lines))
        self.assertTrue(lines[0].endswith("unknown (measurement failed); limit < 3"))
        self.assertIn(self.globals["PROJECT"], lines[2])
        with self.probes(open_prs=lambda project: 9, api_points=broken(self.Failure("x"))):
            self.assertEqual(decide(7, False, False, [], PROJECT, LIMITS)[0], 2)  # an unknown outranks a failure

    def test_main_prints_launch_only_when_every_check_passes(self):
        main = self.lr["main"]
        project_file = Path(self.globals["PROJECT"])
        calls = []

        def run(argv, project=PROJECT, decision=(0, []), **values):
            project_file.write_text(json.dumps(project))
            with self.patched(settings=lambda: LIMITS, decide=lambda *a: calls.append(a) or decision, **values), \
                    contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
                return main(argv), out.getvalue(), err.getvalue()
        self.assertEqual(run(["7", "--heavy", "--file", "a.py"]), (0, "launch\n", ""))
        self.assertEqual(calls[0][:4], (7, False, True, ["a.py"]))
        self.assertEqual(run(["7"], decision=(1, ["PR count: 3; limit < 3"])), (1, "", "launch-rules: PR count: 3; limit < 3\n"))
        self.assertEqual(run(["7"], decision=(2, ["load: x\nnext"])), (2, "", "launch-rules: load: x\\nnext\n"))
        calls.clear()
        self.assertEqual(run(["7"], project={"matrix": []}), (0, "", ""))  # a project with no director section isn't gated
        self.assertEqual(calls, [])
        for argv, project, message in (([], PROJECT, "usage: launch-rules"), (["7"], [], "is not an object"),
                                       (["7"], dict(PROJECT, director=[]), "director must be an object")):
            with self.subTest(argv=argv, project=project):
                code, out, err = run(argv, project=project)
                self.assertEqual((code, out), (2, ""))
                self.assertIn(message, err)
        project_file.write_text("{broken")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(["7"]), 2)
        self.assertTrue(err.getvalue().startswith("launch-rules: "))
        project_file.write_text(json.dumps(PROJECT))
        with self.patched(settings=lambda: (_ for _ in ()).throw(KeyboardInterrupt)), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(["7"]), 130)
        self.assertEqual(err.getvalue(), "launch-rules: interrupted\n")


if __name__ == "__main__":
    unittest.main()
