"""Focused launch-rules tests; every settings/lock fixture lives in a temporary checkout.

Run: python3 -I -B .process/scripts/tests/run_launch_rules.py
Providers are patched in process; production has no supplied-observations CLI.
"""
import contextlib
import datetime
import errno
import fcntl
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from run_heavy_lock import TreeCase


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

DAY = datetime.datetime(2026, 11, 16, 14, tzinfo=datetime.timezone(datetime.timedelta(hours=-5)))
PROJECT = {"repository": {"host": "github", "slug": "example/project"},
           "tracker": {"owner": "example", "number": 2, "statusField": "Status"},
           "director": {"settings": {}},
           "heavyRuns": {"slots": 2, "timeZone": "America/New_York", "loadCeilings": [
               {"from": "08:00", "to": "21:00", "ceiling": 25},
               {"from": "21:00", "to": "08:00", "ceiling": 45}]}}


class LaunchCase(TreeCase):
    project = PROJECT
    settings = {}  # project capacity applies unless a case changes the machine file

    def setUp(self):
        super().setUp()
        scripts = os.path.dirname(self.script)
        for name in ("director_settings.py", "task_cap.py", "ready-check.py", "hot-files.py", "sql-lease.py", "sql-lease",
                     "launch-rules.py", "launch-rules"):
            shutil.copy2(os.path.join(HERE, "..", name), scripts)
        self.module = load("launch_rules", os.path.join(scripts, "launch-rules.py"))
        # No case reads the project's In Progress Tasks unless it says so (TaskCapLaunchTests).
        self.enterContext(patch.object(self.module, "set_status_module", create=True, return_value=types.SimpleNamespace(
            start_refusal=lambda task, timeout=None: None, Failure=RuntimeError)))
        self.director = os.path.join(self.settings_folder, "director.json")
        self.env = dict(os.environ, DIRECTOR_SETTINGS_DIR=self.settings_folder)
        self.enterContext(patch.dict(os.environ, self.env))

    def enterContext(self, manager):
        # unittest.TestCase.enterContext arrived after the supported Apple Python.
        value = manager.__enter__()
        self.addCleanup(manager.__exit__, None, None, None)
        return value

    def settings_json(self, values):
        with open(self.director, "w") as stream:
            json.dump(values, stream)

    def invoke(self, args=("1805",), **values):
        defaults = {"open_prs": 2, "free_memory": 12, "api_points": 1500,
                    "sql_free": (1, 5), "heavy_free": 1, "hot_conflicts": []}
        defaults.update(values)
        with contextlib.ExitStack() as stack:
            for name, value in defaults.items():
                options = {"side_effect": value} if isinstance(value, Exception) else {"return_value": value}
                stack.enter_context(patch.object(self.module, name, **options))
            stack.enter_context(patch.object(self.module.HEAVY, "current_time", return_value=DAY))
            stack.enter_context(patch.object(self.module.os, "getloadavg", return_value=(values.get("load", 20), 0, 0)))
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = self.module.main(list(args))
            return code, out.getvalue(), err.getvalue()


class DecisionTests(LaunchCase):
    def test_numeric_boundaries(self):
        for provider, cases, label in (
                ("open_prs", ((2, 0), (3, 1), (4, 1)), "PR count"),
                ("api_points", ((999, 1), (1000, 0), (1001, 0)), "GraphQL budget")):
            for value, expected in cases + ((True, 2), (-1, 2), (float("nan"), 2)):
                with self.subTest(provider=provider, value=value):
                    code, out, err = self.invoke(**{provider: value})
                    self.assertEqual(expected, code, err)
                    self.assertEqual("launch\n" if not expected else "", out)
                    if expected:
                        self.assertIn(label, err)
                        self.assertIn("unknown" if expected == 2 else str(value), err)

    def test_all_failures_and_unknown_are_reported_without_provider_secrets(self):
        secret = "password=synthetic-private-value"
        values = dict(open_prs=3, api_points=999,
                      sql_free=(0, 5), heavy_free=0, hot_conflicts=["file.sql: task #9"])
        self.write_settings({"lockDir": self.lock_dir, "loadCeilings": [
            {"from": "08:00", "to": "21:00", "ceiling": 19}]})
        for bad_provider in (None, "open_prs", "api_points", "sql_free", "heavy_free", "hot_conflicts"):
            with self.subTest(provider=bad_provider):
                observed = dict(values)
                if bad_provider:
                    observed[bad_provider] = OSError(secret)
                code, out, err = self.invoke(("1805", "--sql", "--heavy", "--file", "file.sql"), **observed)
                self.assertEqual(2 if bad_provider else 1, code)
                self.assertEqual("", out)
                for name in ("PR count", "load", "SQL pools", "heavy slots", "GraphQL budget", "hot files"):
                    self.assertIn(name, err)
                for bound in ("3", "19", "1000", "1", "0"):
                    self.assertIn(bound, err)
                self.assertNotIn(secret, err)
                self.assertNotIn("Traceback", err)
                if bad_provider:
                    self.assertIn("unknown", err)

    def test_optional_resources_are_not_probed(self):
        for flags, sql_calls, heavy_calls in (((), 0, 0), (("--sql",), 1, 0), (("--heavy",), 0, 1)):
            with self.subTest(flags=flags), patch.object(self.module, "open_prs", return_value=0), \
                    patch.object(self.module, "free_memory", return_value=12), \
                    patch.object(self.module, "api_points", return_value=1500), \
                    patch.object(self.module, "hot_conflicts", return_value=[]), \
                    patch.object(self.module, "sql_free", return_value=(1, 5)) as sql, \
                    patch.object(self.module, "heavy_free", return_value=1) as heavy, \
                    patch.object(self.module.os, "getloadavg", return_value=(0, 0, 0)):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(0, self.module.main(["1805", *flags]))
                self.assertEqual(sql_calls, sql.call_count)
                self.assertEqual(heavy_calls, heavy.call_count)


