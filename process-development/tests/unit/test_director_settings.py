import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"


class DirectorSettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.scripts = self.root / "kit/scripts"
        self.scripts.mkdir(parents=True)
        self.module = runpy.run_path(str(SCRIPTS / "director_settings.py"))
        # as if the script sat in this folder, whose parent holds the shared config.json (when a test writes one)
        patcher = patch.dict(self.module["read_settings"].__globals__, HERE=str(self.scripts))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.Failure = self.module["Failure"]
        self.folder = self.root / "settings"
        self.folder.mkdir()

    def write(self, name, value):
        path = self.root / name
        path.write_bytes(value if isinstance(value, bytes) else json.dumps(value).encode())
        return str(path)

    def test_read_json_names_what_and_where_for_each_unreadable_file(self):
        read = self.module["read_json"]
        self.assertEqual(read(self.write("ok.json", {"a": [1]}), "settings file"), {"a": [1]})
        (self.root / "dir").mkdir()
        os.mkfifo(self.root / "pipe")
        cases = {
            "is not an ordinary file": str(self.root / "pipe"),
            "can't be read": str(self.root / "dir"),
            "can't be read (absent)": str(self.root / "absent.json"),
            "is not UTF-8": self.write("latin.json", b"\xff\xfe"),
            "is not JSON": self.write("bad.json", b"{"),
            "is not JSON (NaN)": self.write("nan.json", b"NaN"),
            "nests too deeply": self.write("deep.json", b"[" * 200000 + b"]" * 200000),
            "bytes": self.write("big.json", b" " * ((1 << 20) + 1)),
        }
        for message, path in cases.items():
            with self.subTest(message), self.assertRaises(self.Failure) as raised:
                read(path, "thing")
            text = str(raised.exception)
            self.assertIn("thing " + path, text)
            self.assertIn(message.split(" (")[0], text)

    def test_check_settings_accepts_the_documented_values_and_names_the_first_bad_key(self):
        check = self.module["check_settings"]
        check({"iteration": None, "openPrLimit": 2, "memoryFloorGiB": 0.5, "reviewerPool": "pool",
               "loadCeilings": [{"from": "09:00", "to": "17:00", "ceiling": 4}], "adapter": "herdr",
               "archiveOnFinish": False, "stallMinutes": 10080, "stallCheckMinutes": 1440, "sessionCap": 2,
               "acknowledgmentDeadlineSeconds": 5}, "here")
        cases = [
            ([], "here is not a JSON object"), ({"nope": 1}, "nope is not a Director setting"),
            ({"iteration": " "}, "iteration must be null or text"), ({"openPrLimit": 0}, "openPrLimit"),
            ({"memoryFloorGiB": True}, "memoryFloorGiB"), ({"apiFloorPoints": -1}, "apiFloorPoints"),
            ({"loadCeilings": {}}, "loadCeilings must be a list"), ({"poolCount": 1.5}, "poolCount"),
            ({"reviewerPool": ""}, "reviewerPool"), ({"archiveOnFinish": 1}, "archiveOnFinish"),
            ({"adapter": "other"}, "adapter must be herdr"), ({"stallMinutes": 10081}, "from 1 to 10080"),
            ({"stallCheckMinutes": 1441}, "from 1 to 1440"), ({"sessionCap": 0}, "sessionCap"),
            ({"acknowledgmentDeadlineSeconds": 0}, "acknowledgmentDeadlineSeconds"),
            ({"loadCeilings": [{"from": "9", "to": "17:00", "ceiling": 4}]}, "HH:MM"),
        ]
        for values, message in cases:
            with self.subTest(values), self.assertRaises(self.Failure) as raised:
                check(values, "here")
            self.assertIn(message, str(raised.exception))

    def test_settings_folder_prefers_the_argument_then_the_variable_and_must_be_absolute(self):
        folder = self.module["settings_folder"]
        variable = self.module["HEAVY_LOCK"].SETTINGS_FOLDER_VARIABLE
        self.assertEqual(folder("/given"), "/given")
        with patch.dict(os.environ, {variable: "/from-variable"}):
            self.assertEqual(folder(None), "/from-variable")
        with patch.dict(os.environ, {variable: ""}), patch.dict(os.environ, {"HOME": "/home/user"}):
            self.assertEqual(folder(None), "/home/user/.config/director")
        with self.assertRaises(self.Failure):
            folder("relative")

    def test_read_settings_layers_defaults_machine_project_and_local_values(self):
        read = self.module["read_settings"]
        (self.root / "kit/config.json").write_text(json.dumps({"director": {"settings": {"sessionCap": 5, "openPrLimit": 4}}}))
        project = self.write("project.json", {
            "heavyRuns": {"loadCeilings": [{"from": "01:00", "to": "02:00", "ceiling": 2}]},
            "sqlPools": {"poolCount": 2, "reviewerPool": "r"}, "director": {"settings": {"openPrLimit": 6}}})
        values = read(project, str(self.folder))
        self.assertEqual((values["sessionCap"], values["openPrLimit"], values["poolCount"], values["reviewerPool"]),
                         (5, 6, 2, "r"))
        self.assertEqual(values["loadCeilings"], [{"from": "01:00", "to": "02:00", "ceiling": 2}])
        self.assertEqual(values["stallMinutes"], 30)
        (self.folder / "director.json").write_text(json.dumps({"sessionCap": 9}))
        self.assertEqual(read(project, str(self.folder))["sessionCap"], 9)
        for bad, message in (({"sqlPools": {"poolCount": 0}}, "project.json sqlPools"),
                             ({"director": {"settings": {"zzz": 1}}}, "project.json director.settings"),
                             ([], "is not a JSON object")):
            with self.subTest(bad), self.assertRaises(self.Failure) as raised:
                read(self.write("bad-project.json", bad), str(self.folder))
            self.assertIn(message, str(raised.exception))
        (self.folder / "director.json").write_text(json.dumps({"openPrLimit": 0}))
        with self.assertRaises(self.Failure) as raised:
            read(project, str(self.folder))
        self.assertIn("settings file", str(raised.exception))
