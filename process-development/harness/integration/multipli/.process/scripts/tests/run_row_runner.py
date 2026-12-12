"""Tests for ../row-runner.py, which runs every row of Codex's full matrix run, rows that share no resource at the same
time (#2104). The order tests drive run_rows with a simulated clock and launcher, so they are exact and fast; the
chain tests run run() in a temporary git checkout whose heavy wrapper and test environment are stand-ins that keep
their contracts and whose row-timing is the real one; the lock test runs the real heavy-lock.py in a temporary kit.
No test runs a matrix row, a container or the machine's own lock folder.

Usage: python3 -I -B run_row_runner.py
"""
import contextlib
import importlib.util
import io
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
import unittest.mock

sys.dont_write_bytecode = True
here = os.path.dirname(os.path.abspath(__file__))
KIT = os.path.realpath(os.path.join(here, "..", ".."))
ROOT = os.path.dirname(KIT)
script = os.path.join(here, "..", "row-runner.py")
spec = importlib.util.spec_from_file_location("row_runner", script)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
with open(os.path.join(KIT, "project.json"), encoding="utf-8") as f:
    PROJECT = json.load(f)
# G5: L34 -> L35 L34-L35 ../row-runner.py:L367-L385; L35 -> L38 L34-L35 ../row-runner.py:L367-L385
LONGEST = 600.0  # simulated seconds no simulated run comes near; a run still going then never ends
POLLS = 1000000  # finish() calls no simulated run comes near; a run that never sleeps between them never ends


def rows(*specs):
    """Rows from (id, kind) pairs: kind "plain", "heavy" or "sql" (a SQL row is heavy)."""
    return [runner.Row(index, {"id": row, "command": ["true"], "heavy": kind != "plain"}, kind == "sql")
            for index, (row, kind) in enumerate(specs)]


class Simulation:
    """A clock, a launcher and a finisher for run_rows: each row runs for its duration; a SQL row started while
    `pools` SQL rows hold a pool is refused at once, as test-environment's exit 13; a row is admitted (past its heavy
    admission and lease) `admissions` seconds after it starts, at once by default, and a refused row never is."""

    def __init__(self, durations, pools=5, admissions=None):
        self.now, self.durations, self.pools, self.held, self.runs = 0.0, durations, pools, 0, []
        self.admissions, self.polls = admissions or {}, 0

    def admitted(self, row, entry):
        return not entry["refused"] and self.now - entry["start"] >= self.admissions.get(row.id, 0.0)

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now = round(self.now + seconds, 6)
        if self.now > LONGEST:
            raise AssertionError("run_rows is still running after %d simulated seconds" % LONGEST)

    def start(self, row, offset):
        refused = row.sql and self.held >= self.pools
        self.held += row.sql and not refused
        entry = {"id": row.id, "start": self.now, "end": None, "offset": offset, "refused": refused}
        self.runs.append(entry)
        return entry

    def finish(self, row, entry):
        self.polls += 1
        if self.polls > POLLS:
            raise AssertionError("run_rows polled %d times without the simulated clock ending its rows" % POLLS)
        if entry["refused"]:
            entry["end"] = self.now
            return runner.RETRY_ROW
        if self.now - entry["start"] < self.durations.get(row.id, 1.0):
            return None
        entry["end"] = self.now
        self.held -= row.sql
        return {"result": "PASS"}

    def run(self, found, cap=2, serial=False):
        return runner.run_rows(found, cap, serial, self.start, self.finish, self.admitted, clock=self.clock,
                               sleep=self.sleep)

    def ran(self, row):
        return [entry for entry in self.runs if entry["id"] == row and not entry["refused"]]

    def most_at_once(self, ids):
        found = [entry for entry in self.runs if entry["id"] in ids and not entry["refused"]]
        return max(sum(1 for other in found if other["start"] <= entry["start"] < other["end"]) for entry in found)


class OverlapTests(unittest.TestCase):
    """Rows that share no resource run at the same time; a waiting row never holds back a later one that doesn't need
    what it waits for."""

    def test_independent_rows_overlap(self):
        sim = Simulation({})
        sim.run(rows(("a", "plain"), ("b", "plain"), ("c", "plain")))
        self.assertEqual([0.0, 0.0, 0.0], [sim.ran(row)[0]["start"] for row in "abc"])

    def test_a_later_row_passes_an_earlier_waiting_one(self):
        sim = Simulation({"h1": 5.0, "h2": 1.0, "p": 1.0})
        sim.run(rows(("h1", "heavy"), ("h2", "heavy"), ("p", "plain")), cap=1)
        self.assertEqual((0.0, 5.0), (sim.ran("p")[0]["start"], sim.ran("h2")[0]["start"]))

    def test_a_plain_row_starts_while_both_heavy_slots_are_full(self):
        sim = Simulation({"h1": 5.0, "h2": 5.0, "h3": 1.0})
        sim.run(rows(("h1", "heavy"), ("h2", "heavy"), ("h3", "heavy"), ("p", "plain")))
        self.assertEqual(0.0, sim.ran("p")[0]["start"])

    def test_a_heavy_row_waiting_for_its_admission_doesnt_hold_back_a_sql_row(self):
        sim = Simulation({"h1": 0.5, "h2": 5.0}, admissions={"h2": 3.0})
        sim.run(rows(("h1", "heavy"), ("h2", "heavy"), ("s", "sql")))
        self.assertEqual(0.5, sim.ran("s")[0]["start"])

    def test_a_sql_row_waiting_for_its_lease_doesnt_hold_back_a_later_heavy_row(self):
        sim = Simulation({"s": 5.0, "h": 1.0}, admissions={"s": 3.0})
        sim.run(rows(("s", "sql"), ("h", "heavy")))
        self.assertEqual(0.0, sim.ran("h")[0]["start"])

    def test_a_heavy_row_started_in_the_same_pass_doesnt_hold_back_a_sql_row(self):
        sim = Simulation({"h": 5.0, "s": 1.0}, admissions={"h": 3.0})
        sim.run(rows(("h", "heavy"), ("s", "sql")))
        self.assertEqual(0.0, sim.ran("s")[0]["start"])


class HeavyCapTests(unittest.TestCase):
    """Never more heavy rows at once than the cap."""

    def test_never_more_than_two_heavy_rows_at_once(self):
        sim = Simulation({})
        sim.run(rows(("h1", "heavy"), ("h2", "heavy"), ("h3", "sql"), ("h4", "heavy")))
        self.assertEqual(2, sim.most_at_once({"h1", "h2", "h3", "h4"}))

    def test_a_heavy_row_starts_beside_a_running_plain_row_at_a_cap_of_one(self):
        sim = Simulation({"p": 5.0})
        sim.run(rows(("p", "plain"), ("h", "heavy")), cap=1)
        self.assertEqual(0.0, sim.ran("h")[0]["start"])


class SharedResourceOrderTests(unittest.TestCase):
    """Rows that share a pool or an offset start in matrix order and never overlap on it."""

    def test_configured_exclusive_rows_wait_in_order_while_other_rows_run(self):
        project = {"matrix": [{"id": name, "command": ["probe", name]} for name in ("a", "b", "c", "d")],
                   "codex": {"exclusiveRowGroups": {"serial-fixture": ["a", "b", "d"]}}}
        sim = Simulation({"a": 3.0})
        sim.run(runner.read_rows(project))
        self.assertEqual([0, 3, 0, 4], [sim.ran(name)[0]["start"] for name in "abcd"])

    def test_rows_sharing_one_pool_run_in_matrix_order(self):
        sim = Simulation({}, pools=1)
        sim.run(rows(("s1", "sql"), ("s2", "sql"), ("s3", "sql")), cap=3)
        spans = sorted((entry["start"], entry["end"], entry["id"]) for entry in sim.runs if not entry["refused"])
        self.assertEqual((["s1", "s2", "s3"], True), ([span[2] for span in spans],
                                                      all(a[1] <= b[0] for a, b in zip(spans, spans[1:]))))

    def test_waiting_rows_take_offsets_in_matrix_order(self):
        durations = dict(("p%d" % number, 5.0) for number in range(12))
        durations.update(p0=1.0, late1=1.0, late2=1.0)
        sim = Simulation(durations)
        found = rows(*[("p%d" % number, "plain") for number in range(12)] + [("late1", "plain"), ("late2", "plain")])
        sim.run(found)
        self.assertEqual((1.0, 2.0), (sim.ran("late1")[0]["start"], sim.ran("late2")[0]["start"]))

    def test_a_freed_offset_is_available_before_higher_unused_offsets(self):
        sim = Simulation({})
        sim.run(rows(("first", "heavy"), ("next", "heavy")), cap=1)
        self.assertEqual([10500, 10500], [entry["offset"] for entry in sim.runs])

    def test_running_rows_hold_distinct_offsets(self):
        sim = Simulation({})
        sim.run(rows(*[("p%d" % number, "plain") for number in range(12)] + [("h", "heavy")]))
        offsets = [entry["offset"] for entry in sim.runs if entry["start"] == 0.0]
        self.assertEqual(len(offsets), len(set(offsets)))


