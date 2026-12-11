import json
import os
import unittest
from unittest.mock import patch

from test_heavy_lane_config import LaneCase

COMMANDS = [["bash", "tools/check.sh"], ["python3", "-B", "tools/x.py"], ["dotnet", "test", "-m:1", "<relative path>"],
            ["make", "all"]]
PROJECT = {"name": "demo", "heavyRuns": {
    "slots": 3, "commands": COMMANDS, "optInProperties": {"a/app.sln": ["-p:One", "-p:Two"]},
    "filterCharacters": {"a/app.sln": "/"},
    "suite": {"commands": [["make", "all"]], "use": "make unit"}}}


class HeavyLaneCommandTests(LaneCase):
    def setUp(self):
        super().setUp()
        self.lane(PROJECT)

    def test_only_listed_commands_match_with_optional_flags_target_options_and_filters(self):
        heavy = self.api["matches"]
        table = [
            (["bash", "tools/check.sh"], True), (["bash", "tools/check.sh", "x"], False), (["tools/check.sh"], False),
            (["python3", "tools/x.py"], True), (["python3", "-B", "tools/x.py"], True), (["python3", "-O", "tools/x.py"], False),
            (["dotnet", "test", "a/app.sln"], True), (["dotnet", "test", "-m:1", "a/app.sln"], True),
            (["dotnet", "test", "a/app.sln", "-p:One", "-p:Two"], True), (["dotnet", "test", "a/app.sln", "-p:Two", "-p:One"], True),
            (["dotnet", "test", "a/app.sln", "-p:One", "-p:One"], False), (["dotnet", "test", "a/app.sln", "-p:Three"], False),
            (["dotnet", "test", "a/app.csproj"], True), (["dotnet", "test", "../app.sln"], False),
            (["dotnet", "test", "a/../app.sln"], False), (["dotnet", "test", "/abs/app.sln"], False),
            (["dotnet", "test", "a/app.txt"], False), (["dotnet", "test"], False),
            (["dotnet", "test", "a/app.sln", "--filter", "Name~x|y"], True),
            (["dotnet", "test", "a/app.sln", "--filter", "a/b"], True),
            (["dotnet", "test", "b/other.sln", "--filter", "a/b"], False),
            (["dotnet", "test", "a/app.sln", "--filter", "a b"], False),
            (["dotnet", "test", "a/app.sln", "--filter", "x", "--logger", "trx", "--results-directory", "out/r"], True),
            (["dotnet", "test", "a/app.sln", "--logger", "console"], False),
            (["dotnet", "test", "a/app.sln", "--results-directory", "/abs"], False),
            (["dotnet", "test", "a/app.sln", "--results-directory", "out", "--logger", "trx"], False),
            (["make"], False), (["make", "all"], True), ([], False),
        ]
        for command, expected in table:
            with self.subTest(command=command):
                self.assertEqual(any(heavy(entry, list(command)) for entry in COMMANDS), expected)
        self.assertEqual(self.api["consume"](["a", "-x"], ["a", "b"]), (["b"], {"a"}))
        self.assertEqual(self.api["consume"](["a", "b"], ["a"]), (None, set()))

    def test_allowed_listing_and_suite_refusal_for_claude_sessions(self):
        lane = self.api
        self.assertEqual(lane["allowed"](),
                         "bash tools/check.sh, python3 [-B] tools/x.py, dotnet test [-m:1] <relative path>.sln|.csproj "
                         "[--filter <expression>] [--logger trx] [--results-directory <relative path>], make all")
        self.assertEqual(lane["command_paths"](), ["tools/check.sh", "tools/x.py"])
        claude = {"CLAUDE_CODE_SESSION_ID": "s"}
        refusal = lane["suite_refusal"](["make", "all"], claude)
        self.assertIn("refused make all", refusal.replace(":", ""))
        self.assertTrue(refusal.endswith("run: make unit"))
        for env in ({}, {"CLAUDE_CODE_SESSION_ID": "s", "CODEX_THREAD_ID": "t"}, {"CLAUDE_CODE_SESSION_ID": "s", "CI": "1"}):
            self.assertIsNone(lane["suite_refusal"](["make", "all"], env))
        self.assertIsNone(lane["suite_refusal"](["bash", "tools/check.sh"], claude))
        self.g.update(SUITE=())
        self.assertIsNone(lane["suite_refusal"](["make", "all"], claude))

    def test_overlong_command_lines_are_refused_with_a_bounded_line_that_never_leaks_environment_values(self):
        long = self.api["too_long_line"]
        line = long(["python3", "x" * 300], {})
        self.assertRegex(line, r"^command line too long: \d+ bytes, limit 262144 bytes: python3 x+\.\.\.\n$")
        self.assertLess(len(line), 200)
        secret = "s3cr3t-value"
        self.assertEqual(long(["tool", "--token", secret], {"TOKEN": secret}),
                         "command line too long: %d bytes, limit 262144 bytes...\n" % len("tool --token " + secret))
        self.assertTrue(long(["tool"], {"EMPTY": "", "NUM": "99"}).startswith("command line too long: 4 bytes"))
        self.assertIn(": tool", long(["tool"], {"EMPTY": ""}))
        self.assertEqual(long(["a\x01b"], {}), "command line too long: 5 bytes, limit 262144 bytes: 'a...\n")  # cut at the first unprintable

    def test_main_runs_nothing_it_refuses_and_exits_2_with_one_line(self):
        lane, g = self.api, self.g
        err = []
        calls = []
        stubs = dict(protection_refusal=lambda: None, check_tools=lambda: None, holds_lock=lambda: False,
                     through_lock=lambda *a: calls.append(("lock",) + a), run=lambda *a, **k: calls.append(("run",) + a) or 0)
        with patch.dict(g, stubs), patch("sys.stderr") as stderr:
            def lines():
                return "".join(call.args[0] for call in stderr.write.call_args_list)
            usage = []
            for args in ([], ["--wait"], ["--wait", "x", "bash"], ["--load"], ["-x"], ["--pool"]):
                usage.append(lane["main"](list(args)))
            self.assertEqual(usage, [2] * 6)
            self.assertIn(lane["USAGE"], lines())
            self.assertEqual(lane["main"](["curl", "x"]), 2)
            self.assertIn("refused curl x: not an allowed heavy command", lines())
            self.assertEqual(lane["main"](["bash\nx"]), 2)
            self.assertEqual(lane["main"](["make", "all"]), 0)  # no Claude session: the suite is allowed
            with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "s"}):
                os.environ.pop("CODEX_THREAD_ID", None)
                os.environ.pop("CI", None)
                self.assertEqual(lane["main"](["make", "all"]), 2)
            self.assertIn("run: make unit", lines())
            self.assertEqual(lane["main"](["--pool", "none", "make", "all"]), 2)
            self.assertIn("--pool must name the reviewer's pool", lines())
            self.assertEqual(lane["main"](["--port-offset", "1", "make", "all"]), 2)
            self.assertIn("--port-offset is not configured", lines())
            self.assertEqual(lane["main"](["make", "x" * 300000]), 2)
            self.assertIn("command line too long", lines())
            self.assertEqual(lane["main"](["--wait", "7", "--load", "make", "all"]), 0)
            self.assertEqual(calls[-1][1:], (["make", "all"], 7, True))
            self.assertEqual(lane["main"](["dotnet", "test", "a/app.sln", "--port-offset", "1"]), 2)
            g["ERROR"] = "bad project"
            self.assertEqual(lane["main"](["make", "all"]), 2)
            self.assertIn("heavy-lane: bad project", lines())
        g["ERROR"] = None
        with patch.dict(g, stubs, protection_refusal=lambda: "refused: missing"), patch("sys.stderr") as stderr:
            self.assertEqual(lane["main"](["make", "all"]), 2)
            self.assertIn("heavy-lane: refused: missing", "".join(c.args[0] for c in stderr.write.call_args_list))
        def broken():
            raise lane["Failure"]("tool unusable")
        with patch.dict(g, stubs, check_tools=broken), patch("sys.stderr") as stderr:
            self.assertEqual(lane["main"](["make", "all"]), 2)
            self.assertIn("tool unusable", "".join(c.args[0] for c in stderr.write.call_args_list))

    def test_main_reports_slot_refusals_interrupts_and_the_skipped_parts(self):
        lane, g = self.api, self.g
        stubs = dict(protection_refusal=lambda: None, check_tools=lambda: None, holds_lock=lambda: True)
        calls = []

        def run(*args, **kwargs):
            calls.append((args, kwargs))
            raise self.outcome
        with patch.dict(g, stubs, run=run), patch("sys.stderr") as stderr, \
                patch("signal.signal") as handler:
            def lines():
                return "".join(call.args[0] for call in stderr.write.call_args_list)
            for outcome, code, text in ((lane["Refused"]("all slots held"), 3, "all slots held"),
                                        (lane["Failure"]("lock folder bad"), 2, "heavy-lane: lock folder bad"),
                                        (KeyboardInterrupt(), 130, "")):
                self.outcome = outcome
                with self.subTest(outcome=type(outcome).__name__):
                    self.assertEqual(lane["main"](["make", "all"], lock=True), code)
                    self.assertIn(text, lines())
            self.assertEqual(calls[0][1], {"outer": True})
            self.assertEqual(calls[0][0], (["make", "all"], 1800, False))
            self.assertEqual({call.args[0] for call in handler.call_args_list} & {15, 1}, {15, 1})
        g["SKIPPED"] = ["heavyRuns.waitSeconds"]
        with patch.dict(g, stubs, run=lambda *a, **k: 5), patch("sys.stderr") as stderr, patch("signal.signal"):
            self.assertEqual(lane["main"](["make", "all"], lock=True), 5)
            self.assertIn("skipped (not in project.json): heavyRuns.waitSeconds",
                          "".join(c.args[0] for c in stderr.write.call_args_list))
            self.assertEqual(lane["terminated"].__name__, "terminated")
            with self.assertRaises(SystemExit) as stop:
                lane["terminated"](15, None)
            self.assertEqual(stop.exception.code, 143)

    def test_through_lock_replaces_this_process_with_heavy_lock_in_the_account_settings_folder(self):
        lane = self.api
        with patch.dict(os.environ, {"HEAVY_LOCK_HOLDER": "1:2:x", "KEEP": "y"}), \
                patch.dict(lane["lock_environment"].__globals__, user_home=lambda: "/home/acct"):
            env = lane["lock_environment"]()
        self.assertEqual((env["KEEP"], env["DIRECTOR_SETTINGS_DIR"]), ("y", "/home/acct/.config/director"))
        self.assertNotIn("HEAVY_LOCK_HOLDER", env)
        with patch("os.execve") as execve, patch.dict(lane["through_lock"].__globals__,
                                                      lock_environment=lambda: {"E": "1"}):
            lane["through_lock"](["make", "all"], 9, True)
        lock = os.path.join(self.g["SCRIPT_FOLDER"], "heavy-lock")
        execve.assert_called_once_with(lock, [lock, "--wait", "9", "--wait", "9", "--load", "make", "all"], {"E": "1"})
        self.assertEqual(lane["user_home"](), lane["account_home"]())


