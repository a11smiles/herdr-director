"""Tests for ../row-timing.py, which times each row of Codex's full matrix run and prints its timing table (#2103).
Each test works in its own temporary folder holding a minimal .process/project.json, runs the script in process with
its clock (current_time, monotonic) patched, and runs the real interpreter as the row's command, so no test calls a
code host or runs a matrix row.

Usage: python3 -I -B run_row_timing.py
"""
import contextlib
import datetime
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

sys.dont_write_bytecode = True
here = os.path.dirname(os.path.abspath(__file__))
scripts = os.path.abspath(os.path.join(here, "../../../../kit/scripts"))
if os.path.basename(os.path.dirname(os.path.dirname(here))) == ".process":
    scripts = os.path.dirname(here)
script = os.path.join(scripts, "row-timing.py")
wrapper = os.path.join(scripts, "row-timing")
spec = importlib.util.spec_from_file_location("row_timing", script)
timing = importlib.util.module_from_spec(spec)
spec.loader.exec_module(timing)
UTC = datetime.timezone.utc
HEADER = ["| Row | Start | End | Wall seconds |", "| --- | --- | --- | --- |"]


def instant(seconds):
    """A fixed UTC instant, seconds after the fixture's base, 2026-11-24 in UTC."""
    return datetime.datetime(2026, 11, 24, tzinfo=UTC) + datetime.timedelta(seconds=seconds)


class AdmissionModuleTests(unittest.TestCase):
    def test_the_configured_admission_module_is_a_regular_python_file_in_the_scripts_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            scripts = os.path.realpath(folder)
            module = os.path.join(scripts, "slot_verifier.py")
            with open(module, "w") as source:
                source.write("")
            self.assertEqual(module, timing.admission_module(scripts, "slot_verifier.py"))

    def test_an_invalid_admission_module_is_refused_before_loading_code(self):
        with tempfile.TemporaryDirectory() as folder:
            scripts = os.path.realpath(folder)
            os.symlink(script, os.path.join(scripts, "linked.py"))
            os.mkdir(os.path.join(scripts, "directory.py"))
            with open(os.path.join(scripts, "notes.txt"), "w") as notes:
                notes.write("fixture description")
            for name in ("missing.py", "directory.py", "linked.py", "../other.py", script, "text.sh", "notes.txt", [], ""):
                with self.subTest(name=name), self.assertRaises(timing.Refusal):
                    timing.admission_module(scripts, name)

    def test_rows_with_no_admission_module_require_no_descriptor_provider(self):
        self.assertIsNone(timing.admission_module("/unused", None))


class AdmissionDescriptorTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.checkout = os.path.realpath(scratch.name)
        project_dir = os.path.join(self.checkout, ".process")
        os.mkdir(project_dir)
        with open(os.path.join(project_dir, "project.json"), "w") as target:
            json.dump({"heavyRuns":{"admissionModule":"slot_verifier.py"}},target)
        installed = os.path.join(self.checkout,"installed")
        if os.path.basename(os.path.dirname(scripts)) == ".process":
            installed = os.path.join(project_dir,"scripts")
        os.mkdir(installed)
        with open(os.path.join(installed,"slot_verifier.py"),"w") as provider:
            provider.write("# synthetic descriptor provider\n")
        location = unittest.mock.patch.object(timing,"__file__",os.path.join(installed,"row-timing.py"))
        location.start()
        self.addCleanup(location.stop)
        environment = unittest.mock.patch.dict(os.environ,{"PROCESS_PROJECT_ROOT": self.checkout})
        environment.start()
        self.addCleanup(environment.stop)

    def test_no_provider_is_loaded_without_a_holder_and_project_binding(self):
        for holder in (False, True):
            environment = {"PROCESS_PROJECT_ROOT": self.checkout}
            if holder:
                environment["HEAVY_LOCK_HOLDER"] = "present"
            with self.subTest(holder=holder), unittest.mock.patch.dict(os.environ, environment, clear=True), \
                    unittest.mock.patch.object(timing, "read_project", return_value={}) as project, \
                    unittest.mock.patch.object(timing.runpy, "run_path") as load:
                self.assertEqual((), timing.slot_descriptors())
                if holder:
                    project.assert_called_once_with(self.checkout)
                else:
                    project.assert_not_called()
                load.assert_not_called()

    def test_a_native_refusal_leaves_the_next_wrapper_to_acquire_its_slot(self):
        class NativeRefusal(Exception):
            pass

        refused = unittest.mock.Mock(side_effect=NativeRefusal)
        wrapper = {"inherited_slots": refused, "Failure": NativeRefusal}
        with unittest.mock.patch.dict(os.environ, {"HEAVY_LOCK_HOLDER": "present"}), \
                unittest.mock.patch.object(timing.runpy, "run_path", return_value=wrapper):
            self.assertEqual((), timing.slot_descriptors())
            refused.assert_called_once_with()
            refused.side_effect = RuntimeError("provider failed")
            with self.assertRaisesRegex(RuntimeError, "provider failed"):
                timing.slot_descriptors()

    def test_the_row_receives_every_descriptor_the_native_wrapper_authenticated(self):
        with tempfile.TemporaryFile() as first, tempfile.TemporaryFile() as second:
            wrapper = {"inherited_slots": lambda: contextlib.nullcontext([first, second]), "Failure": ValueError}
            with unittest.mock.patch.dict(os.environ, {"HEAVY_LOCK_HOLDER": "present"}), \
                    unittest.mock.patch.object(timing.runpy, "run_path", return_value=wrapper):
                self.assertEqual((first.fileno(), second.fileno()), timing.slot_descriptors())

    def test_the_row_inherits_its_authenticated_slot_with_or_without_an_output_copy(self):
        with tempfile.TemporaryFile() as slot, tempfile.TemporaryFile() as capture:
            command = [sys.executable, "-c", "import os,sys; os.fstat(int(sys.argv[1]))", str(slot.fileno())]
            with unittest.mock.patch.object(timing, "slot_descriptors", return_value=(slot.fileno(),)):
                for copy in (None, capture):
                    with self.subTest(copied=copy is not None):
                        self.assertEqual(0, timing.execute(command, copy))


class Folder(unittest.TestCase):
    """A temporary folder with a project.json whose matrix holds the given ids, as the current folder."""

    ids = ("alpha", "bravo", "charlie")

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.folder, ".process"))
        with open(os.path.join(self.folder, ".process", "project.json"), "w", encoding="utf-8") as f:
            json.dump({"matrix": [{"id": row, "command": ["true"]} for row in self.ids]}, f)
        self.record = os.path.join(self.folder, "timing.jsonl")
        previous = os.getcwd()
        os.chdir(self.folder)
        self.addCleanup(os.chdir, previous)

    def main(self, *args, times=(), clock=()):
        """Runs main with the patched clocks; returns (exit, stdout lines, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        with unittest.mock.patch.object(timing, "current_time", side_effect=list(times)), \
                unittest.mock.patch.object(timing, "monotonic", side_effect=list(clock)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = timing.main(list(args))
        return code, out.getvalue().splitlines(), err.getvalue()

    def write_record(self, *lines):
        with open(self.record, "w", encoding="utf-8") as f:
            f.write("".join(json.dumps(line) + "\n" for line in lines))

    def recorded(self):
        if not os.path.exists(self.record):
            return []
        with open(self.record, encoding="utf-8") as f:
            return [json.loads(line) for line in f]


def line(row, start, wall):
    return {"id": row, "start": instant(start).isoformat(), "end": instant(start + wall).isoformat(),
            "wallSeconds": wall, "exit": 0}


class RunTests(Folder):
    """run: times the row's command into the record and passes its exit code through."""

    def test_run_records_the_rows_id_start_end_and_wall_seconds(self):
        code, _, _ = self.main("run", "--record", self.record, "--row", "bravo", "--", sys.executable, "-c", "pass",
                               times=(instant(5), instant(67)), clock=(100.0, 162.4))
        self.assertEqual((0, [{"id": "bravo", "start": "2026-11-24T00:00:05+00:00", "end": "2026-11-24T00:01:07+00:00",
                               "wallSeconds": 62, "exit": 0}]), (code, self.recorded()))

    def test_run_exits_with_the_commands_own_exit_code(self):
        code, _, _ = self.main("run", "--record", self.record, "--row", "alpha", "--", sys.executable, "-c",
                               "import sys; sys.exit(3)", times=(instant(0), instant(1)), clock=(0.0, 1.0))
        self.assertEqual(3, code)

    def test_a_command_that_cant_start_is_recorded_and_exits_127(self):
        missing = os.path.join(self.folder, "no-such-command")
        code, _, err = self.main("run", "--record", self.record, "--row", "alpha", "--", missing,
                                 times=(instant(0), instant(0)), clock=(0.0, 0.0))
        self.assertEqual((127, ["alpha"], True), (code, [entry["id"] for entry in self.recorded()],
                                                  "row alpha can't start" in err))