class PollingTests(unittest.TestCase):
    def test_polling_stops_when_the_last_row_finishes(self):
        sim = Simulation({"last": 1.0})
        sim.run(rows(("last", "plain")))
        self.assertEqual(1.0, sim.clock())


class RetryTests(unittest.TestCase):
    """A SQL row whose lease is refused hasn't run; it runs later, once."""

    def test_a_refused_sql_row_runs_once_later(self):
        sim = Simulation({"s1": 3.0}, pools=1)
        outcomes = sim.run(rows(("s1", "sql"), ("s2", "sql")), cap=2)
        self.assertEqual((1, 1, ["s1", "s2"]), (len(sim.ran("s1")), len(sim.ran("s2")), sorted(outcomes)))

    def test_a_refused_row_waits_for_the_pool_holder_before_its_next_attempt(self):
        sim = Simulation({"s1": 3.0}, pools=1)
        sim.run(rows(("s1", "sql"), ("s2", "sql")), cap=2)
        attempts = [entry["refused"] for entry in sim.runs if entry["id"] == "s2"]
        self.assertEqual([True, False], attempts)

    def test_a_refused_row_starts_as_soon_as_the_pool_holder_ends(self):
        sim = Simulation({"s1": 1.0}, pools=1)
        sim.run(rows(("s1", "sql"), ("s2", "sql")), cap=2)
        self.assertEqual(1.0, sim.ran("s2")[0]["start"])


class SerialTests(unittest.TestCase):
    """--serial starts one row at a time, in matrix order."""

    def test_serial_never_runs_two_rows_at_once(self):
        sim = Simulation({})
        sim.run(rows(("a", "plain"), ("b", "heavy"), ("c", "plain")), serial=True)
        self.assertEqual((1, ["a", "b", "c"]), (sim.most_at_once({"a", "b", "c"}),
                                                [entry["id"] for entry in sorted(sim.runs, key=lambda e: e["start"])]))


class PortProfileTests(unittest.TestCase):
    """Every offset the run can hand out, the reviewer band's and every pool band's, gives a port profile that shares
    no port with another offset's (test_environment.py's PORTS)."""

    def test_no_two_offsets_share_a_port(self):
        environment = runpy.run_path(os.path.join(KIT, "project", "test_environment.py"))
        bases = [base for base, _ in environment["PORTS"]]
        offsets = list(runner.REVIEWER_BAND) + [1000 * place + 50 * step for place in range(1, 6) for step in range(20)]
        seen = {}
        for offset in offsets:
            for port in (base + offset for base in bases):
                seen.setdefault(port, set()).add(offset)
        self.assertEqual((12, []), (len(set(runner.REVIEWER_BAND)),
                                    [port for port, owners in seen.items() if len(owners) > 1]))


class HeavyCapSettingTests(unittest.TestCase):
    """heavy_cap: codex.heavyRows, never above heavy-lock's development slots (its effective slots less one)."""

    def settings(self, slots, codex=None):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        with open(os.path.join(folder, "heavy-lock.json"), "w") as f:
            json.dump({"slots": slots}, f)
        codex = {"heavyRows": 2} if codex is None else codex
        return {"codex": codex, "heavyRuns": {"slots": 3}}, {"DIRECTOR_SETTINGS_DIR": folder}

    def test_a_machine_with_more_slots_still_gets_two(self):
        self.assertEqual(2, runner.heavy_cap(*self.settings(5)))

    def test_a_machine_with_two_slots_gets_one(self):
        project, environ = self.settings(2)
        self.assertEqual(1, runner.development_slots(project, environ, runner.kit_script("heavy-lock.py")))

    def test_no_heavy_rows_setting_means_one_at_a_time(self):
        self.assertEqual(1, runner.heavy_cap(*self.settings(5, codex={})))

    def test_a_heavy_rows_setting_below_one_still_gets_one(self):
        self.assertEqual(1, runner.heavy_cap(*self.settings(5, codex={"heavyRows": 0})))


class ResultTests(unittest.TestCase):
    """result_for: a row that never got to run its command is BLOCKED, not FAIL, so step 5 never bisects for it."""

    def test_a_row_whose_command_cant_start_is_blocked(self):
        row = rows(("h", "heavy"))[0]
        self.assertEqual("BLOCKED", runner.result_for(row, 127, {"exit": 127}, "row-timing: true can't be run"))

    def test_a_heavy_row_the_heavy_lock_refuses_is_blocked(self):
        row = rows(("h", "heavy"))[0]
        self.assertEqual("BLOCKED", runner.result_for(row, 1, {"exit": 1}, "heavy-lock: refused: every slot is held"))

    def test_a_row_that_isnt_heavy_never_reads_heavy_locks_line(self):
        row = rows(("p", "plain"))[0]
        self.assertEqual("FAIL", runner.result_for(row, 1, {"exit": 1}, "heavy-lock: refused: every slot is held"))


class EvidencePathTests(unittest.TestCase):
    def test_a_split_sql_row_records_the_split_launch_path(self):
        row = runner.Row(0, {"id": "consumer", "command": ["worker"], "heavy": True}, sql=True, split=True)
        self.assertEqual("split", runner.path_of(row))

    def test_a_row_records_its_working_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            for settings, expected in [({"cwd": "web"}, "web"), ({}, ".")]:
                with self.subTest(settings=settings):
                    row = runner.Row(0, {"id": "frontend", "command": ["check"], **settings}, sql=False)
                    result = runner.result_entry(row, 0, {"exit": 0}, os.path.join(folder, "timing.jsonl"), "head")
                    self.assertEqual(expected, result["cwd"])

# G5: L291 -> L293-L306 ../row-runner.py:L135-L140
class MatrixTests(unittest.TestCase):
    """matrix_of: only a non-empty list of rows, each a dict with a string id and a non-empty command of strings."""

    def test_every_unusable_matrix_is_refused(self):
        good = {"id": "a", "command": ["true"]}
        unusable = {"missing": None, "not a list": {"a": good}, "empty": [], "a row that isn't a dict": [good, "a"],
                    "an id that isn't a string": [dict(good, id=1)],
                    "a command that isn't a list": [dict(good, command="true")],
                    "an empty command": [dict(good, command=[])],
                    "a word that isn't a string": [dict(good, command=["true", 1])]}
        for name, matrix in unusable.items():
            with self.subTest(name):
                try:
                    found = runner.matrix_of({} if matrix is None else {"matrix": matrix})
                except Exception as error:
                    found = "%s: %s" % (type(error).__name__, error)
                self.assertEqual("Refusal: row-runner: .process/project.json has no usable matrix", found)

# G5: L310 -> L312-L316 ../row-runner.py:L279-L287
class ReapTests(unittest.TestCase):
    """reap: only the rows finish() says have ended leave `running`."""

    def test_only_the_rows_that_ended_leave_running(self):
        first, second = rows(("a", "plain"), ("b", "plain"))
        running = {"a": (first, "running", [10500]), "b": (second, "ended", [10550])}
        ended = runner.reap(running, lambda row, handle: {"result": "PASS"} if handle == "ended" else None)
        self.assertEqual(([(second, [10550], {"result": "PASS"})], ["a"]), (ended, list(running)))

# G5: L320 -> L322-L331 ../row-runner.py:L305
class LiftedTests(unittest.TestCase):
    """lifted: a hold stays until its time, and is gone from that moment on."""
# G5: L323 -> L324-L327 ../row-runner.py:L305
    def lifted(self, hold, now):
        """What lifted gives for `hold` at `now`, or the type of what it raises."""
        try:
            return runner.lifted(hold, lambda: now)
        except Exception as error:
            return "raised %s" % type(error).__name__

    def test_a_hold_is_lifted_once_its_time_has_come(self):
        found = [self.lifted(hold, now) for hold, now in ((5.0, 4.9), (5.0, 5.0), (5.0, 5.1), (None, 9.0))]
        self.assertEqual([5.0, None, None, None], found)

# G5: L335 -> L337-L340 ../row-runner.py:L337-L338
class TakeOffsetsTests(unittest.TestCase):
    """take_offsets: a row takes the reviewer-band offsets at the front of the free ones."""

    def test_a_row_takes_its_offset_from_the_front(self):
        offsets = [10500, 10550, 10600]
        taken, offset = runner.take_offsets(offsets, rows(("p", "plain"))[0], 2)
        self.assertEqual(([10500], 10500, [10550, 10600]), (taken, offset, offsets))

# G5: L344 -> L346-L369 ../row-runner.py:L390-L396
class RecordLineTests(unittest.TestCase):
    """record_line: the row's last line in the record; none when the record can't be read as JSON lines."""

    def record(self, *lines):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        path = os.path.join(folder, "timing.jsonl")
        with open(path, "w") as f:
            f.write("\n".join(lines) + "\n")
        return path

    def test_a_record_that_isnt_json_lines_has_no_line(self):
        record = self.record('{"id": "a", "exit": 0}', "not json")
        try:
            found = runner.record_line(record, "a")
        except Exception as error:
            found = "raised %s" % type(error).__name__
        self.assertIsNone(found)
