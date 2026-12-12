"""row-runner schedules the matrix rows over heavy capacity, offsets and pools, launches each on its path and judges it."""
import contextlib
import datetime
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
GIT = ("git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.test")


class RowRunnerBase(unittest.TestCase):
    def setUp(self):
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.rr = runpy.run_path(str(SCRIPTS / "row-runner.py"))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()

    def globals(self, **values):
        return patch.dict(self.rr["run"].__globals__, values)

    def row(self, name, project=None, sql=False, split=False, **entry):
        entry.setdefault("command", ["cmd", name])
        return self.rr["Row"](0, dict(entry, id=name), sql, split, project)

    def repo(self, name="repo"):
        root = self.tmp / name
        subprocess.run(["git", "init", "-q", root], check=True)
        (root / "tracked").write_text("one")
        subprocess.run(GIT + ("-C", str(root), "add", "tracked"), check=True)
        subprocess.run(GIT + ("-C", str(root), "commit", "-qm", "first"), check=True)
        head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        return root, head


class RowShapeTests(RowRunnerBase):
    def test_a_row_names_the_resources_it_takes_from_its_matrix_entry_and_project(self):
        project = {"heavyRuns": {"wrapper": "wrap"},
                   "codex": {"checkoutSqlRowTools": True, "portOffsetVariable": "OFFSET",
                             "exclusiveRowGroups": {"db": ["a", "b"], "ui": ["b"]}},
                   "matrixFixture": {"projectScript": "tools/fixture"},
                   "testEnvironment": {"supervisor": "tools/test-environment"}}
        a = self.row("a", project, heavy=True, cwd="sub")
        self.assertEqual((a.wrapper, a.cwd, a.offset_variable, a.checkout_sql_tools), ("wrap", "sub", "OFFSET", False))
        self.assertEqual(a.test_environment, "tools/test-environment")
        self.assertEqual(a.exclusive, {("exclusive", "db")})
        self.assertEqual(a.needs(), {"heavy", "offset", ("exclusive", "db")})
        b = self.row("b", project, sql=True, split=True)
        self.assertTrue(b.checkout_sql_tools)
        self.assertEqual(b.needs(), {"pool", ("exclusive", "db"), ("exclusive", "ui")})
        plain = self.row("p")
        self.assertEqual((plain.test_environment, plain.offset_variable), (self.rr["TEST_ENVIRONMENT"], "PROCESS_PORT_OFFSET"))
        for row, cap, units, offsets in ((plain, 4, 0, 1), (a, 4, 1, 1), (b, 4, 4, 0), (self.row("s", split=True), 3, 3, 3)):
            with self.subTest(row=row.id):
                self.assertEqual((row.units(cap), row.offsets(cap)), (units, offsets))

    def test_the_matrix_must_be_a_list_of_rows_with_ids_and_commands(self):
        read_rows, Refusal = self.rr["read_rows"], self.rr["Refusal"]
        good = [{"id": "x", "command": ["a"]}, {"id": "y", "command": ["b"], "heavy": True}, {"id": "z", "command": ["c"]}]
        rows = read_rows({"matrix": good, "matrixFixture": {"rows": ["y"]}, "codex": {"splitRows": ["z"]}})
        self.assertEqual([(r.id, r.index, r.sql, r.split, r.heavy) for r in rows],
                         [("x", 0, False, False, False), ("y", 1, True, False, True), ("z", 2, False, True, False)])
        for bad in (None, [], "x", [{"id": "x"}], [{"id": 1, "command": ["a"]}], [{"id": "x", "command": []}],
                    [{"id": "x", "command": [1]}], [{"id": "x", "command": "a"}], ["x"]):
            with self.subTest(bad=bad), self.assertRaisesRegex(Refusal, "has no usable matrix"):
                read_rows({"matrix": bad})

    def test_heavy_capacity_is_the_smaller_of_codex_rows_and_the_slots_less_the_qa_one(self):
        heavy_cap = self.rr["heavy_cap"]
        lock = {"load_settings": lambda environ: dict(environ), "CAPACITY": 5,
                "tuning": lambda runs, settings: {"slots": runs["slots"]} if "slots" in runs else {}}
        for project, expected in (({"heavyRuns": {"slots": 4}}, 1), ({"heavyRuns": {"slots": 4}, "codex": {"heavyRows": 2}}, 2),
                                  ({"heavyRuns": {"slots": 4}, "codex": {"heavyRows": 9}}, 3), ({"heavyRuns": {"slots": 1}}, 1),
                                  ({}, 1), ({"codex": {"heavyRows": 9}}, 4)):
            with self.subTest(project=project):
                self.assertEqual(heavy_cap(project, {}, lock), expected)
        with patch.object(sys, "path", sys.path.copy()):
            self.assertGreaterEqual(heavy_cap({}, {}), 1)  # the real heavy-lock settings