class HeavyLaneProtectionTests(LaneCase):
    def setUp(self):
        super().setUp()
        self.lane(PROJECT)

    def settings(self, deny_write, deny, **sandbox):
        (self.root / ".claude").mkdir(exist_ok=True)
        body = {"sandbox": dict({"enabled": True, "failIfUnavailable": True, "filesystem": {"denyWrite": deny_write}}, **sandbox),
                "permissions": {"deny": deny}}
        (self.root / ".claude/settings.json").write_text(json.dumps(body))

    def test_required_protection_is_derived_from_the_kit_and_project_json_only_adds(self):
        lane, g = self.api, self.g
        base = [("./.process/scripts", "Edit(/.process/scripts/**)"), ("./.process/project.json", "Edit(/.process/project.json)"),
                ("./.process/project", "Edit(/.process/project/**)")]
        self.assertEqual(lane["required"](), base)
        (self.root / "tools").mkdir()
        (self.root / "tools/f.sh").write_text("")
        g.update(WRITE_PROTECTED=["./tools", "./tools/f.sh", "./.process/project", "plain"], EXTRA_PROTECTED=["./extra"])
        self.assertEqual(lane["required"]()[3:], [("./extra", "Edit(/extra/**)"), ("./tools", "Edit(/tools/**)"),
                                                 ("./tools/f.sh", "Edit(/tools/f.sh)"), ("plain", None)])
        g.update(SCRIPT="tools/hook.py", WRITE_PROTECTED=[], EXTRA_PROTECTED=[])
        installed = os.path.dirname(g["SCRIPT_FOLDER"])
        self.assertEqual(lane["required"](), [("./.process/project.json", "Edit(/.process/project.json)"),
                                              (installed, "Edit(/%s/**)" % installed)])

    def test_protection_refusal_names_each_missing_entry_and_accepts_a_complete_checkout(self):
        lane, g = self.api, self.g
        self.assertRegex(lane["protection_refusal"](), "missing: .*true in sandbox.enabled; true in sandbox.failIfUnavailable")
        pairs = lane["required"]()
        deny_write = [entry for entry, _ in pairs]
        rules = [rule for _, rule in pairs if rule]
        self.settings(deny_write, rules)
        self.assertRegex(lane["protection_refusal"](), "tools/check.sh under no folder")
        covering = deny_write + ["./tools"]
        self.settings(covering, rules + ["Edit(/tools/**)"])
        self.assertIsNone(lane["protection_refusal"]())
        self.settings(deny_write + ["./tools/check.sh", "./tools/x.py"], rules + ["Edit(/tools/check.sh)", "Edit(/tools/x.py)"])
        self.assertIsNone(lane["protection_refusal"]())
        self.settings(covering, rules[:-1] + ["Edit(/tools/**)"])
        self.assertRegex(lane["protection_refusal"](), "Edit\\(/.process/project/\\*\\*\\) in permissions.deny")
        self.settings(covering[1:], rules + ["Edit(/tools/**)"], enabled=False)
        refusal = lane["protection_refusal"]()
        self.assertIn("./.process/scripts in sandbox.filesystem.denyWrite", refusal)
        self.assertIn("true in sandbox.enabled", refusal)
        self.settings(covering, rules + ["Edit(/tools/**)"])
        local = self.root / ".claude/settings.local.json"
        local_deny, local_rule = ["./.claude/settings.local.json"], ["Edit(/.claude/settings.local.json)"]
        self.settings(covering + local_deny, rules + ["Edit(/tools/**)"] + local_rule)
        self.assertIsNone(lane["protection_refusal"]())
        local.write_text(json.dumps({"sandbox": {"enabled": False}}))
        self.assertEqual(lane["protection_refusal"](), "refused: sandbox disabled in .claude/settings.local.json")
        local.write_text(json.dumps({"sandbox": []}))
        self.assertEqual(lane["protection_refusal"](), "refused: sandbox disabled in .claude/settings.local.json")
        local.write_text(json.dumps({"sandbox": {"filesystem": {"denyWrite": ["./more"]}}, "permissions": {"deny": ["Edit(/m)"]}}))
        self.assertIsNone(lane["protection_refusal"]())
        local.unlink()
        local.symlink_to(self.root / ".claude/settings.json")
        self.assertEqual(lane["protection_refusal"](), "refused: invalid .claude/settings.local.json")
        with patch.dict(g, readonly_worker_files=lambda: True):
            self.assertIsNone(lane["protection_refusal"]())

    def test_registered_worker_files_must_all_be_kernel_readonly_real_paths(self):
        lane, g = self.api, self.g
        self.assertFalse(lane["readonly_worker_files"]())
        worker = dict(SCRIPT_FOLDER="/run/process-kit/scripts", KIT="/workspace/.process", SCRIPT="project/p.py",
                      COMMANDS=[["bash", "tools/a.sh"]], WRITE_PROTECTED=["./.claude/settings.local.json", "./x", "y"],
                      EXTRA_PROTECTED=[])
        readonly = lambda path: type("S", (), {"f_flag": os.ST_RDONLY})()
        with patch.dict(g, worker), patch("os.path.realpath", side_effect=lambda p: p), patch("os.statvfs", readonly), \
                patch("os.path.lexists", return_value=False):
            self.assertTrue(lane["readonly_worker_files"]())
        seen = []
        with patch.dict(g, worker), patch("os.path.realpath", side_effect=lambda p: p), \
                patch("os.statvfs", side_effect=lambda p: seen.append(p) or readonly(p)), \
                patch("os.path.lexists", return_value=True):
            lane["readonly_worker_files"]()
        self.assertIn("/workspace/.claude/settings.local.json", seen)
        self.assertIn("/workspace/tools/a.sh", seen)
        self.assertIn("/workspace/.process/project/p.py", seen)
        with patch.dict(g, worker), patch("os.path.realpath", side_effect=lambda p: p + "x"), patch("os.statvfs", readonly):
            self.assertFalse(lane["readonly_worker_files"]())
        with patch.dict(g, worker), patch("os.path.realpath", side_effect=lambda p: p), patch("os.statvfs", side_effect=OSError):
            self.assertFalse(lane["readonly_worker_files"]())


if __name__ == "__main__":
    unittest.main()
