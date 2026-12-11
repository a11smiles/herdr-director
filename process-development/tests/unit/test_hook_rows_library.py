"""lib/rows.py, the STATE.md row format: reading, rendering and capping the file, the atomic replace, the lock and the
table rows and cells."""
import fcntl
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

ROWS = Path(__file__).resolve().parents[2] / "kit/adapters/claude/hooks/lib/rows.py"


class RowsTests(unittest.TestCase):
    def setUp(self):
        self.rows = runpy.run_path(str(ROWS))
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = os.path.join(self.temp.name, "plans", "STATE.md")
        os.makedirs(os.path.dirname(self.path))

    def empty(self):
        return {slug: [] for slug, _ in self.rows["SECTIONS"]}

    def test_the_file_is_read_rendered_and_capped_by_its_fixed_layout(self):
        load, render, capped, Failure, Refused = (self.rows[name] for name in ("load", "render", "capped", "Failure", "Refused"))
        self.assertEqual(load(self.path), self.empty())  # a missing file is the empty template
        sections = self.empty()
        sections["next"] = ["Do the thing."]
        sections["stack"] = ["| Branch | SHA | PR |", "|---|---|---|", "| a | b | c |"]
        text = render(sections)
        self.assertTrue(text.startswith("# State\n\n## Session start\n\n## Stack heads\n| Branch"))
        self.assertTrue(text.endswith("## Pointers\n"))
        Path(self.path).write_text("\n\n" + text.replace("## Next step\n", "## Next step\n\n\n"))
        with self.assertRaises(Failure):
            load(self.path)  # a blank line before the title is not the fixed layout
        Path(self.path).write_text(text.replace("## Next step\nDo the thing.\n", "## Next step\n\n\nDo the thing.\n\n\n"))
        self.assertEqual(load(self.path), sections)
        self.assertEqual(capped(sections), text)
        broken = {"wrong title": "# Other\n", "missing section": text.replace("## Pointers\n", ""), "stray text": text.replace("# State\n", "# State\nstray\n", 1),
                  "not utf-8": b"\xff"}
        for name, content in broken.items():
            with self.subTest(name):
                Path(self.path).write_bytes(content if isinstance(content, bytes) else content.encode())
                with self.assertRaises(Failure) as caught:
                    load(self.path)
                self.assertIn(self.path, str(caught.exception))
        Path(self.path).unlink()
        Path(self.path).mkdir()
        with self.assertRaises(Failure):
            load(self.path)  # a folder can't be read
        sections["next"] = ["line"] * 70
        with self.assertRaises(Refused) as caught:
            capped(sections)
        self.assertIn("the cap is 60", str(caught.exception))
        self.assertIn("the longest is Next step, 70 lines", str(caught.exception))

    def test_tables_and_cells_are_checked_as_the_script_wrote_them(self):
        table, put_table, header, cell, Failure, UsageError = (self.rows[name] for name in
                                                                ("table", "put_table", "header", "cell", "Failure", "UsageError"))
        sections = self.empty()
        self.assertEqual(table(sections, "running"), [])
        put_table(sections, "running", [["a1", "dev", "#5", "10:00"], ["a2", "qa", "#6", "11:00"]])
        self.assertEqual(sections["running"][:2], ["| ID | Role | Task | Since |", "|---|---|---|---|"])
        self.assertEqual(table(sections, "running"), [["a1", "dev", "#5", "10:00"], ["a2", "qa", "#6", "11:00"]])
        put_table(sections, "running", [])
        self.assertEqual(sections["running"], [])
        self.assertEqual(header("stack"), ["| Branch | SHA | PR |", "|---|---|---|"])
        for body in (["| ID |", "|---|"], header("running") + ["no pipes"], header("running") + ["| a | b |"]):
            with self.subTest(body):
                sections["running"] = body
                with self.assertRaises(Failure):
                    table(sections, "running")
        self.assertEqual(cell("fine text"), "fine text")
        for bad in ("", "a|b", "a\nb", "a b", "x\r"):
            with self.subTest(bad):
                with self.assertRaises(UsageError):
                    cell(bad)
        with self.assertRaises(UsageError):
            cell("lone \udcff surrogate")

    def test_the_file_is_replaced_atomically_and_the_lock_waits_or_times_out(self):
        replace_file, locked, Failure, Timeout = (self.rows[name] for name in ("replace_file", "locked", "Failure", "Timeout"))
        replace_file(self.path, "first\n")
        replace_file(self.path, "second\n")
        self.assertEqual(Path(self.path).read_text(), "second\n")
        self.assertEqual(os.listdir(os.path.dirname(self.path)), ["STATE.md"])
        with patch.object(self.rows["os"], "fsync", side_effect=OSError("disk full")):
            with self.assertRaises(Failure) as caught:
                replace_file(self.path, "third\n")
        self.assertIn("disk full; STATE.md is unchanged", str(caught.exception))
        self.assertEqual((Path(self.path).read_text(), os.listdir(os.path.dirname(self.path))), ("second\n", ["STATE.md"]))
        with self.assertRaises(Failure):
            replace_file(os.path.join(self.temp.name, "missing", "STATE.md"), "x")
        with locked(self.path, None):
            self.assertTrue(os.path.exists(self.path + ".lock"))
        with open(self.path + ".lock", "a") as holder:
            fcntl.flock(holder, fcntl.LOCK_EX)
            with self.assertRaises(Timeout) as caught:
                with locked(self.path, 0):
                    self.fail("the body must not run while another writer holds the lock")
            self.assertIn("is held by another writer; gave up after 0 s", str(caught.exception))
            fcntl.flock(holder, fcntl.LOCK_UN)
        with locked(self.path, 1):
            pass

        class Clock:
            now, slept = 0.0, []

            def monotonic(self):
                return self.now

            def sleep(self, seconds):
                self.slept.append(seconds)
                self.now += seconds

        class Contended:
            LOCK_EX, LOCK_NB, tries = fcntl.LOCK_EX, fcntl.LOCK_NB, 0

            def flock(self, lock, flags):
                self.tries += 1
                if self.tries < 3:
                    raise BlockingIOError()

        clock, flocks = Clock(), Contended()
        with locked(self.path, 1, flocks, clock):
            pass
        self.assertEqual((flocks.tries, clock.slept), (3, [0.05, 0.05]))  # tried, waited RETRY, tried, waited, then got it
        blocker = Path(self.temp.name) / "file"
        blocker.write_text("x")
        with self.assertRaises(Failure):
            with locked(str(blocker / "STATE.md"), None):
                pass


if __name__ == "__main__":
    unittest.main()