class SettingsTests(LaunchCase):
    def test_live_director_values_and_default(self):
        for key, initial, changed, observed in (("openPrLimit", 3, 4, {"open_prs": 3}),
                                               ("apiFloorPoints", 1501, 1500, {})):
            with self.subTest(key=key):
                self.settings_json({key: initial})
                self.assertEqual(1, self.invoke(**observed)[0])
                self.settings_json({key: changed})
                self.assertEqual((0, "launch\n", ""), self.invoke(**observed))
        self.settings_json({})
        code, _, err = self.invoke(api_points=999)
        self.assertEqual(1, code)
        self.assertIn("1000", err)

    def test_missing_director_is_silent_without_providers_or_settings(self):
        self.write_project({"name": "minimal"})
        with open(self.director, "w") as stream:
            stream.write("malformed")
        with patch.object(self.module, "open_prs", side_effect=AssertionError("must not probe")), \
                patch.object(self.module.STATE, "read_settings", side_effect=AssertionError("must not read")), \
                patch.object(self.module.HEAVY, "load_settings", side_effect=AssertionError("must not read")), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(0, self.module.main(["1805", "--sql", "--heavy"]))
        self.assertEqual(("", ""), (out.getvalue(), err.getvalue()))
        self.assertFalse(os.path.exists(self.lock_dir))

    def test_bad_director_or_settings_is_named_and_never_launches(self):
        for value in (None, [], "", 0, "bad"):
            with self.subTest(director=value):
                self.write_project(dict(PROJECT, director=value))
                code, out, err = self.invoke()
                self.assertEqual(2, code)
                self.assertEqual("", out)
                self.assertIn("project.json", err)
                self.assertNotIn("Traceback", err)
        self.write_project(PROJECT)
        for text in ("not json", "[]", '{"memoryFloorGiB":null}', '{"memoryFloorGiB":[]}'):
            with self.subTest(settings=text):
                with open(self.director, "w") as stream:
                    stream.write(text)
                code, out, err = self.invoke()
                self.assertEqual(2, code)
                self.assertEqual("", out)
                self.assertIn(self.director, err)


class LoadTests(LaunchCase):
    def test_strict_time_boundaries_and_machine_precedence(self):
        for hour, minute, ceiling in ((7, 59, 45), (8, 0, 25), (20, 59, 25), (21, 0, 45)):
            for delta, blocked in ((-.001, False), (0, True), (.001, True)):
                with self.subTest(hour=hour, minute=minute, delta=delta), \
                        patch.object(self.module.HEAVY, "current_time", return_value=DAY.replace(hour=hour, minute=minute)), \
                        patch.object(self.module.os, "getloadavg", return_value=(ceiling + delta, 0, 0)):
                    value, limit = self.module.machine_load()
                    self.assertEqual((ceiling + delta, ceiling), (value, limit))
                    self.assertEqual(blocked, value >= limit)
        self.settings_json({"loadCeilings": [{"from": "08:00", "to": "21:00", "ceiling": 1}]})
        with patch.object(self.module.HEAVY, "current_time", return_value=DAY), \
                patch.object(self.module.os, "getloadavg", return_value=(20, 0, 0)):
            self.assertEqual((20, 25), self.module.machine_load())
            self.write_settings({"lockDir": self.lock_dir, "loadCeilings": [
                {"from": "08:00", "to": "21:00", "ceiling": 30}]})
            self.assertEqual((20, 30), self.module.machine_load())

    def test_no_table_and_timezone_resolution(self):
        self.write_project(dict(PROJECT, heavyRuns={"timeZone": "America/New_York"}))
        with patch.object(self.module.os, "getloadavg", return_value=(100, 0, 0)), \
                patch.object(self.module.HEAVY, "current_time", return_value=DAY) as clock:
            self.assertEqual((100, None), self.module.machine_load())
            self.assertEqual("America/New_York", clock.call_args[0][0]["timeZone"])

    def test_decision_rejects_exact_ceiling(self):
        self.write_settings({"lockDir": self.lock_dir, "loadCeilings": [
            {"from": "08:00", "to": "21:00", "ceiling": 20}]})
        self.assertEqual(1, self.invoke()[0])