# G5: L363 -> L364-L369 ../row-runner.py:L390-L396
    def test_the_last_of_a_rows_lines_is_its_line(self):
        """A blank line and a line that isn't an object are passed over, not taken for an unreadable record."""
        record = self.record('{"id": "a", "exit": 1}', "", "[1]", '{"id": "b", "exit": 1}', '{"id": "a", "exit": 0}')
        try:
            found = runner.record_line(record, "a")
        except Exception as error:
            found = "raised %s" % type(error).__name__
        self.assertEqual({"id": "a", "exit": 0}, found)

# G5: L373 -> L375-L390 ../row-runner.py:L400-L405
class LastLineTests(unittest.TestCase):
    """last_line: a file's last non-empty line, stripped; "" for a file that is missing or has none."""

    def test_the_last_non_empty_line_or_nothing(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        found = []
        for text in ("first\n  last  \n\n \n", "\n\n", None):
            path = os.path.join(folder, "row.log")
            if text is None:
                os.remove(path)
            else:
                with open(path, "w") as f:
                    f.write(text)
            try:
                found.append(runner.last_line(path))
            except Exception as error:
                found.append("raised %s" % type(error).__name__)
        self.assertEqual(["last", "", ""], found)

# G5: L394 -> L396-L418 ../row-runner.py:L442-L446,L458-L462
class ProjectAndHeadTests(unittest.TestCase):
    """read_project and head_of: a project.json that can't be read, or a head git can't name, is a Refusal."""

    def refusal(self, call):
        try:
            call()
        except Exception as error:
            return "%s: %s" % (type(error).__name__, error)
        return "no refusal"

    def test_a_project_json_that_cant_be_read_is_refused(self):
        folder = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        os.makedirs(os.path.join(folder, ".process"))
        found = [self.refusal(lambda: runner.read_project(folder))]
        with open(os.path.join(folder, ".process", "project.json"), "w") as f:
            f.write("{")
        found.append(self.refusal(lambda: runner.read_project(folder)))
        self.assertEqual(["Refusal: row-runner: .process/project.json can't be read"] * 2, found)

    def test_a_folder_that_isnt_a_git_checkout_has_no_head(self):
        folder = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        with unittest.mock.patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": os.path.dirname(folder)}):
            found = self.refusal(lambda: runner.head_of(folder))
        self.assertEqual("Refusal: row-runner: git can't name the checkout's head", found)

# G5: L422 -> L424-L432 ../row-runner.py:L551-L554
class ReportTests(unittest.TestCase):
    """report: one line per row and the run wall line; 0 only when every row passed."""

    def test_one_row_that_didnt_pass_makes_the_exit_1(self):
        found = rows(("a", "plain"), ("b", "plain"))
        moment = runner.kit_script("row-timing.py")["current_time"]()
        codes = []
        for results in (("PASS", "PASS"), ("PASS", "FAIL")):
            with contextlib.redirect_stdout(io.StringIO()):
                codes.append(runner.report(found, {"a": {"result": results[0]}, "b": {"result": results[1]}},
                                           moment, moment, 0))
        self.assertEqual([0, 1], codes)

# G5: L436-L437 -> L439-L463 ../row-runner.py:L635-L641,L646-L655
class ArgumentTests(unittest.TestCase):
    """run_arguments and main: run's words are [--serial] [--whole] --record <file>; any other form, or any other
    action, is refused with the usage line and exit 2."""
# G5: L440 -> L441-L444
    def outcome(self, call, *args):
        """What call(*args) returns, or "<exception type>: <message>" for what it raises."""
        try:
            return call(*args)
        except Exception as error:
            return "%s: %s" % (type(error).__name__, error)

    def test_runs_words_in_each_of_their_forms(self):
        self.assertEqual([("r.jsonl", False, False), ("r.jsonl", True, False), ("r.jsonl", False, True),
                          ("r.jsonl", True, True)],
                         [self.outcome(runner.run_arguments, words + ["--record", "r.jsonl"])
                          for words in ([], ["--serial"], ["--whole"], ["--serial", "--whole"])])

    def test_every_other_form_of_runs_words_is_refused(self):
        for words in ([], ["--record"], ["--record", "r.jsonl", "x"], ["--whole", "--serial", "--record", "r.jsonl"],
                      ["--file", "r.jsonl"]):
            with self.subTest(words=words):
                self.assertEqual("Refusal: " + runner.USAGE, self.outcome(runner.run_arguments, words))
# G5: L459 -> L460-L463 ../row-runner.py:L635-L641,L646-L655
    def test_any_other_action_exits_2_with_the_usage_line(self):
        """The record's folder doesn't exist, so the words are refused before any row runs whatever main does."""
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = self.outcome(runner.main, ["walk", "--record", os.path.join(os.sep, "no-such-folder", "r.jsonl")])
        self.assertEqual((2, [runner.USAGE]), (code, err.getvalue().splitlines()))


class ProjectBindingTests(unittest.TestCase):
    def test_the_fixture_folder_comes_from_the_projects_variable(self):
        project = {"matrixFixture": {"runDirectoryVariable": "ROUND_PATH"}}
        with unittest.mock.patch.object(runner, "read_project", return_value=project):
            try:
                found = runner.fixture_run({"ROUND_PATH": "/round"})
            except runner.Refusal as error:
                found = str(error)
        self.assertEqual("/round", found)

# G5: L478 -> L480-L484 ../row-runner.py:L182-L187
class FixtureRunFolderTests(unittest.TestCase):
    """An empty run folder has the same meaning as an unset one."""

    def test_an_empty_fixture_run_folder_is_no_fixture(self):
        with unittest.mock.patch.object(runner, "read_project", return_value={}), \
                self.assertRaises(runner.Refusal) as refused:
            runner.fixture_run({"PROCESS_FIXTURE_RUN_DIRECTORY": ""})
        self.assertIn("PROCESS_FIXTURE_RUN_DIRECTORY isn't set", str(refused.exception))

# G5: L488 -> L490-L496 ../row-runner.py:L498
class LeaseRefusedTests(unittest.TestCase):
    """lease_refused: only a SQL row that doesn't split, whose chain exited 13 with no record line, hasn't run."""

    def test_only_an_unsplit_sql_rows_13_with_no_record_line_is_a_refused_lease(self):
        sql, heavy = rows(("s", "sql"), ("h", "heavy"))
        split = split_rows(("t", "split sql"))[0]
        self.assertEqual([True, False, False, False, False],
                         [runner.lease_refused(sql, 13, None), runner.lease_refused(heavy, 13, None),
                          runner.lease_refused(split, 13, None), runner.lease_refused(sql, 13, {"exit": 0}),
                          runner.lease_refused(sql, 16, None)])

# G5: L500 -> L502-L516 ../row-runner.py:L468-L474
class UnsplitTests(unittest.TestCase):
    """unsplit: --whole changes only the split rows; every other row keeps its command, environment and path."""

    def test_a_row_that_doesnt_split_is_left_as_it_is(self):
        checkout = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, checkout)
        os.makedirs(os.path.join(checkout, "run"))
        project = {"matrix": [{"id": "p", "command": ["true"]}, {"id": "s", "command": ["dotnet", "test"]}],
                   "codex": {"splitRows": {"s": {}}}}
        found = runner.read_rows(project)
        try:
            runner.unsplit(project, found, os.path.join(checkout, "run", "timing.jsonl"), checkout)
        except Exception as error:
            found = "raised %s" % type(error).__name__
        self.assertEqual([(["true"], {}, False), (["dotnet", "test", "--logger", "trx", "--results-directory",
                                                   ".row-manifests/run/s.whole"], {}, False)],
                         found if isinstance(found, str) else
                         [(row.command, row.environment, row.split) for row in found])

# G5: L520 -> L521-L526
def hook():
    """Load the hook named by the project's wrapper configuration."""
    path = os.path.join(KIT, PROJECT["heavyRuns"]["projectScript"])
    module = types.ModuleType("project_script")
    module.Failure = Exception
    with open(path, "rb") as f:
        exec(compile(f.read(), path, "exec"), vars(module))
    return module.heavy