class LaunchPathTests(RowRunnerBase):
    def test_each_row_starts_on_its_own_launch_path(self):
        rr = self.rr
        co, record = "/co", "/runs/r.jsonl"
        project = {"heavyRuns": {"wrapper": "wrap"}, "codex": {"environment": {}}}
        timing = [rr["ROW_TIMING"], "run", "--record", record, "--output", "/runs/%s.log", "--row", "%s", "--"]

        def timed(name):
            return [word % name if "%s" in word else word for word in timing]
        reviewer = {"POOL": "codex"}
        plain = self.row("plain", project, command=["go", "test"], cwd="pkg")
        argv, cwd, environment = rr["launch"](plain, co, record, 450, reviewer)
        self.assertEqual((argv, cwd), (timed("plain") + ["go", "test"], "/co/pkg"))
        self.assertEqual({k: environment[k] for k in ("POOL", "PROCESS_PORT_OFFSET", "E2E_PORT", "E2E_DEV_PORT")},
                         {"POOL": "codex", "PROCESS_PORT_OFFSET": "450", "E2E_PORT": "3550", "E2E_DEV_PORT": "3551"})
        argv, cwd, _ = rr["launch"](self.row("p2", project, command=["x"]), co, record, 1, reviewer)
        self.assertEqual((argv[-1], cwd), ("x", co))
        heavy = self.row("hv", project, heavy=True, command=["build"])
        argv, cwd, environment = rr["launch"](heavy, co, record, 10500, reviewer)
        self.assertEqual((argv, cwd), (timed("hv") + ["/co/wrap", "--pool", "codex", "--port-offset", "10500", "build"], co))
        self.assertNotIn("POOL", environment)
        sql = self.row("db", project, sql=True, heavy=True, command=["dbtest"])
        argv, cwd, _ = rr["launch"](sql, co, record, None, reviewer)
        step = [os.path.join(co, rr["ROW_RUNNER"]), "on-fixture", "--"]
        self.assertEqual(argv, ["/co/wrap", os.path.join(co, rr["TEST_ENVIRONMENT"]), "train", "--task", "db"] + step
                         + timed("db") + ["/co/wrap", "dbtest"])
        local = dict(project, codex={"checkoutSqlRowTools": True}, matrixFixture={"projectScript": "tools/fixture"},
                     testEnvironment={"supervisor": "tools/test-environment"})
        argv, _, _ = rr["launch"](self.row("db2", local, sql=True, heavy=True, command=["t"]), co, record, None, {})
        self.assertEqual(argv[1:5], ["/co/tools/test-environment", "train", "--task", "db2"])
        self.assertEqual(argv[5:8], ["/co/.process/scripts/row-runner", "on-fixture", "--"])
        self.assertEqual(argv[8], "/co/.process/scripts/row-timing")
        split = self.row("sp", project, split=True, heavy=True, command=["x"])
        argv, _, _ = rr["launch"](split, co, record, (10500, 10550), reviewer)
        self.assertEqual(argv, timed("sp") + [os.path.join(co, rr["SUITE_SPLIT"]), "run", "--row", "sp", "--record", record,
                                              "--offsets", "10500,10550"])
        argv, _, _ = rr["launch"](split, co, record, (), reviewer)
        self.assertNotIn("--offsets", argv)
        self.assertEqual(rr["fixture_step"](co, in_place=True), [os.path.join(co, rr["ROW_RUNNER"]), "on-fixture", "--in-place", "--"])