class MemoryTests(LaunchCase):
    def test_mac_free_pages_and_page_sizes(self):
        for page_size, pages, expected in ((16384, 524288, 8), (4096, 2097152, 8), (16384, 0, 0)):
            text = ('Mach Virtual Memory Statistics: (page size of %d bytes)\nPages free: %d.\n'
                    'Pages inactive: 999999999.\n' % (page_size, pages))
            with self.subTest(size=page_size, pages=pages), patch.object(self.module.sys, "platform", "darwin"), \
                    patch.object(self.module.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, text, "")) as run:
                self.assertEqual(expected, self.module.free_memory())
                self.assertEqual(["vm_stat"], run.call_args[0][0])
                self.assertGreater(run.call_args[1]["timeout"], 0)

    def test_linux_free_not_available(self):
        path = os.path.join(self.tmp, "meminfo")
        with open(path, "w") as stream:
            stream.write("MemFree: 8388608 kB\nMemAvailable: 999999999 kB\n")
        with patch.object(self.module.sys, "platform", "linux"), patch.object(self.module, "MEMINFO", path):
            self.assertEqual(8, self.module.free_memory())

    def test_bad_memory_output_fails(self):
        for text in ("", "Pages free: 42.", "page size of 16384 bytes\nPages free: -1.",
                     "page size of 0 bytes\nPages free: 2."):
            with self.subTest(text=text), patch.object(self.module.sys, "platform", "darwin"), \
                    patch.object(self.module.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, text, "")):
                with self.assertRaises(self.module.Failure):
                    self.module.free_memory()