class LaunchTests(unittest.TestCase):
    """launch: each path's exact command line and environment, in this checkout."""

    RECORD = "/private/run/timing.jsonl"
    REVIEWER = {"TEST_REVIEW_POOL": "codex", "TEST_SQL_POOL": "codex"}

    def row(self, kind):
        return runner.Row(0, {"id": "dotnet-test-api", "command": ["dotnet", "test", "api/Api.sln"],
                             "heavy": kind != "plain"}, kind == "sql", project=PROJECT)

    def test_the_sql_launch_line_is_one_the_heavy_hook_admits(self):
        row = self.row("sql")
        argv = runner.sql_launch(row, ROOT, runner.timing_words(row, ROOT, self.RECORD))
        self.assertEqual((os.path.join(ROOT, PROJECT["heavyRuns"]["wrapper"]), True), (argv[0], hook()(argv[1:])))

    def test_the_sql_launch_runs_its_row_through_the_on_fixture_step(self):
        row = self.row("sql")
        argv = runner.sql_launch(row, ROOT, runner.timing_words(row, ROOT, self.RECORD))
        self.assertEqual([os.path.join(ROOT, ".process", "scripts", "row-runner"), "on-fixture", "--",
                          os.path.join(ROOT, ".process", "scripts", "row-timing")], argv[5:9])

    def test_a_heavy_row_runs_in_the_wrapper_with_the_reviewers_pool_and_its_offset(self):
        row = self.row("heavy")
        argv = runner.heavy_launch(row, ROOT, runner.timing_words(row, ROOT, self.RECORD), 10550)
        self.assertEqual([os.path.join(ROOT, ".process", "scripts", "row-timing"), "run", "--record", self.RECORD,
                          "--output", "/private/run/dotnet-test-api.log", "--row", "dotnet-test-api", "--",
                          os.path.join(ROOT, PROJECT["heavyRuns"]["wrapper"]), "--pool", "codex", "--port-offset",
                          "10550", "dotnet", "test", "api/Api.sln"], argv)

    def test_a_plain_row_gets_its_offsets_ports_in_its_environment(self):
        offset_name = PROJECT["codex"].get("portOffsetVariable", "PROCESS_PORT_OFFSET")
        environment = runner.plain_environment({}, self.REVIEWER, 10550, self.row("plain").offset_variable)
        self.assertEqual(("10550", "13650", "13651"), (environment.get(offset_name),
                                                       environment.get("E2E_PORT"), environment.get("E2E_DEV_PORT")))

    def test_a_plain_row_gets_the_reviewers_pool_in_its_environment(self):
        environment = runner.plain_environment({}, self.REVIEWER, 10550, self.row("plain").offset_variable)
        self.assertEqual(self.REVIEWER, {name: environment.get(name) for name in self.REVIEWER})

    def test_a_plain_row_runs_from_its_cwd_in_the_checkout(self):
        row = runner.Row(0, {"id": "lint", "command": ["pnpm", "lint"], "cwd": "web"}, False)
        self.assertEqual(os.path.join(ROOT, "web"), runner.launch(row, ROOT, self.RECORD, 10550, self.REVIEWER)[1])

# G5: L573-L575 -> L576 L576-L582
# The start of every test-environment stand-in (#2640): the round fixture test-environment provisions, a run folder in
# the checkout whose clone is the checkout itself and whose private fixture/environment.json is empty, named in
# the fixture run variable so row-runner's on-fixture step runs the row here.
FIXTURE_PRELUDE = r'''import os as _os, tempfile as _tempfile
_run = _tempfile.mkdtemp(dir=_os.getcwd())
_os.symlink(_os.getcwd(), _os.path.join(_run, "clone"))
_os.mkdir(_os.path.join(_run, "fixture"), 0o700)
with open(_os.open(_os.path.join(_run, "fixture", "environment.json"), _os.O_WRONLY | _os.O_CREAT, 0o600), "w") as _f:
    _f.write("{}")
_os.environ["PROCESS_FIXTURE_RUN_DIRECTORY"] = _run
'''
STAND_IN = FIXTURE_PRELUDE + r'''import json, os, subprocess, sys, time
# test-environment's stand-in: train --task <id> <command>...; exit 13 (every pool held, nothing run), 31 (fixture
# provisioning failed, nothing run), 16 (the command failed), 32 (cleanup failed after the command), else 0.
args = sys.argv[1:]
span = os.environ.get("SPAN_LOG")
if span:
    open(span, "a").write("%s start %f\n" % (args[2], time.time()))
row, rest = args[2], args[3:]
mode = json.load(open("behaviors.json")).get(row, "")
if mode == "refuse-once" and not os.path.exists("refused-" + row):
    open("refused-" + row, "w").close()
    sys.exit(13)
if mode == "fail-31":
    print("test-environment: fixture provision failed: synthetic", file=sys.stderr)
    sys.exit(31)
if mode == "slow":
    time.sleep(1)
if mode == "band":
    os.environ["PROCESS_PORT_OFFSET"] = "1000"  # the first pool band's first candidate
code = subprocess.call(rest)
if mode == "slow":
    time.sleep(1)
if mode == "cleanup-32":
    print("test-environment: cleanup failed: synthetic", file=sys.stderr)
    sys.exit(32)
if span:
    open(span, "a").write("%s end %f\n" % (row, time.time()))
sys.exit(0 if code == 0 else 16)
'''
WRAPPER = '#!/usr/bin/env bash\n# Drop --pool and --port-offset, then run the command.\nif [ "$1" = --pool ]; then shift 4; fi\nexec "$@"\n'


def ran(row, code=0, text=""):
    """A row command that counts its runs in ran-<row>, prints `text` and exits `code`."""
    return [sys.executable, "-c", "import sys; open('ran-%s', 'a').write('x'); print(%r); sys.exit(%d)" % (row, text, code)]


class Checkout(unittest.TestCase):
    """A temporary git checkout with the given matrix, stand-ins for the heavy wrapper and test-environment, and the
    real row-timing; run() runs there with its stdout captured."""
# G5: L644-L645 -> L646-L647
    def make(self, matrix, sql=(), behaviors=None, wrapper=WRAPPER, environment=STAND_IN, extra=None, copies=(),
             split=None):
        """`extra` adds keys to project.json; `copies` names kit files (paths under .process) copied in as they are."""
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        for folder in (".process/scripts", ".process/project", "tools", "settings", "run"):
            os.makedirs(os.path.join(self.root, folder))
        project = {"matrix": matrix, "matrixFixture": {"rows": list(sql), "projectScript": "project/x.py"},
                   "codex": {"heavyRows": 2, "splitRows": split or {}},
                   "heavyRuns": {"slots": 3, "wrapper": "tools/row-wrapper"}}
        project.update(extra or {})
        files = {".process/project.json": json.dumps(project), "behaviors.json": json.dumps(behaviors or {}),
                 ".process/project/test-environment": "#!%s\n%s" % (sys.executable, environment),
                 "tools/row-wrapper": wrapper}
        for name, text in files.items():
            with open(os.path.join(self.root, name), "w") as f:
                f.write(text)
        for name in (".process/project/test-environment", "tools/row-wrapper"):
            os.chmod(os.path.join(self.root, name), 0o755)
        # a run with split rows also runs suite-split, which loads row-runner and heavy-lock beside it; a SQL row runs
        # through row-runner's on-fixture step, which loads qa-matrix beside it
        splitting = ("scripts/row-runner.py", "scripts/suite-split", "scripts/suite-split.py", "scripts/heavy-lock",
                     "scripts/heavy-lock.py") if split else ()
        for name in ("scripts/row-timing", "scripts/row-timing.py", "scripts/row-runner", "scripts/row-runner.py",
                     "scripts/qa-matrix.py") + tuple(copies) + splitting:
            shutil.copy2(os.path.join(KIT, name), os.path.join(self.root, ".process", name))
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "init", "-q"], cwd=self.root)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q",
                        "--allow-empty", "-m", "head"], cwd=self.root)
        self.record = os.path.join(self.root, "run", "timing.jsonl")

    def run_all(self, serial=False, whole=False):
        previous = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = runner.run(self.record, serial, {"DIRECTOR_SETTINGS_DIR": os.path.join(self.root, "settings")},
                              whole=whole)
        with open(os.path.join(self.root, "run", "results.json")) as f:
            self.results = {entry["id"]: entry for entry in json.load(f)}
        return code, out.getvalue().splitlines()

    def runs_of(self, row):
        path = os.path.join(self.root, "ran-" + row)
        if not os.path.exists(path):
            return 0
        with open(path) as f:
            return len(f.read())

    def lines_of(self, row):
        with open(self.record) as f:
            return [line for line in map(json.loads, f.read().splitlines()) if line["id"] == row]