class FixtureCommandTests(RowRunnerBase):
    def test_on_fixture_runs_the_command_where_the_round_fixture_puts_it(self):
        on_fixture, Refusal = self.rr["on_fixture"], self.rr["Refusal"]
        for args in ([], ["--"], ["cmd"], ["--in-place"], ["--in-place", "cmd"], ["x", "--", "cmd"]):
            with self.subTest(args=args), self.assertRaisesRegex(Refusal, "usage: row-runner on-fixture"):
                on_fixture(args, {})
        root = self.tmp / "checkout"
        (root / ".process").mkdir(parents=True)
        (root / "sub").mkdir()
        (root / ".process/project.json").write_text(json.dumps({"matrixFixture": {"runDirectoryVariable": "RUN_HERE"}}))
        placed = {}

        def inherited(run, environ, folder):
            placed.update(run=run, folder=folder)
            return str(self.tmp), {"PLACED": "yes", "PATH": os.environ["PATH"]}
        matrix = {"inherited_fixture": inherited, "Failure": ValueError}
        out = self.tmp / "out"
        with self.globals(LOCAL_KIT=True, HERE=str(root / ".process" / "scripts"), kit_script=lambda name: matrix,
                          fixture_slot_descriptors=lambda: ()):
            with self.assertRaisesRegex(Refusal, "RUN_HERE isn't set"):
                on_fixture(["--", "true"], {})
            cwd = os.getcwd()
            os.chdir(root / "sub")
            try:
                code = on_fixture(["--", "sh", "-c", 'echo "$PLACED:$PWD" > "$0"; exit 4', str(out)], {"RUN_HERE": "/run/1"})
                self.assertEqual(code, 4)
                self.assertEqual(placed, {"run": "/run/1", "folder": "sub"})
                self.assertEqual(out.read_text().split(":")[0], "yes")
                on_fixture(["--in-place", "--", "true"], {"RUN_HERE": "/run/2"})
                self.assertEqual(placed["folder"], None)
                os.chdir(root)
                on_fixture(["--", "true"], {"RUN_HERE": "/run/3"})
                self.assertEqual(placed["folder"], "")
            finally:
                os.chdir(cwd)

            class Broken(Exception):
                pass
            matrix.update(Failure=Broken, inherited_fixture=lambda *a: (_ for _ in ()).throw(Broken("qa-matrix: no clone")))
            with self.assertRaisesRegex(Refusal, "^row-runner: no clone$"):
                on_fixture(["--", "true"], {"RUN_HERE": "/run/4"})

    def test_an_installed_kit_finds_its_checkout_through_the_project_file(self):
        checkout, Refusal = self.rr["fixture_checkout"], self.rr["Refusal"]
        path = list(sys.path)
        with patch.dict(os.environ, PROCESS_PROJECT_ROOT=str(self.tmp)):
            self.assertEqual(checkout(), str(self.tmp))
        with patch.dict(os.environ, PROCESS_PROJECT_ROOT="relative"), self.assertRaisesRegex(Refusal, "absolute checkout"):
            checkout()
        self.assertEqual(sys.path, path)  # the kit folder is only borrowed while the project file is looked up
        slots = self.rr["fixture_slot_descriptors"]
        with patch.dict(os.environ):
            os.environ.pop("HEAVY_LOCK_HOLDER", None)
            self.assertEqual(tuple(slots()), ())


