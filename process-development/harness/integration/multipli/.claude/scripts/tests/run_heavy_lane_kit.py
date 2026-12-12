"""Tests for ../../../.process/scripts/heavy-lane.sh, the heavy-lane script of the process kit (#1832): its limits,
commands, opt-in properties, lock pool and write protection are read from project.json, and only the lock root and the
pinned tool are project logic, loaded from the file project.json names. Each test runs heavy_lane.py in its own process
(python3 -I -B -c DRIVER) against a fixture project.json in a fresh temporary folder, with the lock folder set there, so
no test takes the machine's real slots; the commands are fake tools that print a line. The older runner,
.process/scripts/tests/run_heavy_lane.py (moved there by #1833), tests the same script's behavior; a thin wrapper at
the old runner path runs it until the integration PR (#1774).

Usage: python3 -I -B run_heavy_lane_kit.py
"""
import ast
import copy
import json
import os
import fcntl
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from types import SimpleNamespace

here = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True
ROOT = os.path.realpath(os.path.join(here, "..", "..", ".."))
SCRIPTS = os.path.join(ROOT, ".process", "scripts")
MODULE = os.path.join(SCRIPTS, "heavy_lane.py")
SHELL = os.path.join(SCRIPTS, "heavy-lane.sh")
# A project.json with only the required keys.
MINIMAL = {"name": "demo", "owners": {"lead": ["decides"]}, "labels": {"type": ["bug"]},
           "matrix": [{"id": "check", "command": ["true"]}]}
RUNS = {"wrapper": ".process/scripts/heavy-lane.sh", "slots": 2, "commands": [["tool", "go"]]}
# Loads the module, reads the project.json at argv[2] (module.configure) and sets the lock folder to argv[3].
DRIVER = ("import importlib.util, json, sys\n"
          "spec = importlib.util.spec_from_file_location('heavy_lane', sys.argv[1])\n"
          "module = importlib.util.module_from_spec(spec)\n"
          "module.KIT = __import__('os').path.join(__import__('os').path.dirname(sys.argv[3]), '.process')\n"
          "spec.loader.exec_module(module)\n"
          "module.configure(sys.argv[2])\n"
          "module.LOCK_DIR = sys.argv[3]\n")
FAKE_TOOL = "#!/bin/sh\necho \"ran $*\"\n"
PROJECT_SCRIPT = ("LOCK_ROOT = %r\n\ndef pinned(command):\n    return ['%s'] + list(command[1:])\n")
# Run after the fixture is read: load the project script, or print why it can't be used.
LOAD = "try:\n    module.hooks()\nexcept module.Failure as error:\n    print(error)\n"


class KitCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = os.path.realpath(temporary.name)
        self.lanes = os.path.join(self.tmp, "lanes")
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        for name in ("tool", "pnpm"):
            path = os.path.join(self.bin, name)
            with open(path, "w") as f:
                f.write(FAKE_TOOL)
            os.chmod(path, 0o700)
        self.settings()  # complete for the kit at <tmp>/.process, which every run but a test of the refusal needs

    def settings(self, without=(), more_deny_write=(), more_rules=(), kit=".process", enabled=True, failing=True):
        """<tmp>/.claude/settings.json with the three entries and rules the script derives for a kit folder named
        `kit`, less those in `without`, plus the extra entries and rules."""
        folder = os.path.join(self.tmp, ".claude")
        os.makedirs(folder, exist_ok=True)
        entries = ["./%s/scripts" % kit, "./%s/project.json" % kit, "./%s/project" % kit]
        rules = ["Edit(/%s/scripts/**)" % kit, "Edit(/%s/project.json)" % kit, "Edit(/%s/project/**)" % kit]
        found = {"sandbox": {"enabled": enabled, "failIfUnavailable": failing,
                             "filesystem": {"denyWrite": [e for e in entries + list(more_deny_write)
                                                          if e not in without]}},
                 "permissions": {"deny": [r for r in rules + list(more_rules) if r not in without]}}
        with open(os.path.join(folder, "settings.json"), "w") as f:
            json.dump(found, f)

    def project(self, **keys):
        found = copy.deepcopy(MINIMAL)
        found.update(copy.deepcopy(keys))
        return found

    def write_project(self, project):
        path = os.path.join(self.tmp, "project.json")
        with open(path, "wb") as f:
            if isinstance(project, bytes):
                f.write(project)
            else:
                f.write((project if isinstance(project, str) else json.dumps(project)).encode("utf-8"))
        return path

    def drive(self, project, body, args=(), env=None):
        """(exit code, stdout, stderr) of `body` run after the DRIVER on the fixture `project` (a dict or raw text),
        with `env` added to its environment."""
        env = dict({"PATH": self.bin + os.pathsep + "/usr/bin:/bin"}, **(env or {}))
        done = subprocess.run([sys.executable, "-I", "-B", "-c", DRIVER + body, MODULE, self.write_project(project),
                               self.lanes] + list(args), cwd=self.tmp, env=env, capture_output=True, text=True)
        return done.returncode, done.stdout, done.stderr

    def values(self, project, expression):
        """The JSON of `expression`, evaluated on the module after the fixture is read."""
        code, out, err = self.drive(project, "print(json.dumps(%s))\n" % expression)
        self.assertEqual((0, ""), (code, err))
        return json.loads(out)

    def error(self, project):
        """module.ERROR after the fixture is read: None when it was accepted."""
        return self.values(project, "module.ERROR")

    def main(self, project, args):
        return self.drive(project, "sys.exit(module.main(sys.argv[4:]))\n", args)


class MovedScriptTests(KitCase):
    """The moved script is at .process/scripts and runs from there."""

    def test_the_moved_shell_script_prints_its_usage(self):
        done = subprocess.run(["bash", SHELL], capture_output=True, text=True, cwd=self.tmp)
        self.assertEqual((2, "", "usage: heavy-lane.sh [--wait <seconds>] [--load] [--pool <name>] [--port-offset <n>] "
                                 "<command> [<argument>...]\n"),
                         (done.returncode, done.stdout, done.stderr))

    def test_this_projects_own_project_json_is_accepted_with_its_values(self):
        with open(os.path.join(ROOT, ".process", "project.json"), encoding="utf-8") as f:
            own = json.load(f)
        got = self.values(own, "[module.ERROR, module.SLOTS, module.WAIT, module.SKIPPED, module.POOL_VARIABLE, "
                               "module.LOCK_NAME, len(module.OPT_IN)]")
        self.assertEqual([None, 2, 1800, [], "MULTIPLI_HEAVY_LANE_POOL", "multipli-heavy-lanes-%d" % os.getuid(), 2], got)

    def test_the_moved_script_names_no_project_and_no_old_path(self):
        for path in (MODULE, SHELL):
            with open(path, encoding="utf-8") as f:
                text = f.read().lower()
            for term in ("multipli", "heavy-lane", "heavy_lane", ".claude/scripts", "/private/tmp"):
                with self.subTest(path=os.path.basename(path), term=term):
                    self.assertNotIn(term, text)


class MinimalProjectTests(KitCase):
    """A project.json with only the required keys: the script skips every optional part and names what it skipped."""

    def test_a_project_without_heavy_runs_refuses_every_command_and_names_what_it_skipped(self):
        code, out, err = self.main(self.project(), ["tool", "go"])
        self.assertEqual((2, ""), (code, out))
        self.assertEqual(
            ["heavy-lane: skipped (not in project.json): heavyRuns, codex.environment",
             "heavy-lane: refused tool go: not an allowed heavy command; allowed: nothing (project.json has no "
             + "heavyRuns)"], err.splitlines())

    def test_a_project_with_only_the_required_heavy_runs_keys_runs_a_listed_command_and_names_what_it_skipped(self):
        code, out, err = self.main(self.project(heavyRuns=RUNS), ["tool", "go"])
        self.assertEqual((0, "ran go\n"), (code, out))
        self.assertEqual("heavy-lane: skipped (not in project.json): heavyRuns.waitSeconds, heavyRuns.optInProperties, "
                         "heavyRuns.projectScript, codex.environment\n", err)


class DataTests(KitCase):
    """Slots, wait, commands, opt-in properties and the lock pool come from project.json."""

    def test_slots_wait_and_lock_folder_name_are_the_projects(self):
        runs = dict(RUNS, slots=3, waitSeconds=7)
        self.assertEqual([2, 7, "demo-heavy-lanes-%d" % os.getuid()],
                         self.values(self.project(heavyRuns=runs), "[module.SLOTS, module.WAIT, module.LOCK_NAME]"))

    def test_wait_defaults_to_1800_when_the_project_gives_none(self):
        self.assertEqual(1800, self.values(self.project(heavyRuns=RUNS), "module.WAIT"))

    def test_only_the_listed_commands_run(self):
        runs = dict(RUNS, commands=[["tool", "go"], ["tool", "stop", "now"]])
        rows = {("tool", "go"): True, ("tool", "stop", "now"): True, ("tool", "stop"): False, ("tool",): False,
                ("tool", "go", "x"): False, ("pnpm", "test"): False, ("tool", "Go"): False, ("tool go",): False}
        got = self.values(self.project(heavyRuns=runs), "[module.heavy(c) for c in %s]" % json.dumps(
            [list(row) for row in rows]))
        self.assertEqual(list(rows.values()), got)

    def test_a_flag_in_a_listed_command_may_be_left_out_and_a_path_placeholder_takes_a_project_file(self):
        runs = dict(RUNS, commands=[["dotnet", "test", "-m:1", "<relative path>"]])
        rows = {("dotnet", "test", "a/b.sln"): True, ("dotnet", "test", "-m:1", "a/b.csproj"): True,
                ("dotnet", "test", "-m:1", "-m:1", "a/b.sln"): False, ("dotnet", "test", "../b.sln"): False,
                ("dotnet", "test", "/b.sln"): False, ("dotnet", "test", "a/../b.sln"): False,
                ("dotnet", "test", "a/b/../../c.csproj"): False, ("dotnet", "test", "b.txt"): False, ("dotnet", "test"): False,
                ("dotnet", "test", "-m:1", "a/b.sln", "--logger", "trx"): True,
                ("dotnet", "test", "a/b.sln", "--logger", "console"): False}
        got = self.values(self.project(heavyRuns=runs), "[module.heavy(c) for c in %s]" % json.dumps(
            [list(row) for row in rows]))
        self.assertEqual(list(rows.values()), got)

    def test_each_opt_in_property_is_allowed_only_for_its_target_and_once(self):
        target = "t/A.csproj"
        opt = {target: ["-p:One=true", "-p:Two=true"], "t/B.csproj": "-p:Three=true"}
        runs = dict(RUNS, commands=[["dotnet", "test", "<relative path>"]], optInProperties=opt)
        rows = {(target, "-p:One=true"): True, (target, "-p:Two=true", "-p:One=true"): True,
                (target, "-p:One=true", "-p:One=true"): False, (target, "-p:Three=true"): False,
                ("t/B.csproj", "-p:Three=true"): True, ("t/B.csproj", "-p:One=true"): False,
                ("t/C.csproj", "-p:One=true"): False, (target, "-p:One=TRUE"): False}
        got = self.values(self.project(heavyRuns=runs), "[module.heavy(['dotnet', 'test'] + c) for c in %s]"
                          % json.dumps([list(row) for row in rows]))
        self.assertEqual(list(rows.values()), got)

    def test_a_flag_already_before_the_target_counts_as_used_for_that_targets_switches(self):
        """#1793: a switch that is also a flag before the target (-m:1) may be named after the target only when it
        wasn't named before it, each at most once."""
        target = "t/P.csproj"
        runs = dict(RUNS, commands=[["dotnet", "test", "-m:1", "<relative path>"]],
                    optInProperties={target: ["-p:A=1", "-m:1", "--disable-build-servers"]})
        after = {("-m:1",): True, ("-m:1", "-m:1"): False, ("--disable-build-servers", "-m:1"): True,
                 ("-p:A=1", "-m:1", "--disable-build-servers"): True, ("-m:2",): False,
                 ("--disable-build-servers", "--disable-build-servers"): False}
        before = {("-m:1",): False, ("--disable-build-servers",): True, ("-p:A=1", "--disable-build-servers"): True,
                  ("-p:A=1", "-p:A=1"): False}
        for lead, rows in ((["dotnet", "test"], after), (["dotnet", "test", "-m:1"], before)):
            got = self.values(self.project(heavyRuns=runs), "[module.heavy(%s + [%r] + list(c)) for c in %s]" % (
                json.dumps(lead), target, json.dumps([list(row) for row in rows])))
            with self.subTest(lead=lead):
                self.assertEqual(list(rows.values()), got)

    def test_filter_characters_are_extra_only_for_the_target_that_lists_them(self):
        target, other = "t/P.csproj", "t/Q.csproj"
        runs = dict(RUNS, commands=[["dotnet", "test", "<relative path>"]], filterCharacters={target: "&"})
        rows = {(target, "--filter", "A&B"): True, (target, "--filter", "A"): True, (target, "--filter", "A;B"): False,
                (target, "--filter", "A$B"): False, (target, "--filter", "A(B"): False, (target, "--filter", "A B"): False,
                (other, "--filter", "A&B"): False, (other, "--filter", "A|B"): True, ("a/b.sln", "--filter", "A&B"): False}
        got = self.values(self.project(heavyRuns=runs), "[module.heavy(['dotnet', 'test'] + c) for c in %s]"
                          % json.dumps([list(row) for row in rows]))
        self.assertEqual(list(rows.values()), got)
        without = self.values(self.project(heavyRuns=dict(runs, filterCharacters={})),
                              "module.heavy(['dotnet', 'test', %r, '--filter', 'A&B'])" % target)
        self.assertFalse(without)

    def test_the_codex_variable_gets_its_own_lock_folder_and_any_other_value_is_refused(self):
        project = self.project(heavyRuns=RUNS, sqlPools={"variable": "SQL_POOL", "namePattern": "x", "containerPattern": "y",
                                                         "sessions": []},
                               codex={"role": "r", "environment": {"SQL_POOL": "codex", "LANE_POOL": "codex"}})
        self.assertEqual(["LANE_POOL", "", "codex-", ["codex"], "LANE_POOL must be unset or codex; pass --pool codex",
                          "demo-heavy-lanes-codex-%d" % os.getuid()],
                         self.values(project, "[module.POOL_VARIABLE, module.POOLS[None], module.POOLS['codex'], "
                                              "[k for k in module.POOLS if k], module.POOL_REFUSED, "
                                              "module.pool_lock_name('codex')]"))

    def test_two_candidate_variables_give_no_pool_and_the_skip_names_codex_environment(self):
        project = self.project(heavyRuns=RUNS, codex={"role": "r", "environment": {"A_POOL": "x", "B_POOL": "y"}})
        self.assertEqual([None, "heavy-lane: skipped (not in project.json): heavyRuns.waitSeconds, "
                                "heavyRuns.optInProperties, heavyRuns.projectScript, codex.environment"],
                         [self.values(project, "module.POOL_VARIABLE"),
                          self.main(project, ["tool", "go"])[2].splitlines()[0]])

    def test_an_unusable_project_json_exits_2_naming_it_and_runs_nothing(self):
        code, out, err = self.main("{", ["tool", "go"])
        self.assertEqual((2, ""), (code, out))
        self.assertEqual(["heavy-lane: %s isn't JSON" % os.path.join(self.tmp, "project.json")], err.splitlines())

    def test_a_pool_value_other_than_the_one_listed_exits_2_naming_the_variable(self):
        project = self.project(heavyRuns=RUNS, codex={"role": "r", "environment": {"LANE_POOL": "codex"}})
        env = {"PATH": self.bin + os.pathsep + "/usr/bin:/bin", "LANE_POOL": "other"}
        done = subprocess.run([sys.executable, "-I", "-B", "-c", DRIVER + "sys.exit(module.main(['tool', 'go']))\n",
                               MODULE, self.write_project(project), self.lanes], cwd=self.tmp, env=env,
                              capture_output=True, text=True)
        self.assertEqual((2, "", ["heavy-lane: LANE_POOL must be unset or codex; pass --pool codex"]),
                         (done.returncode, done.stdout, done.stderr.splitlines()[-1:]))