class ProjectLaunchBindingTests(Checkout):
    def test_tracked_changes_at_the_recorded_commit_block_local_work(self):
        self.make([{"id": "local", "command": ran("local")}])
        self.assertFalse(runner.at_head(self.root, runner.head_of(self.root), git=os.path.join(self.root, "missing-git")))
        project = os.path.join(self.root, ".process/project.json")
        subprocess.run(["git", "add", ".process/project.json"], cwd=self.root, check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                        "commit", "-qm", "track matrix"], cwd=self.root, check=True)
        with open(project, "a") as target:
            target.write("\n")
        self.assertEqual((1, 0), (self.run_all()[0], self.runs_of("local")))
        self.assertEqual("BLOCKED", self.results["local"]["result"])

    def test_sql_rows_receive_the_recorded_head(self):
        self.make([{"id": "sql", "command": [sys.executable, "-c", "import os; print(os.getenv('PROCESS_MATRIX_HEAD'))"],
                    "heavy": True}], sql=["sql"])
        self.assertEqual(0, self.run_all()[0])
        self.assertEqual(self.results["sql"]["head"], self.results["sql"]["summary"])

    def test_a_moved_checkout_blocks_even_successful_local_evidence(self):
        self.make([{"id": "earlier", "command": ran("earlier")},
                   {"id": "change", "command": ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                                               "commit", "-q", "--allow-empty", "-m", "next checkout"]},
                   {"id": "later", "command": ran("later")}])
        self.assertEqual(1, self.run_all(serial=True)[0])
        self.assertEqual(("BLOCKED", 0, 1), (self.results["earlier"]["result"], self.results["earlier"]["exit"],
                                             self.runs_of("earlier")))
        self.assertEqual(("BLOCKED", 0), (self.results["change"]["result"], self.results["change"]["exit"]))
        self.assertEqual(("BLOCKED", None, 0), (self.results["later"]["result"], self.results["later"]["exit"],
                                                self.runs_of("later")))

    def run_command(self, row):
        result = subprocess.run([os.path.join(self.root, ".process/scripts/row-runner"), "run", "--record", self.record],
                                cwd=self.root, env=dict(os.environ, DIRECTOR_SETTINGS_DIR=os.path.join(self.root, "settings")),
                                capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        with open(os.path.join(self.root, "run", row + ".log")) as source:
            return source.read().splitlines()

    def test_the_wrapper_comes_from_the_project(self):
        wrapper = "#!/usr/bin/env bash\nprintf '%s\\n' \"$0\"\nshift 4\nexec \"$@\"\n"
        self.make([{"id": "unit", "command": ran("unit"), "heavy": True}], wrapper=wrapper,
                  extra={"heavyRuns": {"slots": 3, "wrapper": "tools/count-slot"}}, copies=("scripts/heavy-lock.py",))
        selected = os.path.join(self.root, "tools/count-slot")
        os.rename(os.path.join(self.root, "tools/row-wrapper"), selected)
        self.assertIn(selected, self.run_command("unit"))
        self.assertEqual(1, self.runs_of("unit"))

    def test_the_plain_row_sets_the_projects_offset_variable(self):
        command = [sys.executable, "-c", "import os; print(os.environ.get('ROW_OFFSET'))"]
        self.make([{"id": "check", "command": command}], extra={"codex": {"portOffsetVariable": "ROW_OFFSET"}},
                  copies=("scripts/heavy-lock.py",))
        self.assertEqual(["10500"], self.run_command("check"))
        with open(os.path.join(self.root, "run", "results.json")) as results:
            self.assertEqual([("check", "plain")], [(row["id"], row["path"]) for row in json.load(results)])


class PullRequestNumberTests(unittest.TestCase):
    def test_only_a_positive_integer_from_a_matching_pr_identifies_check_evidence(self):
        for number in (True, 0, -1, 1.25, "17", None):
            with self.subTest(number=number), unittest.mock.patch.object(subprocess, "check_output",
                    return_value=json.dumps({"number": number, "headRefOid": "head"})):
                self.assertIsNone(runner.pull_request_number(".", "head"))

    def test_a_failed_or_invalid_pr_lookup_supplies_no_number(self):
        replies = [OSError(), subprocess.CalledProcessError(1, "gh"), b"{", b"null", b"{}"]
        with unittest.mock.patch.object(subprocess, "check_output", side_effect=replies):
            for reply in replies:
                with self.subTest(reply=reply):
                    self.assertIsNone(runner.pull_request_number(".", "head"))


class PullRequestRowTests(Checkout):
    def prepare(self, heads):
        command = [sys.executable, "-c", "import sys; print(sys.argv[1])", "check-<pr number>"]
        self.make([{"id": "pr", "command": command}, {"id": "other", "command": ["true"]}])
        head = runner.head_of(self.root)
        responses = [{"number": 17, "headRefOid": head if match else "a" * 40} for match in heads]
        with open(os.path.join(self.root, "responses.json"), "w") as f:
            json.dump(responses, f)
        gh = os.path.join(self.root, "gh")
        with open(gh, "w") as f:
            f.write("#!" + sys.executable + "\n" + """import json, sys
if sys.argv[1:] != ["pr", "view", "--json", "number,headRefOid"]:
    sys.exit(2)
with open("responses.json") as source:
    responses = json.load(source)
print(json.dumps(responses.pop(0)))
with open("responses.json", "w") as target:
    json.dump(responses, target)
""")
        os.chmod(gh, 0o755)
        with unittest.mock.patch.dict(os.environ, {"PATH": self.root + os.pathsep + os.environ["PATH"]}):
            return self.run_all()[0]

    def test_a_placeholder_row_records_and_executes_the_pushed_heads_pr_number(self):
        self.assertEqual(0, self.prepare([True, True]))
        row = self.results["pr"]
        self.assertEqual(("check-17", "check-17", "PASS"), (row["command"][-1], row["summary"], row["result"]))

    def test_another_heads_pr_blocks_only_the_placeholder_row_before_launch(self):
        self.assertEqual(1, self.prepare([False]))
        row = self.results["pr"]
        self.assertEqual(("PASS", "BLOCKED", None), (self.results["other"]["result"], row["result"], row["exit"]))

    def test_a_pr_that_moves_during_the_run_cannot_supply_passing_check_evidence(self):
        self.assertEqual(1, self.prepare([True, False]))
        row = self.results["pr"]
        self.assertEqual(("PASS", "BLOCKED", 0), (self.results["other"]["result"], row["result"], row["exit"]))


class ChainTests(Checkout):
    """The real wrapper chain: one run and one record line per row; the row's own exit and summary apart from the
    outer exit; a failure of the test environment's own is BLOCKED evidence, before or after the row."""

    def test_a_refused_lease_is_retried_and_the_row_runs_once(self):
        self.make([{"id": "plain", "command": ran("plain")}, {"id": "sql", "command": ran("sql"), "heavy": True}],
                  sql=["sql"], behaviors={"sql": "refuse-once"})
        code, _ = self.run_all()
        self.assertEqual((0, 1, 1, 1, "PASS"), (code, self.runs_of("sql"), len(self.lines_of("sql")),
                                                self.runs_of("plain"), self.results["sql"]["result"]))

    def test_the_rows_own_exit_and_summary_stay_apart_from_the_outer_exit(self):
        self.make([{"id": "sql", "command": ran("sql", 7, "7 failed"), "heavy": True}], sql=["sql"])
        code, _ = self.run_all()
        found = self.results["sql"]
        self.assertEqual((1, 7, 16, "7 failed", "FAIL"),
                         (code, found["exit"], found["outerExit"], found["summary"], found["result"]))

    def test_a_provisioning_failure_is_blocked_with_no_record_line_and_the_others_still_run(self):
        self.make([{"id": "sql", "command": ran("sql"), "heavy": True}, {"id": "plain", "command": ran("plain")}],
                  sql=["sql"], behaviors={"sql": "fail-31"})
        self.run_all()
        found = self.results["sql"]
        self.assertEqual(("BLOCKED", 31, "test-environment: fixture provision failed: synthetic", 0, [], 1),
                         (found["result"], found["outerExit"], found["outerLine"], self.runs_of("sql"),
                          self.lines_of("sql"), self.runs_of("plain")))

    def test_a_cleanup_failure_after_the_row_is_blocked_not_pass(self):
        self.make([{"id": "sql", "command": ran("sql"), "heavy": True}], sql=["sql"], behaviors={"sql": "cleanup-32"})
        self.run_all()
        found = self.results["sql"]
        self.assertEqual(("BLOCKED", 32, 0, 1), (found["result"], found["outerExit"], found["exit"],
                                                 len(self.lines_of("sql"))))

    def test_a_log_left_by_an_earlier_pass_is_removed_before_the_row_starts(self):
        self.make([{"id": "sql", "command": ran("sql"), "heavy": True}], sql=["sql"], behaviors={"sql": "fail-31"})
        with open(os.path.join(self.root, "run", "sql.log"), "w") as f:
            f.write("stale summary\n")
        self.run_all()
        self.assertEqual("", self.results["sql"]["summary"])


class RecordTests(Checkout):
    """The record must be a .jsonl file; anything else is refused before any row runs."""

    def test_a_record_in_a_missing_folder_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            record = os.path.join(directory, "missing", "timing.jsonl")
            message = r"^row-runner: the record must be a \.jsonl file in a folder that exists$"
            with self.assertRaisesRegex(runner.Refusal, message):
                runner.record_file(record)

    def test_a_record_that_isnt_a_jsonl_file_is_refused_before_any_row_runs(self):
        self.make([{"id": "plain", "command": ran("plain")}])
        self.record = os.path.join(self.root, "run", "timing.json")
        with self.assertRaises(runner.Refusal):
            self.run_all()
        self.assertEqual(0, self.runs_of("plain"))

# G5: L869 -> L870
ONE_POOL = FIXTURE_PRELUDE + r'''import os, subprocess, sys, time
# test-environment's stand-in with one pool: train --task <id> <command>...; the pool is an O_EXCL lock file, so a
# second lease at once exits 13 with nothing run; each lease and refusal is written to events.log.
args = sys.argv[1:]
row, rest = args[2], args[3:]
try:
    fd = os.open("pool.lock", os.O_WRONLY | os.O_CREAT | os.O_EXCL)
except FileExistsError:
    with open("events.log", "a") as f:
        f.write("%f %s refused\n" % (time.time(), row))
    sys.exit(13)
with open("events.log", "a") as f:
    f.write("%f %s leased\n" % (time.time(), row))
code = subprocess.call(rest)
os.close(fd)
os.unlink("pool.lock")
sys.exit(0 if code == 0 else 16)
'''
# The stand-in's outer admission of s1's chain takes a second, as a slow heavy-lock admission does.
SLOW_ADMISSION = '#!/usr/bin/env bash\nif [ "$2" = train ] && [ "$4" = s1 ]; then sleep 1; fi\nexec "$@"\n'


class AdmissionOrderTests(Checkout):
    """SQL rows contending for one free pool lease it in matrix order, however long each one's admission takes: a later
    SQL row doesn't start while an earlier one is still waiting for its admission or its lease."""

    def test_a_later_sql_row_waits_while_an_earlier_one_waits_for_its_lease(self):
        hold = [sys.executable, "-c", "import time; time.sleep(1)"]
        self.make([{"id": "s1", "command": hold, "heavy": True}, {"id": "s2", "command": hold, "heavy": True}],
                  sql=["s1", "s2"], wrapper=SLOW_ADMISSION, environment=ONE_POOL)
        self.run_all()
        with open(os.path.join(self.root, "events.log")) as f:
            events = sorted((float(at), row, kind) for at, row, kind in (line.split() for line in f.read().splitlines()))
        self.assertEqual(["s1", "s2"], [row for _, row, kind in events if kind == "leased"])


LEASING = FIXTURE_PRELUDE + r'''import json, os, runpy, subprocess, sys, time
# test-environment's stand-in that leases through the real test_environment.py and sql-lease.py copied into this
# checkout (synthetic pools, lease folders in it, no server): train --task <id> <command>...; after its lease it makes
# its own fixture folder, fixtures/<row>-<pool>-<pid> with a manifest.json, and gives the command every variable
# variables.json names (the suite's, #2617) set to that manifest; it runs the command, then writes the row, the pool it
# held and the command's start and end to pools.log and the row, pool and fixture to fixtures.log, and releases the pool.
args = sys.argv[1:]
row, rest = args[2], args[3:]
kit = runpy.run_path(os.path.join(os.getcwd(), ".process", "project", "test_environment.py"))
environ = dict(os.environ, DIRECTOR_SETTINGS_DIR=os.path.join(os.getcwd(), "settings"))
try:
    pools, settings, _ = kit["configure"](environ, args[0])
    pool, held, _ = kit["lease"](pools, settings, environ, row)
except kit["Stop"] as stop:
    sys.exit(stop.code)
fixture = os.path.join(os.getcwd(), "fixtures", "%s-%s-%d" % (row, pool, os.getpid()))
os.makedirs(fixture)
manifest = os.path.join(fixture, "manifest.json")
with open(manifest, "w") as f:
    json.dump({"row": row, "pool": pool}, f)
names = json.load(open("variables.json")) if os.path.exists("variables.json") else []
child = dict(os.environ, **{name: manifest for name in names})
start = time.time()
code = subprocess.call(rest, env=child)
with open("pools.log", "a") as f:
    f.write("%s %s %f %f\n" % (row, pool, start, time.time()))
with open("fixtures.log", "a") as f:
    f.write("%s %s %s\n" % (row, pool, fixture))
kit["sql_lease"].release_all(held, True)
sys.exit(0 if code == 0 else 16)
'''


class Leasing(Checkout):
    """A checkout whose test-environment is the LEASING stand-in, with run_sql_lease.py's synthetic pools: five task
    pools and the reviewer's, lease folders in the checkout."""

    def make_leasing(self, matrix, sql):
        pools = {"variable": "SYNTHETIC_POOL", "namePattern": "^[a-z0-9][a-z0-9-]{0,31}$",
                 "containerPattern": "x-<pool>-<kind>", "sessions": [], "pools": ["p1", "p2", "p3", "p4", "p5", "rv"],
                 "poolCount": 5, "reviewerPool": "rv"}
        self.make(matrix, sql=sql, environment=LEASING, copies=("project/test_environment.py", "scripts/sql-lease.py"))
        path = os.path.join(self.root, ".process", "project.json")
        with open(path) as f:
            project = json.load(f)
        project["sqlPools"] = dict(pools, leaseDir=os.path.join(self.root, "leases"))
        with open(path, "w") as f:
            json.dump(project, f)


class PoolLeaseTests(Leasing):
    """Each SQL row runs on its own pool, leased through the real sql-lease.py functions in a temporary kit."""

    def run_leasing(self):
        hold = [sys.executable, "-c", "import time; time.sleep(1)"]
        self.make_leasing([{"id": "s1", "command": hold, "heavy": True}, {"id": "s2", "command": hold, "heavy": True}],
                          ["s1", "s2"])
        self.run_all()

    def test_two_sql_rows_at_once_lease_different_pools(self):
        self.run_leasing()
        with open(os.path.join(self.root, "pools.log")) as f:
            spans = [(pool, float(start), float(end)) for _, pool, start, end in map(str.split, f.read().splitlines())]
        (pool1, start1, end1), (pool2, start2, end2) = spans
        self.assertEqual((True, True), (start1 < end2 and start2 < end1, pool1 != pool2))

    def test_every_pool_is_free_after_the_run(self):
        """Regression: test-environment already releases its lease when the row ends."""
        self.run_leasing()
        found = subprocess.run([sys.executable, "-I", "-B", os.path.join(self.root, ".process", "scripts", "sql-lease.py"),
                                "free"], env=dict(os.environ, DIRECTOR_SETTINGS_DIR=os.path.join(self.root, "settings")),
                               cwd=self.root, stdout=subprocess.PIPE, universal_newlines=True)
        self.assertEqual((0, "free: 5 of 5 pools"), (found.returncode, found.stdout.strip()))


OFFSET_WRAPPER = ('#!/usr/bin/env bash\n# --port-offset sets the offset variable\n'
                  'if [ "$1" = --pool ]; then export PROCESS_PORT_OFFSET="$4"; shift 4; fi\nexec "$@"\n')

# G5: L967 -> L968-L983
def offset_span(row):
    """Keep each of the four rows active until every row has recorded its start."""
    program = """
import os, sys, time
from pathlib import Path

row = sys.argv[1]
start = time.time()
deadline = time.monotonic() + 60
Path(row + ".started").touch()
while len(list(Path(".").glob("*.started"))) < 4:
    if time.monotonic() > deadline:
        sys.exit("four offset probes never started together")
    time.sleep(0.02)
with open("offsets.log", "a") as log:
    print(row, os.environ.get("PROCESS_PORT_OFFSET"), start, time.time(), file=log)
"""
    return [sys.executable, "-c", program, row]


class OffsetTests(Checkout):
    """Inside the two-heavy-row cap, a SQL row, another heavy row and the plain rows running beside them hold pairwise
    distinct offsets and disjoint port profiles (test_environment.py's PORTS), read from what each child recorded."""

    def test_rows_running_at_once_record_distinct_offsets_and_disjoint_ports(self):
        self.make([{"id": "sql", "command": offset_span("sql"), "heavy": True},
                   {"id": "heavy", "command": offset_span("heavy"), "heavy": True},
                   {"id": "p1", "command": offset_span("p1")}, {"id": "p2", "command": offset_span("p2")}],
                  sql=["sql"], behaviors={"sql": "band"}, wrapper=OFFSET_WRAPPER)
        self.run_all()
        bases = [base for base, _ in runpy.run_path(os.path.join(KIT, "project", "test_environment.py"))["PORTS"]]
        ports = lambda offset: {base + int(offset) for base in bases} if offset.isdigit() else set()
        with open(os.path.join(self.root, "offsets.log")) as f:
            spans = [(row, offset, float(start), float(end)) for row, offset, start, end in
                     map(str.split, f.read().splitlines())]
        together = [(a, b) for index, a in enumerate(spans) for b in spans[index + 1:] if a[2] < b[3] and b[2] < a[3]]
        clashes = [(a[0], b[0]) for a, b in together
                   if a[1] == b[1] or not a[1].isdigit() or not b[1].isdigit() or ports(a[1]) & ports(b[1])]
        self.assertEqual((6, []), (len(together), clashes))


class RunWallTests(Checkout):
    """run wall spans the run's own start and end, fixture setup and cleanup included; --serial measures the same."""

    def test_run_wall_covers_provisioning_and_cleanup(self):
        self.make([{"id": "sql", "command": ran("sql"), "heavy": True}], sql=["sql"], behaviors={"sql": "slow"})
        _, lines = self.run_all()
        with open(os.path.join(self.root, "run", "run.json")) as f:
            wall = json.load(f)["wallSeconds"]
        line = self.lines_of("sql")[0]
        self.assertEqual((True, True), (wall >= line["wallSeconds"] + 2, lines[-1].startswith("run wall: %d s (" % wall)))

    def test_serial_runs_one_row_at_a_time(self):
        hold = [sys.executable, "-c", "import time; time.sleep(1.2)"]
        self.make([{"id": "a", "command": hold}, {"id": "b", "command": hold, "heavy": True}])
        self.run_all(serial=True)
        first, second = self.lines_of("a")[0], self.lines_of("b")[0]
        self.assertLessEqual(first["end"], second["start"])


def spanned(row):
    """A row command that writes its start and end to SPAN_LOG and holds for a moment between them."""
    return [sys.executable, "-c", "import os, time; log = os.environ['SPAN_LOG']; open(log, 'a').write('%s start %%f\\n' %% "
            "time.time()); time.sleep(0.8); open(log, 'a').write('%s end %%f\\n' %% time.time())" % (row, row)]


class LockTests(Checkout):
    """Two row-runner instances and a development run against the real heavy-lock.py, slots 3: never more than 2
    development holders at once machine-wide, a SQL row's slot covering its setup and cleanup, the QA reservation
    never taken, every row run once."""

    def test_two_runners_and_a_development_run_never_hold_more_than_two_slots(self):
        kit = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, kit)
        os.makedirs(os.path.join(kit, ".process", "scripts"))
        for name in ("heavy-lock", "heavy-lock.py"):
            shutil.copy2(os.path.join(KIT, "scripts", name), os.path.join(kit, ".process", "scripts", name))
        with open(os.path.join(kit, ".process", "project.json"), "w") as f:
            json.dump({"heavyRuns": {"slots": 3, "lockDir": os.path.join(kit, "locks"), "waitSeconds": 120}}, f)
        lock = os.path.join(kit, ".process", "scripts", "heavy-lock")
        wrapper = ('#!/usr/bin/env bash\n# One heavy-lock slot, kept by an inner call\n'
                   'if [ "$1" = --pool ]; then shift 4; fi\nif [ -n "$FAKE_HELD" ]; then exec "$@"; fi\n'
                   'export FAKE_HELD=1\nexec %s "$@"\n' % lock)
        span = os.path.join(kit, "spans.log")
        environment = dict(os.environ, SPAN_LOG=span, DIRECTOR_SETTINGS_DIR=os.path.join(kit, "settings"))
        environment.pop("FAKE_HELD", None)
        os.makedirs(environment["DIRECTOR_SETTINGS_DIR"])
        runs = []
        for side in ("x", "y"):
            matrix = [{"id": side + "-sql", "command": spanned(side + "-row"), "heavy": True},
                      {"id": side + "-h1", "command": spanned(side + "-h1"), "heavy": True},
                      {"id": side + "-h2", "command": spanned(side + "-h2"), "heavy": True}]
            self.make(matrix, sql=[side + "-sql"], behaviors={side + "-sql": "slow"}, wrapper=wrapper)
            runs.append((self.root, subprocess.Popen([sys.executable, "-I", "-B", script, "run", "--record",
                                                      self.record], cwd=self.root, env=environment)))
        development = subprocess.Popen([lock] + spanned("dev"), env=environment)
        codes = [process.wait() for _, process in runs] + [development.wait()]
        with open(span) as f:
            events = sorted((float(at), kind == "start", name) for name, kind, at in
                            (text.split() for text in f.read().splitlines()))
        held, most, sql_life = 0, 0, {}
        for at, starting, name in events:
            if name.endswith("-row"):
                continue  # the SQL row's own command runs inside its test-environment span, on the same slot
            held += 1 if starting else -1
            most = max(most, held)
        for at, starting, name in events:
            sql_life.setdefault(name, []).append(at)
        inside = all(sql_life[side + "-sql"][0] < sql_life[side + "-row"][0] and sql_life[side + "-row"][1] < sql_life[side + "-sql"][1]
                     for side in ("x", "y"))
        reviewer = os.path.join(kit, "locks", "reviewer-1")
        untaken = not os.path.exists(reviewer) or os.path.getsize(reviewer) == 0
        self.assertEqual(([0, 0, 0], 2, True, True), (codes, most, inside, untaken))


