import json
import os
from pathlib import Path
import runpy
import shutil
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings as kit_settings

SCRIPTS = Path(kit_settings.__file__).resolve().parents[1] / "scripts"


class LaneCase(unittest.TestCase):
    """A heavy_lane.py loaded against a temporary project: <root>/.process/{project.json,scripts/}."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.kit = self.root / ".process"
        (self.kit / "scripts").mkdir(parents=True)
        (self.root / "project").mkdir()
        self.api = None

    def lane(self, project=None, **init):
        if project is not None:
            (self.kit / "project.json").write_text(json.dumps(project))
        with patch.dict(os.environ, {"PROCESS_PROJECT_ROOT": str(self.root)}):
            self.api = runpy.run_path(str(SCRIPTS / "heavy_lane.py"), init_globals=dict(KIT=str(self.kit), **init))
        self.g = self.api["main"].__globals__
        self.Failure = self.api["Failure"]
        return self.api

    def config(self, project):
        """The error configure gives for `project` (None when it is used)."""
        (self.kit / "project.json").write_text(json.dumps(project))
        return self.api["configure"]()


RUNS = {"slots": 3, "commands": [["bash", "tools/check.sh"], ["dotnet", "test", "<relative path>"]]}


class HeavyLaneConfigTests(LaneCase):
    def setUp(self):
        super().setUp()
        self.lane({"name": "demo", "heavyRuns": RUNS})

    def test_project_json_values_are_checked_and_loaded_into_state(self):
        lane = self.api
        self.assertIsNone(self.config({"name": "demo", "heavyRuns": RUNS}))
        self.assertEqual((self.g["NAME"], self.g["SLOTS"], self.g["WAIT"], self.g["COMMANDS"][0]),
                         ("demo", 2, 1800, ["bash", "tools/check.sh"]))
        self.assertEqual(self.g["SKIPPED"], ["heavyRuns.waitSeconds", "heavyRuns.optInProperties",
                                             "heavyRuns.projectScript", "codex.environment"])
        full = dict(RUNS, waitSeconds=9, optInProperties={"a.sln": "-p:X=1", "b.sln": ["-p:Y", "-p:Z"]},
                    filterCharacters={"a.sln": "/"}, projectScript="project/hooks.py",
                    suite={"commands": [["dotnet", "test", "all.sln"]], "use": " run units "})
        data = {"repository": {"slug": "org/slug-name"}, "heavyRuns": full, "sandbox": {"writeProtected": ["./x"]},
                "codex": {"environment": {"POOLV": "rev", "SQLV": "s1"}}, "sqlPools": {"variable": "SQLV"}}
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("POOLV", None)
            self.assertIsNone(self.config(data))
        self.assertEqual((self.g["NAME"], self.g["WAIT"], self.g["SCRIPT"], self.g["WRITE_PROTECTED"], self.g["SKIPPED"]),
                         ("slug-name", 9, "project/hooks.py", ["./x"], []))
        self.assertEqual((self.g["OPT_IN"]["b.sln"], self.g["SUITE_USE"], self.g["POOL_VARIABLE"], self.g["POOLS"],
                          self.g["LOCK_NAME"]), (frozenset({"-p:Y", "-p:Z"}), "run units", "POOLV", {None: "", "rev": "rev-"},
                                                 "slug-name-heavy-lanes-%d" % os.getuid()))
        self.assertEqual(self.g["REVIEWER_ENV"], {"POOLV": "rev", "SQLV": "s1"})
        self.assertTrue(self.g["FILTERS"]["a.sln"].fullmatch("a/b"))
        self.assertFalse(self.g["FILTERS"]["a.sln"].fullmatch("a b"))
        self.assertIsNone(self.config({"name": "nohcommands"}))
        self.assertEqual((self.g["COMMANDS"], self.g["SKIPPED"][0]), ((), "heavyRuns"))
        self.assertEqual(lane["allowed"](), "nothing (project.json has no heavyRuns)")
        bad = [({"heavyRuns": RUNS}, "name must be a plain name"), ({"name": "a b", "heavyRuns": RUNS}, "name must be a plain"),
               ({"name": "n", "heavyRuns": 3}, "heavyRuns must be an object"),
               ({"name": "n", "heavyRuns": {"slots": 1}}, "slots must be a whole number at least 2"),
               ({"name": "n", "heavyRuns": dict(RUNS, waitSeconds=-1)}, "waitSeconds"),
               ({"name": "n", "heavyRuns": dict(RUNS, commands=[])}, "commands must be a non-empty list"),
               ({"name": "n", "heavyRuns": dict(RUNS, commands=[["<relative path>", "x"]])}, r"commands\[0\]"),
               ({"name": "n", "heavyRuns": dict(RUNS, optInProperties=[])}, "optInProperties must be an object"),
               ({"name": "n", "heavyRuns": dict(RUNS, optInProperties={"a": []})}, "optInProperties must be an object"),
               ({"name": "n", "heavyRuns": dict(RUNS, filterCharacters={"a": "a b"})}, "filterCharacters"),
               ({"name": "n", "heavyRuns": dict(RUNS, filterCharacters=[])}, "filterCharacters"),
               ({"name": "n", "heavyRuns": dict(RUNS, projectScript="../x.py")}, "projectScript must be a file name"),
               ({"name": "n", "heavyRuns": dict(RUNS, suite={"commands": [], "use": "u"})}, "suite must be an object"),
               ({"name": "n", "heavyRuns": dict(RUNS, suite={"commands": [["a"]], "use": " "})}, "suite must be an object"),
               ({"name": "n", "heavyRuns": dict(RUNS, suite=3)}, "suite must be an object"),
               ({"name": "n", "sqlPools": {"variable": ""}, "codex": {"environment": {}}}, "sqlPools.variable"),
               ({"name": "n", "codex": {"environment": {"A": "b c"}}}, "codex.environment"),
               ({"name": "n", "codex": []}, "codex must be an object"),
               ({"name": "n", "sandbox": {"writeProtected": [1]}}, "sandbox.writeProtected must be a list")]
        for data, text in bad:
            with self.subTest(data=data):
                self.assertRegex(self.config(data), text)
                self.assertRegex(self.g["ERROR"], text)
        self.assertIsNone(self.config({"name": "ok"}))  # a good file clears the error again
        self.assertIsNone(self.g["ERROR"])
        (self.kit / "project.json").write_text("[]")
        self.assertRegex(lane["configure"](), "isn't a JSON object")
        explicit = self.root / "other.json"
        explicit.write_text(json.dumps({"name": "viaPath"}))
        self.assertIsNone(lane["configure"](str(explicit)))
        self.assertEqual(self.g["NAME"], "viaPath")

    def test_json_files_and_word_lists_are_read_defensively(self):
        lane = self.api
        read_json = lane["read_json"]
        (self.root / "ok.json").write_text('{"a": 1}')
        self.assertEqual(read_json(str(self.root / "ok.json")), {"a": 1})
        os.mkfifo(self.root / "fifo")
        (self.root / "list.json").write_text("[]")
        (self.root / "deep.json").write_text("[" * 100000)
        for name, text in (("missing", "can't be read"), ("fifo", "isn't an ordinary file"), ("list.json", "isn't a JSON object"),
                           ("deep.json", "isn't JSON")):
            with self.subTest(name), self.assertRaisesRegex(self.Failure, text):
                read_json(str(self.root / name))
        self.assertEqual(lane["read_settings"](str(self.root / "missing")), {})
        self.assertEqual(lane["read_settings"](str(self.root / "ok.json")), {"a": 1})
        self.assertEqual((lane["words"](["a"]), lane["words"]([]), lane["words"](["a", ""]), lane["words"]("a")),
                         (True, False, False, False))
        self.assertEqual((lane["whole"](0, 0), lane["whole"](True, 0), lane["whole"](1.0, 0)), (True, False, False))
        self.assertEqual((lane["relative_folder"]("a/b"), lane["relative_folder"]("a/../b"), lane["relative_folder"]("/a"),
                          lane["relative_folder"]("-a")), (True, False, False, False))
        self.assertEqual((lane["listed"]({"a": {"b": ["x"]}}, "a", "b"), lane["listed"]({"a": 1}, "a", "b"),
                          lane["listed"]({}, "a")), (["x"], [], []))
        self.assertIsNone(lane["section"]({}, "k"))
        with self.assertRaisesRegex(self.Failure, "k must be an object"):
            lane["section"]({"k": 1}, "k")
        self.assertEqual(lane["read_pool"]({"codex": {"environment": {"A": "x", "B": "y"}}}), None)
        self.assertEqual(lane["read_pool"]({"codex": {"environment": {"A": "x"}}}), ("A", "x"))
        self.assertEqual(lane["read_sandbox"]({}), [])

    def test_project_scripts_load_only_as_plain_files_and_failures_name_the_script(self):
        lane = self.api
        scripts = self.kit / "project"
        scripts.mkdir()
        (self.root / "tools").mkdir()
        (scripts / "good.py").write_text("LOCK_ROOT = '/x'\ndef heavy(command):\n    return command == ['go']\n")
        (self.root / "tools/good.py").write_text("MARKER = 5\n")
        (scripts / "boom.py").write_text("raise RuntimeError('no')\n")
        (scripts / "quit.py").write_text("import sys\nsys.exit(3)\n")
        (scripts / "refuse.py").write_text("raise Failure('own words')\n")
        (scripts / "denied.py").write_text("open('/nonexistent/dir/x')\n")
        (scripts / "real.py").write_text("X = 1\n")
        (scripts / "link.py").symlink_to(scripts / "real.py")
        self.assertEqual(lane["load_hooks"](None), {})
        self.assertEqual(lane["load_hooks"]("project/good.py")["LOCK_ROOT"], "/x")
        self.assertEqual(lane["load_hooks"]("tools/good.py")["MARKER"], 5)
        for name, text in (("project/boom.py", "RuntimeError"), ("project/quit.py", "SystemExit"),
                           ("project/refuse.py", "own words"), ("project/denied.py", "No such file"),
                           ("project/link.py", "not an ordinary file with no link"),
                           ("project/missing.py", "FileNotFoundError|No such file|not an ordinary")):
            with self.subTest(name), self.assertRaisesRegex(self.Failure, "projectScript %s can't be used: .*%s" % (name, text)):
                lane["load_hooks"](name)
        for good in ("project/a.py", "tools/sub/a.sh"):
            self.assertEqual(lane["script_name"](good), good)
        for bad in (None, "a.py", "other/a.py", "project/../a.py", "project//a.py", "/project/a.py"):
            with self.subTest(bad=bad), self.assertRaises(self.Failure):
                lane["script_name"](bad)

    def test_hooks_are_loaded_once_after_protection_and_expose_the_script_values(self):
        lane = self.api
        scripts = self.kit / "project"
        scripts.mkdir()
        (scripts / "hooks.py").write_text(
            "LOCK_ROOT = '%s'\nDOTNET = 'script'\nPORT_BASES = {'P1': 100}\nPORT_OFFSET = ('OFF', 9, 3)\n"
            "def pinned(c):\n    return ['pinned'] + c\ndef environment(c):\n    return {'X': '1'}\n"
            "def check_dotnet():\n    raise Failure('no dotnet')\ndef heavy(c):\n    return c == ['extra']\n" % self.root)
        self.g.update(SCRIPT="project/hooks.py")
        with patch.dict(self.g, protection_refusal=lambda: "refused: lacking"):
            with self.assertRaisesRegex(self.Failure, "refused: lacking"):
                lane["hooks"]()
            self.assertEqual(lane["ports"](0), [])
            self.assertEqual(lane["run_offset"](), 0)
            self.assertFalse(lane["heavy"](["extra"]))
        self.g.update(HOOKS=None, DOTNET="override")
        with patch.dict(self.g, protection_refusal=lambda: None):
            self.assertEqual(lane["hooks"]()["DOTNET"], "override")
            self.assertEqual(lane["__getattr__"]("DOTNET"), "override")
            self.assertEqual(lane["__getattr__"]("LOCK_DIR"), os.path.join(str(self.root), self.g["LOCK_NAME"]))
            with self.assertRaises(AttributeError):
                lane["__getattr__"]("__nope__")
            with self.assertRaises(AttributeError):
                lane["__getattr__"]("MISSING")
            self.assertEqual(lane["pin_command"](["x"]), ["pinned", "x"])
            self.assertEqual(lane["command_environment"](["x"]), {"X": "1"})
            with self.assertRaisesRegex(self.Failure, "no dotnet"):
                lane["check_tools"]()
            self.assertTrue(lane["heavy"](["extra"]))
            self.assertFalse(lane["heavy"](["other"]))
            self.assertEqual(lane["ports"](5), [105])
            with patch.dict(os.environ, {"P1": "77", "OFF": "4"}):
                self.assertEqual(lane["ports"](5), [77])
                self.assertEqual(lane["run_offset"](), 4)
            with patch.dict(os.environ, {"OFF": "x"}):
                self.assertEqual(lane["run_offset"](), 0)
        self.g.update(SCRIPT=None, HOOKS=None)
        self.assertIsNone(lane["hook"]("anything"))
        self.assertIsNone(lane["check_tools"]())
        self.assertEqual(lane["pin_command"](["x"]), ["x"])
        self.assertEqual(lane["command_environment"](["x"]), dict(os.environ))
        with self.assertRaises(AttributeError):
            lane["__getattr__"]("DOTNET")

    def test_pool_and_port_offset_options_rewrite_the_environment_or_name_the_refusal(self):
        lane = self.api
        self.config({"name": "demo", "heavyRuns": RUNS, "codex": {"environment": {"POOLV": "rev"}}})
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("POOLV", None)
            self.assertEqual(lane["use_pool"]("other", "prog"), "prog: --pool must name the reviewer's pool (rev)")
            self.assertIsNone(lane["use_pool"]("rev"))
            self.assertEqual(os.environ["POOLV"], "rev")
            self.assertEqual(self.g["LOCK_NAME"], "demo-heavy-lanes-rev-%d" % os.getuid())
            self.assertEqual(lane["pool_lock_name"](None), "demo-heavy-lanes-%d" % os.getuid())
            self.assertEqual(lane["pool_lock_name"]("unlisted"), "demo-heavy-lanes-%d" % os.getuid())
            os.environ.pop("POOLV")
        self.config({"name": "demo", "heavyRuns": RUNS})
        self.assertRegex(lane["use_pool"]("x"), "none is configured")
        self.g.update(SCRIPT="project/p.py", HOOKS={"PORT_OFFSET": ("OFF", 12, 5), "PORT_BASES": {"PA": 100, "PB": 200}})
        with patch.dict(os.environ, {}, clear=False):
            for value, pool, text in (("7", None, None), ("13", None, "from 0 to 12"), ("3", "rev", "from 5 to 12 with --pool rev"),
                                      ("x", None, "must be a whole number"), ("007", None, "must be a whole number"),
                                      ("12", "rev", None)):
                with self.subTest(value=value, pool=pool):
                    result = lane["use_port_offset"](value, pool, "p")
                    self.assertTrue(result is None if text is None else text in result and result.startswith("p: "))
            self.assertEqual((os.environ["OFF"], os.environ["PA"], os.environ["PB"]), ("12", "112", "212"))
        self.g.update(HOOKS={})
        self.assertEqual(lane["use_port_offset"]("1", None), "heavy-lane: --port-offset is not configured (the project script names no PORT_OFFSET)")
        self.g.update(HOOKS=None, SCRIPT="project/missing.py")
        with patch.dict(self.g, protection_refusal=lambda: "refused: nope"):
            self.assertEqual(lane["use_port_offset"]("1", None), "heavy-lane: refused: nope")


if __name__ == "__main__":
    unittest.main()
