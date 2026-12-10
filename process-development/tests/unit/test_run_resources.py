import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
RUN = "run-1"


class RunResourcesTests(unittest.TestCase):
    def setUp(self):
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.rr = runpy.run_path(str(SCRIPTS / "run_resources.py"))
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.project = self.tmp / "project.json"
        self.project.write_text(json.dumps({"cleanup": {"kinds": {"worktree": {}, "tmp-dir": {}}}}))
        self.folder = self.tmp / "process" / "runs" / RUN
        self.folder.mkdir(parents=True)
        for patcher in (patch.dict(self.rr["register"].__globals__, {"PROJECT_FILE": str(self.project)}),
                        patch.dict(os.environ, {"PROCESS_RUN_ID": RUN, "TMPDIR": str(self.tmp)})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_register_appends_one_json_line_per_resource_privately(self):
        self.assertTrue(self.rr["register"]("worktree", "wt-1", "agent-a"))
        self.assertTrue(self.rr["register"]("tmp-dir", "d\u00e9", "agent-b"))
        log = self.folder / "resources.jsonl"
        entries = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(e["kind"], e["name"], e["created_by"]) for e in entries],
                         [("worktree", "wt-1", "agent-a"), ("tmp-dir", "d\u00e9", "agent-b")])
        self.assertRegex(entries[0]["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z$")
        self.assertEqual(oct(log.stat().st_mode & 0o777), "0o600")
        self.assertEqual(self.rr["runs_folder"](RUN), str(self.folder))
        with patch.dict(os.environ, {"TMPDIR": ""}):
            self.assertEqual(self.rr["temp_base"](), tempfile.gettempdir())

    def test_register_does_nothing_without_a_run_or_a_cleanup_key(self):
        with patch.dict(os.environ, {"PROCESS_RUN_ID": ""}):
            self.assertFalse(self.rr["register"]("worktree", "a", "b"))
        self.project.write_text("{}")
        self.assertFalse(self.rr["register"]("worktree", "a", "b"))
        self.assertIsNone(self.rr["configured_kinds"]())
        self.assertFalse((self.folder / "resources.jsonl").exists())

    def test_register_refuses_bad_input_and_writes_nothing(self):
        register = self.rr["register"]
        table = [
            (("worktree", "a", "b"), {"PROCESS_RUN_ID": "bad id!"}, "PROCESS_RUN_ID is not a run id"),
            (("Worktree", "a", "b"), {}, "kind is not configured"),
            (("unknown", "a", "b"), {}, "kind is not configured"),
            ((3, "a", "b"), {}, "kind is not configured"),
            (("worktree", "", "b"), {}, "name must be a non-empty string"),
            (("worktree", "a", None), {}, "by must be a non-empty string"),
            (("worktree", "x" * 513, "b"), {}, "name is over 512 characters"),
            (("worktree", "a\nb", "b"), {}, "name holds a control or line-separator character"),
            (("worktree", "a", "b\u2028"), {}, "by holds a control"),
            (("worktree", "a", "b"), {"PROCESS_RUN_ID": "missing"}, "run folder"),
        ]
        for args, env, text in table:
            with self.subTest(text=text, args=args), patch.dict(os.environ, env), self.assertRaises(ValueError) as caught:
                register(*args)
            self.assertIn(text, str(caught.exception))
        self.assertFalse((self.folder / "resources.jsonl").exists())
        for content, text in (("{", "can't be read as JSON"), ('{"cleanup": 3}', "cleanup.kinds must be an object"),
                              ('{"cleanup": {"kinds": []}}', "cleanup.kinds must be an object")):
            with self.subTest(content=content):
                self.project.write_text(content)
                with self.assertRaises(ValueError) as caught:
                    register("worktree", "a", "b")
                self.assertIn(text, str(caught.exception))
        self.project.unlink()
        with self.assertRaises(ValueError):
            register("worktree", "a", "b")