class RunRefusalTests(Folder):
    """run refuses, with exit 2 and nothing recorded, a row id that isn't a matrix id's form or a missing command."""

    def test_run_refuses_a_bad_row_id_and_records_nothing(self):
        code, _, _ = self.main("run", "--record", self.record, "--row", "Bad_Row", "--", sys.executable, "-c", "pass")
        self.assertEqual((2, False), (code, os.path.exists(self.record)))

    def test_run_refuses_no_command_and_records_nothing(self):
        code, _, _ = self.main("run", "--record", self.record, "--row", "alpha", "--")
        self.assertEqual((2, False), (code, os.path.exists(self.record)))


class TableTests(Folder):
    """table: one line per matrix row, slowest first, equal walls by id, unrecorded rows after the timed ones."""

    def test_the_table_has_one_line_per_matrix_row_with_its_id_start_end_and_wall_seconds(self):
        self.write_record(line("alpha", 0, 30), line("bravo", 30, 90), line("charlie", 120, 10))
        code, lines, _ = self.main("table", "--record", self.record)
        self.assertEqual((0, HEADER + [
            "| bravo | 2026-11-24T00:00:30+00:00 | 2026-11-24T00:02:00+00:00 | 90 |",
            "| alpha | 2026-11-24T00:00:00+00:00 | 2026-11-24T00:00:30+00:00 | 30 |",
            "| charlie | 2026-11-24T00:02:00+00:00 | 2026-11-24T00:02:10+00:00 | 10 |"]), (code, lines))

    def test_rows_sort_slowest_first_with_equal_walls_by_id(self):
        self.write_record(line("charlie", 0, 40), line("alpha", 40, 40), line("bravo", 80, 50))
        _, lines, _ = self.main("table", "--record", self.record)
        self.assertEqual(["bravo", "alpha", "charlie"], [row.split(" | ")[0][2:] for row in lines[2:]])

    def test_a_row_with_no_record_shows_unknown_after_every_timed_row(self):
        self.write_record(line("charlie", 0, 1))
        _, lines, _ = self.main("table", "--record", self.record)
        self.assertEqual(["| charlie | 2026-11-24T00:00:00+00:00 | 2026-11-24T00:00:01+00:00 | 1 |",
                          "| alpha | unknown | unknown | unknown |", "| bravo | unknown | unknown | unknown |"],
                         lines[2:])


class UnorderedMatrixTests(Folder):
    """Unrecorded rows follow the timed ones by id, not in the matrix's order (QA F3 on #2594)."""

    ids = ("zulu", "alpha", "mike")

    def test_rows_with_no_record_sort_by_id_when_the_matrix_isnt_in_id_order(self):
        self.write_record(line("mike", 0, 5))
        _, lines, _ = self.main("table", "--record", self.record)
        self.assertEqual(["mike", "alpha", "zulu"], [row.split(" | ")[0][2:] for row in lines[2:]])