class SchedulerTests(RowRunnerBase):
    def make(self, specs, project=None):
        rows = []
        for index, (name, kind) in enumerate(specs):
            entry = {"id": name, "command": [name], "heavy": kind in ("heavy", "sql", "split")}
            rows.append(self.rr["Row"](index, entry, kind == "sql", kind == "split", project))
        return rows

    def test_resource_shortfalls_and_queueing_follow_matrix_order(self):
        shortfall, waits, take_offsets = self.rr["shortfall"], self.rr["waits"], self.rr["take_offsets"]
        plain, heavy, sql, split = self.make([("p", "plain"), ("h", "heavy"), ("s", "sql"), ("x", "split")])
        for row, args, expected in ((heavy, (1, 1, False, 3), {"heavy"}), (heavy, (0, 1, False, 0), {"offset"}),
                                    (heavy, (0, 1, False, 1), set()), (plain, (5, 1, True, 1), set()),
                                    (sql, (0, 2, True, 0), {"pool"}), (sql, (1, 2, False, 0), set()),
                                    (split, (1, 3, False, 3), {"heavy"}), (split, (0, 3, False, 2), {"offset"})):
            with self.subTest(row=row.id, args=args):
                self.assertEqual(shortfall(row, *args), expected)
        queued = {"heavy"}
        self.assertFalse(waits(plain, set(), queued))
        self.assertTrue(waits(heavy, set(), queued))
        self.assertEqual(queued, {"heavy"})
        queued = set()
        self.assertTrue(waits(heavy, {"offset"}, queued))
        self.assertEqual(queued, {"offset"})
        offsets = [10500, 10550, 10600, 10650]
        self.assertEqual(take_offsets(offsets, plain, 2), ([10500], 10500))
        self.assertEqual(take_offsets(offsets, split, 2), ([10550, 10600], (10550, 10600)))
        self.assertEqual(take_offsets(offsets, sql, 2), ([], None))
        self.assertEqual(offsets, [10650])

    def test_start_ready_starts_in_matrix_order_without_overtaking_a_waiting_row(self):
        start_ready = self.rr["start_ready"]
        project = {"codex": {"exclusiveRowGroups": {"db": ["e1", "e2"]}}}
        rows = {row.id: row for row in self.make([("h1", "heavy"), ("h2", "heavy"), ("p", "plain"), ("e1", "plain"),
                                                  ("e2", "plain"), ("s1", "sql"), ("s2", "sql")], project)}

        def drive(order, cap=1, serial=False, held=False, admitted=lambda row, handle: True, running=None, offsets=None):
            pending = [rows[name] for name in order]
            running = {} if running is None else running
            offsets = [10500, 10550, 10600, 10650] if offsets is None else offsets
            start_ready(pending, running, offsets, cap, serial, held, lambda row, offset: (row.id, offset), admitted)
            return sorted(running), [row.id for row in pending]
        self.assertEqual(drive(["h1", "h2", "p"]), (["h1", "p"], ["h2"]))
        self.assertEqual(drive(["h1", "h2", "p"], cap=2), (["h1", "h2", "p"], []))
        self.assertEqual(drive(["h1", "h2", "p"], serial=True), (["h1"], ["h2", "p"]))
        self.assertEqual(drive(["e1", "e2", "p"]), (["e1", "p"], ["e2"]))
        self.assertEqual(drive(["p", "h1"], offsets=[10500]), (["p"], ["h1"]))
        self.assertEqual(drive(["s1", "s2"], cap=2), (["s1"], ["s2"]))  # the first is not past its lease yet
        started = {"s1": (rows["s1"], "h", [])}
        self.assertEqual(drive(["s2"], cap=2, running=started, admitted=lambda row, handle: False), (["s1"], ["s2"]))
        self.assertEqual(drive(["s2"], cap=2, running=started), (["s1", "s2"], []))
        self.assertEqual(drive(["s1", "p"], held=True), (["p"], ["s1"]))
        busy = {"e1": (rows["e1"], "h", [])}
        self.assertEqual(drive(["e2", "p"], running=busy), (["e1", "p"], ["e2"]))

    def test_run_rows_reaps_returns_offsets_and_retries_a_refused_lease_after_the_hold(self):
        run_rows, RETRY_ROW, RETRY = self.rr["run_rows"], self.rr["RETRY_ROW"], self.rr["RETRY"]
        rows = self.make([("s1", "sql"), ("p", "plain"), ("s2", "sql")])
        started, polls, refused = [], {}, []
        now = [100.0]
        pools = []

        def start(row, offset):
            started.append((row.id, now[0]))
            return row.id

        def finish(row, handle):
            polls[row.id] = polls.get(row.id, 0) + 1
            if polls[row.id] < 2:
                return None
            if row.id == "s1" and not refused:
                refused.append(now[0])
                return RETRY_ROW
            return "done-" + row.id

        def sleep(seconds):
            now[0] += 1.0
        outcomes = run_rows(rows, 1, False, start, finish, lambda row, handle: True, clock=lambda: now[0], sleep=sleep)
        self.assertEqual(outcomes, {"p": "done-p", "s1": "done-s1", "s2": "done-s2"})
        starts = [name for name, _ in started]
        self.assertEqual(starts.count("s1"), 2)
        again = [at for name, at in started if name == "s1"][1]
        self.assertGreaterEqual(again - refused[0], RETRY)

    def test_reap_and_hold_helpers(self):
        reap, requeue, next_hold, lifted = self.rr["reap"], self.rr["requeue"], self.rr["next_hold"], self.rr["lifted"]
        heavy_taken, sql_waiting = self.rr["heavy_taken"], self.rr["sql_waiting"]
        a, b, c = self.make([("a", "heavy"), ("b", "sql"), ("c", "split")])
        running = {"a": (a, 1, [10500]), "b": (b, 2, []), "c": (c, 3, [10550])}
        self.assertEqual(reap(running, lambda row, handle: None if row.id == "b" else row.id.upper()),
                         [(a, [10500], "A"), (c, [10550], "C")])
        self.assertEqual(list(running), ["b"])
        self.assertEqual([r.id for r in requeue([c, a], b)], ["a", "b", "c"])
        self.assertEqual(next_hold(None, a, self.rr["RETRY_ROW"], lambda: 10.0), 10.0 + self.rr["RETRY"])
        self.assertIsNone(next_hold(50.0, b, "done", lambda: 10.0))
        self.assertEqual(next_hold(50.0, a, "done", lambda: 10.0), 50.0)
        self.assertEqual((lifted(5.0, lambda: 5.0), lifted(5.0, lambda: 4.0), lifted(None, lambda: 4.0)), (None, 5.0, None))
        self.assertEqual(heavy_taken({"a": (a, 1, []), "c": (c, 3, []), "b": (b, 2, [])}, 3), 1 + 3 + 1)
        self.assertTrue(sql_waiting({"b": (b, "h", [])}, lambda row, handle: False))
        self.assertFalse(sql_waiting({"a": (a, "h", []), "b": (b, "h", [])}, lambda row, handle: row.id == "b"))