def split_rows(*specs):
    """Rows as rows() gives them, a kind written "split <kind>" a split row of that kind (#2105)."""
    found = rows(*[(row, kind.replace("split ", "")) for row, kind in specs])
    for row, (_, kind) in zip(found, specs):
        row.split = kind.startswith("split ")
    return found


class SplitOrderTests(unittest.TestCase):
    """A split row takes all heavy capacity and, when it isn't a SQL row, that many offsets; a later heavy row never
    takes a slot a waiting split row needs; plain rows still start beside it (#2105 criterion 5)."""

    def test_a_split_row_and_another_heavy_row_never_run_at_once_and_a_plain_row_starts_beside_them(self):
        sim = Simulation({"h": 2.0})
        sim.run(split_rows(("h", "heavy"), ("s", "split heavy"), ("p", "plain")))
        self.assertEqual((1, 0.0), (sim.most_at_once({"h", "s"}), sim.ran("p")[0]["start"]))

    def test_a_later_heavy_row_waits_behind_a_waiting_split_row(self):
        sim = Simulation({"h1": 2.0, "s": 2.0})
        sim.run(split_rows(("h1", "heavy"), ("s", "split heavy"), ("h2", "heavy")))
        self.assertLessEqual(sim.ran("s")[0]["end"], sim.ran("h2")[0]["start"])

    def test_a_plain_split_row_takes_as_many_distinct_offsets_as_the_cap(self):
        sim = Simulation({})
        sim.run(split_rows(("s", "split heavy")))
        offset = sim.ran("s")[0]["offset"]
        self.assertEqual((tuple, 2, 2), (type(offset), len(offset), len(set(offset))))

    def test_a_sql_split_row_takes_no_offset(self):
        sim = Simulation({})
        sim.run(split_rows(("s", "split sql")))
        self.assertEqual((), sim.ran("s")[0]["offset"])