class ResourceTests(LaunchCase):
    def test_sql_contract_and_bounded_arguments(self):
        for code, stdout, expected in ((0, "free: 1 of 5 pools\n", (1, 5)),
                                       (0, "free: no SQL pools configured\n", (None, None)),
                                       (3, "", (0, None))):
            with self.subTest(code=code, stdout=stdout), patch.object(self.module.subprocess, "run", return_value=
                    subprocess.CompletedProcess([], code, stdout, "holder password=private")) as run:
                self.assertEqual(expected, self.module.sql_free())
                self.assertEqual("free", run.call_args[0][0][-1])
                self.assertTrue(run.call_args[0][0][0].endswith("/sql-lease"))
                self.assertGreater(run.call_args[1]["timeout"], 0)
        for code, stdout in ((2, ""), (0, "bad"), (0, "free: 0 of 5 pools"), (0, "free: 6 of 5 pools")):
            with self.subTest(code=code, stdout=stdout), patch.object(self.module.subprocess, "run", return_value=
                    subprocess.CompletedProcess([], code, stdout, "password=private")):
                with self.assertRaises(self.module.Failure):
                    self.module.sql_free()

    def test_heavy_snapshot_uses_development_slots_and_releases_without_record_write(self):
        self.enterContext(patch.object(self.module.HEAVY.os, "getloadavg", return_value=(0, 0, 0)))
        os.mkdir(self.lock_dir, 0o700)
        with open(os.path.join(self.lock_dir, "slot-1"), "w+") as first, \
                open(os.path.join(self.lock_dir, "slot-2"), "w+") as second:
            for held in (first, second):
                held.write('{"pid":123,"command":["synthetic"]}')
                held.flush()
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(0, self.module.heavy_free())
        acquired = []
        attempt = self.module.HEAVY.attempt

        def observe_attempt(*args, **kwargs):
            result = attempt(*args, **kwargs)
            if result[0] is not None:
                acquired.append(result[0])
                self.addCleanup(result[0].close)
            return result

        with patch.object(self.module.HEAVY, "attempt", side_effect=observe_attempt):
            self.assertEqual(1, self.module.heavy_free())
        self.assertEqual(1, len(acquired))
        self.assertTrue(acquired[0].closed, "probe must explicitly close the retained acquired descriptor")
        self.assertEqual(1, self.module.heavy_free())
        for number in (1, 2):
            with open(os.path.join(self.lock_dir, "slot-%d" % number), "r+") as available:
                fcntl.flock(available, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with open(os.path.join(self.lock_dir, "slot-1")) as stream:
            self.assertEqual('{"pid":123,"command":["synthetic"]}', stream.read())
        self.write_settings({"lockDir": self.lock_dir, "slots": 3})
        self.assertEqual(1, self.module.heavy_free())

    def test_hot_claims_are_shared_normalized_and_unchanged(self):
        common = os.path.join(self.tmp, "common")
        os.mkdir(common)
        project = dict(PROJECT, hotFiles=["file.sql"])
        self.write_project(project)
        store = os.path.join(common, self.module.HOT.STORE)
        claim = {"file": "file.sql", "task": 9, "branch": "issue-9-test", "session": "synthetic"}
        with open(store, "w") as stream:
            json.dump({"claims": [claim]}, stream)
        with open(store, "rb") as stream:
            before = stream.read()
        with patch.object(self.module.HOT, "git", return_value=common), \
                patch.object(self.module.HOT, "stale", return_value=None):
            self.assertEqual([], self.module.hot_conflicts(9, ["file.sql"], project))
            self.assertEqual([], self.module.hot_conflicts(8, ["other.sql"], project))
            found = self.module.hot_conflicts(8, ["sub/../file.sql"], project)
            self.assertEqual(1, len(found))
            self.assertIn("task #9", found[0])
        with patch.object(self.module.HOT, "git", return_value=common), \
                patch.object(self.module.HOT, "stale", return_value="gone"):
            self.assertEqual([], self.module.hot_conflicts(8, ["file.sql"], project))
        with open(store, "rb") as stream:
            self.assertEqual(before, stream.read())


def connection(nodes, more=False, cursor=None):
    return {"nodes": nodes, "pageInfo": {"hasNextPage": more, "endCursor": cursor}}


def pull(number, statuses, state="OPEN"):
    issues = []
    for index, status in enumerate(statuses):
        issues.append({"id": "I%d-%d" % (number, index), "projectItems": connection([{
            "project": {"number": 2, "owner": {"login": "example"}},
            "fieldValueByName": {"name": status} if status is not None else None}])})
    return {"id": "P%d" % number, "number": number, "state": state, "closingIssuesReferences": connection(issues)}


def flat_github(pr_pages, links, items):
    """Literal per-connection pages, selected by opaque ID/cursor; no production expectations."""
    def respond(*args, **kwargs):
        fields = dict(word.split("=", 1) for word in args if "=" in word)
        query, after = fields["query"], fields.get("after")
        if "pullRequests(" in query:
            return {"data": {"repository": {"pullRequests": pr_pages[after]}}}
        if "closingIssuesReferences(" in query:
            return {"data": {"node": {"closingIssuesReferences": links[(fields["id"], after)]}}}
        return {"data": {"node": {"projectItems": items[(fields["id"], after)]}}}
    return respond


class GithubTests(LaunchCase):
    def test_all_open_pr_statuses_and_pages(self):
        prs = [pull(1, ["Ready"]), pull(10, ["Complete"], "CLOSED"), pull(2, ["Complete"]), pull(3, ["Not Ready"]),
               pull(4, ["Needs Review"]), pull(5, ["In Progress"]), pull(6, [None]),
               pull(7, []), pull(8, ["Ready", "Complete"]), pull(9, ["Ready", "Ready"]),
               pull(11, ["Complete"], "MERGED")]
        pages = [{"data": {"repository": {"pullRequests": connection(prs[:1], True, "next")}}},
                 {"data": {"repository": {"pullRequests": connection(prs[1:])}}}]
        links = {(pr["id"], None): connection([{"id": issue["id"]} for issue in pr["closingIssuesReferences"]["nodes"]])
                 for pr in prs}
        items = {(issue["id"], None): issue["projectItems"] for pr in prs for issue in pr["closingIssuesReferences"]["nodes"]}
        with patch.object(self.module.READY, "gh", side_effect=flat_github(
                {None: pages[0]["data"]["repository"]["pullRequests"],
                 "next": pages[1]["data"]["repository"]["pullRequests"]}, links, items)) as gh:
            self.assertEqual(7, self.module.open_prs(PROJECT))
            self.assertEqual(21, gh.call_count)
            self.assertTrue(any("after=next" in call[0] for call in gh.call_args_list))
            self.assertGreater(gh.call_args[1]["timeout"], 0)

    def test_unknown_shapes_and_partial_data_cannot_pass(self):
        for value in (None, [], "", 0, "bad", {}, {"data": None},
                      {"errors": [{"message": "bad"}], "data": {"repository": {"pullRequests": connection([])}}},
                      {"data": {"repository": {"pullRequests": connection([{}])}}},
                      {"data": {"repository": {"pullRequests": connection([pull(1, [], "UNKNOWN")])}}},
                      {"data": {"repository": {"pullRequests": connection([{
                          "number": 1, "state": "OPEN", "closingIssuesReferences": connection([], True, "more")}])}}},
                      {"data": {"repository": {"pullRequests": connection([], True, None)}}}):
            with self.subTest(value=value), patch.object(self.module.READY, "gh", return_value=value):
                with self.assertRaises(self.module.Failure):
                    self.module.open_prs(PROJECT)

    def test_graphql_budget_and_unknown(self):
        for value in (999, 1000, 1001):
            with self.subTest(value=value), patch.object(self.module.READY, "gh", return_value={
                    "data": {"rateLimit": {"remaining": value}}, "resources": {"core": {"remaining": 5000}}}) as gh:
                self.assertEqual(value, self.module.api_points())
                self.assertEqual(("api", "graphql"), gh.call_args[0][:2])
        for value in (None, [], "", 0, "bad", {}, {"data": {"rateLimit": {"remaining": True}}},
                      {"data": {"rateLimit": {"remaining": -1}}}):
            with self.subTest(value=value), patch.object(self.module.READY, "gh", return_value=value):
                with self.assertRaises(self.module.Failure):
                    self.module.api_points()


class CommandTests(LaunchCase):
    def test_invalid_arguments_before_probes(self):
        os.symlink("/tmp", os.path.join(self.tmp, "escape"))
        for args in ([], ["0"], ["-1"], ["1", "--sql", "--sql"], ["1", "--heavy", "--heavy"],
                     ["1", "--file"], ["1", "--file", "../../escape"], ["1", "--file", "/absolute"],
                     ["1", "--unknown"], ["1", "--file", "bad\nfile"], ["1", "--file", "escape/outside"]):
            with self.subTest(args=args), patch.object(self.module, "open_prs", side_effect=AssertionError("probe")), \
                    contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(2, self.module.main(args))
                self.assertEqual("", out.getvalue())
                self.assertEqual(1, len(err.getvalue().splitlines()))

    def test_budget_is_measured_after_pr_queries(self):
        calls = []
        with patch.object(self.module, "open_prs", side_effect=lambda project: calls.append("prs") or 0), \
                patch.object(self.module, "api_points", side_effect=lambda: calls.append("api") or 1500), \
                patch.object(self.module, "free_memory", return_value=12), \
                patch.object(self.module, "hot_conflicts", return_value=[]), \
                patch.object(self.module.os, "getloadavg", return_value=(0, 0, 0)), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(0, self.module.main(["1805"]))
        self.assertEqual(["prs", "api"], calls)

    def test_wrapper_missing_project_and_minimal_project(self):
        wrapper = os.path.join(os.path.dirname(self.script), "launch-rules")
        self.write_project({"name": "minimal"})
        done = subprocess.run([wrapper, "1805"], env=self.env, capture_output=True, text=True, timeout=10)
        self.assertEqual((0, "", ""), (done.returncode, done.stdout, done.stderr))
        os.unlink(os.path.join(self.tmp, ".process", "project.json"))
        done = subprocess.run([wrapper, "1805"], env=self.env, capture_output=True, text=True, timeout=10)
        self.assertEqual(2, done.returncode)
        self.assertIn("project.json", done.stderr)
        self.assertEqual(1, len(done.stderr.splitlines()))


class GhTimeoutTests(LaunchCase):
    def test_existing_gh_caller_forwards_timeout(self):
        with patch.object(self.module.READY.subprocess, "run", return_value=
                subprocess.CompletedProcess([], 0, "{}", "")) as run:
            self.assertEqual({}, self.module.READY.gh("api", "graphql", timeout=30))
            self.assertEqual(30, run.call_args[1].get("timeout"))

    def test_pr_query_fits_github_maximum_node_budget(self):
        with patch.object(self.module.READY, "gh", return_value={
                "data": {"repository": {"pullRequests": connection([])}}}) as gh:
            self.assertEqual(0, self.module.open_prs(PROJECT))
        query = gh.call_args[0][3]
        requests = [int(value) for value in re.findall(r"first:([0-9]+)", query)]
        self.assertEqual(1, len(requests))
        product, total = 1, 0
        for count in requests:
            product *= count
            total += product
        self.assertLessEqual(total, 100, "Each query reads one flat connection of at most 100 nodes")


class IntegrationTests(LaunchCase):
    def test_sql_free_reloads_its_file_and_preserves_reviewer_reservation(self):
        subprocess.run(["git", "init", "-q", self.tmp], check=True, capture_output=True, timeout=10)
        lease = os.path.join(self.tmp, "leases")
        self.write_project(dict(PROJECT, sqlPools={"pools": ["task", "review"], "poolCount": 2,
            "reviewerPool": "review", "namePattern": "[a-z]+", "variable": "SYNTHETIC_POOL", "leaseDir": lease}))
        self.settings_json({"poolCount": 1, "reviewerPool": "task"})
        settings = os.path.join(self.settings_folder, "sql-lease.json")
        with open(settings, "w") as stream:
            json.dump({"poolCount": 0}, stream)
        self.assertEqual((0, None), self.module.sql_free())
        with open(settings, "w") as stream:
            json.dump({"poolCount": 2}, stream)
        self.assertEqual((1, 1), self.module.sql_free())
        with open(os.path.join(lease, "task"), "w+") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual((0, None), self.module.sql_free())

    def test_unknown_load_preserves_other_failed_checks(self):
        for error in (OSError("password=private"), RecursionError("nested JSON")):
            with self.subTest(error=type(error).__name__), patch.object(self.module, "machine_load", side_effect=error):
                try:
                    code, out, err = self.invoke(open_prs=3, api_points=0)
                except RecursionError:
                    code, out, err = "escaped", "", ""
                self.assertEqual(2, code)
                self.assertEqual("", out)
                for word in ("load", "unknown", "PR count", "GraphQL budget"):
                    self.assertIn(word, err)
                self.assertNotIn("password", err)

    def test_settings_file_kinds_and_crlf(self):
        with open(self.director, "w", newline="") as stream:
            stream.write('{\r\n"openPrLimit": 4, "memoryFloorGiB": 8\r\n}\r\n')
        self.assertEqual((0, "launch\n", ""), self.invoke(open_prs=3))
        os.unlink(self.director)
        os.mkdir(self.director)
        code, out, err = self.invoke()
        self.assertEqual(2, code)
        self.assertEqual("", out)
        self.assertIn(self.director, err)


class CleanupTests(LaunchCase):
    def test_heavy_probe_closes_folder_on_failed_slot_read(self):
        self.enterContext(patch.object(self.module.HEAVY.os, "getloadavg", return_value=(0, 0, 0)))
        os.mkdir(self.lock_dir, 0o700)
        descriptor = os.open(self.lock_dir, os.O_RDONLY)
        try:
            with patch.object(self.module.HEAVY, "open_folder", return_value=descriptor), \
                    patch.object(self.module.HEAVY, "try_slots", side_effect=OSError("synthetic failure")):
                with self.assertRaises(OSError):
                    self.module.heavy_free()
            with self.assertRaises(OSError):
                os.fstat(descriptor)
        finally:
            try:
                os.close(descriptor)
            except OSError:
                # heavy_free normally closes it; fallback cleanup must tolerate that.
                pass

    def test_hot_probe_restores_working_folder_on_failure(self):
        previous = os.getcwd()
        with patch.object(self.module.HOT, "git", side_effect=OSError("synthetic failure")):
            with self.assertRaises(OSError):
                self.module.hot_conflicts(1, ["file.sql"], dict(PROJECT, hotFiles=["file.sql"]))
        self.assertEqual(previous, os.getcwd())

    def test_diagnostics_redact_claim_secrets_and_control_characters(self):
        code, out, err = self.invoke(hot_conflicts=["file.sql: task #9 password=synthetic-private\nextra"])
        self.assertEqual(1, code)
        self.assertEqual("", out)
        self.assertNotIn("synthetic-private", err)
        self.assertEqual(1, len(err.splitlines()))
        self.assertIn("task #9", err)


class SettingsPathTests(LaunchCase):
    def test_bad_heavy_settings_names_the_file(self):
        self.write_settings("not json")
        code, out, err = self.invoke()
        self.assertEqual(2, code)
        self.assertEqual("", out)
        self.assertIn(self.settings_path, err)
        self.assertIn("load", err)

    def test_director_file_permissions_and_links(self):
        for kind in ("broken", "unreadable", "pipe"):
            with self.subTest(kind=kind):
                if kind == "broken":
                    os.symlink(os.path.join(self.tmp, "missing"), self.director)
                elif kind == "unreadable":
                    self.settings_json({})
                    os.chmod(self.director, 0)
                else:
                    os.mkfifo(self.director)
                try:
                    code, out, err = self.invoke()
                    self.assertEqual(2, code)
                    self.assertEqual("", out)
                    self.assertIn(self.director, err)
                    self.assertNotIn("Traceback", err)
                finally:
                    os.unlink(self.director)


class HotWorktreeTests(LaunchCase):
    def test_missing_hot_files_never_reads_claims(self):
        with patch.object(self.module.HOT, "git", side_effect=AssertionError("unexpected probe")) as git:
            self.assertEqual([], self.module.hot_conflicts(8, ["file.sql"], PROJECT))
            git.assert_not_called()

    def test_two_real_worktrees_read_one_live_claim(self):
        subprocess.run(["git", "init", "-q", self.tmp], check=True, capture_output=True, timeout=10)
        subprocess.run(["git", "-C", self.tmp, "-c", "user.name=Synthetic", "-c", "user.email=test@example.invalid",
                        "-c", "core.hooksPath=/dev/null", "commit", "--allow-empty", "-qm", "synthetic"],
                       check=True, capture_output=True, timeout=10)
        subprocess.run(["git", "-C", self.tmp, "branch", "holder"], check=True, capture_output=True, timeout=10)
        other = os.path.join(self.tmp, "other")
        subprocess.run(["git", "-C", self.tmp, "worktree", "add", "--detach", other],
                       check=True, capture_output=True, timeout=10)
        store = os.path.join(self.tmp, ".git", self.module.HOT.STORE)
        with open(store, "w") as stream:
            json.dump({"claims": [{"file": "file.sql", "task": 9, "branch": "holder", "session": "synthetic"}]}, stream)
        for root in (self.tmp, other):
            with self.subTest(root=root), patch.object(self.module, "ROOT", root):
                found = self.module.hot_conflicts(8, ["file.sql"], dict(PROJECT, hotFiles=["file.sql"]))
                self.assertEqual(["file.sql: task #9 (branch holder, session synthetic)"], found)


class ReviewFixTests(LaunchCase):
    def capacity_cases(self):
        heavy = self.module.HEAVY
        try:
            minimum = heavy.check_settings({"slots": 2})
            single = heavy.check_settings({"slots": 1})
            reviewers = heavy.check_settings({"reviewerSlots": 2})
        except Exception:
            raise AssertionError("unsupported allocator configuration profile") from None
        if minimum is None:
            if single is None and reviewers is None:
                return ((1, 1), (2, 2), (3, 3))
            if type(single) is str and single and type(reviewers) is str and reviewers:
                return ((1, 2), (2, 3), (3, 4))
        raise AssertionError("unsupported allocator configuration profile")

    def assert_held_capacity(self, lock, total, handles):
        # Caller-owned with blocks span every held and released-slot assertion.
        for held in handles:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with self.subTest(phase="held"):
            self.assertEqual(0, self.module.heavy_free())
        with self.subTest(phase="no-phantom"):
            self.assertFalse(os.path.exists(os.path.join(lock, "slot-%d" % (total + 1))))
            self.assertFalse(os.path.exists(os.path.join(lock, "reviewer-1")))
        handles[-1].close()
        with self.subTest(phase="legitimate-free"):
            self.assertEqual(1, self.module.heavy_free())

    def test_final_allocator_capacity_and_reviewer_only_availability(self):
        self.enterContext(patch.object(self.module.HEAVY.os, "getloadavg", return_value=(0, 0, 0)))
        for total, configured in self.capacity_cases():
            with self.subTest(total=total):
                lock = os.path.join(self.tmp, "capacity-%d" % total)
                os.mkdir(lock, 0o700)
                self.write_settings({"lockDir": lock, "slots": configured})
                with open(os.path.join(lock, "slot-1"), "w+") as first:
                    if total == 1:
                        self.assert_held_capacity(lock, total, (first,))
                    else:
                        with open(os.path.join(lock, "slot-2"), "w+") as second:
                            if total == 2:
                                self.assert_held_capacity(lock, total, (first, second))
                            else:
                                with open(os.path.join(lock, "slot-3"), "w+") as third:
                                    self.assert_held_capacity(lock, total, (first, second, third))

    def test_main_allocator_default_development_capacity(self):
        self.enterContext(patch.object(self.module.HEAVY.os, "getloadavg", return_value=(0, 0, 0)))
        runs = {key: value for key, value in PROJECT["heavyRuns"].items() if key != "slots"}
        self.write_project(dict(PROJECT, heavyRuns=runs))
        self.write_settings({"lockDir": self.lock_dir})
        self.assertEqual(1, self.module.heavy_free())

    def test_actual_allocator_contract_availability(self):
        # Verification may supply an actual alternate allocator outside this checkout.
        alternate = os.environ.get("LAUNCH_TEST_ALLOCATOR")
        if alternate:
            self.module.HEAVY = load("alternate_heavy", alternate)
        reserved = os.environ.get("LAUNCH_TEST_RESERVED")
        with patch.object(self.module.HEAVY.os, "getloadavg", return_value=(0, 0, 0)):
            for count, configured in self.capacity_cases():
                lock = os.path.join(self.tmp, "actual-%d" % count)
                os.mkdir(lock, 0o700)
                self.write_settings({"lockDir": lock, "slots":
                                     configured if reserved is None else count + int(reserved)})
                for number in range(1, count + 1):
                    with open(os.path.join(lock, "slot-%d" % number), "w") as record:
                        record.write('{"pid":123,"command":["password=private"]}')
                with open(os.path.join(lock, "slot-1"), "r+") as first:
                    if count == 1:
                        self.assert_held_capacity(lock, count, (first,))
                    else:
                        with open(os.path.join(lock, "slot-2"), "r+") as second:
                            if count == 2:
                                self.assert_held_capacity(lock, count, (first, second))
                            else:
                                with open(os.path.join(lock, "slot-3"), "r+") as third:
                                    self.assert_held_capacity(lock, count, (first, second, third))
                with open(os.path.join(lock, "slot-%d" % count)) as record:
                    self.assertIn("password=private", record.read())
                with open(os.path.join(lock, "slot-%d" % count), "r+") as available:
                    fcntl.flock(available, fcntl.LOCK_EX | fcntl.LOCK_NB)
            runs = {k: v for k, v in PROJECT["heavyRuns"].items() if k != "slots"}
            self.write_project(dict(PROJECT, heavyRuns=runs))
            self.write_settings({"lockDir": self.lock_dir})
            self.assertEqual(1, self.module.heavy_free())
            descriptor = os.open(self.lock_dir, os.O_RDONLY)
            try:
                with patch.object(self.module.HEAVY, "open_folder", return_value=descriptor), \
                        patch.object(self.module.HEAVY, "attempt", side_effect=OSError("private")):
                    with self.assertRaises(OSError):
                        self.module.heavy_free()
                with self.assertRaises(OSError):
                    os.fstat(descriptor)
            finally:
                try:
                    os.close(descriptor)
                except OSError as error:
                    # The code-under-test closure was asserted before fallback cleanup.
                    if error.errno != errno.EBADF:
                        raise

    def test_complete_flat_pages_deduplicate_issue_statuses(self):
        for later_status, expected in (("Ready", 0), ("Complete", 1), (None, 1)):
            with self.subTest(later=later_status):
                first, second = pull(1, []), pull(2, [])
                ready = pull(3, ["Ready"])["closingIssuesReferences"]["nodes"][0]["projectItems"]["nodes"]
                later = pull(4, [later_status])["closingIssuesReferences"]["nodes"][0]["projectItems"]["nodes"]
                other = [{"project": {"number": 99, "owner": {"login": "example"}},
                          "fieldValueByName": {"name": "Ready"}}]
                replies = flat_github(
                    {None: connection([first], True, "prs2"), "prs2": connection([second])},
                    {("P1", None): connection([{"id": "shared"}], True, "links2"),
                     ("P1", "links2"): connection([{"id": "later"}]),
                     ("P2", None): connection([{"id": "shared"}])},
                    {("shared", None): connection(other, True, "projects2"),
                     ("shared", "projects2"): connection(ready), ("later", None): connection(later)})
                with patch.object(self.module.READY, "gh", side_effect=replies) as gh:
                    self.assertEqual(expected, self.module.open_prs(PROJECT))
                    self.assertEqual(8, gh.call_count)
                    for call in gh.call_args_list:
                        query = next(arg for arg in call[0] if arg.startswith("query="))
                        self.assertEqual(["100"], re.findall(r"first:([0-9]+)", query))

    def test_status_cache_lives_only_for_one_decision(self):
        pr = pull(1, [])
        for status, expected in (("Ready", 0), (None, 1)):
            item = pull(2, [status])["closingIssuesReferences"]["nodes"][0]["projectItems"]
            with patch.object(self.module.READY, "gh", side_effect=flat_github(
                    {None: connection([pr])}, {("P1", None): connection([{"id": "shared"}])},
                    {("shared", None): item})) as gh:
                self.assertEqual(expected, self.module.open_prs(PROJECT))
                self.assertEqual(3, gh.call_count)


class TaskCapLaunchTests(LaunchCase):
    """decide: a launch is refused by start-task's own check, set_status.start_refusal, when it would move a Task into
    In Progress while 10 other Tasks are In Progress (#2307)."""

    def setUp(self):
        super().setUp()
        self.real = self.module.TaskLimit(PROJECT,self.module.READY.gh)
        self.enterContext(patch.object(self.module, "set_status_module", return_value=self.real))
        self.record = {"number": 1805, "type": {"name": "Task"}}
        self.item = {"id": "PVTI_1805", "status": "Todo"}
        self.enterContext(patch.object(self.real, "issue", side_effect=lambda number, timeout=None: self.record))
        self.enterContext(patch.object(self.real, "project_item",
                                       side_effect=lambda repository, number, timeout=None: self.item))

    def others(self, count):
        return [(self.real.REPOSITORY, 100 + n, "Task %d" % n) for n in range(count)]

    def test_task_inventory_filters_rows_and_refuses_incomplete_pagination(self):
        def row(number, kind="Task", status="In Progress", archived=False, typename="Issue"):
            return dict(id=str(number), isArchived=archived, status=dict(name=status),
                        content=dict(__typename=typename, issueType=dict(name=kind), number=number,
                                     title=str(number), repository=dict(nameWithOwner=self.real.REPOSITORY)))

        def page(nodes, more=False, cursor=None):
            return dict(data=dict(node=dict(items=connection(nodes, more, cursor))))

        first = page([row(8), row(2, archived=True), row(3, kind="Bug"),
                      row(4, status="Ready"), row(5, typename="PullRequest")], True, "next")
        self.real.project_id = "board"
        with patch.object(self.real, "gh", side_effect=[first, page([row(1)])]) as query:
            self.assertEqual(self.real.in_progress_tasks(), [(self.real.REPOSITORY, n, str(n)) for n in (1, 8)])
            self.assertIn("cursor=next", query.call_args_list[1].args)
        for incomplete in (dict(errors=[{"message": "partial"}]), page([], True, None),
                           page([], True, "next"), page([row(8)])):
            with self.subTest(incomplete=incomplete), patch.object(self.real, "gh", side_effect=[first, incomplete]):
                with self.assertRaises(self.real.Failure):
                    self.real.in_progress_tasks()

    def launch(self, tasks=None, **provider):
        """The exit code, stdout and stderr of launching #1805 with the In Progress Tasks `tasks` ((repository,
        number, title) records), or with the read failing as `provider` says."""
        options = provider or {"return_value": tasks}
        with patch.object(self.real, "in_progress_tasks", create=True, **options):
            return self.invoke(("1805",))

    def test_an_eleventh_task_launch_is_refused_by_the_start_task_check(self):
        ten = self.others(10)
        code, out, err = self.launch(ten)
        self.assertEqual(1, code, err)
        self.assertEqual("", out)
        self.assertIn("In Progress Tasks", err)
        # The refusal text is the one start-task prints, from the same function.
        with patch.object(self.real, "in_progress_tasks", create=True, return_value=ten):
            self.assertIn(self.real.cap_refusal(1805), err)
        code, out, err = self.launch(ten[:9])
        self.assertEqual((0, "launch\n"), (code, out), err)
        code, out, err = self.launch(side_effect=self.real.Failure("synthetic failure"))
        self.assertEqual(2, code, err)
        self.assertIn("In Progress Tasks: unknown", err)
        self.assertNotIn("synthetic failure", err)
        with patch.object(self.real, "start_refusal", create=True, return_value="Refused: synthetic.") as refusal:
            code, out, err = self.launch(ten)
        self.assertEqual(1, code, err)
        refusal.assert_called_once_with(1805, timeout=self.module.TIMEOUT)

    def test_a_launch_that_starts_no_task_is_not_refused_at_the_cap(self):
        rows = {"a Task already In Progress": ({"name": "Task"}, "In Progress"),
                "a Feature": ({"name": "Feature"}, "Todo"),
                "an issue with no type": (None, "Todo")}
        for name, (kind, status) in rows.items():
            with self.subTest(issue=name):
                self.record, self.item = {"number": 1805, "type": kind}, {"id": "PVTI_1805", "status": status}
                code, out, err = self.launch(self.others(10))
                self.assertEqual((0, "launch\n"), (code, out), err)

    def test_a_task_that_would_move_into_in_progress_is_still_refused_at_the_cap(self):
        for status in ("Todo", "Planned", None):
            with self.subTest(status=status):
                self.item = {"id": "PVTI_1805", "status": status}
                code, out, err = self.launch(self.others(10))
                self.assertEqual(1, code, err)
                self.assertIn("In Progress Tasks", err)
        self.item = None
        code, out, err = self.launch(self.others(10))
        self.assertEqual(1, code, err)


class TaskCapTimeoutTests(LaunchCase):
    """launch-rules: the In Progress Task reads are bounded by TIMEOUT; a gh that stalls is an unknown measurement
    (exit 2), never a hang (#2307)."""

    def setUp(self):
        super().setUp()
        self.real = self.module.TaskLimit(PROJECT,self.module.READY.gh)
        self.enterContext(patch.object(self.module, "set_status_module", return_value=self.real))
        self.enterContext(patch.object(self.module, "TIMEOUT", 0.3))
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        shim = os.path.join(folder, "gh")
        with open(shim, "w") as stream:
            stream.write("#!/bin/sh\nexec sleep 20\n")
        os.chmod(shim, 0o755)
        self.enterContext(patch.dict(os.environ, {"PATH": folder + os.pathsep + os.environ["PATH"]}))

    def stalled_launch(self):
        started = time.monotonic()
        result = self.invoke(("1805",))
        self.assertLess(time.monotonic() - started, 10)
        return result

    def test_a_stalled_gh_is_an_unknown_measurement_and_not_a_hang(self):
        code, out, err = self.stalled_launch()
        self.assertEqual(2, code, err)
        self.assertIn("In Progress Tasks: unknown", err)

    def test_a_stalled_in_progress_read_is_an_unknown_measurement_and_not_a_hang(self):
        record, item = {"number": 1805, "type": {"name": "Task"}}, {"id": "PVTI_1805", "status": "Todo"}
        with patch.object(self.real, "issue", return_value=record), patch.object(self.real, "project_item",
                                                                               return_value=item):
            code, out, err = self.stalled_launch()
        self.assertEqual(2, code, err)
        self.assertIn("In Progress Tasks: unknown", err)


if __name__ == "__main__":
    unittest.main(verbosity=2)