class ResultJudgementTests(RowRunnerBase):
    def test_a_rows_result_comes_from_its_own_exit_the_outer_chain_and_its_summary(self):
        result_for = self.rr["result_for"]
        plain = self.row("p")
        heavy = self.row("h", heavy=True)
        split = self.row("s", split=True)
        refused = "heavy-lock: refused after waiting 3 s: busy"
        cases = [(plain, 0, None, "", "BLOCKED"), (plain, 0, {"exit": 0}, "", "PASS"), (plain, 1, {"exit": 0}, "", "BLOCKED"),
                 (plain, 0, {"exit": 1}, "boom", "FAIL"), (plain, 0, {"exit": 127}, "", "BLOCKED"),
                 (plain, 0, {"exit": 1}, refused, "FAIL"), (heavy, 0, {"exit": 1}, refused, "BLOCKED"),
                 (heavy, 0, {"exit": 1}, "tests failed", "FAIL"),
                 (split, 1, {"exit": 1}, "suite-split: 4 workers, 3 passed, 0 failed, 1 blocked", "BLOCKED"),
                 (split, 1, {"exit": 1}, "suite-split: 4 workers, 2 passed, 1 failed, 1 blocked", "FAIL"),
                 (split, 1, {"exit": 1}, "suite-split: build BLOCKED (exit 127), no worker run", "BLOCKED"),
                 (plain, 1, {"exit": 1}, "suite-split: 4 workers, 3 passed, 0 failed, 1 blocked", "FAIL")]
        for row, outer, line, summary, expected in cases:
            with self.subTest(row=row.id, line=line, summary=summary):
                self.assertEqual(result_for(row, outer, line, summary), expected)

    def test_record_and_log_files_are_read_leniently(self):
        record_line, last_line, log_path = self.rr["record_line"], self.rr["last_line"], self.rr["log_path"]
        record = self.tmp / "r.jsonl"
        self.assertIsNone(record_line(str(record), "a"))
        record.write_text('{"id": "a", "exit": 1}\n\n[1]\n{"id": "b", "exit": 2}\n{"id": "a", "exit": 0}\n')
        self.assertEqual(record_line(str(record), "a"), {"id": "a", "exit": 0})
        self.assertIsNone(record_line(str(record), "zzz"))
        record.write_text("{broken\n")
        self.assertIsNone(record_line(str(record), "a"))
        log = self.tmp / "a.log"
        self.assertEqual(last_line(str(log)), "")
        log.write_text("first\n  last one  \n\n")
        self.assertEqual(last_line(str(log)), "last one")
        log.write_bytes(b"\xff bad \xfe\n")
        self.assertIn("bad", last_line(str(log)))
        log.write_text("\n\n")
        self.assertEqual(last_line(str(log)), "")
        self.assertEqual(log_path("/x/y/r.jsonl", "row", "err"), "/x/y/row.err")

    def test_finishing_a_row_gives_its_entry_a_retry_or_nothing_while_it_runs(self):
        finish_row, RETRY_ROW = self.rr["finish_row"], self.rr["RETRY_ROW"]
        record = str(self.tmp / "r.jsonl")
        (self.tmp / "p.log").write_text("working\nall good\n")
        (self.tmp / "p.err").write_text("outer note\n")
        plain, sql = self.row("p"), self.row("q", sql=True, heavy=True)

        class Process:
            def __init__(self, code):
                self.code = code

            def poll(self):
                return self.code
        Path(record).write_text('{"id": "p", "exit": 0}\n')
        with self.globals(at_head=lambda checkout, head: True):
            entry = finish_row(plain, ("argv", "cwd", Process(0)), record, "H", "/co")
            self.assertEqual((entry["result"], entry["summary"], entry["outerLine"], entry["path"], entry["cwd"]),
                             ("PASS", "all good", "outer note", "plain", "."))
            self.assertIsNone(finish_row(plain, ("a", "c", Process(None)), record, "H", "/co"))
            self.assertEqual(finish_row(sql, ("a", "c", Process(13)), record, "H", "/co"), RETRY_ROW)
            moved = finish_row(plain, None, record, "H", "/co")
            self.assertEqual((moved["result"], moved["summary"], moved["outerLine"]),
                             ("BLOCKED", "", "row-runner: checkout moved before launch"))
        with self.globals(at_head=lambda checkout, head: False):
            entry = finish_row(plain, ("a", "c", Process(0)), record, "H", "/co")
        self.assertEqual((entry["result"], entry["outerLine"]), ("BLOCKED", "row-runner: could not verify the checkout at H"))

    def test_evidence_files_and_the_report_line(self):
        write_evidence, report = self.rr["write_evidence"], self.rr["report"]
        rows = [self.row("a"), self.row("b")]
        outcomes = {"b": {"result": "FAIL"}, "a": {"result": "PASS"}}
        begin = datetime.datetime(2026, 1, 2, 3, 4, 5)
        end = datetime.datetime(2026, 1, 2, 3, 5, 5)
        write_evidence(str(self.tmp / "r.jsonl"), rows, outcomes, begin, end, 60)
        self.assertEqual(json.loads((self.tmp / "results.json").read_text()), [{"result": "PASS"}, {"result": "FAIL"}])
        self.assertEqual(json.loads((self.tmp / "run.json").read_text()),
                         {"start": begin.isoformat(), "end": end.isoformat(), "wallSeconds": 60})
        for results, code in ((("PASS", "PASS"), 0), (("PASS", "BLOCKED"), 1)):
            outcomes = {"a": {"result": results[0]}, "b": {"result": results[1]}}
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(report(rows, outcomes, begin, end, 60), code)
            self.assertEqual(out.getvalue().splitlines(), ["a: " + results[0], "b: " + results[1],
                                                           "run wall: 60 s (%s to %s)" % (begin.isoformat(), end.isoformat())])