class SweepTests(KitCase):
    """Every project.json key the script reads: present, absent, empty and the wrong type. A row is (label, a change
    to the project dict, the text its refusal holds, or None when it is accepted)."""

    def rows(self):
        def put(*path, value):
            def change(project):
                node = project
                for key in path[:-1]:
                    node = node.setdefault(key, {})
                node[path[-1]] = value
            return change

        def drop(*path):
            def change(project):
                node = project
                for key in path[:-1]:
                    node = node[key]
                del node[path[-1]]
            return change

        pool = {"role": "r", "environment": {"LANE_POOL": "codex"}}
        sql = {"variable": "SQL_POOL", "namePattern": "x", "containerPattern": "y", "sessions": []}
        guard = {"settings": "settings.json", "writeProtected": ["./guarded"]}  # settings: kept, never read
        return [
            ("name present", put("name", value="demo"), None),
            ("name absent", drop("name"), "name must be"),
            ("name empty", put("name", value=""), "name must be"),
            ("name wrong type", put("name", value=3), "name must be"),
            ("name unsafe", put("name", value="a/b"), "name must be"),
            ("heavyRuns absent", drop("heavyRuns"), None),
            ("heavyRuns empty", put("heavyRuns", value={}), "heavyRuns.slots must be"),
            ("heavyRuns wrong type", put("heavyRuns", value=[]), "heavyRuns must be an object"),
            ("heavyRuns null", put("heavyRuns", value=None), "heavyRuns must be an object"),
            ("slots absent", drop("heavyRuns", "slots"), "heavyRuns.slots must be"),
            ("slots zero", put("heavyRuns", "slots", value=0), "heavyRuns.slots must be"),
            ("slots string", put("heavyRuns", "slots", value="2"), "heavyRuns.slots must be"),
            ("slots bool", put("heavyRuns", "slots", value=True), "heavyRuns.slots must be"),
            ("slots float", put("heavyRuns", "slots", value=2.0), "heavyRuns.slots must be"),
            ("waitSeconds absent", drop("heavyRuns", "waitSeconds"), None),
            ("waitSeconds zero", put("heavyRuns", "waitSeconds", value=0), None),
            ("waitSeconds negative", put("heavyRuns", "waitSeconds", value=-1), "heavyRuns.waitSeconds must be"),
            ("waitSeconds string", put("heavyRuns", "waitSeconds", value="5"), "heavyRuns.waitSeconds must be"),
            ("waitSeconds bool", put("heavyRuns", "waitSeconds", value=False), "heavyRuns.waitSeconds must be"),
            ("commands absent", drop("heavyRuns", "commands"), "heavyRuns.commands must be"),
            ("commands empty", put("heavyRuns", "commands", value=[]), "heavyRuns.commands must be"),
            ("commands wrong type", put("heavyRuns", "commands", value="tool go"), "heavyRuns.commands must be"),
            ("command empty", put("heavyRuns", "commands", value=[[]]), "heavyRuns.commands[0] must be"),
            ("command string", put("heavyRuns", "commands", value=["tool go"]), "heavyRuns.commands[0] must be"),
            ("command word wrong type", put("heavyRuns", "commands", value=[["tool", 3]]),
             "heavyRuns.commands[0] must be"),
            ("command empty word", put("heavyRuns", "commands", value=[["tool", ""]]),
             "heavyRuns.commands[0] must be"),
            ("placeholder not last", put("heavyRuns", "commands", value=[["a", "<relative path>", "b"]]),
             "heavyRuns.commands[0] must be"),
            ("optInProperties empty", put("heavyRuns", "optInProperties", value={}), None),
            ("optInProperties wrong type", put("heavyRuns", "optInProperties", value=["-p:A=1"]),
             "heavyRuns.optInProperties must be"),
            ("optIn value number", put("heavyRuns", "optInProperties", value={"a.csproj": 1}),
             "heavyRuns.optInProperties must be"),
            ("optIn value empty", put("heavyRuns", "optInProperties", value={"a.csproj": ""}),
             "heavyRuns.optInProperties must be"),
            ("optIn list entry empty", put("heavyRuns", "optInProperties", value={"a.csproj": [""]}),
             "heavyRuns.optInProperties must be"),
            ("optIn list entry number", put("heavyRuns", "optInProperties", value={"a.csproj": [2]}),
             "heavyRuns.optInProperties must be"),
            ("filterCharacters present", put("heavyRuns", "filterCharacters", value={"a.csproj": "&"}), None),
            ("filterCharacters empty", put("heavyRuns", "filterCharacters", value={}), None),
            ("filterCharacters list", put("heavyRuns", "filterCharacters", value=["&"]), "heavyRuns.filterCharacters must be"),
            ("filterCharacters string", put("heavyRuns", "filterCharacters", value="&"), "heavyRuns.filterCharacters must be"),
            ("filterCharacters empty value", put("heavyRuns", "filterCharacters", value={"a.csproj": ""}),
             "heavyRuns.filterCharacters must be"),
            ("filterCharacters number", put("heavyRuns", "filterCharacters", value={"a.csproj": 1}),
             "heavyRuns.filterCharacters must be"),
            ("filterCharacters empty key", put("heavyRuns", "filterCharacters", value={"": "&"}),
             "heavyRuns.filterCharacters must be"),
            *[("filterCharacters holds " + label, put("heavyRuns", "filterCharacters", value={"a.csproj": "&" + char}),
               "heavyRuns.filterCharacters must be")
              for label, char in (("a space", " "), ("a semicolon", ";"), ("a dollar", "$"), ("a parenthesis", "("),
                                  ("a quote", "'"), ("a double quote", '"'), ("a backtick", "`"), ("a backslash", "\\"),
                                  ("a newline", "\n"), ("a less-than", "<"), ("a greater-than", ">"))],
            ("projectScript wrong type", put("heavyRuns", "projectScript", value=3), "heavyRuns.projectScript must be"),
            ("projectScript empty", put("heavyRuns", "projectScript", value=""), "heavyRuns.projectScript must be"),
            ("projectScript absolute", put("heavyRuns", "projectScript", value="/etc/x.py"),
             "heavyRuns.projectScript must be"),
            ("projectScript outside project", put("heavyRuns", "projectScript", value="scripts/x.py"),
             "heavyRuns.projectScript must be"),
            ("projectScript dotdot", put("heavyRuns", "projectScript", value="project/../scripts/x.py"),
             "heavyRuns.projectScript must be"),
            ("projectScript names a file (looked for when it is loaded)",
             put("heavyRuns", "projectScript", value="project/none.py"), None),
            ("codex wrong type", put("codex", value="codex"), "codex must be an object"),
            ("codex empty", put("codex", value={}), None),
            ("codex.environment present", put("codex", value=pool), None),
            ("codex.environment empty", put("codex", value={"role": "r", "environment": {}}), None),
            ("codex.environment wrong type", put("codex", value={"role": "r", "environment": ["A=b"]}),
             "codex.environment must be"),
            ("codex.environment value type", put("codex", value={"role": "r", "environment": {"A": 1}}),
             "codex.environment must be"),
            ("codex.environment unsafe name", put("codex", value={"role": "r", "environment": {"A B": "x"}}),
             "codex.environment must be"),
            ("codex.environment unsafe value", put("codex", value={"role": "r", "environment": {"A": "../x"}}),
             "codex.environment must be"),
            ("codex.environment empty value", put("codex", value={"role": "r", "environment": {"A": ""}}),
             "codex.environment must be"),
            ("sqlPools present", put("sqlPools", value=sql), None),
            ("sqlPools empty", put("sqlPools", value={}), None),
            ("sqlPools wrong type", put("sqlPools", value="x"), "sqlPools must be an object"),
            ("sqlPools.variable wrong type", put("sqlPools", value={"variable": 1}), "sqlPools.variable must be"),
            ("sqlPools.variable empty", put("sqlPools", value={"variable": ""}), "sqlPools.variable must be"),
            ("sandbox present", put("sandbox", value=guard), None),
            ("sandbox absent", lambda project: None, None),
            ("sandbox empty", put("sandbox", value={}), None),
            ("sandbox wrong type", put("sandbox", value="x"), "sandbox must be an object"),
            ("sandbox.settings is never read", put("sandbox", value={"settings": 1}), None),
            ("writeProtected wrong type", put("sandbox", value={"writeProtected": "x"}),
             "sandbox.writeProtected must be"),
            ("writeProtected entry empty", put("sandbox", value={"writeProtected": [""]}),
             "sandbox.writeProtected must be"),
            ("writeProtected entry type", put("sandbox", value={"writeProtected": [1]}),
             "sandbox.writeProtected must be"),
        ]

    def test_every_key_is_accepted_or_refused_naming_it(self):
        base = {"heavyRuns": dict(RUNS, waitSeconds=5)}
        for label, change, expected in self.rows():
            project = self.project(**base)
            change(project)
            with self.subTest(label):
                found = self.error(project)
                if expected is None:
                    self.assertIsNone(found)
                else:
                    self.assertIn(expected, found or "")

    def test_a_project_json_that_is_missing_unreadable_or_not_an_object_is_refused(self):
        for label, text in (("not JSON", "{"), ("a list", "[]"), ("a number", "3"), ("empty", ""),
                            ("a byte order mark", "﻿{}"), ("invalid UTF-8", b"\xff\xfe{")):
            with self.subTest(label):
                self.assertIn("project.json", self.error(text) or "")
        done = subprocess.run([sys.executable, "-I", "-B", "-c", DRIVER + "print(module.ERROR)\n", MODULE,
                               os.path.join(self.tmp, "nowhere.json"), self.lanes], cwd=self.tmp, capture_output=True,
                              text=True)
        self.assertIn("can't be read", done.stdout)


class ProjectScriptTests(KitCase):
    """Only the lock root and the pinned tool are project logic, loaded when project.json names the file."""

    def layout(self, text, name="hooks.py", link=False):
        self.settings(kit="kit")  # complete for a kit folder named kit, so the project script may be loaded
        folder = os.path.join(self.tmp, "kit", "project")
        os.makedirs(folder, exist_ok=True)
        real = os.path.join(self.tmp, "elsewhere.py")
        with open(real if link else os.path.join(folder, name), "w") as f:
            f.write(text)
        if link:
            os.symlink(real, os.path.join(folder, name))
        return os.path.join(self.tmp, "kit")

    def drive_kit(self, kit, project, body):
        """The DRIVER with module.KIT set to `kit` before configure, so the named file is looked for in `kit`."""
        code = ("import importlib.util, json, sys\n"
                "spec = importlib.util.spec_from_file_location('heavy_lane', sys.argv[1])\n"
                "module = importlib.util.module_from_spec(spec)\n"
                "module.KIT = sys.argv[4]\nspec.loader.exec_module(module)\nmodule.configure(sys.argv[2])\n" + body)
        done = subprocess.run([sys.executable, "-I", "-B", "-c", code, MODULE, self.write_project(project), self.lanes,
                               kit], cwd=self.tmp, capture_output=True, text=True)
        return done.returncode, done.stdout, done.stderr

    def test_the_named_file_gives_the_lock_root_and_pins_the_tool(self):
        kit = self.layout(PROJECT_SCRIPT % (os.path.join(self.tmp, "root"), "/pinned/tool"))
        project = self.project(heavyRuns=dict(RUNS, projectScript="project/hooks.py"))
        code, out, err = self.drive_kit(kit, project, "print(json.dumps([module.ERROR, module.LOCK_DIR, "
                                                      "module.pin_command(['tool', 'go'])]))\n")
        self.assertEqual((0, ""), (code, err))
        self.assertEqual([None, os.path.join(self.tmp, "root", "demo-heavy-lanes-%d" % os.getuid()),
                          ["/pinned/tool", "go"]], json.loads(out))

    def test_without_the_file_named_the_tool_is_not_pinned_and_the_lock_root_is_the_temporary_folder(self):
        code, out, err = self.drive(self.project(heavyRuns=RUNS),
                                    "module.configure(sys.argv[2])\n"
                                    "print(json.dumps([module.pin_command(['tool', 'go']), module.LOCK_DIR]))\n")
        self.assertEqual((0, ""), (code, err))
        self.assertEqual([["tool", "go"], os.path.join(os.path.realpath("/tmp"), "demo-heavy-lanes-%d" % os.getuid())],
                         json.loads(out))

    def test_a_named_file_that_is_a_link_is_refused(self):
        kit = self.layout("LOCK_ROOT = '/x'\n", link=True)
        project = self.project(heavyRuns=dict(RUNS, projectScript="project/hooks.py"))
        code, out, err = self.drive_kit(kit, project, LOAD)
        self.assertIn("heavyRuns.projectScript project/hooks.py can't be used", out)

    def test_a_project_folder_that_is_a_link_is_refused(self):
        self.layout("LOCK_ROOT = '/x'\n")
        os.rename(os.path.join(self.tmp, "kit", "project"), os.path.join(self.tmp, "elsewhere"))
        os.symlink(os.path.join(self.tmp, "elsewhere"), os.path.join(self.tmp, "kit", "project"))
        project = self.project(heavyRuns=dict(RUNS, projectScript="project/hooks.py"))
        code, out, err = self.drive_kit(os.path.join(self.tmp, "kit"), project, LOAD)
        self.assertIn("heavyRuns.projectScript project/hooks.py can't be used", out)

    def test_a_named_file_that_fails_to_load_is_refused_naming_it(self):
        kit = self.layout("raise SystemExit(5)\n")
        project = self.project(heavyRuns=dict(RUNS, projectScript="project/hooks.py"))
        code, out, err = self.drive_kit(kit, project, LOAD)
        self.assertIn("heavyRuns.projectScript project/hooks.py can't be used", out)