class ClockTests(unittest.TestCase):
    """The real clock, unpatched, gives UTC to the second (QA F2 on #2594)."""

    def test_the_real_clock_gives_utc_to_the_second(self):
        now = timing.current_time()
        self.assertEqual((datetime.timedelta(0), 0), (now.utcoffset(), now.microsecond))


class TableRefusalTests(Folder):
    """table refuses, with exit 2 and no table, a record it can't trust."""

    def assertRefused(self, *lines):
        self.write_record(*lines)
        code, out, _ = self.main("table", "--record", self.record)
        self.assertEqual((2, []), (code, out))

    def test_an_id_recorded_twice_is_refused(self):
        self.assertRefused(line("alpha", 0, 1), line("alpha", 1, 1))

    def test_an_id_not_in_the_matrix_is_refused(self):
        self.assertRefused(line("delta", 0, 1))

    def test_a_record_line_that_isnt_runs_is_refused(self):
        self.assertRefused({"id": "alpha", "start": instant(0).isoformat(), "wallSeconds": 1})

    def test_a_start_without_its_utc_offset_is_refused(self):
        entry = line("alpha", 0, 1)
        entry["start"] = "2026-11-24T00:00:00"
        self.assertRefused(entry)

    def test_a_wall_time_that_isnt_a_whole_number_of_seconds_is_refused(self):
        entry = line("alpha", 0, 1)
        entry["wallSeconds"] = -1
        self.assertRefused(entry)


class OutputTests(Folder):
    """run --output: the command's output and error are copied to the file and passed on, and the record line holds
    the command's own exit (#2104)."""

    def test_the_output_file_holds_the_commands_output_and_error(self):
        output = os.path.join(self.folder, "alpha.log")
        self.main("run", "--record", self.record, "--output", output, "--row", "alpha", "--", sys.executable, "-c",
                  "import sys; print('out'); print('err', file=sys.stderr)", times=(instant(0), instant(1)),
                  clock=(0.0, 1.0))
        with open(output, encoding="utf-8") as f:
            self.assertEqual(["err", "out"], sorted(f.read().splitlines()))

    def test_the_record_line_holds_the_commands_own_exit(self):
        code, _, _ = self.main("run", "--record", self.record, "--output", os.path.join(self.folder, "alpha.log"),
                               "--row", "alpha", "--", sys.executable, "-c", "import sys; print('7 failed'); sys.exit(7)",
                               times=(instant(0), instant(1)), clock=(0.0, 1.0))
        self.assertEqual((7, [7]), (code, [entry.get("exit") for entry in self.recorded()]))

    def test_twenty_runs_writing_one_record_at_once_leave_twenty_whole_lines(self):
        runs = [subprocess.Popen(["bash", wrapper, "run", "--record", self.record, "--row", "alpha", "--", "true"])
                for _ in range(20)]
        for process in runs:
            process.wait()
        with open(self.record, encoding="utf-8") as f:
            self.assertEqual(20, len([json.loads(text) for text in f.read().splitlines()]))

    def test_an_output_file_left_by_an_earlier_run_is_replaced(self):
        output = os.path.join(self.folder, "alpha.log")
        with open(output, "w", encoding="utf-8") as f:
            f.write("an earlier run's output, longer than this one's\n")
        self.main("run", "--record", self.record, "--output", output, "--row", "alpha", "--", sys.executable, "-c",
                  "print('out')", times=(instant(0), instant(1)), clock=(0.0, 1.0))
        with open(output, encoding="utf-8") as f:
            self.assertEqual("out\n", f.read())


class WrapperTests(Folder):
    """The shell entry runs row-timing.py with this interpreter's isolation flags."""

    def test_the_wrapper_prints_the_table(self):
        self.write_record(line("alpha", 0, 2))
        result = subprocess.run(["bash", wrapper, "table", "--record", self.record], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, universal_newlines=True)
        self.assertEqual((0, ["| alpha | 2026-11-24T00:00:00+00:00 | 2026-11-24T00:00:02+00:00 | 2 |"]),
                         (result.returncode, result.stdout.splitlines()[2:3]))