class CheckoutAndPullRequestTests(RowRunnerBase):
    def test_project_record_and_head_must_be_usable(self):
        read_project, record_file, head_of, Refusal = (self.rr[k] for k in ("read_project", "record_file", "head_of", "Refusal"))
        root, head = self.repo()
        with self.assertRaisesRegex(Refusal, "project.json can't be read"):
            read_project(str(root))
        (root / ".process").mkdir()
        (root / ".process/project.json").write_text("{bad")
        with self.assertRaisesRegex(Refusal, "project.json can't be read"):
            read_project(str(root))
        (root / ".process/project.json").write_text('{"matrix": []}')
        self.assertEqual(read_project(str(root))["matrix"], [])
        with self.globals(HERE=str(self.tmp / "nowhere")):
            self.assertEqual(read_project(str(root)), {"matrix": []})
        self.assertEqual(record_file(str(self.tmp / "r.jsonl")), str(self.tmp / "r.jsonl"))
        for bad in (str(self.tmp / "r.json"), str(self.tmp / "missing" / "r.jsonl")):
            with self.subTest(bad=bad), self.assertRaisesRegex(Refusal, "must be a .jsonl file"):
                record_file(bad)
        self.assertEqual(head_of(str(root)), head)
        with self.assertRaisesRegex(Refusal, "git can't name"):
            head_of(str(self.tmp))

    def test_a_checkout_is_at_its_head_only_while_tracked_source_is_unchanged(self):
        at_head = self.rr["at_head"]
        root, head = self.repo()
        self.assertTrue(at_head(str(root), head))
        (root / "untracked").write_text("new")
        self.assertTrue(at_head(str(root), head))
        self.assertFalse(at_head(str(root), "0" * 40))
        (root / "tracked").write_text("two")
        self.assertFalse(at_head(str(root), head))
        self.assertFalse(at_head(str(self.tmp), head))
        self.assertFalse(at_head(str(root), head, git=str(self.tmp / "no-git")))

    def test_the_pull_request_is_bound_checked_and_blocks_its_rows_when_it_moves(self):
        number_of, bind, check = self.rr["pull_request_number"], self.rr["bind_pull_request"], self.rr["check_pull_request"]
        reply = lambda value: patch.object(subprocess, "check_output", return_value=json.dumps(value).encode())
        for value, expected in (({"number": 7, "headRefOid": "H"}, "7"), ({"number": 7, "headRefOid": "X"}, None),
                                ({"number": "7", "headRefOid": "H"}, None), ({"number": 0, "headRefOid": "H"}, None),
                                ({"number": True, "headRefOid": "H"}, None), ({"headRefOid": "H"}, None), ([1], None)):
            with self.subTest(value=value), reply(value):
                self.assertEqual(number_of("/co", "H"), expected)
        for error in (OSError(), subprocess.CalledProcessError(1, "gh")):
            with self.subTest(error=error), patch.object(subprocess, "check_output", side_effect=error):
                self.assertIsNone(number_of("/co", "H"))
        with patch.object(subprocess, "check_output", return_value=b"not json"):
            self.assertIsNone(number_of("/co", "H"))
        dependent = self.row("pr", command=["check", "--pr=<pr number>"])
        other = self.row("other")
        with self.globals(pull_request_number=lambda checkout, head: "12"):
            required, number = bind([dependent, other], "/co", "H")
        self.assertEqual((required, number, dependent.command, other.command), ([dependent], "12", ["check", "--pr=12"], ["cmd", "other"]))
        with self.globals(pull_request_number=lambda *a: self.fail("no row needs a pull request")):
            self.assertEqual(bind([other], "/co", "H"), ([], None))
        record = str(self.tmp / "r.jsonl")
        outcomes = {}
        check([], None, outcomes, "/co", "H", record)
        with self.globals(pull_request_number=lambda *a: "12"):
            check([dependent], "12", outcomes, "/co", "H", record)
        self.assertEqual(outcomes, {})
        outcomes = {"pr": {"result": "PASS", "summary": "s"}}
        with self.globals(pull_request_number=lambda *a: "13"):
            check([dependent, other], "12", outcomes, "/co", "H", record)
        self.assertEqual(outcomes["pr"]["result"], "BLOCKED")
        self.assertEqual(outcomes["other"]["outerLine"], "row-runner: could not verify the PR at H")
        self.assertEqual(outcomes["other"]["summary"], "")