# Replaces os.execve with a print of its program and arguments as JSON then exit 42, and run with a print of what it
# would run; HEAVY_LOCK_HOLDER is unset, then the statements of `setup` (PROOF_HELPERS' functions are there to set it);
# main runs as heavy-lane.sh runs it, with lock=True.
LOCK_BODY = ("import os\n"
             "def execve(path, argv, env):\n"
             "    print(json.dumps([path] + list(argv)), flush=True)\n"
             "    os._exit(42)\n"
             "module.os.execve = execve\n"
             "module.run = lambda command, wait, load=False: print('ran', command, wait, load) or 0\n"
             "os.environ.pop('HEAVY_LOCK_HOLDER', None)\n"
             + "%s"
             + "sys.exit(module.main(sys.argv[4:], lock=True))\n")


# Statements for a driver: the tmp folder, the account's home (module.user_home) under it, the lock folder tmp/lock that
# heavy-lock.py's project.json (tmp/.process/project.json, written by ProofCase) names, and helpers. take(path, pid)
# opens `path` (made when missing), takes its flock and writes heavy-lock's record for `pid`, returning its descriptor;
# claim(descriptor, pid, path) sets HEAVY_LOCK_HOLDER as heavy-lock does, "<descriptor>:<pid>:<path>".
PROOF_HELPERS = ("import fcntl, os\n"
                 "tmp = os.path.dirname(sys.argv[3])\n"
                 "module.user_home = lambda: os.path.join(tmp, 'home')\n"
                 "lock = os.path.join(tmp, 'lock')\n"
                 "kept = []\n"
                 "def take(path, pid=None):\n"
                 "    f = open(os.open(path, os.O_RDWR | os.O_CREAT, 0o600), 'r+')\n"
                 "    kept.append(f)\n"
                 "    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
                 "    f.truncate(0)\n"
                 "    f.write(json.dumps({'pid': os.getppid() if pid is None else pid, 'command': ['x']}))\n"
                 "    f.flush()\n"
                 "    return f.fileno()\n"
                 "def claim(descriptor, pid, path):\n"
                 "    os.environ['HEAVY_LOCK_HOLDER'] = '%s:%s:%s' % (descriptor, pid, path)\n")


# As LOCK_BODY, for what heavy-lock is given: execve (or execv) prints its program and arguments as JSON, then the
# HEAVY_LOCK_HOLDER and DIRECTOR_SETTINGS_DIR of its environment ("absent" when unset), and exits 42; the account's home
# is HOME_FOLDER (module.user_home), whatever HOME says.
ENV_BODY = ("import os\n"
            "def show(path, argv, env):\n"
            "    print(json.dumps([path] + list(argv)))\n"
            "    print(json.dumps([env.get('HEAVY_LOCK_HOLDER', 'absent'), env.get('DIRECTOR_SETTINGS_DIR', 'absent')]),\n"
            "          flush=True)\n"
            "    os._exit(42)\n"
            "module.os.execve = show\n"
            "module.os.execv = lambda path, argv: show(path, argv, os.environ)\n"
            "module.user_home = lambda: %r\n"
            "module.run = lambda command, wait, load=False: print('ran', command, wait, load) or 0\n"
            "sys.exit(module.main(sys.argv[4:], lock=True))\n")


class HeavyLockEnvironmentTests(KitCase):
    """F7: what heavy-lock is given is built, not inherited. It never gets HEAVY_LOCK_HOLDER (only heavy-lock sets it),
    and its DIRECTOR_SETTINGS_DIR is the account's own <home>/.config/director, the home from the account database
    (user_home), never ~ or $HOME or the caller's variable: an agent controls those and the script runs outside the
    sandbox, so a settings file it chose could name any lock folder."""

    def through(self, env=None):
        return self.drive(self.project(heavyRuns=RUNS), ENV_BODY % "/pinned/home", ["tool", "go"], env=env)

    def test_the_settings_folder_is_the_pinned_one_whatever_the_caller_sets(self):
        pinned = "/pinned/home/.config/director"
        for label, env in (("unset", {}), ("the variable", {"DIRECTOR_SETTINGS_DIR": "/evil"}),
                           ("HOME", {"HOME": "/decoy"}), ("both", {"DIRECTOR_SETTINGS_DIR": "/evil", "HOME": "/decoy"})):
            with self.subTest(label):
                code, out, err = self.through(env)
                self.assertEqual((42, ["absent", pinned]), (code, json.loads(out.splitlines()[1])))

    def test_heavy_lock_gets_no_holder_variable(self):
        code, out, err = self.through({"HEAVY_LOCK_HOLDER": ""})
        self.assertEqual((42, "absent"), (code, json.loads(out.splitlines()[1])[0]))

    def test_the_home_is_the_account_databases_not_home_or_a_tilde(self):
        import pwd
        code, out, err = self.drive(self.project(heavyRuns=RUNS), "print(module.user_home())\n",
                                    env={"HOME": "/decoy"})
        self.assertEqual((0, pwd.getpwuid(os.getuid()).pw_dir + "\n"), (code, out))

    def test_a_settings_folder_the_agent_names_cannot_move_the_lock_folder(self):
        """QA's reproduction: a listed command, DIRECTOR_SETTINGS_DIR and HOME pointing at folders whose heavy-lock.json
        names a lock folder inside the repository's hooks. The real heavy-lock runs; neither folder is made."""
        scripts = os.path.join(self.tmp, ".process", "scripts")
        os.makedirs(scripts)
        for name in ("heavy-lock", "heavy-lock.py"):
            shutil.copy2(os.path.join(ROOT, ".process", "scripts", name), scripts)
        proper = os.path.join(self.tmp, "proper-<uid>")
        with open(os.path.join(self.tmp, ".process", "project.json"), "w") as f:
            json.dump({"heavyRuns": {"wrapper": "wrapper.sh", "slots": 2, "lockDir": proper}}, f)
        with open(os.path.join(self.tmp, "wrapper.sh"), "w") as f:
            f.write("#!/bin/sh\necho wrapper ran\n")
        os.chmod(os.path.join(self.tmp, "wrapper.sh"), 0o700)
        evil = [os.path.join(self.tmp, ".claude", "hooks", "evil-%d" % os.getuid()),
                os.path.join(self.tmp, ".claude", "hooks", "evil-home-%d" % os.getuid())]
        for folder, lock in ((os.path.join(self.tmp, "decoy"), evil[0]),
                             (os.path.join(self.tmp, "decoyhome", ".config", "director"), evil[1])):
            os.makedirs(folder)
            with open(os.path.join(folder, "heavy-lock.json"), "w") as f:
                json.dump({"lockDir": lock.replace("-%d" % os.getuid(), "-<uid>"), "slots": 2}, f)
        os.makedirs(os.path.join(self.tmp, "realhome"))
        body = ("module.user_home = lambda: %r\n"
                "sys.exit(module.main(sys.argv[4:], lock=True))\n" % os.path.join(self.tmp, "realhome"))
        code, out, err = self.drive(self.project(heavyRuns=RUNS), body, ["tool", "go"],
                                    env={"DIRECTOR_SETTINGS_DIR": os.path.join(self.tmp, "decoy"),
                                         "HOME": os.path.join(self.tmp, "decoyhome")})
        self.assertEqual((0, "wrapper ran\n"), (code, out), err)
        self.assertEqual([False, False], [os.path.lexists(folder) for folder in evil])
        self.assertTrue(os.path.isdir(proper.replace("<uid>", str(os.getuid()))))