# G5: L298 -> L300-L331 ../row-timing.py:L84-L89,L94-L96,L302-L310
class RunArgumentTests(Folder):
    """run and table refuse, with exit 2 and nothing recorded or printed, every form but their own."""

    def test_run_refuses_a_row_id_with_a_leading_dash_or_a_trailing_mark(self):
        for row in ("-alpha", "alpha!"):
            with self.subTest(row=row):
                code, _, _ = self.main("run", "--record", self.record, "--row", row, "--", sys.executable, "-c", "pass")
                self.assertEqual((2, False), (code, os.path.exists(self.record)))

    def test_run_refuses_each_malformed_form_and_records_nothing(self):
        command = [sys.executable, "-c", "pass"]
        empty = subprocess.run([sys.executable, "-IB", script, "run"], capture_output=True, text=True)
        self.assertEqual((2, False), (empty.returncode, os.path.exists(self.record)))
        for args in (["--log", self.record, "--row", "alpha", "--"] + command, ["--record", self.record, "--row", "alpha"],
                     ["--record", self.record, "--rows", "alpha", "--"] + command,
                     ["--record", self.record, "--row", "alpha", "++"] + command):
            with self.subTest(args=args):
                code, _, _ = self.main("run", *args)
                self.assertEqual((2, False), (code, os.path.exists(self.record)))

    def test_run_refuses_an_output_flag_with_no_file(self):
        code, _, _ = self.main("run", "--record", self.record, "--output")
        self.assertEqual((2, False), (code, os.path.exists(self.record)))

    def test_table_refuses_each_malformed_form(self):
        self.write_record(line("alpha", 0, 1))
        for args in (["table", "--record", self.record, "extra"], ["table", "--log", self.record]):
            with self.subTest(args=args):
                code, out, _ = self.main(*args)
                self.assertEqual((2, []), (code, out))

    def test_an_unknown_action_is_refused_with_the_usage_line(self):
        self.write_record(line("alpha", 0, 1))
        code, out, err = self.main("time", "--record", self.record)
        self.assertEqual((2, [], timing.USAGE), (code, out, err.strip()))

# G5: L335 -> L337-L369 ../row-timing.py:L165-L169,L109-L114,L302-L310 ../row-timing.py:L43-L44
class OpenRefusalTests(Folder):
    """run refuses, with exit 2 and one line, a record or output file it can't open or that is a link."""

    def link(self, name):
        target = os.path.join(self.folder, "target")
        with open(target, "w", encoding="utf-8"):
            pass
        os.symlink(target, os.path.join(self.folder, name))
        return os.path.join(self.folder, name), target

    def read(self, path):
        with open(path, encoding="utf-8") as f:
            return f.read()

    def test_a_record_that_cant_be_opened_is_refused(self):
        record = os.path.join(self.folder, "none", "timing.jsonl")
        code, _, err = self.main("run", "--record", record, "--row", "alpha", "--", sys.executable, "-c", "pass")
        self.assertEqual((2, True), (code, err.startswith("row-timing: the record can't be opened: ")))

    def test_a_record_that_is_a_link_is_refused_and_its_target_untouched(self):
        record, target = self.link("timing.jsonl")
        code, _, _ = self.main("run", "--record", record, "--row", "alpha", "--", sys.executable, "-c", "pass",
                               times=(instant(0), instant(1)), clock=(0.0, 1.0))
        self.assertEqual((2, ""), (code, self.read(target)))

    def test_an_output_file_that_cant_be_opened_is_refused(self):
        output = os.path.join(self.folder, "none", "alpha.log")
        code, _, err = self.main("run", "--record", self.record, "--output", output, "--row", "alpha", "--",
                                 sys.executable, "-c", "pass")
        self.assertEqual((2, True), (code, err.startswith("row-timing: the output file can't be opened: ")))

    def test_an_output_file_that_is_a_link_is_refused_and_its_target_untouched(self):
        output, target = self.link("alpha.log")
        code, _, _ = self.main("run", "--record", self.record, "--output", output, "--row", "alpha", "--",
                               sys.executable, "-c", "print('out')", times=(instant(0), instant(1)), clock=(0.0, 1.0))
        self.assertEqual((2, ""), (code, self.read(target)))

