import datetime
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings as kit_settings


def load():
    scripts = Path(kit_settings.__file__).resolve().parents[1] / "scripts"
    return runpy.run_path(str(scripts / "heavy-lock.py"))


class HeavyLockSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = load()
        cls.Failure = cls.api["Failure"]

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()

    def test_read_json_accepts_only_an_ordinary_json_object_file(self):
        read = self.api["read_json"]
        good = self.tmp / "good.json"
        good.write_text('{"a": 1}', encoding="utf-8")
        self.assertEqual(read(str(good), "thing"), {"a": 1})
        fifo = self.tmp / "fifo"
        os.mkfifo(fifo)
        (self.tmp / "text").write_text("not json")
        (self.tmp / "array.json").write_text("[1]")
        cases = [(self.tmp / "missing", "can't be read"), (self.tmp, "can't be read: Is a directory"),
                 (fifo, "is not an ordinary file"), (self.tmp / "text", "is not JSON"),
                 (self.tmp / "array.json", "is not a JSON object")]
        for path, reason in cases:
            with self.subTest(path=path.name), self.assertRaisesRegex(self.Failure, reason) as caught:
                read(str(path), "thing")
            self.assertIn("thing " + str(path), str(caught.exception))

    def test_tuning_and_window_rules_name_the_first_broken_key(self):
        check, window = self.api["check_tuning"], self.api["check_window"]
        self.assertTrue(self.api["whole"](3, 3))
        self.assertFalse(self.api["whole"](True, 0))
        self.assertFalse(self.api["whole"](2, 3))
        self.assertIsNone(check({}, ""))
        ok_window = {"from": "08:00", "to": "20:00", "ceiling": 2.5}
        self.assertIsNone(check({"slots": 2, "reviewerSlots": 1, "timeZone": "UTC", "orphanReclaimSeconds": 5,
                                 "loadCeilings": [ok_window]}, ""))
        self.assertIsNone(check({"loadCeiling": 4}, "heavyRuns."))
        cases = [
            ({"orphanReclaimSeconds": 0}, "x.orphanReclaimSeconds must be"),
            ({"slots": 1}, "x.slots must be a whole number at least 2"),
            ({"slots": True}, "x.slots must be"),
            ({"reviewerSlots": 2}, "x.reviewerSlots must be exactly 1"),
            ({"timeZone": "Not/AZone"}, "x.timeZone must be an IANA"),
            ({"timeZone": 5}, "x.timeZone must be an IANA"),
            ({"loadCeiling": 0}, "x.loadCeiling must be a number above 0"),
            ({"loadCeiling": "1"}, "x.loadCeiling must be"),
            ({"loadCeiling": 1, "loadCeilings": [ok_window]}, "x.loadCeiling must be"),
            ({"loadCeilings": []}, "x.loadCeilings must be a list of at least one"),
            ({"loadCeilings": "no"}, "x.loadCeilings must be a list"),
            ({"loadCeilings": [{"from": "08:00"}]}, "each x.loadCeilings window must have exactly"),
        ]
        for found, text in cases:
            with self.subTest(found=found):
                self.assertIn(text, check(found, "x.") or "")
        windows = [(5, "each loadCeilings window"), ({"from": "8:00", "to": "20:00", "ceiling": 1}, "from must be a time"),
                   ({"from": "08:00", "to": "25:00", "ceiling": 1}, "to must be a time"),
                   ({"from": "08:00", "to": "08:00", "ceiling": 1}, "from and to must differ"),
                   ({"from": "08:00", "to": "09:00", "ceiling": 0}, "ceiling must be a number above 0"),
                   ({"from": "08:00", "to": "09:00", "ceiling": "x"}, "ceiling must be a number above 0")]
        for bad, text in windows:
            with self.subTest(window=bad):
                self.assertIn(text, window(bad, ""))
        self.assertIn("heavyRuns.loadCeilings window's to", window({"from": "08:00", "to": "x", "ceiling": 1}, "heavyRuns."))

    def test_settings_file_is_found_by_folder_variable_and_checked_for_known_keys_and_absolute_lock_dir(self):
        folder_variable = self.api["SETTINGS_FOLDER_VARIABLE"]
        load_settings, check, path_of = self.api["load_settings"], self.api["check_settings"], self.api["settings_path"]
        env = {folder_variable: str(self.tmp)}
        self.assertEqual(path_of(env), str(self.tmp / "heavy-lock.json"))
        with patch.dict(os.environ, {"HOME": str(self.tmp)}):
            self.assertEqual(path_of({}), str(self.tmp / ".config/director/heavy-lock.json"))
        with self.assertRaisesRegex(self.Failure, "must be an absolute path"):
            path_of({folder_variable: "relative"})
        self.assertEqual(load_settings(env), {})
        target = self.tmp / "heavy-lock.json"
        target.write_text(json.dumps({"slots": 4, "lockDir": "/tmp/x"}))
        self.assertEqual(load_settings(env), {"slots": 4, "lockDir": "/tmp/x"})
        target.write_text(json.dumps({"bogus": 1, "alsoBogus": 2}))
        with self.assertRaisesRegex(self.Failure, "unknown keys alsoBogus, bogus"):
            load_settings(env)
        target.unlink()
        target.mkdir()
        with self.assertRaisesRegex(self.Failure, "can't be read: Is a directory"):
            load_settings(env)
        self.assertEqual(check({"lockDir": "rel"}), "lockDir must be an absolute path")
        self.assertEqual(check({"lockDir": "/a\0b"}), "lockDir must be an absolute path")
        self.assertEqual(check({"lockDir": "/\ud800"}), "lockDir must be an absolute path")
        self.assertIsNone(check({"lockDir": "/ok"}))
        self.assertIn("slots", check({"slots": 1}))
        self.assertFalse(self.api["absolute"](5))
        target.rmdir()
        target.write_text(json.dumps({"slots": 1}))
        with self.assertRaisesRegex(self.Failure, "settings .*heavy-lock.json: slots must be"):
            load_settings(env)

    def test_project_heavy_runs_are_validated_before_admission(self):
        root = self.tmp / "checkout"
        (root / ".process").mkdir(parents=True)
        project = root / ".process/project.json"
        load_project = self.api["load_project"]
        with patch.dict(load_project.__globals__, {"project_root": lambda: str(root)}):
            project.write_text(json.dumps({"x": 1}))
            self.assertEqual(load_project(), {})
            project.write_text(json.dumps({"heavyRuns": {"waitSeconds": 5, "slots": 3, "lockDir": "/tmp/q",
                                                          "wrapper": "tools/w.sh", "reviewerEnv": {"A": "b"}}}))
            self.assertEqual(load_project()["wrapper"], "tools/w.sh")
            cases = [
                ({"heavyRuns": []}, "heavyRuns must be an object"),
                ({"heavyRuns": {"wrapper": "/abs/w.sh"}}, "heavyRuns.wrapper must be a path from the repository root"),
                ({"heavyRuns": {"wrapper": ""}}, "heavyRuns.wrapper must be a path"),
                ({"heavyRuns": {"lockDir": "rel"}}, "heavyRuns.lockDir must be an absolute path"),
                ({"heavyRuns": {"waitSeconds": -1}}, "heavyRuns.waitSeconds must be a whole number"),
                ({"heavyRuns": {"slots": 1}}, "heavyRuns.slots must be a whole number at least 2"),
                ({"heavyRuns": {"reviewerEnv": {}}}, "reviewerEnv must be an object"),
                ({"heavyRuns": {"reviewerEnv": {"A=": "b"}}}, "reviewerEnv must be an object"),
            ]
            for body, text in cases:
                with self.subTest(body=body):
                    project.write_text(json.dumps(body))
                    with self.assertRaisesRegex(self.Failure, text):
                        load_project()
            explicit = self.tmp / "other.json"
            explicit.write_text(json.dumps({"heavyRuns": {"slots": 5}}))
            self.assertEqual(load_project(str(explicit)), {"slots": 5})

    def test_project_root_is_the_enclosing_checkout_and_must_match_the_override(self):
        root_of = self.api["project_root"]
        checkout = self.tmp / "repo"
        (checkout / ".git").mkdir(parents=True)
        (checkout / "sub").mkdir()
        outside = self.tmp / "outside"
        outside.mkdir()
        previous = os.getcwd()
        self.addCleanup(os.chdir, previous)
        env = {key: value for key, value in os.environ.items() if key != "PROCESS_PROJECT_ROOT"}
        with patch.dict(os.environ, env, clear=True):
            os.chdir(checkout / "sub")
            self.assertEqual(root_of(), str(checkout))
            os.environ["PROCESS_PROJECT_ROOT"] = str(checkout)
            self.assertEqual(root_of(), str(checkout))
            for bad in ("relative", str(outside)):
                os.environ["PROCESS_PROJECT_ROOT"] = bad
                with self.assertRaisesRegex(self.Failure, "must match the current checkout"):
                    root_of()
            del os.environ["PROCESS_PROJECT_ROOT"]
            os.chdir(outside)
            with patch.dict(root_of.__globals__, {"HERE": "/nowhere/scripts"}):
                with patch("os.path.exists", return_value=False), \
                        self.assertRaisesRegex(self.Failure, "requires the project checkout"):
                    root_of()
            with patch.dict(root_of.__globals__, {"HERE": str(self.tmp / ".process/scripts"), "ROOT": "/the/root"}):
                self.assertEqual(root_of(), "/the/root")

    def test_ceiling_picks_the_first_window_holding_the_time_else_the_lowest(self):
        tuning, ceiling, minutes = self.api["tuning"], self.api["ceiling"], self.api["minutes"]
        runs = {"slots": 3, "loadCeiling": 2, "lockDir": "/ignored", "loadCeilings": None}
        runs.pop("loadCeilings")
        self.assertEqual(tuning(runs, {}), {"slots": 3, "loadCeiling": 2})
        windows = [{"from": "08:00", "to": "20:00", "ceiling": 4}, {"from": "22:00", "to": "06:00", "ceiling": 1.5}]
        self.assertEqual(tuning({"loadCeiling": 2}, {"loadCeilings": windows, "slots": 9}),
                         {"loadCeilings": windows, "slots": 9})
        self.assertEqual(tuning({"loadCeilings": windows}, {"loadCeiling": 7}), {"loadCeiling": 7})
        self.assertEqual(minutes("07:30"), 450)
        at = lambda hour, minute: datetime.datetime(2026, 1, 1, hour, minute)
        self.assertIsNone(ceiling({}, at(1, 0)))
        self.assertEqual(ceiling({"loadCeiling": 3}, at(1, 0)), 3)
        for now, expected in ((at(8, 0), 4), (at(19, 59), 4), (at(20, 0), 1.5), (at(23, 0), 1.5),
                              (at(5, 59), 1.5), (at(6, 0), 1.5)):
            with self.subTest(now=now):
                self.assertEqual(ceiling({"loadCeilings": windows}, now), expected)
        self.assertEqual(ceiling({"loadCeilings": windows[:1]}, at(21, 0)), 4)

    def test_current_time_follows_the_settings_zone_and_lock_path_expands_the_user_id(self):
        current, lock_path = self.api["current_time"], self.api["lock_path"]
        zoned = current({"timeZone": "UTC"})
        self.assertEqual(zoned.utcoffset(), datetime.timedelta(0))
        self.assertIsNone(current({}).tzinfo)
        with self.assertRaises(ValueError):
            self.api["zone"]("Not/AZone")
        uid = str(os.getuid())
        self.assertEqual(lock_path({"lockDir": "/a/<uid>/./b/"}, {}), "/a/%s/b" % uid)
        self.assertEqual(lock_path({"lockDir": "/proj"}, {"lockDir": "/set//x"}), "/set/x")
        self.assertEqual(lock_path({}, {}), os.path.normpath(self.api["LOCK_DIR"]))
        self.assertTrue(self.api["check_marker"]({"A": ""}))
        self.assertFalse(self.api["check_marker"]({"A": 1}))
        self.assertFalse(self.api["check_marker"]([]))


if __name__ == "__main__":
    unittest.main()
