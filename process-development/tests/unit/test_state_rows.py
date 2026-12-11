import fcntl
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
    ROWS = runpy.run_path(str(SCRIPTS / "state_rows.py"))
Failure, UsageError, Refused, Timeout = ROWS["Failure"], ROWS["UsageError"], ROWS["Refused"], ROWS["Timeout"]
EMPTY = {slug: [] for slug, _ in ROWS["SECTIONS"]}


class StateRowsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.path = str(self.tmp / "STATE.md")

    def test_render_and_load_round_trip_every_section_and_missing_file_is_the_empty_template(self):
        self.assertEqual(ROWS["load"](self.path), EMPTY)
        sections = dict(EMPTY, session=["started now"], next=["do it", "then this"])
        ROWS["put_table"](sections, "stack", [["main", "abc", "#1"]])
        text = ROWS["render"](sections)
        self.assertTrue(text.startswith("# State\n\n## Session start\nstarted now\n\n## Stack heads\n| Branch | SHA | PR |"))
        self.assertTrue(text.endswith("## Pointers\n"))
        Path(self.path).write_text(text)
        self.assertEqual(ROWS["load"](self.path), sections)
        self.assertEqual(ROWS["table"](sections, "stack"), [["main", "abc", "#1"]])
        self.assertEqual(ROWS["table"](sections, "queue"), [])
        ROWS["put_table"](sections, "stack", [])
        self.assertEqual(sections["stack"], [])
        self.assertEqual(ROWS["strip_blank"](["", " ", "a", "", "b", "\t", ""]), ["a", "", "b"])

    def test_load_refuses_files_that_are_not_the_fixed_template(self):
        good = ROWS["render"](EMPTY)
        bad_files = {
            "wrong title": good.replace("# State", "# Other", 1),
            "missing section": good.replace("## Pointers\n", ""),
            "reordered": good.replace("## Next step", "## Zzz"),
            "stray text": good.replace("# State\n", "# State\nstray\n", 1),
        }
        for name, text in bad_files.items():
            with self.subTest(name):
                Path(self.path).write_text(text)
                with self.assertRaises(Failure) as caught:
                    ROWS["load"](self.path)
                self.assertIn("fix it by hand", str(caught.exception))
        with self.subTest("not utf-8"):
            Path(self.path).write_bytes(b"\xff\xfe")
            with self.assertRaises(Failure) as caught:
                ROWS["read_state"](self.path)
            self.assertIn("can't read", str(caught.exception))
        with self.subTest("directory"), self.assertRaises(Failure):
            ROWS["read_state"](str(self.tmp))

    def test_cell_table_and_cap_refuse_what_the_file_could_not_read_back(self):
        self.assertEqual(ROWS["cell"]("ok value"), "ok value")
        for bad in ("", "a|b", "a\nb", "a b", "\udcff"):
            with self.subTest(bad=bad), self.assertRaises(UsageError):
                ROWS["cell"](bad)
        sections = dict(EMPTY, running=["not a header"])
        with self.assertRaises(Failure) as caught:
            ROWS["table"](sections, "running")
        self.assertIn("isn't a table this script wrote", str(caught.exception))
        sections["running"] = ROWS["header"]("running") + ["| a | b |"]
        with self.assertRaises(Failure) as caught:
            ROWS["table"](sections, "running")
        self.assertIn("a row that isn't a table row", str(caught.exception))
        sections["running"] = ROWS["header"]("running") + ["junk"]
        with self.assertRaises(Failure):
            ROWS["table"](sections, "running")
        big = dict(EMPTY, next=["line"] * 60)
        with self.assertRaises(Refused) as caught:
            ROWS["capped"](big)
        self.assertIn("the longest is Next step, 60 lines", str(caught.exception))
        self.assertEqual(ROWS["capped"](dict(EMPTY, next=["line"])), ROWS["render"](dict(EMPTY, next=["line"])))

    def test_replace_file_is_atomic_and_leaves_no_temporary_on_failure(self):
        ROWS["replace_file"](self.path, "first\n")
        self.assertEqual(Path(self.path).read_text(), "first\n")
        with patch.object(os, "replace", side_effect=PermissionError(13, "denied")):
            with self.assertRaises(Failure) as caught:
                ROWS["replace_file"](self.path, "second\n")
        self.assertIn("STATE.md is unchanged", str(caught.exception))
        self.assertEqual(Path(self.path).read_text(), "first\n")
        self.assertEqual(os.listdir(self.tmp), ["STATE.md"])
        with self.assertRaises(Failure):
            ROWS["replace_file"](str(self.tmp / "no" / "dir" / "STATE.md"), "x")

    def test_locked_waits_times_out_and_refuses_an_uncreatable_lock(self):
        locked = ROWS["locked"]
        with locked(self.path, None):
            self.assertTrue(Path(self.path + ".lock").exists())
        with locked(str(self.tmp / "sub" / "STATE.md"), 1):
            self.assertTrue((self.tmp / "sub" / "STATE.md.lock").exists())
        holder = open(self.path + ".lock", "a")
        self.addCleanup(holder.close)
        fcntl.flock(holder, fcntl.LOCK_EX)
        clock = iter([0, 0.01, 0.02, 5.0])
        slept = []

        class Time:
            monotonic = staticmethod(lambda: next(clock))
            sleep = staticmethod(slept.append)

        with self.assertRaises(Timeout) as caught:
            with locked(self.path, 1, time=Time):
                self.fail("must not run")
        self.assertIn("is held by another writer; gave up after 1 s", str(caught.exception))
        self.assertEqual(slept, [ROWS["RETRY"]] * 2)
        blocker = self.tmp / "file"
        blocker.write_text("")
        with self.assertRaises(Failure):
            with locked(str(blocker / "STATE.md"), None):
                pass