class SplitLaunchTests(unittest.TestCase):
    """A split row runs suite-split from the checkout, with its offsets when it isn't a SQL row; a row that doesn't
    split keeps its #2104 path (regression)."""

    def row(self, sql, split):
        return runner.Row(0, {"id": "s", "command": ["x"], "heavy": True}, sql, split,
                          {"heavyRuns": {"wrapper": "tools/row-wrapper"}})

    def timing(self):
        return ["/c/.process/scripts/row-timing", "run", "--record", "/r/t.jsonl", "--output", "/r/s.log", "--row",
                "s", "--"]

    def test_a_split_row_runs_suite_split_with_its_offsets(self):
        argv, cwd, _ = runner.launch(self.row(False, True), "/c", "/r/t.jsonl", (10500, 10550), {})
        self.assertEqual((self.timing() + ["/c/.process/scripts/suite-split", "run", "--row", "s", "--record",
                                           "/r/t.jsonl", "--offsets", "10500,10550"], "/c"), (argv, cwd))

    def test_a_sql_split_row_passes_no_offsets(self):
        row = self.row(True, True)
        argv = runner.split_launch(row, "/c", "/r/t.jsonl", self.timing(), ())
        self.assertEqual(self.timing() + ["/c/.process/scripts/suite-split", "run", "--row", "s", "--record",
                                          "/r/t.jsonl"], argv)

    def test_a_heavy_row_that_doesnt_split_keeps_its_path(self):
        argv, _, _ = runner.launch(self.row(False, False), "/c", "/r/t.jsonl", 10500, {})
        self.assertEqual(self.timing() + ["/c/tools/row-wrapper", "--pool", "codex", "--port-offset",
                                          "10500", "x"], argv)


class SplitResultTests(unittest.TestCase):
    """result_for: a split row whose summary reports a blocked worker and no failed one, or a blocked build, is
    BLOCKED; a failed worker is FAIL; a row that doesn't split never reads suite-split's line."""

    def test_the_split_summary_decides_blocked_or_fail(self):
        split = runner.Row(0, {"id": "s", "command": ["x"], "heavy": True}, False, True)
        plain = runner.Row(0, {"id": "s", "command": ["x"], "heavy": True}, False, False)
        blocked = "suite-split: 2 workers, 1 passed, 0 failed, 1 blocked"
        self.assertEqual(["BLOCKED", "FAIL", "FAIL", "BLOCKED"], [
            runner.failed_result(split, 1, blocked),
            runner.failed_result(split, 1, "suite-split: 2 workers, 0 passed, 1 failed, 1 blocked"),
            runner.failed_result(plain, 1, blocked),
            runner.failed_result(split, 1, "suite-split: build BLOCKED (exit 2), no worker run")])
# G5: L1159 -> L1160-L1164 ../row-runner.py:L421,L427-L429,L434-L437
    def test_no_other_summary_line_blocks_a_split_row(self):
        """No blocked worker, a build that failed rather than blocked, or suite-split's line inside another: FAIL."""
        split = runner.Row(0, {"id": "s", "command": ["x"], "heavy": True}, False, True)
        self.assertEqual(["FAIL", "FAIL", "FAIL"], [runner.failed_result(split, 1, summary) for summary in (
            "suite-split: 2 workers, 2 passed, 0 failed, 0 blocked",
            "suite-split: build FAILED (exit 1), no worker run",
            "row s: suite-split: 2 workers, 1 passed, 0 failed, 1 blocked")])


SPLIT_ENTRY = {"build": ran("build"), "runner": ran("worker"), "shard": "a", "together": "b",
               "servers": {"shard": {}, "together": {}}, "manifest": "SPLIT_MANIFEST"}