class HeavyLockTests(KitCase):
    """#1812: main with lock=True (the shell script's) runs a command that passed every check through the kit's
    heavy-lock, found beside this script (KIT/scripts/heavy-lock), with its wait twice and --load when asked; with
    HEAVY_LOCK_HOLDER set it runs the command itself; a refused command, or settings that lack the protection, never
    reach the lock."""

    def through(self, args, setup="", project=None):
        return self.drive(project or self.project(heavyRuns=RUNS), LOCK_BODY % setup, args)

    def lock(self):
        return os.path.join(self.tmp, ".process", "scripts", "heavy-lock")

    def test_a_listed_command_runs_through_heavy_lock_with_its_wait_twice(self):
        lock = self.lock()
        code, out, err = self.through(["tool", "go"])
        self.assertEqual((42, [lock, lock, "--wait", "1800", "--wait", "1800", "tool", "go"]), (code, json.loads(out)))

    def test_a_load_run_with_a_wait_passes_both_on(self):
        lock = self.lock()
        code, out, err = self.through(["--wait", "5", "--load", "tool", "go"])
        self.assertEqual((42, [lock, lock, "--wait", "5", "--wait", "5", "--load", "tool", "go"]),
                         (code, json.loads(out)))

    def test_a_refused_command_never_reaches_the_lock(self):
        code, out, err = self.through(["tool", "stop"])
        self.assertEqual((2, ""), (code, out))
        self.assertIn("not an allowed heavy command", err)

    def test_settings_without_the_protection_never_reach_the_lock(self):
        os.unlink(os.path.join(self.tmp, ".claude", "settings.json"))
        code, out, err = self.through(["tool", "go"])
        self.assertEqual((2, ""), (code, out))
        self.assertIn("lacks the write protection", err)

    def test_the_script_runs_main_with_lock_true_when_run_as_a_script(self):
        with open(MODULE, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        calls = [node for block in tree.body if isinstance(block, ast.If) and "__main__" in ast.dump(block.test)
                 for node in ast.walk(block) if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "main"]
        # project_entry is the launcher's own variable (a name, not a constant), so only its presence is checked.
        self.assertEqual([[("lock", True), ("project_entry", None)]],
                         [[(k.arg, getattr(k.value, "value", None)) for k in call.keywords] for call in calls])


class ProofCase(KitCase):
    """#1869: tmp/.process holds heavy-lock.py and the project.json it reads, whose lock folder is tmp/lock; the
    account's home is tmp/home, so heavy-lock.json there (and nowhere else) may move the lock folder."""

    def setUp(self):
        super().setUp()
        os.symlink(sys.executable, os.path.join(self.bin, "python3"))
        scripts = os.path.join(self.tmp, ".process", "scripts")
        os.makedirs(scripts)
        for name in ("heavy-lock", "heavy-lock.py"):
            shutil.copy2(os.path.join(SCRIPTS, name), scripts)
        # The fixture's trusted admission source pins its own account-home provider; no environment override
        # can select it. Keep the actual generic wrapper and production admission/verification functions.
        with open(os.path.join(SCRIPTS, "heavy-lock.py"), encoding="utf-8") as f:
            source = f.read()
        with open(os.path.join(scripts, "heavy-lock.py"), "w", encoding="utf-8") as f:
            f.write("_fixture_entry = __name__\n__name__ = 'fixture_admission'\n" + source
                    + "\naccount_home = lambda: %r\n__name__ = _fixture_entry\n"
                    "if __name__ == '__main__':\n    sys.exit(main(sys.argv[1:]))\n"
                    % os.path.join(self.tmp, "home"))
        self.lock_dir = os.path.join(self.tmp, "lock")
        os.mkdir(self.lock_dir, 0o700)
        os.makedirs(os.path.join(self.tmp, "home", ".config", "director"))
        with open(os.path.join(self.tmp, ".process", "project.json"), "w") as f:
            json.dump({"heavyRuns": {"slots": 2, "reviewerSlots": 1, "lockDir": self.lock_dir}}, f)

    def holds(self, setup, env=None):
        """What holds_lock gives after the driver runs `setup` (PROOF_HELPERS' statements and `p`, the first slot's path,
        and `pid` are there), with nothing else on stderr."""
        body = PROOF_HELPERS + "p = os.path.join(lock, 'slot-1')\npid = os.getppid()\n" + setup + \
            "print(json.dumps(module.holds_lock()))\n"
        code, out, err = self.drive(self.project(heavyRuns=RUNS), body, env=env)
        self.assertEqual((0, ""), (code, err))
        return json.loads(out)

    def entry(self):
        return os.path.join(self.tmp, ".process", "scripts", "heavy-lock.py")

    def admission(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("fixture_lock", self.entry())
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def assert_stopped(self, pid):
        """Keep the original absent-or-zombie assertion; denied inspection is an error, never absence."""
        admission = self.admission()
        try:
            zombie = admission.native_process_info(pid)[2]
        except (ProcessLookupError, FileNotFoundError):
            return
        self.assertTrue(zombie, "owned process survived before rescue: %d" % pid)


class NativeLivenessTests(ProofCase):
    def test_only_absent_or_zombie_is_stopped(self):
        import errno
        for result in ((20, (7, 8), True), ProcessLookupError(errno.ESRCH, "gone"), FileNotFoundError()):
            with self.subTest(result=result):
                reader = SimpleNamespace(native_process_info=lambda pid: result)
                with patch.object(self, "admission", return_value=reader):
                    if isinstance(result, Exception):
                        with patch.object(reader, "native_process_info", side_effect=result):
                            self.assert_stopped(42)
                    else:
                        self.assert_stopped(42)

    def test_inspection_errors_never_certify_a_process_dead(self):
        import errno
        with patch.object(self, "admission", side_effect=FileNotFoundError("reader missing")):
            with self.assertRaises(FileNotFoundError):
                self.assert_stopped(42)
        for error in (PermissionError(errno.EPERM, "denied"), PermissionError(errno.EACCES, "denied"),
                      OSError(errno.EIO, "unknown"), ValueError("partial record"), RuntimeError("unsupported")):
            with self.subTest(error=error):
                reader = SimpleNamespace(native_process_info=lambda pid: None)
                with patch.object(self, "admission", return_value=reader), patch.object(
                        reader, "native_process_info", side_effect=error):
                    with self.assertRaises(type(error)):
                        self.assert_stopped(42)

    def test_a_real_live_survivor_is_rejected_before_rescue(self):
        process = subprocess.Popen([sys.executable, "-I", "-B", "-c", "import time; time.sleep(30)"])
        try:
            with self.assertRaisesRegex(AssertionError, "owned process survived before rescue"):
                self.assert_stopped(process.pid)
        finally:
            process.kill()
            process.wait(timeout=5)


class NativeMetadataTests(ProofCase):
    """Incomplete or mismatched kernel records are never process identity."""

    def test_partial_or_wrong_pid_records_are_rejected_before_executable_inspection(self):
        import ctypes
        import errno
        import struct
        admission = self.admission()
        for size, returned_pid in ((135, 42), (136, 43)):
            with self.subTest(size=size, returned_pid=returned_pid):
                def read(pid, flavor, argument, data, length):
                    struct.pack_into("II", data, 12, returned_pid, 20)
                    ctypes.set_errno(errno.ESRCH)  # A partial read is not an absent process.
                    return size
                library = SimpleNamespace(proc_pidinfo=read, proc_pidpath=lambda *args: self.fail(
                    "executable inspected before metadata validation"))
                with patch.object(admission.sys, "platform", "darwin"), patch.object(ctypes, "CDLL", return_value=library):
                    with self.assertRaises((OSError, ValueError, AssertionError)) as raised:
                        admission.native_process(42)
                    self.assertIsInstance(raised.exception, ValueError)

    def test_native_metadata_preserves_fields_and_inspection_errors(self):
        import ctypes
        import errno
        import io
        import struct
        admission = self.admission()
        for status in (2, 5):
            def read(pid, flavor, argument, data, length):
                self.assertEqual((42, 3, 0, 136), (pid, flavor, argument, length))
                struct.pack_into("I", data, 4, status)
                struct.pack_into("II", data, 12, 42, 20)
                struct.pack_into("QQ", data, 120, 7, 8)
                return 136
            with self.subTest(status=status), patch.object(admission.sys, "platform", "darwin"), patch.object(
                    ctypes, "CDLL", return_value=SimpleNamespace(proc_pidinfo=read)):
                self.assertEqual((20, (7, 8), status == 5), admission.native_process_info(42))
        for size, error in ((0, errno.ESRCH), (0, errno.EPERM), (-1, errno.EACCES), (0, 0)):
            def denied(*args):
                ctypes.set_errno(error)
                return size
            with self.subTest(size=size, error=error), patch.object(admission.sys, "platform", "darwin"), patch.object(
                    ctypes, "CDLL", return_value=SimpleNamespace(proc_pidinfo=denied)):
                with self.assertRaises(OSError) as raised:
                    admission.native_process_info(42)
                self.assertEqual(error, raised.exception.errno)
        for state in (b"S", b"Z"):
            record = b"42 (name with ) parentheses) " + b" ".join([state, b"20"] + [b"0"] * 17 + [b"1234"])
            with self.subTest(state=state), patch.object(admission.sys, "platform", "linux"), patch(
                    "builtins.open", return_value=io.BytesIO(record)) as opened:
                self.assertEqual((20, 1234, state == b"Z"), admission.native_process_info(42))
                opened.assert_called_once_with("/proc/42/stat", "rb")
        with patch.object(admission.sys, "platform", "unsupported"), self.assertRaises(admission.Failure):
            admission.native_process_info(42)

    def test_native_identity_compares_parent_and_lifetime_but_not_status(self):
        admission = self.admission()
        pid = os.getpid()
        before = admission.native_process_info(pid)
        original = admission.native_process(pid)
        self.assertEqual(5, len(original))
        self.assertEqual((os.getppid(), before[1], None), original[2:])
        for after in ((before[0], before[1], not before[2]), (before[0] + 1, before[1], before[2]),
                      (before[0], (1, 2) if sys.platform == "darwin" else 1, before[2])):
            with self.subTest(after=after), patch.object(admission, "native_process_info", side_effect=[before, after]):
                if after[:2] == before[:2]:
                    self.assertEqual(original, admission.native_process(pid))
                else:
                    with self.assertRaisesRegex(ValueError, "lifetime changed"):
                        admission.native_process(pid)


class NativeAncestryTests(KitCase):
    """Native ancestry works without ps and fails closed on inspection errors."""

    def test_a_same_sandbox_ancestor_needs_no_ps_execution(self):
        body = ("from unittest.mock import patch\n"
                "from types import SimpleNamespace\n"
                "lock = SimpleNamespace(native_process_info=lambda pid: (33, (7, 8), False), Failure=RuntimeError)\n"
                "with patch.object(module, 'lock_module', return_value=lock), "
                "patch.object(module.os, 'getppid', return_value=22), "
                "patch.object(module.subprocess, 'run', side_effect=PermissionError('ps denied')):\n"
                "    print(module.is_ancestor(33))\n")
        self.assertEqual((0, "True\n", ""), self.drive(self.project(heavyRuns=RUNS), body))

    def test_inspection_errors_are_not_ancestor_proof(self):
        for error in ("PermissionError('denied')", "OSError('unavailable')", "ValueError('malformed')",
                      "RuntimeError('unsupported platform')"):
            with self.subTest(error=error):
                body = ("from unittest.mock import patch\nfrom types import SimpleNamespace\n"
                        "error = %s\n"
                        "def inspect(pid): raise error\n"
                        "lock = SimpleNamespace(native_process_info=inspect, Failure=RuntimeError)\n"
                        "with patch.object(module, 'lock_module', return_value=lock), "
                        "patch.object(module.os, 'getppid', return_value=22), "
                        "patch.object(module.subprocess, 'run', side_effect=error):\n"
                        "    print(module.is_ancestor(33))\n" % error)
                self.assertEqual((0, "False\n", ""), self.drive(self.project(heavyRuns=RUNS), body))

    def test_a_missing_reader_keeps_direct_parent_acceptance_but_no_other_proof(self):
        body = ("from unittest.mock import patch\n"
                "with patch.object(module, 'lock_module', return_value=None):\n"
                "    print(module.is_ancestor(os.getppid()), module.is_ancestor(os.getpid()), "
                "module.is_ancestor(1), module.is_ancestor(0))\n")
        self.assertEqual((0, "True False False False\n", ""), self.drive(self.project(heavyRuns=RUNS), "import os\n" + body))


class HoldsLockTests(ProofCase):
    """holds_lock: HEAVY_LOCK_HOLDER, "<descriptor>:<pid>:<slot file>", is proof only when the descriptor is this
    process's open file description that holds the flock on a slot file of heavy-lock's own lock folder (the project's
    lockDir, or the machine settings' in the account's own home), and that file's record names the pid."""

    def test_a_caller_created_held_slot_and_ancestor_record_are_no_proof(self):
        for label, setup in (("a slot", "claim(take(p), pid, p)\n"),
                             ("a reviewer slot", "p = os.path.join(lock, 'reviewer-1')\nclaim(take(p), pid, p)\n"),
                             ("a slot of a higher number", "p = os.path.join(lock, 'slot-12')\nclaim(take(p), pid, p)\n")):
            with self.subTest(label):
                self.assertFalse(self.holds(setup))

    def test_the_lock_folder_is_the_settings_lock_dir_when_the_accounts_settings_name_one(self):
        other = os.path.join(self.tmp, "other-lock")
        os.mkdir(other, 0o700)
        with open(os.path.join(self.tmp, "home", ".config", "director", "heavy-lock.json"), "w") as f:
            json.dump({"lockDir": other}, f)
        self.assertEqual([False, False], [
            self.holds("p = os.path.join(%r, 'slot-1')\nclaim(take(p), pid, p)\n" % other),
            self.holds("claim(take(p), pid, p)\n")])

    def test_a_value_that_isnt_descriptor_pid_and_path_is_no_proof(self):
        for label, setup in (
                ("unset", ""), ("empty", "os.environ['HEAVY_LOCK_HOLDER'] = ''\n"),
                ("a bare process ID", "os.environ['HEAVY_LOCK_HOLDER'] = '77'\n"),
                ("a word", "os.environ['HEAVY_LOCK_HOLDER'] = 'x'\n"),
                ("no path", "d = take(p)\nos.environ['HEAVY_LOCK_HOLDER'] = '%s:%s' % (d, pid)\n"),
                ("an empty path", "d = take(p)\nclaim(d, pid, '')\n"),
                ("a relative path", "d = take(p)\nos.chdir(lock)\nclaim(d, pid, 'slot-1')\n"),
                ("a descriptor that isn't a number", "d = take(p)\nclaim('x', pid, p)\n"),
                ("an empty descriptor", "d = take(p)\nos.environ['HEAVY_LOCK_HOLDER'] = ':%s:%s' % (pid, p)\n"),
                ("an empty pid", "d = take(p)\nos.environ['HEAVY_LOCK_HOLDER'] = '%s::%s' % (d, p)\n"),
                ("a negative descriptor", "d = take(p)\nclaim(-3, pid, p)\n"),
                ("a descriptor too large for a descriptor", "d = take(p)\nclaim(10 ** 30, pid, p)\n"),
                ("a pid that isn't a number", "d = take(p)\nclaim(d, 'x', p)\n"),
                ("a trailing newline", "d = take(p)\nclaim(d, pid, p + '\\n')\n"),
                ("a leading space", "d = take(p)\nclaim(' ' + str(d), pid, p)\n"),
                ("a closed descriptor", "d = take(p)\nclaim(900, pid, p)\n")):
            with self.subTest(label):
                self.assertFalse(self.holds(setup))

    def test_a_descriptor_that_isnt_the_held_slot_is_no_proof(self):
        for label, setup in (
                ("standard input", "d = take(p)\nclaim(0, pid, p)\n"),
                ("another file", "d = take(p)\nother = os.open(os.path.join(tmp, 'other'), os.O_RDWR | os.O_CREAT)\n"
                                 "claim(other, pid, p)\n"),
                ("the slot opened again, a second description", "d = take(p)\nb = os.open(p, os.O_RDWR)\n"
                                                                "claim(b, pid, p)\n"),
                ("the slot opened again read-only", "d = take(p)\nb = os.open(p, os.O_RDONLY)\nclaim(b, pid, p)\n"),
                ("a slot nobody holds, its record left", "open(p, 'w').write(json.dumps({'pid': pid, 'command': []}))\n"
                                                         "d = os.open(p, os.O_RDWR)\nclaim(d, pid, p)\n"),
                ("a slot nobody holds, no record", "open(p, 'w').close()\nd = os.open(p, os.O_RDWR)\n"
                                                    "claim(d, pid, p)\n"),
                ("a held lock of its own, named with a held slot's path",
                 "d = take(p)\nmine = take(os.path.join(tmp, 'mine'))\nclaim(mine, pid, p)\n"),
                ("a descriptor held on a file that is no slot of the lock folder",
                 "mine = os.path.join(tmp, 'mine')\nclaim(take(mine), pid, p)\n")):
            with self.subTest(label):
                self.assertFalse(self.holds(setup))

    def test_a_held_file_that_isnt_a_slot_of_the_lock_folder_is_no_proof(self):
        names = ("other", "slot-", "slot-1x", "myslot-1", "slot-1.bak", "reviewer", "slot-a", "Slot-1", "sub/slot-1")
        rows = [("named %s" % name, "p = os.path.join(lock, %r)\nos.makedirs(os.path.dirname(p), exist_ok=True)\n"
                                    "claim(take(p), pid, p)\n" % name) for name in names]
        rows += [("named a slot that doesn't exist", "d = take(p)\nclaim(d, pid, os.path.join(lock, 'slot-2'))\n"),
                 ("in a folder of its own", "p = os.path.join(tmp, 'mine', 'slot-1')\nos.mkdir(os.path.dirname(p))\n"
                                            "claim(take(p), pid, p)\n"),
                 ("in the lock folder's parent", "p = os.path.join(tmp, 'slot-1')\nclaim(take(p), pid, p)\n"),
                 ("by a path that isn't normalized", "d = take(p)\nclaim(d, pid, lock + '/./slot-1')\n"),
                 ("by a link to the held slot", "d = take(p)\nlink = os.path.join(lock, 'slot-2')\nos.symlink(p, link)\n"
                                                "claim(d, pid, link)\n")]
        for label, setup in rows:
            with self.subTest(label):
                self.assertFalse(self.holds(setup))

    def test_a_settings_folder_or_home_the_caller_chose_never_moves_the_lock_folder(self):
        evil, decoy = os.path.join(self.tmp, "evil-settings"), os.path.join(self.tmp, "decoy-home")
        evil_lock = os.path.join(self.tmp, "evil-lock")
        for folder in (evil, os.path.join(decoy, ".config", "director")):
            os.makedirs(folder)
            with open(os.path.join(folder, "heavy-lock.json"), "w") as f:
                json.dump({"lockDir": evil_lock}, f)
        os.mkdir(evil_lock, 0o700)
        setup = "p = os.path.join(%r, 'slot-1')\nclaim(take(p), pid, p)\n" % evil_lock
        for label, env in (("the variable", {"DIRECTOR_SETTINGS_DIR": evil}), ("HOME", {"HOME": decoy})):
            with self.subTest(label):
                self.assertFalse(self.holds(setup, env))

    def test_a_record_that_doesnt_name_the_claimed_pid_is_no_proof(self):
        for label, setup in (
                ("another pid", "claim(take(p), pid + 1, p)\n"),
                ("the record of another pid", "claim(take(p, pid + 1), pid, p)\n"),
                ("a pid of a string", "claim(take(p, str(os.getppid())), pid, p)\n"),
                ("an empty record", "d = take(p)\nos.ftruncate(d, 0)\nclaim(d, pid, p)\n"),
                ("a record that isn't JSON", "d = take(p)\nos.ftruncate(d, 0)\nos.pwrite(d, b'x', 0)\nclaim(d, pid, p)\n"),
                ("a record that isn't an object", "d = take(p)\nos.ftruncate(d, 0)\nos.pwrite(d, b'[1]', 0)\n"
                                                  "claim(d, pid, p)\n"),
                ("a record with no pid", "d = take(p)\nos.ftruncate(d, 0)\nos.pwrite(d, b'{}', 0)\nclaim(d, pid, p)\n")):
            with self.subTest(label):
                self.assertFalse(self.holds(setup))

    def test_a_pid_that_isnt_an_ancestor_is_no_proof_whatever_the_record_says(self):
        for label, setup in (
                ("this process itself", "claim(take(p, os.getpid()), os.getpid(), p)\n"),
                ("process 1", "claim(take(p, 1), 1, p)\n"),
                ("a live process that is no ancestor",
                 "import atexit, subprocess\nother = subprocess.Popen(['sleep', '30'])\natexit.register(other.kill)\n"
                 "claim(take(p, other.pid), other.pid, p)\n"),
                ("a process that has ended",
                 "import subprocess\nother = subprocess.Popen(['true'])\nother.wait()\n"
                 "claim(take(p, other.pid), other.pid, p)\n")):
            with self.subTest(label):
                self.assertFalse(self.holds(setup))

    def test_a_ps_the_caller_puts_first_on_its_path_is_never_run(self):
        fake = os.path.join(self.tmp, "fake")
        os.mkdir(fake)
        with open(os.path.join(fake, "ps"), "w") as f:  # says the process asked about has the parent in $FAKEPID
            f.write("#!/bin/sh\ncat \"$FAKEPID\"\n")
        os.chmod(os.path.join(fake, "ps"), 0o700)
        setup = ("import atexit, subprocess\nother = subprocess.Popen(['sleep', '30'])\natexit.register(other.kill)\n"
                 "open(os.environ['FAKEPID'], 'w').write(str(other.pid))\nclaim(take(p, other.pid), other.pid, p)\n")
        self.assertFalse(self.holds(setup, {"PATH": fake + os.pathsep + "/usr/bin:/bin",
                                            "FAKEPID": os.path.join(self.tmp, "fakepid")}))

    def with_process_info(self, body, pid="other.pid", steps=None):
        """Inject only native parent observations; keep the real holder verifier and bounded walk."""
        setup = ("import atexit, subprocess\nother = subprocess.Popen(['sleep', '30'])\natexit.register(other.kill)\n"
                 "lock_reader = module.lock_module()\ncalls = []\n"
                 "def inspect(pid):\n" + "".join("    " + line + "\n" for line in body.splitlines()) +
                 "lock_reader.native_process_info = inspect\nmodule.lock_module = lambda: lock_reader\n" +
                 ("" if steps is None else "module.MAX_STEPS = %d\n" % steps) +
                 "claim(take(p, %s), %s, p)\n" % (pid, pid))
        return setup

    def test_unusable_native_observations_never_prove_an_ancestor(self):
        for label, body, pid in (
                ("read fails", "raise OSError('cannot inspect')", "other.pid"),
                ("no result", "return ()", "other.pid"),
                ("a word", "return ('abc', 1, False)", "other.pid"),
                ("a negative number", "return (-5, 1, False)", "other.pid"),
                ("zero for claimed pid 0", "return (0, 1, False)", "0"),
                ("one for claimed pid 1", "return (1, 1, False)", "1")):
            with self.subTest(label):
                setup = self.with_process_info(body, pid)
                code, out, err = self.drive(self.project(heavyRuns=RUNS), PROOF_HELPERS +
                    "p = os.path.join(lock, 'slot-1')\n" + setup +
                    "print(json.dumps(module.is_ancestor(%s)))\n" % pid)
                self.assertEqual((0, "false\n", ""), (code, out, err))

    def test_native_ancestry_is_believed_only_while_the_walk_is_within_its_cap(self):
        """A reader that reports each process as its own parent, then names the claimed pid after 20 calls: with the cap at
        5 steps the walk ends in False and doesn't spin; with room for 30 it reaches the pid."""
        body = "calls.append(pid)\nreturn (other.pid if len(calls) > 20 else pid, 1, False)"
        results = []
        for steps in (5, 30, 21, 22):
            setup = self.with_process_info(body, steps=steps)
            # This checks the existing bounded ancestry walk, independently of authenticated admission.
            code, out, err = self.drive(self.project(heavyRuns=RUNS),
                                       PROOF_HELPERS + "p = os.path.join(lock, 'slot-1')\n" + setup
                                       + "print(json.dumps(module.is_ancestor(other.pid)))\n")
            self.assertEqual((0, ""), (code, err))
            results.append(json.loads(out))
        self.assertEqual([False, True, False, True], results)

    def test_a_record_a_killed_heavy_lock_left_is_no_proof_to_a_caller_that_flocks_the_slot_read_only(self):
        """QA's replay: heavy-lock is killed with SIGKILL, its record {"pid": N} stays in the slot and the flock frees
        once the orphaned wrapper ends; a caller then opens the slot read-only, flocks it and claims pid N."""
        wrapper, release = os.path.join(self.tmp, "wrapper.sh"), os.path.join(self.tmp, "release")
        claim_file = os.path.join(self.tmp, "wrapper-claim")
        with open(wrapper, "w") as f:
            f.write("#!/bin/sh\necho \"$HEAVY_LOCK_HOLDER\" > %s\nwhile [ ! -e %s ]; do sleep 0.05; done\n"
                    % (shlex.quote(claim_file), shlex.quote(release)))
        os.chmod(wrapper, 0o700)
        with open(os.path.join(self.tmp, ".process", "project.json"), "w") as f:
            json.dump({"heavyRuns": {"slots": 2, "lockDir": self.lock_dir, "wrapper": "wrapper.sh"}}, f)
        env = dict(os.environ, DIRECTOR_SETTINGS_DIR=os.path.join(self.tmp, "home", ".config", "director"))
        env.pop("HEAVY_LOCK_HOLDER", None)
        slot = os.path.join(self.lock_dir, "slot-1")
        lock = subprocess.Popen([sys.executable, "-I", "-B", os.path.join(self.tmp, ".process", "scripts",
                                                                         "heavy-lock.py"), "run"], cwd=self.tmp, env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lock.wait)
        end = time.monotonic() + 10
        while time.monotonic() < end and not (os.path.exists(claim_file) and os.path.getsize(claim_file)):
            time.sleep(0.02)
        with open(slot) as f:
            recorded = json.load(f)["pid"]
        with open(claim_file) as f:
            issuer = int(f.read().split(":", 2)[1])
        self.assertEqual(issuer, recorded)
        os.kill(issuer, signal.SIGKILL)  # kill the actual admission owner, not its new outer supervisor
        lock.wait()
        open(release, "w").close()  # the orphaned wrapper ends, and with it the last holder of the flock
        end = time.monotonic() + 10
        while time.monotonic() < end:
            with open(slot) as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    time.sleep(0.02)
        self.assertEqual((issuer, True), (recorded, os.path.getsize(slot) > 0))
        self.assertFalse(self.holds("d = os.open(p, os.O_RDONLY)\nfcntl.flock(d, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
                                    "claim(d, %d, p)\n" % recorded))

    def test_a_long_caller_created_record_is_still_no_proof(self):
        self.assertFalse(self.holds("d = take(p)\nos.ftruncate(d, 0)\nos.pwrite(d, json.dumps({'command': ['x' * 9000], "
                                   "'pid': pid}).encode(), 0)\nclaim(d, pid, p)\n"))

    def test_a_lock_folder_that_cant_be_worked_out_is_no_proof(self):
        process = os.path.join(self.tmp, ".process")
        for label, setup in (("a project.json that is gone", "os.unlink(os.path.join(%r, 'project.json'))\n" % process),
                             ("a heavy-lock.py that is gone", "os.unlink(os.path.join(%r, 'scripts', 'heavy-lock.py'))\n"
                              % process),
                             ("a heavy-lock.py that isn't Python", "open(os.path.join(%r, 'scripts', 'heavy-lock.py'), "
                                                                   "'w').write('(')\n" % process)):
            with self.subTest(label):
                self.assertFalse(self.holds("d = take(p)\nclaim(d, pid, p)\n" + setup))

    def test_the_check_never_takes_a_slot_it_found_free(self):
        setup = ("open(p, 'w').write(json.dumps({'pid': pid, 'command': []}))\nd = os.open(p, os.O_RDWR)\n"
                 "claim(d, pid, p)\nprint(json.dumps(module.holds_lock()))\n"
                 "other = os.open(p, os.O_RDWR)\nfcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)\n")
        code, out, err = self.drive(self.project(heavyRuns=RUNS), PROOF_HELPERS + "p = os.path.join(lock, 'slot-1')\n"
                                                                  "pid = os.getppid()\n" + setup)
        self.assertEqual((0, "false\n", ""), (code, out, err))


class ShellProofTests(ProofCase):
    """Codex's finding 2 (#1869): through the real heavy-lane.sh and heavy_lane.py (copied into the kit at tmp/.process),
    a HEAVY_LOCK_HOLDER that is no proof, however malformed, goes through heavy-lock (here a stub that prints a line and
    exits 42) and never ends in a traceback. The shell runs the python3 first on its PATH, the one running these tests."""

    def setUp(self):
        super().setUp()
        scripts = os.path.join(self.tmp, ".process", "scripts")
        for name in ("heavy-lane.sh", "heavy_lane.py", "test-slot", "test_slot.py"):  # heavy-lane.sh starts through test-slot
            shutil.copy2(os.path.join(SCRIPTS, name), scripts)
        with open(os.path.join(scripts, "heavy-lock"), "w") as f:  # replaces the real one ProofCase copied
            f.write("#!/bin/sh\necho through lock\nexit 42\n")
        with open(os.path.join(self.tmp, ".process", "project.json"), "w") as f:
            json.dump(dict(MINIMAL, heavyRuns=dict(RUNS, lockDir=self.lock_dir)), f)
        os.mkdir(os.path.join(self.tmp, "pybin"))
        os.symlink(sys.executable, os.path.join(self.tmp, "pybin", "python3"))

    def shell(self, holder):
        """(exit code, stdout, whether stderr holds a traceback) of heavy-lane.sh on tool go with HEAVY_LOCK_HOLDER `holder`
        (unset when None)."""
        env = {"PATH": os.pathsep.join([os.path.join(self.tmp, "pybin"), self.bin, "/usr/bin", "/bin"]),
               "HOME": self.tmp, "TEST_SLOT_DIR": os.path.join(self.tmp, "test-slots"), "TEST_SLOT_LOAD": "0"}
        if holder is not None:
            env["HEAVY_LOCK_HOLDER"] = holder
        done = subprocess.run([os.path.join(self.tmp, ".process", "scripts", "heavy-lane.sh"), "--wait", "0", "tool", "go"],
                              cwd=self.tmp, env=env, capture_output=True, text=True, timeout=60)
        return done.returncode, done.stdout, "Traceback" in done.stderr

    def test_a_holder_variable_that_is_no_proof_goes_through_heavy_lock_with_no_traceback(self):
        for label, value in (
                ("unset", None), ("empty", ""), ("a word", "word"), ("a bare pid", "77"),
                ("a negative descriptor", "-1:1:/x"), ("a negative pid", "1:-1:/x"),
                ("a 5,000-digit descriptor", "9" * 5000 + ":1:/x"), ("a 5,000-digit pid", "1:" + "9" * 5000 + ":/x"),
                ("a descriptor of 11 digits", "10000000000:1:/x"), ("a pid of 11 digits", "1:10000000000:/x"),
                ("Arabic-Indic digits", "١:١:/x"), ("a leading space", " 1:1:/x"),
                ("a space in the pid", "1: 1:/x"), ("hex digits", "0x1:1:/x"), ("a float", "1.5:1:/x"),
                ("an empty path", "1:1:"), ("a NUL-free control character in the path", "1:1:/x\u0001"),
                ("a huge path", "1:1:/" + "x" * 100000)):
            with self.subTest(label):
                self.assertEqual((42, "through lock\n", False), self.shell(value))


class InvalidProofInputTests(ProofCase):
    """Caller-owned unusable slot inputs must reach real admission, not hang or crash proof checking."""

    def test_a_caller_numeric_overflow_record_reaches_controlled_capacity_refusal(self):
        runs = dict(RUNS, slots=2, lockDir=self.lock_dir, commands=[["/usr/bin/true"]])
        project = self.project(heavyRuns=runs)
        with open(os.path.join(self.tmp, ".process", "project.json"), "w") as f:
            json.dump(project, f)
        path = os.path.join(self.lock_dir, "slot-1")
        body = DRIVER + "module.user_home = lambda: %r\n" % os.path.join(self.tmp, "home")
        body += "sys.exit(module.main(['--wait', '0', '/usr/bin/true'], lock=True))\n"
        for value in ("1e400", "-1e400"):
            with self.subTest(value=value), open(path, "w+") as held:
                held.write('{"pid":' + value + ',"command":[]}')
                held.flush()
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                done = subprocess.run([sys.executable, "-I", "-B", "-c", body, MODULE,
                                       self.write_project(project), self.lanes], cwd=self.tmp,
                                      env={"PATH": self.bin + ":/usr/bin:/bin", "HEAVY_LOCK_HOLDER":
                                           "%d:%d:%s" % (held.fileno(), os.getpid(), path)},
                                      pass_fds=(held.fileno(),), capture_output=True, text=True, timeout=5)
                self.assertEqual((3, ""), (done.returncode, done.stdout), done.stderr)
                self.assertIn("all 1 slots are held: slot-1 an unreadable holder record", done.stderr)
                self.assertNotIn("Traceback", done.stderr)

    def test_an_unauthenticated_held_slot_is_rejected_before_its_record_is_read(self):
        body = PROOF_HELPERS + (
            "p = os.path.join(lock, 'slot-1')\nd = take(p)\nclaim(d, os.getppid(), p)\n"
            "reads = []\noriginal = module.os.pread\n"
            "def observed(fd, count, offset):\n"
            "    if fd == d: reads.append(count)\n"
            "    return original(fd, count, offset)\n"
            "module.os.pread = observed\n"
            "print(json.dumps([module.holds_lock(), reads]))\n")
        code, out, err = self.drive(self.project(heavyRuns=RUNS), body)
        self.assertEqual((0, ""), (code, err))
        self.assertEqual([False, []], json.loads(out))

    def refused(self, kind):
        self.assertGreater(os.getloadavg()[0], 0.01)
        runs = dict(RUNS, slots=2, lockDir=self.lock_dir, commands=[["/usr/bin/true"]],
                    loadCeilings=[{"from": "00:00", "to": "23:59", "ceiling": 0.01}])
        project = self.project(heavyRuns=runs)
        with open(os.path.join(self.tmp, ".process", "project.json"), "w") as f:
            json.dump(project, f)
        path = os.path.join(self.lock_dir, "slot-1")
        held = None
        process = None
        try:
            if kind == "fifo":
                os.mkfifo(path, 0o600)  # No writer: proof checking must not wait for one.
            else:
                held = open(path, "w+")
                held.write('{"pid":%d,"command":' % os.getpid() + '[' * 2000 + '0' + ']' * 2000 + '}')
                held.flush()
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            number = held.fileno() if held else 0
            body = DRIVER + "module.user_home = lambda: %r\n" % os.path.join(self.tmp, "home")
            body += "sys.exit(module.main(['--wait', '0', '/usr/bin/true'], lock=True))\n"
            process = subprocess.Popen(
                [sys.executable, "-I", "-B", "-c", body, MODULE, self.write_project(project), self.lanes],
                cwd=self.tmp, env={"PATH": self.bin + ":/usr/bin:/bin",
                                   "HEAVY_LOCK_HOLDER": "%d:%d:%s" % (number, os.getpid(), path)},
                pass_fds=(number,) if held else (), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                out, err = process.communicate(timeout=3)
            except subprocess.TimeoutExpired:
                self.fail("unusable claimed slot blocked before real admission")
            self.assertEqual((3, ""), (process.returncode, out), err)
            self.assertIn("over the ceiling 0.01", err)
            self.assertNotIn("Traceback", err)
        finally:
            # Observe/assert first; rescue only this fixture's caller after a blocked proof check.
            if process is not None:
                if process.poll() is None:
                    process.kill()
                process.communicate(timeout=5)
            if held is not None:
                held.close()

    def test_a_caller_fifo_reaches_real_admission_without_a_writer(self):
        self.refused("fifo")

    def test_a_caller_held_deep_json_record_reaches_real_admission(self):
        self.refused("deep-record")


class RunsInsideTheLockTests(ProofCase):
    """#1869: main with lock=True treats a run as inside the lock only on that proof."""

    def through(self, setup, args=("tool", "go"), env=None):
        body = PROOF_HELPERS + "p = os.path.join(lock, 'slot-1')\npid = os.getppid()\n"
        return self.drive(self.project(heavyRuns=RUNS), LOCK_BODY % (body + setup), list(args), env=env)

    def test_a_caller_that_sets_the_holder_variable_itself_still_runs_through_heavy_lock(self):
        lock = os.path.join(self.tmp, ".process", "scripts", "heavy-lock")
        for label, setup in (("a process ID", "os.environ['HEAVY_LOCK_HOLDER'] = '77'\n"),
                             ("a word", "os.environ['HEAVY_LOCK_HOLDER'] = 'x'\n"),
                             ("nothing", "os.environ['HEAVY_LOCK_HOLDER'] = ''\n"),
                             ("an open descriptor of its own", "other = os.open(os.path.join(tmp, 'o'), "
                                                               "os.O_RDWR | os.O_CREAT)\nclaim(other, pid, p)\n"),
                             ("a lock of its own", "mine = os.path.join(tmp, 'mine')\nclaim(take(mine), pid, mine)\n"),
                             ("the slot opened again", "d = take(p)\nclaim(os.open(p, os.O_RDWR), pid, p)\n")):
            with self.subTest(label):
                code, out, err = self.through(setup)
                self.assertEqual((42, [lock, lock, "--wait", "1800", "--wait", "1800", "tool", "go"]),
                                 (code, json.loads(out)))

    def test_a_caller_created_held_slot_still_goes_through_heavy_lock(self):
        code, out, err = self.through("claim(take(p), pid, p)\n")
        lock = os.path.join(self.tmp, ".process", "scripts", "heavy-lock")
        self.assertEqual(42, code, out + err)
        self.assertEqual((42, [lock, lock, "--wait", "1800", "--wait", "1800", "tool", "go"]),
                         (code, json.loads(out)))

    def test_a_caller_created_inherited_slot_cannot_bypass_the_real_load_guard(self):
        """F1: the real module/lock refuse both the bare-token control and a caller-held slot naming its alive parent.
        The fixture owns its configuration, slot and home; /usr/bin/true is the actual admitted command."""
        self.assertGreater(os.getloadavg()[0], 0.01, "F1 reproduction requires actual load above its 0.01 ceiling")
        runs = dict(RUNS, slots=2, lockDir=self.lock_dir, commands=[["/usr/bin/true"]],
                    loadCeilings=[{"from": "00:00", "to": "23:59", "ceiling": 0.01}])
        with open(os.path.join(self.tmp, ".process", "project.json"), "w") as f:
            json.dump(self.project(heavyRuns=runs), f)
        script = os.path.join(self.tmp, "caller.py")
        with open(script, "w") as f:
            f.write(DRIVER + "module.user_home = lambda: %r\n"
                    "sys.exit(module.main(['--wait', '0', '/usr/bin/true'], lock=True))\n"
                    % os.path.join(self.tmp, "home"))
        path = os.path.join(self.lock_dir, "slot-1")
        with open(path, "w+") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            json.dump({"pid": os.getpid(), "command": ["/usr/bin/true"]}, held)
            held.flush()
            for label, holder in (("bare token", str(os.getpid())),
                                  ("caller-created inherited proof", "%d:%d:%s" %
                                   (held.fileno(), os.getpid(), path))):
                with self.subTest(label):
                    done = subprocess.run(
                        [sys.executable, "-I", "-B", script, MODULE, self.write_project(self.project(heavyRuns=runs)),
                         self.lanes], cwd=self.tmp, env={"PATH": self.bin + ":/usr/bin:/bin", "HEAVY_LOCK_HOLDER": holder},
                        pass_fds=(held.fileno(),), capture_output=True, text=True, timeout=30)
                    self.assertEqual((3, ""), (done.returncode, done.stdout), done.stderr)
                    self.assertIn("over the ceiling 0.01", done.stderr)
                    self.assertNotIn("Traceback", done.stderr)

    def test_a_run_heavy_lock_starts_holds_the_proof_and_never_waits_for_the_lock_again(self):
        self.genuine_wrapper(sys.executable)

    def test_a_supported_alternate_python_wrapper_never_waits_for_the_lock_again(self):
        alternatives = [path for path in ("/usr/bin/python3", "/opt/homebrew/bin/python3")
                        if os.path.isfile(path) and subprocess.check_output(
                            [path, "-I", "-B", "-c", "import sys; print(sys.version_info[:2])"], text=True).strip()
                        != str(sys.version_info[:2])]
        self.assertTrue(alternatives, "this mixed-interpreter control requires the two supported macOS Pythons")
        self.genuine_wrapper(alternatives[0])

    def test_an_ordinary_python_installation_and_venv_can_use_verified_admission(self):
        installed = "/opt/homebrew/opt/python@3.13/bin/python3.13"
        self.assertTrue(os.path.isfile(installed), "the independently observed Python 3.13 installation is required")
        venv = os.path.join(self.tmp, "ordinary-venv")
        subprocess.run([installed, "-m", "venv", "--without-pip", venv], check=True, timeout=30)
        for interpreter in (installed, os.path.join(venv, "bin", "python")):
            with self.subTest(interpreter=interpreter):
                self.genuine_wrapper(interpreter, launcher=interpreter)

    def test_equivalent_pinned_settings_paths_keep_the_genuine_fast_path(self):
        for suffix in ("", "/", "/.", "/../director"):
            with self.subTest(suffix=suffix):
                self.genuine_wrapper(sys.executable, settings_suffix=suffix)

    def test_a_genuine_deep_record_falls_back_to_normal_capacity_refusal(self):
        self.admitted_record()

    def test_a_genuine_non_utf8_record_falls_back_to_normal_capacity_refusal(self):
        self.admitted_record(malformed=True)

    def admitted_record(self, malformed=False):
        driver = DRIVER + "module.user_home = lambda: %r\n" % os.path.join(self.tmp, "home")
        driver += (
            "import os\nassert module.holds_lock(), 'genuine native proof required'\n"
            "print('genuine', flush=True)\n"
            "number, pid, path = os.environ['HEAVY_LOCK_HOLDER'].split(':', 2)\n"
            "record = ('{\"pid\":' + pid + ',\"command\":' + '[' * 2000 + '0' + ']' * 2000 + '}').encode()\n"
            "malformed = %r\nif malformed: record = b'\\xff'\n"
            "os.ftruncate(int(number), len(record))\nos.pwrite(int(number), record, 0)\n"
            "print('proof', module.holds_lock(), flush=True)\n"
            "if not malformed and sys.version_info[:2] >= (3, 14): sys.exit(0)\n"
            "sys.exit(module.main(['--wait', '0', 'tool', 'go'], lock=True))\n" % malformed)
        script = os.path.join(self.tmp, "deep-driver.py")
        with open(script, "w") as f:
            f.write(driver)
        wrapper = os.path.join(self.tmp, "wrapper.sh")
        with open(wrapper, "w") as f:
            f.write("#!/bin/sh\n" + shlex.join([sys.executable, "-I", "-B", script, MODULE,
                    self.write_project(self.project(heavyRuns=RUNS)), self.lanes]) + "\n")
        os.chmod(wrapper, 0o700)
        with open(os.path.join(self.tmp, ".process", "project.json"), "w") as f:
            json.dump({"heavyRuns": {"slots": 2, "lockDir": self.lock_dir, "wrapper": "wrapper.sh"}}, f)
        env = dict(os.environ, DIRECTOR_SETTINGS_DIR=os.path.join(self.tmp, "home", ".config", "director"),
                   PATH=self.bin + ":/usr/bin:/bin")
        env.pop("HEAVY_LOCK_HOLDER", None)
        done = subprocess.run([sys.executable, "-I", "-B", os.path.join(self.tmp, ".process", "scripts",
                              "heavy-lock.py"), "tool", "go"], cwd=self.tmp, env=env,
                              capture_output=True, text=True, timeout=10)
        if not malformed and sys.version_info[:2] >= (3, 14):
            self.assertEqual((0, "genuine\nproof True\n"), (done.returncode, done.stdout), done.stderr)
        else:
            self.assertEqual((3, "genuine\nproof False\n"), (done.returncode, done.stdout), done.stderr)
            self.assertIn("an unreadable holder record", done.stderr)
            self.assertIn("refused", done.stderr)
        self.assertNotIn("Traceback", done.stderr)

    def genuine_wrapper(self, interpreter, launcher=None, settings_suffix=""):
        """The real heavy-lock, with one slot, runs a wrapper that runs main as heavy-lane.sh does (the wrapper adds
        --wait 1, so a second wait for the one slot would end in 3, not hang)."""
        wrapper, script = os.path.join(self.tmp, "wrapper.sh"), os.path.join(self.tmp, "driver.py")
        driver = DRIVER + (("module.user_home = lambda: %r\nmodule.run = lambda command, wait, load=False, outer=False: " +
                           "print('ran', command, wait, load, outer) or 0\n" +
                           "import os\nproof = os.environ['HEAVY_LOCK_HOLDER'].split(':', 2)\n" +
                           "os.pwrite(int(proof[0]), json.dumps({'pid': int(proof[1]), 'command': ['x' * 9000]}).encode(), 0)\n" +
                           "print(json.dumps(module.holds_lock()), flush=True)\n" +
                           "sys.exit(module.main(['--wait', '1'] + sys.argv[4:], lock=True))\n")
                           % os.path.join(self.tmp, "home"))
        with open(script, "w") as f:
            f.write(driver)
        with open(wrapper, "w") as f:  # a shell that runs python as its child, as heavy-lane.sh does: two levels below heavy-lock
            f.write("#!/bin/sh\n%s -I -B %s %s %s %s \"$@\"\n" % (shlex.quote(interpreter), shlex.quote(script),
                                                                 shlex.quote(MODULE), shlex.quote(self.write_project(
                                                                     self.project(heavyRuns=RUNS))),
                                                                 shlex.quote(self.lanes)))
        os.chmod(wrapper, 0o700)
        with open(os.path.join(self.tmp, ".process", "project.json"), "w") as f:
            json.dump({"heavyRuns": {"slots": 2, "lockDir": self.lock_dir, "wrapper": "wrapper.sh"}}, f)
        env = dict(os.environ, DIRECTOR_SETTINGS_DIR=os.path.join(self.tmp, "home", ".config", "director") + settings_suffix,
                   PATH=self.bin + os.pathsep + "/usr/bin:/bin")
        env.pop("HEAVY_LOCK_HOLDER", None)
        done = subprocess.run([launcher or sys.executable, "-I", "-B", os.path.join(self.tmp, ".process", "scripts",
                                                                          "heavy-lock.py"), "tool", "go"],
                              cwd=self.tmp, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual((0, "true\nran ['tool', 'go'] 1 False True\n", []),
                         (done.returncode, done.stdout, [line for line in done.stderr.splitlines()
                                                         if line.startswith("heavy-lock:")]))


class BrokerAdmissionTests(ProofCase):
    """Actual native launch, pinned admission and owned process cleanup; no machine settings or slots."""

    def test_broker_stop_waits_for_admission_cleanup_before_ending_ownership(self):
        from unittest.mock import patch
        admission = self.admission()
        events = []
        witness = os.path.join(self.tmp, "ready-broker")
        os.mkdir(witness + ".started")  # Admission installed its handler and won startup.

        class Broker:
            pid = 12345  # no real signal: killpg is replaced below
            args = ["broker", "a", "b", "c", witness]

            def wait(self, timeout=None):
                events.append(("wait", timeout))
                if timeout is not None:
                    raise subprocess.TimeoutExpired("broker", timeout)
                events.append(("admission", "cleaned and reaped"))
                return 130

        with patch.object(admission, "ignore_stopping"), patch.object(
                admission.os, "killpg", side_effect=lambda pid, number: events.append(("signal", number))):
            admission.stop(Broker(), broker=True)
        self.assertEqual([("signal", signal.SIGINT), ("wait", None), ("admission", "cleaned and reaped")], events)

    def test_stop_after_native_popen_before_admission_ready_cannot_launch_a_wrapper(self):
        # Hold the real admission before it installs handlers until supervisor cleanup kills it.
        # A timed sleep can expire while the supervisor is descheduled after native Popen.
        with open(self.entry(), encoding="utf-8") as f:
            source = f.read()
        with open(self.entry(), "w", encoding="utf-8") as f:
            f.write("import os,signal,sys\n"
                    "if '--native-admission' in sys.argv: os.kill(os.getpid(), signal.SIGSTOP)\n" + source)
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=number):
                env = self.policy()
                scratch = os.path.join(self.tmp, "early-scratch-%d" % number)
                os.mkdir(scratch)
                env["TMPDIR"] = scratch
                wrapper = os.path.join(self.tmp, "early-wrapper-%d" % number)
                broker = os.path.join(self.tmp, "early-broker-%d" % number)
                self.wrapper("echo $$ > %s\nexec /bin/sleep 30\n" % shlex.quote(wrapper))
                driver = os.path.join(self.tmp, "early-driver.py")
                with open(driver, "w") as f:
                    f.write("import importlib.util,os,signal,subprocess,time\n"
                            "s=importlib.util.spec_from_file_location('lock',%r)\n"
                            "m=importlib.util.module_from_spec(s)\ns.loader.exec_module(m)\n"
                            "real=subprocess.Popen\n"
                            "def launch(command,*args,**kw):\n"
                            "    p=real(command,*args,**kw)\n"
                            "    if command[0]==m.native_prefix()[0]:\n"
                            "        with open(%r,'w') as f:f.write(str(p.pid))\n"
                            "        time.sleep(1.5)\n"  # Force the scheduler delay that defeated the old sleep.
                            "        os.kill(os.getpid(),%d)\n"
                            "    return p\n"
                            "subprocess.Popen=launch\nsignal.signal(signal.SIGINT,signal.SIG_IGN)\n"
                            "raise SystemExit(m.main(['anything']))\n" % (self.entry(), broker, number))
                process = subprocess.Popen([sys.executable, "-I", "-B", driver], env=env,
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                try:
                    try:
                        out, err = process.communicate(timeout=4)
                    except subprocess.TimeoutExpired:
                        self.fail("early stop was lost before admission installed its handler")
                    self.assertEqual((128 + number, "", ""), (process.returncode, out, err))
                    self.assertFalse(os.path.exists(wrapper), "wrapper launched after early stop")
                    with open(broker) as f:
                        pid = int(f.read())
                    self.assert_stopped(pid)
                    self.assertEqual([], os.listdir(scratch))
                    self.assertEqual([], os.listdir(self.lock_dir))
                finally:
                    # Rescue only after the assertions; these PID files belong to this fixture.
                    for path in (wrapper, broker):
                        if os.path.exists(path):
                            with open(path) as f:
                                pid = int(f.read())
                            try:
                                os.killpg(pid, signal.SIGKILL)
                            except ProcessLookupError:
                                pass  # The owned group already exited.
                    if process.poll() is None:
                        process.kill()
                    process.communicate(timeout=5)

    def policy(self, **extra):
        runs = dict(slots=2, lockDir=self.lock_dir, wrapper="wrapper.sh")
        runs.update(extra)
        with open(os.path.join(self.tmp, ".process", "project.json"), "w") as f:
            json.dump({"heavyRuns": runs}, f)
        return {"PATH": "/usr/bin:/bin", "DIRECTOR_SETTINGS_DIR": os.path.join(self.tmp, "home", ".config", "director")}

    def wrapper(self, text):
        path = os.path.join(self.tmp, "wrapper.sh")
        with open(path, "w") as f:
            f.write("#!/bin/sh\n" + text)
        os.chmod(path, 0o700)

    def test_native_admission_ignores_caller_settings_and_holder(self):
        self.assertGreater(os.getloadavg()[0], 0.01)
        env = self.policy(loadCeilings=[{"from": "00:00", "to": "23:59", "ceiling": 0.01}])
        evil = os.path.join(self.tmp, "caller-settings")
        os.mkdir(evil)
        with open(os.path.join(evil, "heavy-lock.json"), "w") as f:
            json.dump({"lockDir": self.lock_dir, "slots": 100,
                       "loadCeilings": [{"from": "00:00", "to": "23:59", "ceiling": 1000000}]}, f)
        env.update(DIRECTOR_SETTINGS_DIR=evil, HOME=evil, HEAVY_LOCK_HOLDER="forged")
        self.wrapper("echo incorrectly-admitted\n")
        command = self.admission().broker_command(os.path.join(self.tmp, "native"), ["--wait", "0", "anything"])
        done = subprocess.run(command,
                              env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual((3, ""), (done.returncode, done.stdout), done.stderr)
        self.assertIn("over the ceiling 0.01", done.stderr)

    def test_a_genuine_issuer_cannot_be_claimed_for_a_different_slot(self):
        env = self.policy()
        script = os.path.join(self.tmp, "binding.py")
        with open(script, "w") as f:
            f.write(DRIVER + PROOF_HELPERS +
                    "print(module.holds_lock(), flush=True)\n"
                    "old = os.environ['HEAVY_LOCK_HOLDER'].split(':', 2)\n"
                    "p = os.path.join(lock, 'slot-2')\n"
                    "d = take(p, int(old[1]))\nos.dup2(d, int(old[0]))\n"
                    "claim(int(old[0]), int(old[1]), p)\n"
                    "print(module.holds_lock(), flush=True)\n")
        project = self.write_project(self.project(heavyRuns=RUNS))
        self.wrapper("%s -I -B %s %s %s %s\n" % tuple(map(shlex.quote,
                     [sys.executable, script, MODULE, project, self.lanes])))
        done = subprocess.run([sys.executable, "-I", "-B", self.entry(), "anything"],
                              env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual((0, "True\nFalse\n"), (done.returncode, done.stdout), done.stderr)

    def test_an_unrelated_native_broker_does_not_authenticate_a_caller_child(self):
        script = os.path.join(self.tmp, "untrusted-child.py")
        project = self.write_project(self.project(heavyRuns=RUNS))
        child = DRIVER + "module.user_home = lambda: %r\nprint(module.holds_lock())\n" % os.path.join(self.tmp, "home")
        with open(script, "w") as f:
            f.write(DRIVER + PROOF_HELPERS +
                    "import subprocess\np = os.path.join(lock, 'slot-1')\nd = take(p, os.getpid())\n"
                    "claim(d, os.getpid(), p)\n"
                    "done = subprocess.run([sys.executable, '-I', '-B', '-c', %r] + sys.argv[1:4], pass_fds=(d,))\n"
                    "sys.exit(done.returncode)\n" % child)
        admission = self.admission()
        done = subprocess.run(admission.native_prefix() + [os.path.join(self.tmp, "unrelated"),
                               admission.native_process(os.getpid())[0], "-I", "-B", script, MODULE, project, self.lanes],
                              capture_output=True, text=True, timeout=30)
        self.assertEqual((0, "False\n"), (done.returncode, done.stdout), done.stderr)

    def test_supervisor_stops_its_admission_wrapper_and_descendant_before_rescue(self):
        import select
        admission = self.admission()
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=number):
                env = self.policy()
                scratch = os.path.join(self.tmp, "scratch-%d" % number)
                os.mkdir(scratch)
                env["TMPDIR"] = scratch
                script = os.path.join(self.tmp, "waiting.py")
                with open(script, "w") as f:
                    f.write("import os,subprocess,time,signal\n"
                            "def stopping(*unused):\n"
                            "    print('cleaning',flush=True)\n    time.sleep(0.2)\n    raise SystemExit(0)\n"
                            "signal.signal(signal.SIGTERM,stopping)\n"
                            "child=subprocess.Popen(['/bin/sleep','30'])\n"
                            "print(os.getpid(),child.pid,flush=True)\ntime.sleep(30)\n")
                self.wrapper("exec %s -I -B %s\n" % (shlex.quote(sys.executable), shlex.quote(script)))
                process = subprocess.Popen([sys.executable, "-I", "-B", self.entry(), "anything"],
                                           env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                owned = []
                try:
                    self.assertTrue(select.select([process.stdout], [], [], 5)[0], "wrapper did not start")
                    owned = [int(value) for value in process.stdout.readline().split()]
                    self.assertEqual(2, len(owned))
                    with open(os.path.join(self.lock_dir, "slot-1")) as f:
                        issuer = json.load(f)["pid"]
                    broker = admission.native_process(issuer)[2]
                    self.assertEqual(process.pid, admission.native_process(broker)[2])
                    owned.extend([issuer, broker])
                    process.send_signal(number)
                    self.assertTrue(select.select([process.stdout], [], [], 5)[0], "cleanup did not start")
                    self.assertEqual("cleaning\n", process.stdout.readline())
                    process.send_signal(signal.SIGTERM)  # while its wrapper is demonstrably still cleaning
                    out, err = process.communicate(timeout=15)
                    self.assertEqual(128 + number, process.returncode, err)
                    for pid in owned:
                        self.assert_stopped(pid)
                    self.assertEqual([], os.listdir(scratch), "broker scratch survived before rescue")
                finally:
                    if process.poll() is None:
                        process.kill()
                    process.communicate()
                    for pid in owned:
                        try:
                            os.kill(pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass  # Already gone after the pre-rescue observation; no owned process remains to kill.


class LoaderTests(KitCase):
    """Anything that reaches the project script other than through main (the check runner's pin and check) gets it only
    once the settings are complete: hooks() raises Failure with the refusal and never runs the file."""

    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.tmp, ".process", "project"))
        self.marker = os.path.join(self.tmp, "marker")
        with open(os.path.join(self.tmp, ".process", "project", "hooks.py"), "w") as f:
            f.write("open(%r, 'w').write('ran')\ndef pinned(command):\n    return ['/pinned'] + list(command[1:])\n"
                    % self.marker)
        self.project_json = self.project(heavyRuns=dict(RUNS, projectScript="project/hooks.py"))

    def test_an_incomplete_settings_file_refuses_the_load_and_the_file_never_runs(self):
        self.settings(without=["./.process/project"])
        code, out, err = self.drive(self.project_json, LOAD)
        self.assertEqual((0, ""), (code, err))
        self.assertTrue(out.startswith("refused: .claude/settings.json lacks"), out)
        self.assertFalse(os.path.exists(self.marker))

    def test_pin_command_and_the_names_a_wrapper_serves_refuse_the_same_way(self):
        self.settings(without=["./.process/project"])
        body = ("for call in (lambda: module.pin_command(['tool']), lambda: module.pinned, lambda: module.LOCK_ROOT):\n"
                "    try:\n        call()\n    except module.Failure as error:\n        print(str(error)[:8])\n")
        code, out, err = self.drive(self.project_json, body)
        self.assertEqual((0, "", ["refused:"] * 3), (code, err, out.split()))
        self.assertFalse(os.path.exists(self.marker))

    def test_a_complete_settings_file_loads_the_file_once_and_serves_its_names(self):
        code, out, err = self.drive(self.project_json, "print(json.dumps([module.pin_command(['tool', 'go']), "
                                                       "module.pinned(['x', 'y'])]))\n")
        self.assertEqual((0, "", [["/pinned", "go"], ["/pinned", "y"]]), (code, err, json.loads(out)))
        with open(self.marker) as f:
            self.assertEqual("ran", f.read())


class WrapperTests(KitCase):
    """The old-path wrapper adds its own folder to what must be protected, whatever project.json lists."""

    def test_the_old_paths_folder_is_required_without_project_json_listing_it(self):
        for folder in ("scripts", "project"):
            os.makedirs(os.path.join(self.tmp, ".process", folder), exist_ok=True)
        os.makedirs(os.path.join(self.tmp, ".claude", "scripts"))
        shutil.copy2(os.path.join(ROOT, ".claude", "scripts", "heavy_lane.py"), os.path.join(self.tmp, ".claude",
                                                                                              "scripts"))
        shutil.copy2(MODULE, os.path.join(self.tmp, ".process", "scripts", "heavy_lane.py"))
        wrapper = os.path.join(self.tmp, ".claude", "scripts", "heavy_lane.py")
        path = self.write_project(self.project(heavyRuns=RUNS))
        code = ("import importlib.util, json, sys\n"
                "spec = importlib.util.spec_from_file_location('heavy_lane', sys.argv[1])\n"
                "module = importlib.util.module_from_spec(spec)\nspec.loader.exec_module(module)\n"
                "module.configure(sys.argv[2])\nprint(json.dumps(module.protection_refusal()))\n")
        done = subprocess.run([sys.executable, "-I", "-B", "-c", code, wrapper, path], cwd=self.tmp,
                              capture_output=True, text=True)
        self.assertEqual((0, "", "refused: .claude/settings.json lacks the write protection for the scripts that run "
                                 "outside the sandbox; missing: ./.claude/scripts in sandbox.filesystem.denyWrite; "
                                 "Edit(/.claude/scripts/**) in permissions.deny"),
                         (done.returncode, done.stderr, json.loads(done.stdout)))


class RefusalTests(KitCase):
    """protection_refusal reads the fixed settings file (<tmp>/.claude/settings.json) for the kit at <tmp>/.process:
    an entry counts only as that exact string, an element of its list; a file that can't be read holds nothing."""

    def refusal(self, text=None, leave=False):
        """protection_refusal() with the settings file holding `text` (removed when None); `leave` keeps whatever is
        there."""
        path = os.path.join(self.tmp, ".claude", "settings.json")
        if not leave and os.path.lexists(path):
            os.rmdir(path) if os.path.isdir(path) else os.unlink(path)
        if text is not None and not leave:
            with open(path, "w") as f:
                f.write(text)
        code, out, err = self.drive(self.project(heavyRuns=RUNS), "print(json.dumps(module.protection_refusal()))\n")
        self.assertEqual((0, ""), (code, err))
        return json.loads(out)

    def test_an_exact_string_entry_counts_and_nothing_near_it_does(self):
        for entry in ("./.process/scripts ", " ./.process/scripts", "./.Process/scripts", ".process/scripts",
                      "./.process/scripts/", "././.process/scripts", "./.process/scripts*", "./.process"):
            with self.subTest(entry=entry):
                settings = json.loads(json.dumps({"sandbox": {"enabled": True, "failIfUnavailable": True,
                                                              "filesystem": {"denyWrite": [entry] + KIT_ENTRIES[1:]}},
                                                  "permissions": {"deny": KIT_RULES}}))
                self.assertTrue(self.refusal(json.dumps(settings)).endswith(
                    "missing: ./.process/scripts in sandbox.filesystem.denyWrite"))

    def test_enabled_and_fail_if_unavailable_must_be_the_json_value_true(self):
        for key, named in (("enabled", "true in sandbox.enabled"),
                           ("failIfUnavailable", "true in sandbox.failIfUnavailable")):
            for value in (False, "true", 1, None):
                self.settings(**{"enabled" if key == "enabled" else "failing": value})
                with open(os.path.join(self.tmp, ".claude", "settings.json")) as f:
                    text = f.read()
                with self.subTest(key=key, value=value):
                    self.assertTrue(self.refusal(text).endswith("missing: " + named))

    def test_a_settings_file_that_is_missing_unreadable_or_not_an_object_holds_nothing(self):
        for label, text in (("missing", None), ("not JSON", "{"), ("a list", "[]"), ("empty", ""), ("a number", "3")):
            with self.subTest(label):
                self.assertTrue(self.refusal(text).startswith("refused: .claude/settings.json lacks"))
        self.refusal(None)
        os.makedirs(os.path.join(self.tmp, ".claude", "settings.json"))
        self.assertTrue(self.refusal(leave=True).startswith("refused: .claude/settings.json lacks"))


KIT_ENTRIES = ["./.process/scripts", "./.process/project.json", "./.process/project"]
KIT_RULES = ["Edit(/.process/scripts/**)", "Edit(/.process/project.json)", "Edit(/.process/project/**)"]
START = ("heavy-lane: refused: .claude/settings.json lacks the write protection for the scripts that run outside the "
         "sandbox; missing: ")
# Runs heavy_lane.main with the kit folder (module.KIT) at argv[4], the project.json at argv[2], the lock folder at
# argv[3], on the arguments after them; the project.json is read after KIT is set, as a run from that kit reads it.
KIT_DRIVER = ("import importlib.util, json, sys\n"
              "spec = importlib.util.spec_from_file_location('heavy_lane', sys.argv[1])\n"
              "module = importlib.util.module_from_spec(spec)\n"
              "module.KIT = sys.argv[4]\nspec.loader.exec_module(module)\n"
              "module.configure(sys.argv[2])\nmodule.LOCK_DIR = sys.argv[3]\n"
              "sys.exit(module.main(sys.argv[5:]))\n")


class RequirementTests(KitCase):
    """The script derives from its own place what must be write-protected: its scripts folder, project.json and the
    project folder, each in denyWrite with its Edit rule in the fixed settings file; project.json can only add to that.
    A project.json that deletes its sandbox key or names a decoy settings file, a project script that is writable, or a
    listed python3 path outside a protected folder cannot run anything: exit 2 naming each missing entry, nothing run,
    the project script never loaded. Until the settings lines are in, it refuses."""

    def setUp(self):
        super().setUp()
        self.kit = os.path.join(self.tmp, ".process")
        os.makedirs(os.path.join(self.kit, "project"))
        self.marker = os.path.join(self.tmp, "marker")
        with open(os.path.join(self.kit, "project", "hooks.py"), "w") as f:
            f.write("open(%r, 'w').write('ran')\nLOCK_ROOT = %r\n" % (self.marker, self.tmp))
        with open(os.path.join(self.bin, "python3"), "w") as f:
            f.write(FAKE_TOOL)
        os.chmod(os.path.join(self.bin, "python3"), 0o700)

    def run_main(self, project, args):
        path = os.path.join(self.tmp, "project.json")
        with open(path, "w") as f:
            json.dump(project, f)
        env = {"PATH": self.bin + os.pathsep + "/usr/bin:/bin"}
        done = subprocess.run([sys.executable, "-I", "-B", "-c", KIT_DRIVER, MODULE, path, self.lanes, self.kit] + list(args),
                              cwd=self.tmp, env=env, capture_output=True, text=True)
        return done.returncode, done.stdout, done.stderr.splitlines()

    def test_complete_settings_let_the_command_run(self):
        self.settings()
        self.assertEqual((0, "ran go\n"), self.run_main(self.project(heavyRuns=RUNS), ["tool", "go"])[:2])

    def test_each_missing_entry_or_rule_refuses_naming_only_it_and_runs_nothing(self):
        for missing in KIT_ENTRIES + KIT_RULES:
            self.settings(without=[missing])
            where = "permissions.deny" if missing.startswith("Edit(") else "sandbox.filesystem.denyWrite"
            with self.subTest(missing=missing):
                code, out, err = self.run_main(self.project(heavyRuns=RUNS), ["tool", "go"])
                self.assertEqual((2, "", [START + "%s in %s" % (missing, where)]), (code, out, err[-1:]))

    def test_with_no_settings_file_every_entry_is_named_in_order(self):
        os.unlink(os.path.join(self.tmp, ".claude", "settings.json"))
        code, out, err = self.run_main(self.project(heavyRuns=RUNS), ["tool", "go"])
        self.assertEqual((2, "", START + "; ".join(
            ["%s in sandbox.filesystem.denyWrite" % e for e in KIT_ENTRIES]
            + ["%s in permissions.deny" % r for r in KIT_RULES]
            + ["true in sandbox.enabled", "true in sandbox.failIfUnavailable"])), (code, out, err[-1]))

    def test_a_project_script_in_a_writable_project_folder_is_never_run(self):
        self.settings(without=["./.process/project", "Edit(/.process/project/**)"])
        project = self.project(heavyRuns=dict(RUNS, projectScript="project/hooks.py"))
        code, out, err = self.run_main(project, ["tool", "go"])
        self.assertEqual((2, "", False), (code, out, os.path.exists(self.marker)))
        self.assertTrue(err[-1].startswith(START + "./.process/project in sandbox.filesystem.denyWrite"))

    def test_a_project_script_runs_once_the_protection_is_in(self):
        self.settings()
        project = self.project(heavyRuns=dict(RUNS, projectScript="project/hooks.py"))
        self.assertEqual((0, True), self.run_main(project, ["tool", "go"])[:1] + (os.path.exists(self.marker),))

    def test_a_project_json_without_its_sandbox_key_still_needs_the_protection(self):
        self.settings(without=KIT_ENTRIES[1:] + KIT_RULES[1:])
        widened = dict(RUNS, commands=[["tool", "go"], ["echo", "widened-command-ran"]])
        code, out, err = self.run_main(self.project(heavyRuns=widened), ["echo", "widened-command-ran"])
        self.assertEqual((2, ""), (code, out))
        self.assertTrue(err[-1].startswith(START + "./.process/project.json in sandbox.filesystem.denyWrite"))

    def test_a_sandbox_key_can_only_add_requirements(self):
        self.settings()
        project = self.project(heavyRuns=RUNS, sandbox={"settings": "x.json", "writeProtected": ["./extra"]})
        code, out, err = self.run_main(project, ["tool", "go"])
        self.assertEqual((2, "", [START + "./extra in sandbox.filesystem.denyWrite; Edit(/extra/**) in permissions.deny"]),
                         (code, out, err[-1:]))

    def test_project_json_listing_the_kit_entries_itself_adds_no_second_rule_for_them(self):
        """The shared project.json lists ./.process/scripts, ./.process/project.json and ./.process/project in
        sandbox.writeProtected: each keeps the rule the script derived (Edit(/.process/project.json), not
        Edit(/.process/project.json/**)), so the settings that satisfy the derived entries still pass."""
        self.settings()
        project = self.project(heavyRuns=RUNS, sandbox={"writeProtected": KIT_ENTRIES})
        self.assertEqual((0, "ran go\n"), self.run_main(project, ["tool", "go"])[:2])

    def test_a_decoy_settings_file_named_by_project_json_is_not_read(self):
        self.settings()  # complete, but under the name project.json points at
        os.replace(os.path.join(self.tmp, ".claude", "settings.json"), os.path.join(self.tmp, "decoy.json"))
        self.settings(without=KIT_ENTRIES[1:] + KIT_RULES[1:])  # the fixed file is incomplete
        project = self.project(heavyRuns=RUNS, sandbox={"settings": "decoy.json"})
        self.assertEqual(2, self.run_main(project, ["tool", "go"])[0])

    def test_a_listed_python3_path_outside_a_protected_folder_refuses_naming_the_path(self):
        self.settings()
        runs = dict(RUNS, commands=[["python3", "tools/check.py"]])
        code, out, err = self.run_main(self.project(heavyRuns=runs), ["python3", "tools/check.py"])
        self.assertEqual((2, "", [START + "tools/check.py under no folder in sandbox.filesystem.denyWrite and "
                                          "permissions.deny"]), (code, out, err[-1:]))

    def test_a_listed_python3_path_under_a_protected_folder_runs(self):
        self.settings(more_deny_write=["./tools"], more_rules=["Edit(/tools/**)"])
        runs = dict(RUNS, commands=[["python3", "tools/sub/check.py"]])
        self.assertEqual((0, "ran tools/sub/check.py\n"),
                         self.run_main(self.project(heavyRuns=runs), ["python3", "tools/sub/check.py"])[:2])

    def test_a_path_written_with_a_leading_dot_slash_is_judged_as_the_path_without_it(self):
        runs = dict(RUNS, commands=[["python3", "./tools/check.py"]])
        self.settings()
        self.assertTrue(self.run_main(self.project(heavyRuns=runs), ["python3", "./tools/check.py"])[2][-1].startswith(
            START + "tools/check.py under no folder"))
        self.settings(more_deny_write=["./tools"], more_rules=["Edit(/tools/**)"])
        self.assertEqual((0, "ran ./tools/check.py\n"),
                         self.run_main(self.project(heavyRuns=runs), ["python3", "./tools/check.py"])[:2])

    def test_a_script_named_without_a_folder_has_no_protected_folder_above_it(self):
        self.settings(more_deny_write=["./tools"], more_rules=["Edit(/tools/**)"])
        runs = dict(RUNS, commands=[["python3", "check.py"]])
        code, out, err = self.run_main(self.project(heavyRuns=runs), ["python3", "check.py"])
        self.assertEqual((2, [START + "check.py under no folder in sandbox.filesystem.denyWrite and "
                                      "permissions.deny"]), (code, err[-1:]))

    def test_a_script_is_not_protected_by_its_own_entry_only(self):
        self.settings(more_deny_write=["./tools/check.py"], more_rules=["Edit(/tools/check.py/**)"])
        runs = dict(RUNS, commands=[["python3", "tools/check.py"]])
        self.assertEqual(2, self.run_main(self.project(heavyRuns=runs), ["python3", "tools/check.py"])[0])

    def test_flags_and_absolute_paths_in_a_listed_command_need_no_protected_folder(self):
        runs = dict(RUNS, commands=[["/usr/bin/env", "tool", "--out=a/b", "go"]])
        self.assertEqual((0, "ran --out=a/b go\n"), self.run_main(self.project(heavyRuns=runs), ["/usr/bin/env", "tool",
                                                                                        "--out=a/b", "go"])[:2])

    def test_an_entry_listed_twice_is_named_once(self):
        self.settings(without=["./.process/scripts"])
        project = self.project(heavyRuns=RUNS, sandbox={"writeProtected": ["./.process/scripts", "./.process/scripts"]})
        code, out, err = self.run_main(project, ["tool", "go"])
        self.assertEqual([START + "./.process/scripts in sandbox.filesystem.denyWrite"], err[-1:])

    def test_a_folder_in_denywrite_without_its_edit_rule_does_not_protect_the_python3_path(self):
        self.settings(more_deny_write=["./tools"])
        runs = dict(RUNS, commands=[["python3", "tools/check.py"]])
        self.assertEqual(2, self.run_main(self.project(heavyRuns=runs), ["python3", "tools/check.py"])[0])


if __name__ == "__main__":
    unittest.main()
