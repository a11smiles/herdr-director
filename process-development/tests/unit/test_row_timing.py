import contextlib
import datetime
import io
import json
import os
from pathlib import Path
import runpy
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
START = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc)


class RowTimingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.scripts = self.root / "kit/scripts"
        self.scripts.mkdir(parents=True)
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.module = runpy.run_path(str(SCRIPTS / "row-timing.py"))
        self.main = self.module["main"]
        self.record = str(self.root / "record.jsonl")
        self.clock = self.module["main"].__globals__
        self.ticks = iter(range(100))
        self.clock.update(current_time=lambda: START + datetime.timedelta(seconds=next(self.ticks)),
                          monotonic=lambda: 10.0 * next(self.ticks))
        self.addCleanup(os.chdir, os.getcwd())

    def call(self, *args):
        out, err = io.TextIOWrapper(io.BytesIO(), write_through=True), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.main(list(args))
        out.seek(0)
        return code, out.buffer.getvalue().decode(), err.getvalue()

    def lines(self):
        return [json.loads(line) for line in Path(self.record).read_text().splitlines()]

    def test_run_records_the_row_returns_the_exit_code_and_copies_output_to_the_output_file(self):
        code, _, _ = self.call("run", "--record", self.record, "--row", "unit-a", "--", sys.executable, "-c",
                               "raise SystemExit(3)")
        self.assertEqual(code, 3)
        entry = self.lines()[0]
        self.assertEqual((entry["id"], entry["exit"]), ("unit-a", 3))
        self.assertEqual(set(entry), {"id", "start", "end", "wallSeconds", "exit"})
        self.assertTrue(entry["start"].startswith("2026-01-02T03:04:0") and entry["start"].endswith("+00:00"))
        self.assertEqual(stat.S_IMODE(os.stat(self.record).st_mode), 0o600)
        code, _, err = self.call("run", "--record", self.record, "--row", "unit-b", "--", str(self.root / "absent"))
        self.assertEqual((code, self.lines()[1]["exit"]), (127, 127))
        self.assertIn("row unit-b can't start", err)
        self.copy_output()

    def copy_output(self):
        output = self.root / "out.txt"
        output.write_text("old contents that must go\n")
        code, shown, _ = self.call("run", "--record", self.record, "--output", str(output), "--row", "r", "--",
                                   sys.executable, "-c", "import sys; print('out'); print('err', file=sys.stderr)")
        self.assertEqual(code, 0)
        self.assertEqual(sorted(shown.split()), ["err", "out"])
        self.assertEqual(sorted(output.read_text().split()), ["err", "out"])
        fresh = self.root / "fresh.txt"
        self.call("run", "--record", self.record, "--output", str(fresh), "--row", "f", "--", "true")
        self.assertEqual(stat.S_IMODE(os.stat(fresh).st_mode), 0o600)
        link = self.root / "link.txt"
        link.symlink_to(self.root / "target.txt")
        code, _, err = self.call("run", "--record", self.record, "--output", str(link), "--row", "q", "--", "true")
        self.assertEqual(code, 2)
        self.assertIn("the output file can't be opened", err)
        self.assertFalse((self.root / "target.txt").exists())
        self.assertEqual([entry["id"] for entry in self.lines()], ["unit-a", "unit-b", "r", "f"])

    def test_bad_arguments_and_records_are_refused_before_anything_runs(self):
        marker = self.root / "ran"
        touch = ["touch", str(marker)]
        link = self.root / "record-link"
        link.symlink_to(self.root / "somewhere")
        cases = [
            ([], "usage:"), (["other"], "usage:"), (["table"], "usage:"), (["table", "--record"], "usage:"),
            (["run", "--record", self.record, "--row", "x"], "usage:"),
            (["run", "--record", self.record, "--row", "x", "-", *touch], "usage:"),
            (["run", "--record", self.record, "--output", "--row", "x", "--", *touch], "usage:"),
            (["run", "--record", self.record, "--row", "Bad Id", "--", *touch], "isn't a matrix id"),
            (["run", "--record", self.record, "--row", "x", "--"], "no command after --"),
            (["run", "--record", str(link), "--row", "x", "--", *touch], "the record can't be opened"),
        ]
        for args, message in cases:
            with self.subTest(args):
                code, _, err = self.call(*args)
                self.assertEqual(code, 2)
                self.assertIn(message, err)
        self.assertFalse(marker.exists())
        self.assertFalse((self.root / "somewhere").exists())

    def test_table_lists_timed_rows_slowest_first_then_unrun_rows_by_id(self):
        project = self.root / "checkout/.process"
        project.mkdir(parents=True)
        (project / "project.json").write_text(json.dumps({"matrix": [{"id": i} for i in ("c", "a", "b", "d", "e")]}))
        os.chdir(self.root / "checkout")
        stamp = "2026-01-02T03:04:05+00:00"

        def row(identifier, wall, **more):
            return json.dumps(dict({"id": identifier, "start": stamp, "end": stamp, "wallSeconds": wall, "exit": 0}, **more))

        Path(self.record).write_text("\n".join([row("b", 5), row("c", 9), row("a", 5)]) + "\n")
        code, shown, _ = self.call("table", "--record", self.record)
        self.assertEqual(code, 0)
        table = shown.splitlines()
        self.assertEqual(table[0], "| Row | Start | End | Wall seconds |")
        self.assertEqual([line.split(" | ")[0].strip("| ") for line in table[2:]], ["c", "a", "b", "d", "e"])
        self.assertEqual(table[2], "| c | %s | %s | 9 |" % (stamp, stamp))
        self.assertEqual(table[-1], "| e | unknown | unknown | unknown |")
        bad = {
            "line 1 isn't one row-timing run writes": ["not json", row("a", 1, extra=1), row("a", -1), row("a", 1.5),
                                                      row("a", 1).replace("+00:00", "+01:00"),
                                                      row("a", True).replace("true", "true"),
                                                      row("a", 1).replace('"exit": 0', '"exit": "0"')],
            "line 1 names a row the matrix doesn't hold": [row("zzz", 1)],
        }
        for message, texts in bad.items():
            for text in texts:
                with self.subTest(text):
                    Path(self.record).write_text(text + "\n")
                    code, shown, err = self.call("table", "--record", self.record)
                    self.assertEqual((code, shown), (2, ""))
                    self.assertIn(message, err)
        Path(self.record).write_text(row("a", 1) + "\n" + row("a", 2) + "\n")
        self.assertIn("line 2 times row a again", self.call("table", "--record", self.record)[2])
        self.assertIn("the record can't be read", self.call("table", "--record", str(self.root / "none"))[2])
        Path(self.record).write_bytes(b"\xff\n")
        self.assertIn("the record can't be read", self.call("table", "--record", self.record)[2])
        for text in ("{", "{}", '{"matrix": [1]}'):
            (project / "project.json").write_text(text)
            self.assertIn("has no matrix", self.call("table", "--record", self.record)[2])

    def test_slot_descriptors_come_only_from_the_configured_admission_module_in_the_kit(self):
        slots = self.module["slot_descriptors"]
        project = self.root / "target/.process"
        project.mkdir(parents=True)
        environment = {"HEAVY_LOCK_HOLDER": "1", "PROCESS_PROJECT_ROOT": str(self.root / "target")}
        (self.scripts / "lane.py").write_text(
            "import contextlib\n\nclass Failure(Exception):\n    pass\n\nclass Slot:\n    def fileno(self):\n"
            "        return 7\n\n@contextlib.contextmanager\ndef inherited_slots():\n    yield [Slot(), Slot()]\n")
        (self.scripts / "refused.py").write_text(
            "class Failure(Exception):\n    pass\n\ndef inherited_slots():\n    raise Failure('no')\n")
        with patch.dict(os.environ, {k: v for k, v in environment.items() if k != "HEAVY_LOCK_HOLDER"}):
            self.assertEqual(slots(), ())
        patched = patch.dict(slots.__globals__, __file__=str(self.scripts / "row-timing.py"))  # as if the kit were here
        patched.start()
        self.addCleanup(patched.stop)
        with patch.dict(os.environ, environment):
            for text, expected in (("{}", ()), ('{"heavyRuns": {}}', ()),
                                   ('{"heavyRuns": {"admissionModule": "lane.py"}}', (7, 7)),
                                   ('{"heavyRuns": {"admissionModule": "refused.py"}}', ())):
                with self.subTest(text):
                    (project / "project.json").write_text(text)
                    self.assertEqual(slots(), expected)
            for name in ("../lane.py", "absent.py", "lane.sh", 5):
                with self.subTest(name), self.assertRaises(self.module["Refusal"]):
                    (project / "project.json").write_text(json.dumps({"heavyRuns": {"admissionModule": name}}))
                    slots()
        with patch.dict(os.environ, dict(environment, PROCESS_PROJECT_ROOT="relative")):
            with self.assertRaises(self.module["Refusal"]):
                slots()