class SplitChainTests(Checkout):
    """A split row runs through suite-split and keeps one results.json entry, one record line and suite-split's
    summary; --whole runs split rows unsplit with only their manifests added (#2105 criteria 1 and 5)."""

    def test_a_split_build_from_a_moved_checkout_starts_no_workers(self):
        build = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q",
                 "--allow-empty", "-m", "next checkout"]
        self.make([{"id": "split", "command": ran("split"), "heavy": True}],
                  sql=["split"], split={"split": dict(SPLIT_ENTRY, build=build)})
        self.assertEqual(1, self.run_all()[0])
        with open(os.path.join(self.root, "run", "split.workers.json")) as source:
            report = json.load(source)
        self.assertEqual(("BLOCKED", 0, []), (report["build"]["result"], report["build"]["exit"], report["workers"]))

    def test_a_split_row_keeps_one_entry_one_record_line_and_its_summary(self):
        self.make([{"id": "plain", "command": ran("plain")}, {"id": "split", "command": ran("split"), "heavy": True}],
                  split={"split": SPLIT_ENTRY})
        with unittest.mock.patch.dict(os.environ, {"DIRECTOR_SETTINGS_DIR": os.path.join(self.root, "settings")}):
            code, _ = self.run_all()
        found = self.results["split"]
        self.assertEqual((0, ["plain", "split"], "split", "PASS", "suite-split: 2 workers, 2 passed, 0 failed, 0 blocked",
                          1, 1, 3, 0), (code, sorted(self.results), found["path"], found["result"], found["summary"],
                                        len(self.lines_of("split")), self.runs_of("build"), self.runs_of("worker"),
                                        self.runs_of("split")))

    def test_whole_runs_split_rows_unsplit_with_only_their_manifests(self):
        writer = [sys.executable, "-c", "import os; open('whole-manifest', 'w').write(os.environ['SPLIT_MANIFEST'])"]
        self.make([{"id": "dn", "command": ran("dn"), "heavy": True}, {"id": "e", "command": writer, "heavy": True}],
                  split={"dn": {}, "e": SPLIT_ENTRY})
        code, _ = self.run_all(whole=True)
        with open(os.path.join(self.root, "whole-manifest")) as f:
            manifest = f.read()
        self.assertEqual((0, ran("dn") + ["--logger", "trx", "--results-directory", ".row-manifests/run/dn.whole"],
                          os.path.join(self.root, ".row-manifests", "run", "e.whole.json"), 1, 0, "heavy"),
                         (code, self.results["dn"]["command"], manifest, self.runs_of("dn"), self.runs_of("worker"),
                          self.results["e"]["path"]))




class OnFixtureStepTests(unittest.TestCase):
    def test_the_fixture_step_passes_its_authenticated_slot_to_the_timing_process(self):
        with tempfile.TemporaryFile() as slot:
            command = [sys.executable, "-c", "import os,sys; os.fstat(int(sys.argv[1]))", str(slot.fileno())]
            descriptor_provider = unittest.mock.Mock(return_value=(slot.fileno(),))
            native_script = runner.kit_script

            def load(name):
                if name == "row-timing.py":
                    return {"slot_descriptors": descriptor_provider}
                return native_script(name)

            with unittest.mock.patch.object(runner, "kit_script", side_effect=load):
                code, lines = self.main(["on-fixture", "--"] + command)
            self.assertEqual((0, []), (code, lines))
            descriptor_provider.assert_called_once_with()

    """row-runner on-fixture (#2640): the command runs where qa-matrix's on_fixture puts a fixture row, with the
    fixture's variables, and exits with its exit code; with no fixture it runs nothing."""
# G5: L1244 -> L1245
    def setUp(self):
        self.run_folder = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.run_folder)
        os.makedirs(os.path.join(self.run_folder, "clone", ".process"))
        os.mkdir(os.path.join(self.run_folder, "fixture"), 0o700)
        descriptor = os.open(os.path.join(self.run_folder, "fixture", "environment.json"), os.O_WRONLY | os.O_CREAT, 0o600)
        with os.fdopen(descriptor, "w") as f:
            json.dump({"FIXTURE_VALUE": "from-the-fixture"}, f)
        self.seen = os.path.join(self.run_folder, "seen.json")
        snapshot = unittest.mock.patch.dict(os.environ, {"FIXTURE_VALUE": "from-the-fixture"})
        snapshot.start()
        self.addCleanup(snapshot.stop)
        previous = os.getcwd()
        os.chdir(os.path.join(ROOT, ".process"))  # a folder of this checkout: the step's relative folder is .process
        self.addCleanup(os.chdir, previous)
# G5: L1248 -> L1249-L1250
    def command(self, code=0):
        """A command that writes its folder and FIXTURE_VALUE to seen.json and exits `code`."""
        return [sys.executable, "-c", "import json, os, sys; json.dump([os.getcwd(), os.environ.get('FIXTURE_VALUE')],"
                + " open(sys.argv[1], 'w')); sys.exit(int(sys.argv[2]))", self.seen, str(code)]
# G5: L1253 -> L1254-L1261
    def main(self, args, fixture=True):
        """(exit code, stderr lines) of main; clear the fixture variable when the caller has no fixture."""
        err = io.StringIO()
        with unittest.mock.patch.object(runner, "read_project", return_value={}), \
                unittest.mock.patch.dict(os.environ, {"PROCESS_FIXTURE_RUN_DIRECTORY": self.run_folder}), \
                contextlib.redirect_stderr(err):
            if not fixture:
                del os.environ["PROCESS_FIXTURE_RUN_DIRECTORY"]
            found = runner.main(args)
        return found, err.getvalue().splitlines()
# G5: L1264 -> L1265-L1265 L29-L29
    def step(self, *words, code=0, fixture=True):
        """(exit code, stderr lines) of row-runner's main on `on-fixture <words> --` and command(code)."""
        return self.main(["on-fixture"] + list(words) + ["--"] + self.command(code), fixture)
# G5: L1268 -> L1269-L1272
    def seen_value(self):
        """What the command wrote to seen.json, or None when it never ran."""
        if not os.path.exists(self.seen):
            return None
        with open(self.seen) as f:
            return json.load(f)

    def test_the_on_fixture_step_runs_its_command_where_on_fixture_puts_it(self):
        self.step()
        self.assertEqual([os.path.join(self.run_folder, "clone", ".process"), "from-the-fixture"], self.seen_value())

    def test_the_fixture_step_uses_the_supervisors_validated_environment(self):
        with unittest.mock.patch.dict(os.environ, {"FIXTURE_VALUE": "from-provisioning"}):
            self.step()
        self.assertEqual([os.path.join(self.run_folder, "clone", ".process"), "from-provisioning"], self.seen_value())
        variable = PROJECT["matrixFixture"]["runDirectoryVariable"]
        with unittest.mock.patch.dict(os.environ, {variable: self.run_folder, "FIXTURE_VALUE": "ambient"}):
            code = runner.on_fixture(["--", *self.command()], {variable: self.run_folder, "FIXTURE_VALUE": "snapshot"})
        self.assertEqual((0, [os.path.join(self.run_folder, "clone", ".process"), "snapshot"]), (code, self.seen_value()))

    def test_the_in_place_step_keeps_the_callers_folder_and_gives_the_fixture_variables(self):
        self.step("--in-place")
        self.assertEqual([os.path.join(ROOT, ".process"), "from-the-fixture"], self.seen_value())

    def test_the_on_fixture_step_exits_with_its_commands_exit_code(self):
        self.assertEqual(3, self.step(code=3)[0])

    def test_the_on_fixture_step_with_no_fixture_exits_2_with_one_line_and_runs_nothing(self):
        code, lines = self.step(fixture=False)
        self.assertEqual((2, 1, True, False), (code, len(lines), "PROCESS_FIXTURE_RUN_DIRECTORY" in "".join(lines),
                                               os.path.exists(self.seen)))
# G5: L1300 -> L1301-L1304 ../row-runner.py:L173-L177,L219-L223,L646-L655
    def test_a_malformed_on_fixture_step_exits_2_with_its_usage_line_and_runs_nothing(self):
        """F1 (#2640): no `--`, `--` with no command, or a word where `--` belongs is refused before anything runs."""
        usage = ["usage: row-runner on-fixture [--in-place] -- <command>..."]
        for words in ([], ["--"], ["x", "--"] + self.command(), ["x"] + self.command()):
            with self.subTest(words=words[:2]):
                self.assertEqual((2, usage, None), self.main(["on-fixture"] + words) + (self.seen_value(),))
# G5: L1307 -> L1308-L1308 ../row-runner.py:L173-L177,L219-L223
    def test_a_one_word_command_runs(self):
        """The shortest command after `--` is one word: its exit code comes back, not a usage refusal."""
        self.assertEqual((1, []), self.main(["on-fixture", "--", "false"]))
# G5: L1311 -> L1312-L1318 ../qa-matrix.py:L621-L644,L670-L671,L649-L655 ../row-runner.py:L202-L206,L646-L655
    def test_an_unusable_fixture_exits_2_with_one_line_and_runs_nothing(self):
        """F1 (#2640): a fixture/environment.json that isn't private, or is missing, is refused before anything runs."""
        environment = os.path.join(self.run_folder, "fixture", "environment.json")
        found = []
        for unusable in (lambda: os.chmod(environment, 0o644), lambda: os.unlink(environment)):
            unusable()
            found.append(self.step() + (self.seen_value(),))
        line = ["row-runner: fixture/environment.json must be a private environment object"]
        self.assertEqual([(2, line, None), (2, line, None)], found)


if __name__ == "__main__":
    project_tests = runpy.run_path(os.path.join(KIT, "project", "tests", "run_row_runner_fixture.py"))
    globals().update({name: project_tests[name] for name in ("FixtureRowTests", "FixtureRunTests")})
    unittest.main()