# G5: L373 -> L375-L441 ../row-timing.py:L205-L209,L269-L279,L294-L298,L302-L310
class TableInputTests(Folder):
    """table refuses, with exit 2 and no table, a project or record it can't use, and times a zero wall time."""

    def refused(self, text):
        with open(self.record, "w", encoding="utf-8") as f:
            f.write(text)
        code, out, _ = self.main("table", "--record", self.record)
        return code, out

    def changed(self, **fields):
        entry = line("alpha", 0, 1)
        entry.update(fields)
        return self.refused(json.dumps(entry) + "\n")

    def test_a_project_with_no_matrix_is_refused(self):
        with open(os.path.join(self.folder, ".process", "project.json"), "w", encoding="utf-8") as f:
            json.dump({}, f)
        self.assertEqual((2, []), self.refused(""))

    def test_a_record_that_cant_be_read_is_refused(self):
        code, out, _ = self.main("table", "--record", os.path.join(self.folder, "none.jsonl"))
        self.assertEqual((2, []), (code, out))

    def test_a_record_line_that_isnt_json_is_refused(self):
        self.assertEqual((2, []), self.refused("not json\n"))

    def test_a_record_line_with_an_extra_key_is_refused(self):
        self.assertEqual((2, []), self.changed(note="extra"))

    def test_a_start_that_isnt_text_is_refused(self):
        self.assertEqual((2, []), self.changed(start=5))

    def test_a_start_with_another_utc_offset_is_refused(self):
        self.assertEqual((2, []), self.changed(start="2026-11-24T00:00:00+01:00"))

    def test_an_end_without_its_utc_offset_is_refused(self):
        self.assertEqual((2, []), self.changed(end="2026-11-24T00:00:01"))

    def test_an_exit_that_isnt_a_whole_number_is_refused(self):
        self.assertEqual((2, []), self.changed(exit="0"))

    def test_a_wall_time_with_a_fraction_is_refused(self):
        self.assertEqual((2, []), self.changed(wallSeconds=1.5))

    def test_a_zero_wall_time_is_timed(self):
        code, out = self.refused(json.dumps(line("alpha", 0, 0)) + "\n")
        self.assertEqual((0, "| alpha | 2026-11-24T00:00:00+00:00 | 2026-11-24T00:00:00+00:00 | 0 |"), (code, out[2]))

    def test_a_project_json_that_isnt_there_is_refused(self):
        os.remove(os.path.join(self.folder, ".process", "project.json"))
        self.assertEqual((2, []), self.refused(""))

    def test_a_project_json_that_isnt_json_is_refused(self):
        with open(os.path.join(self.folder, ".process", "project.json"), "w", encoding="utf-8") as f:
            f.write("not json")
        self.assertEqual((2, []), self.refused(""))

    def test_a_matrix_whose_entries_arent_objects_is_refused(self):
        with open(os.path.join(self.folder, ".process", "project.json"), "w", encoding="utf-8") as f:
            json.dump({"matrix": ["alpha"]}, f)
        self.assertEqual((2, []), self.refused(""))

    def test_a_record_that_isnt_utf_8_is_refused(self):
        with open(self.record, "wb") as f:
            f.write(b"\xff\n")
        code, out, _ = self.main("table", "--record", self.record)
        self.assertEqual((2, []), (code, out))

    def test_a_start_that_isnt_an_iso_time_is_refused(self):
        self.assertEqual((2, []), self.changed(start="yesterday"))


if __name__ == "__main__":
    unittest.main()