class StartAndRunTests(RowRunnerBase):
    def test_a_row_is_started_with_its_output_files_only_while_the_checkout_is_at_head(self):
        start_row, remove_stale_log = self.rr["start_row"], self.rr["remove_stale_log"]
        record = str(self.tmp / "r.jsonl")
        row = self.row("p", command=["echo", "hi"])
        row.environment["PROCESS_MATRIX_HEAD"] = "H"
        (self.tmp / "p.log").write_text("stale")
        with self.globals(at_head=lambda checkout, head: False):
            self.assertIsNone(start_row(row, 1, str(self.tmp), record, {}))
        self.assertTrue((self.tmp / "p.log").exists())
        launched = {}

        class Popen:
            def __init__(self, argv, **options):
                launched.update(argv=argv, **options)
        with self.globals(at_head=lambda checkout, head: True), patch.object(subprocess, "Popen", Popen):
            argv, cwd, process = start_row(row, 1, str(self.tmp), record, {"R": "1"})
        self.assertEqual((argv[-2:], cwd, launched["cwd"]), (["echo", "hi"], str(self.tmp), str(self.tmp)))
        self.assertEqual(launched["env"]["R"], "1")
        self.assertFalse((self.tmp / "p.log").exists())
        self.assertTrue((self.tmp / "p.out").exists() and (self.tmp / "p.err").exists())
        remove_stale_log(record, "p")  # nothing left to remove is fine

    def test_small_judgements_about_paths_leases_and_logs(self):
        rr = self.rr
        plain, heavy, sql, split = self.row("p"), self.row("h", heavy=True), self.row("s", sql=True), self.row("x", split=True)
        self.assertEqual([rr["path_of"](r) for r in (plain, heavy, sql, split)], ["plain", "heavy", "sql", "split"])
        self.assertEqual([rr["lease_refused"](r, 13, None) for r in (plain, sql, split)], [False, True, False])
        self.assertFalse(rr["lease_refused"](sql, 13, {"exit": 1}))
        self.assertFalse(rr["lease_refused"](sql, 1, None))
        record = str(self.tmp / "r.jsonl")
        self.assertFalse(rr["log_started"](record, plain))
        (self.tmp / "p.log").write_text("")
        self.assertTrue(rr["log_started"](record, plain))
        self.assertEqual(rr["run_arguments"](["--record", "r"]), ("r", False, False))
        self.assertEqual(rr["run_arguments"](["--serial", "--whole", "--record", "r"]), ("r", True, True))
        self.assertEqual(rr["run_arguments"](["--whole", "--record", "r"]), ("r", False, True))
        for bad in ([], ["--serial"], ["--record"], ["--whole", "--serial", "--record", "r"], ["--record", "r", "x"]):
            with self.subTest(bad=bad), self.assertRaisesRegex(rr["Refusal"], "usage: row-runner run"):
                rr["run_arguments"](bad)

    def test_whole_unsplits_split_rows_into_the_runs_artifact_folder(self):
        unsplit = self.rr["unsplit"]
        checkout = self.tmp / "co"
        checkout.mkdir()
        record = str(self.tmp / "run1" / "r.jsonl")
        split_row, plain = self.row("sp", split=True, command=["dotnet", "test"]), self.row("p")
        project = {"matrix": [{"id": "sp", "command": ["dotnet", "test"]}], "codex": {"splitRows": {"sp": {}}}}
        unsplit(project, [split_row, plain], record, str(checkout))
        self.assertFalse(split_row.split)
        self.assertEqual(split_row.command[-2:], ["--results-directory", ".row-manifests/run1/sp.whole"])
        self.assertTrue((checkout / ".row-manifests" / "run1").is_dir())
        self.assertEqual(plain.command, ["cmd", "p"])

    def test_the_whole_run_launches_every_row_judges_it_and_writes_the_evidence(self):
        root, head = self.repo("project")
        (root / ".process").mkdir()
        project = {"matrix": [{"id": "good", "command": ["sh", "-c", "echo fine"]},
                              {"id": "bad", "command": ["sh", "-c", "echo broke; exit 3"]}]}
        (root / ".process/project.json").write_text(json.dumps(project))
        subprocess.run(GIT + ("-C", str(root), "add", "-A"), check=True)
        subprocess.run(GIT + ("-C", str(root), "commit", "-qm", "project"), check=True)
        head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        runs = self.tmp / "runs"
        runs.mkdir()
        environ = dict(os.environ, PROCESS_PROJECT_ROOT=str(root))
        cwd = os.getcwd()
        os.chdir(root)
        try:
            with patch.dict(os.environ, environ), contextlib.redirect_stdout(io.StringIO()) as out:
                code = self.rr["run"](str(runs / "r.jsonl"), True)
        finally:
            os.chdir(cwd)
        self.assertEqual(code, 1)
        results = json.loads((runs / "results.json").read_text())
        self.assertEqual([(r["id"], r["result"], r["exit"], r["summary"], r["head"]) for r in results],
                         [("good", "PASS", 0, "fine", head), ("bad", "FAIL", 3, "broke", head)])
        self.assertEqual(out.getvalue().splitlines()[:2], ["good: PASS", "bad: FAIL"])
        self.assertIn("wallSeconds", json.loads((runs / "run.json").read_text()))

    def test_main_dispatches_the_two_commands_and_turns_refusals_into_exit_2(self):
        main = self.rr["main"]
        for args, message in (([], "usage: row-runner run"), (["bogus"], "usage: row-runner run"),
                              (["run"], "usage: row-runner run"), (["on-fixture"], "usage: row-runner on-fixture")):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(main(args), 2)
                self.assertIn(message, err.getvalue())
        seen = []
        with self.globals(run=lambda record, serial, whole=False: seen.append((record, serial, whole)) or 0,
                          on_fixture=lambda args: seen.append(args) or 9):
            self.assertEqual(main(["run", "--serial", "--record", "r.jsonl"]), 0)
            self.assertEqual(main(["on-fixture", "--", "x"]), 9)
        self.assertEqual(seen, [("r.jsonl", True, False), ["--", "x"]])


if __name__ == "__main__":
    unittest.main()
