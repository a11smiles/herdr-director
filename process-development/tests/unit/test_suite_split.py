"""suite-split deals a slow matrix row into workers, runs them and proves every test ran exactly once across them."""
import contextlib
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
MANIFEST = "REPORT"
PROJECT = {
    "matrix": [{"id": "api", "command": ["dotnet", "test", "Api.sln", "--filter", "A|B|C"]},
               {"id": "svc", "command": ["dotnet", "test", "Svc.sln"]},
               {"id": "pair", "command": ["dotnet", "test", "Pair.sln"]},
               {"id": "ui", "command": ["pnpm", "e2e"]}, {"id": "plain", "command": ["true"]}],
    "heavyRuns": {"wrapper": "wrap"},
    "codex": {"splitRows": {
        "api": {},
        "svc": {"classes": ["X", "Y"], "namespace": "N"},
        "pair": {"classes": ["Z"], "paired": {"test": "N.Pair", "driver": "d.sh"}},
        "ui": {"runner": ["pnpm", "e2e"], "build": ["pnpm", "build"], "shard": "chromium", "together": "dev",
               "servers": {"shard": {"PORT": "1"}, "together": {"PORT": "2"}}, "manifest": MANIFEST}}},
}
TRX = "{http://microsoft.com/schemas/VisualStudio/TeamTest/2010}"


class SplitBase(unittest.TestCase):
    def setUp(self):
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.ss = runpy.run_path(str(SCRIPTS / "suite-split.py"))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()

    def globals(self, **values):
        return patch.dict(self.ss["run"].__globals__, values)

    def kit(self, **replaced):
        kit = dict(self.ss["runner"]())
        kit.update(replaced)
        return self.globals(RUNNER=kit)

    def argv(self, step):
        return step["argv"]


class SplitPlanTests(SplitBase):
    def test_a_rows_build_and_workers_are_dealt_from_its_split_entry(self):
        parts, Refusal = self.ss["parts"], self.ss["Refusal"]
        build, workers = parts(PROJECT, "api", 2, "F")
        self.assertEqual(build["argv"], ["dotnet", "build", "Api.sln"])
        base = ["dotnet", "test", "Api.sln", "--no-build"]
        self.assertEqual([[s["argv"] for s in w] for w in workers], [
            [base + ["--filter", "A|C", "--logger", "trx", "--results-directory", "F/api.w1"]],
            [base + ["--filter", "B", "--logger", "trx", "--results-directory", "F/api.w2"]]])
        self.assertEqual(len(parts(PROJECT, "api", 9, "F")[1]), 3)  # at most one worker per class term
        filters = [s["argv"][s["argv"].index("--filter") + 1] if "--filter" in s["argv"] else None
                   for w in parts(PROJECT, "svc", 3, "F")[1] for s in w]
        self.assertEqual(filters, ["FullyQualifiedName~N.X.", "FullyQualifiedName~N.Y.",
                                   "FullyQualifiedName!~N.X.&FullyQualifiedName!~N.Y."])
        single = parts(PROJECT, "svc", 1, "F")[1]
        self.assertNotIn("--filter", single[0][0]["argv"])  # one worker runs every test
        _, paired = parts(PROJECT, "pair", 2, "F")
        self.assertEqual([[s["label"] for s in w] for w in paired], [["w1"], ["w2", "pair"]])
        self.assertIn("(FullyQualifiedName~Z.)&FullyQualifiedName!=N.Pair", paired[0][0]["argv"])
        self.assertEqual(paired[1][0]["argv"][paired[1][0]["argv"].index("--filter") + 1], "(FullyQualifiedName!~Z.)&FullyQualifiedName!=N.Pair")
        self.assertEqual(paired[1][1]["argv"], ["bash", "d.sh"])
        build, shards = parts(PROJECT, "ui", 2, "F", "/co")
        self.assertEqual(build["argv"], ["pnpm", "build"])
        self.assertEqual([[(s["label"], s["argv"][2:], s["environment"]) for s in w] for w in shards], [
            [("w1", ["--project=chromium", "--shard=1/2"], {"PORT": "1", MANIFEST: "/co/F/ui.w1.json"}),
             ("dev", ["--project=dev"], {"PORT": "2", MANIFEST: "/co/F/ui.dev.json"})],
            [("w2", ["--project=chromium", "--shard=2/2"], {"PORT": "1", MANIFEST: "/co/F/ui.w2.json"})]])
        for row in ("plain", "ghost"):
            with self.subTest(row=row), self.assertRaisesRegex(Refusal, "is not a matrix row in codex.splitRows"):
                parts(PROJECT, row, 2, "F")
        with self.assertRaisesRegex(Refusal, "must be an object of matrix ids"):
            parts({"codex": {"splitRows": ["api"]}}, "api", 2, "F")
        with self.assertRaisesRegex(Refusal, "is not a matrix row"):
            parts(dict(PROJECT, matrix=PROJECT["matrix"] * 2), "api", 2, "F")

    def test_the_unsplit_command_adds_only_its_manifest(self):
        whole, unfiltered = self.ss["whole"], self.ss["unfiltered"]
        self.assertEqual(whole(PROJECT, "api", "F"),
                         (["dotnet", "test", "Api.sln", "--filter", "A|B|C", "--logger", "trx", "--results-directory", "F/api.whole"], {}))
        self.assertEqual(whole(PROJECT, "pair", "F"), (["bash", "d.sh"], {}))
        command, environment = whole(PROJECT, "ui", "F", "/co")
        self.assertEqual((command, environment), (["pnpm", "e2e"], {MANIFEST: "/co/F/ui.whole.json"}))
        self.assertEqual(unfiltered(["a", "--filter", "x", "b"]), ["a", "b"])
        self.assertEqual(unfiltered(("a", "b")), ["a", "b"])

    def test_the_heavy_run_hook_admits_only_exact_split_commands_in_a_plain_relative_folder(self):
        admits, relative, artifact_folder = self.ss["admits"], self.ss["relative"], self.ss["artifact_folder"]
        folder = ".row-manifests/run1"
        build, workers = self.ss["parts"](PROJECT, "api", 3, folder)
        _, shards = self.ss["parts"](PROJECT, "ui", 2, folder)
        for command in (build["argv"], workers[2][0]["argv"], shards[0][1]["argv"], ["pnpm", "build"],
                        self.ss["whole"](PROJECT, "api", folder)[0], ["pnpm", "e2e"]):
            with self.subTest(command=command):
                self.assertTrue(admits(PROJECT, command))
        two = workers[0][0]["argv"] + ["--results-directory", "other/api.w1"]
        absolute = [word.replace(folder, "/abs") for word in workers[0][0]["argv"]]
        escaping = [word.replace(folder, "../up") for word in workers[0][0]["argv"]]
        for command in (["rm", "-rf", "x"], ["bash", "d.sh"], two, absolute, escaping, workers[0][0]["argv"] + ["extra"]):
            with self.subTest(command=command):
                self.assertFalse(admits(PROJECT, command))
        self.assertEqual([relative(f) for f in ("a/b", "a.b-c", "", "/a", "a//b", "a/../b", ".", "-a", "a b")],
                         [True, True, False, False, False, False, False, False, False])
        self.assertEqual(artifact_folder(str(self.tmp / "run7" / "r.jsonl")), ".row-manifests/run7")
        with self.assertRaisesRegex(self.ss["Refusal"], "one plain part"):
            artifact_folder("/-bad/r.jsonl")


class RunContextTests(SplitBase):
    def checkout(self, project=PROJECT):
        root = self.tmp / "co"
        (root / ".process").mkdir(parents=True, exist_ok=True)
        (root / ".process/project.json").write_text(json.dumps(project))
        return root

    @contextlib.contextmanager
    def inside(self, root):
        cwd = os.getcwd()
        os.chdir(root)
        try:
            yield
        finally:
            os.chdir(cwd)

    def test_the_project_and_record_must_be_usable_before_anything_runs(self):
        read_project, run_record, prepare, Refusal = (self.ss[k] for k in ("read_project", "run_record", "prepare", "Refusal"))
        empty = self.tmp / "none"
        empty.mkdir()
        with self.assertRaisesRegex(Refusal, "project.json can't be read"):
            read_project(str(empty))
        (empty / ".process").mkdir()
        (empty / ".process/project.json").write_text("[")
        with self.assertRaisesRegex(Refusal, "project.json can't be read"):
            read_project(str(empty))
        root = self.checkout()
        self.assertEqual(read_project(str(root))["heavyRuns"], {"wrapper": "wrap"})
        with self.globals(HERE=str(self.tmp)):
            self.assertEqual(read_project(str(root))["matrix"], PROJECT["matrix"])
        runs = self.tmp / "runs"
        runs.mkdir()
        self.assertEqual(run_record(str(runs / "r.jsonl")), str(runs / "r.jsonl"))
        for bad in (str(runs / "r.txt"), str(runs / "gone" / "r.jsonl")):
            with self.assertRaisesRegex(Refusal, "must be a .jsonl file"):
                run_record(bad)
        with self.kit(heavy_cap=lambda project, environ: 2), self.inside(root):
            context = prepare("api", str(runs / "r.jsonl"), [10500, 10550], {"E": "1"})
            self.assertEqual((context["row"], context["sql"], len(context["workers"]), context["wrapper"]),
                             ("api", False, 2, "wrap"))
            self.assertEqual(context["record"], str(runs / "r.jsonl"))
            self.assertTrue((root / ".row-manifests" / "runs").is_dir())
            for offsets in (None, [10500]):
                with self.assertRaisesRegex(Refusal, "api needs 2 reviewer-band offsets"):
                    prepare("api", str(runs / "r.jsonl"), offsets, {})
            with self.assertRaisesRegex(Refusal, "plain is not a matrix row"):
                prepare("plain", str(runs / "r.jsonl"), [10500], {})
            sql = self.checkout(dict(PROJECT, matrixFixture={"rows": ["api"]}, codex=dict(PROJECT["codex"], checkoutSqlRowTools=True)))
            context = prepare("api", str(runs / "r.jsonl"), None, {})
        self.assertEqual((context["sql"], context["checkoutSqlRowTools"], context["supervisor"]),
                         (True, True, self.ss["runner"]()["TEST_ENVIRONMENT"]))


class FakeProcesses:
    """Stands in for Popen: writes the record line row-timing would write, and ends with the configured exit codes."""

    def __init__(self, exits, polls=1):
        self.exits, self.polls, self.started = exits, polls, []

    def __call__(self, argv, **options):
        name = argv[argv.index("--row") + 1]
        record = argv[argv.index("--record") + 1]
        output = argv[argv.index("--output") + 1]
        code = self.exits.get(name, 0)
        self.started.append((name, argv, options))
        if code != 13:
            with open(record, "a") as stream:
                stream.write(json.dumps({"id": name, "exit": code}) + "\n")
            with open(output, "w") as stream:
                stream.write("setup\n%s says %d\n" % (name, code))
        return FakeProcess(code, self.polls)


class FakeProcess:
    def __init__(self, code, polls):
        self.code, self.polls = code, polls

    def poll(self):
        self.polls -= 1
        return None if self.polls >= 0 else self.code

    def wait(self):
        return self.code


class StepExecutionTests(SplitBase):
    def context(self, sql=False, chained_tools=False, environ=None):
        record = self.tmp / "r.jsonl"
        kit = dict(self.ss["runner"]())
        kit["at_head"] = lambda checkout, head: head == "H"
        return {"row": "api", "checkout": "/co", "record": str(record), "kit": kit, "sql": sql, "environ": environ or {},
                "wrapper": "wrap", "supervisor": "tools/test-environment", "checkoutSqlRowTools": chained_tools}

    def step(self, label="w1", environment=None):
        return {"label": label, "argv": ["run", label], "environment": environment or {}}

    def test_each_step_starts_on_the_path_its_row_kind_needs(self):
        launch_step = self.ss["launch_step"]
        timing = lambda context, each: [context["kit"]["ROW_TIMING"], "run", "--record", str(self.tmp / "api.workers.jsonl"),
                                        "--output", str(self.tmp / ("api.%s.log" % each["label"])), "--row", "api-" + each["label"], "--"]
        fake = FakeProcesses({})
        with patch.object(subprocess, "Popen", fake):
            context, each = self.context(), self.step("w2", {"X": "1"})
            argv, _ = launch_step(context, each, 10550, False)
            self.assertEqual(argv, timing(context, each) + ["/co/wrap", "--pool", "codex", "--port-offset", "10550", "run", "w2"])
            self.assertEqual(fake.started[-1][2]["env"], {"X": "1"})
            self.assertEqual(fake.started[-1][2]["cwd"], "/co")
            sql = self.context(sql=True)
            argv, _ = launch_step(sql, self.step("build"), None, False)
            self.assertEqual(argv, timing(sql, self.step("build")) + ["/co/wrap", "run", "build"])
            argv, _ = launch_step(sql, each, None, True)
            kit = sql["kit"]
            self.assertEqual(argv, ["/co/wrap", "/co/tools/test-environment", "train", "--task", "api-w2",
                                    kit["sql_tool"]("/co", kit["ROW_RUNNER"], False), "on-fixture", "--in-place", "--"]
                             + timing(sql, each) + ["/co/wrap", "run", "w2"])
            argv, _ = launch_step(self.context(sql=True, chained_tools=True), self.step("pair"), None, True)
            self.assertEqual(argv[5:8], ["/co/.process/scripts/row-runner", "on-fixture", "--"])  # the pair has no --in-place
            self.assertTrue((self.tmp / "api.w2.err").exists())

    def test_a_steps_outcome_is_its_result_unless_a_sql_worker_lease_was_refused(self):
        step_outcome = self.ss["step_outcome"]
        record = self.tmp / "api.workers.jsonl"
        (self.tmp / "api.w1.log").write_text("noise\nsummary line\n")
        record.write_text('{"id": "api-w1", "exit": 0}\n')
        outcome = step_outcome(self.context(), self.step(), ["argv"], 0)
        self.assertEqual(outcome, {"label": "w1", "command": ["argv"], "exit": 0, "outerExit": 0,
                                   "summary": "summary line", "result": "PASS"})
        self.assertEqual(step_outcome(self.context(), self.step(), ["a"], 1)["result"], "BLOCKED")
        self.assertEqual(step_outcome(self.context(), self.step("w9"), ["a"], 13)["exit"], None)
        self.assertIsNone(step_outcome(self.context(sql=True), self.step("w9"), ["a"], 13))
        self.assertEqual(step_outcome(self.context(sql=True), self.step("build"), ["a"], 13)["result"], "BLOCKED")
        record.write_text('{"id": "api-w1", "exit": 1}\n')
        self.assertEqual(step_outcome(self.context(), self.step(), ["a"], 0)["result"], "FAIL")
        record.write_text('{"id": "api-w1", "exit": 0}\n')
        moved = step_outcome(self.context(environ={"PROCESS_MATRIX_HEAD": "other"}), self.step(), ["a"], 0)
        self.assertEqual((moved["result"], moved["summary"]), ("BLOCKED", "suite-split: could not verify the checkout at other"))
        self.assertEqual(step_outcome(self.context(environ={"PROCESS_MATRIX_HEAD": "H"}), self.step(), ["a"], 0)["result"], "PASS")
        self.assertTrue(self.ss["lease_refused"]({"LEASE_REFUSED": 13}, 13, None))
        self.assertFalse(self.ss["lease_refused"]({"LEASE_REFUSED": 13}, 13, {"exit": 1}))

    def test_a_worker_advances_one_poll_at_a_time_and_a_refused_lease_starts_again_later(self):
        advance, run_workers = self.ss["advance"], self.ss["run_workers"]
        context = self.context(sql=True)
        fake = FakeProcesses({"api-w1": 13}, polls=0)
        state = {"steps": [self.step("w1"), self.step("dev")], "at": 0, "process": None, "after": 5.0, "results": [], "offset": None}
        with patch.object(subprocess, "Popen", fake):
            advance(context, state, lambda: 1.0)
            self.assertIsNone(state["process"])  # not due yet
            advance(context, state, lambda: 6.0)
            self.assertIsNotNone(state["process"])
            advance(context, state, lambda: 6.0)  # the lease was refused: nothing ran
            self.assertEqual((state["process"], state["at"], state["results"], state["after"]),
                             (None, 0, [], 6.0 + context["kit"]["RETRY"]))
            fake.exits.clear()
            advance(context, state, lambda: 20.0)
            advance(context, state, lambda: 20.0)
            self.assertEqual((state["at"], [r["label"] for r in state["results"]]), (1, ["w1"]))
            done = dict(state, at=2)
            advance(context, done, lambda: 99.0)
            self.assertEqual(done["at"], 2)
            running = dict(state, process=(["a"], FakeProcess(0, 3)), at=1)
            advance(context, running, lambda: 99.0)
            self.assertEqual(running["at"], 1)
        sleeps = []
        context = self.context()
        fake = FakeProcesses({}, polls=1)
        workers = [[self.step("w1")], [self.step("w2"), self.step("dev")]]
        context["workers"] = workers
        with patch.object(subprocess, "Popen", fake):
            states = run_workers(context, [10500, 10550], lambda: 0.0, sleeps.append)
        self.assertEqual([[r["label"] for r in s["results"]] for s in states], [["w1"], ["w2", "dev"]])
        self.assertEqual([s["offset"] for s in states], [10500, 10550])
        self.assertTrue(sleeps)
        self.assertEqual(run_workers(dict(context, workers=[[]]), None, lambda: 0.0, sleeps.append)[0]["offset"], None)


class RunSummaryTests(SplitBase):
    def start(self, project=PROJECT):
        root = self.tmp / "co"
        (root / ".process").mkdir(parents=True)
        (root / ".process/project.json").write_text(json.dumps(project))
        runs = self.tmp / "runs"
        runs.mkdir()
        cwd = os.getcwd()
        os.chdir(root)
        self.addCleanup(os.chdir, cwd)
        return runs

    def run_split(self, runs, exits, offsets=(10500, 10550), row="api", cap=2):
        fake = FakeProcesses(exits)
        with self.kit(heavy_cap=lambda project, environ: cap), patch.object(subprocess, "Popen", fake), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            code = self.ss["run"](row, str(runs / "r.jsonl"), list(offsets), {}, clock=lambda: 0.0, sleep=lambda s: None)
        return code, out.getvalue().splitlines(), json.loads((runs / "api.workers.json").read_text()), fake

    def test_the_build_gates_the_workers_and_every_worker_is_summed_into_the_last_line(self):
        runs = self.start()
        code, lines, report, fake = self.run_split(runs, {})
        self.assertEqual(code, 0)
        self.assertEqual(lines, ["w1: PASS api-w1 says 0", "w2: PASS api-w2 says 0",
                                 "suite-split: 2 workers, 2 passed, 0 failed, 0 blocked"])
        self.assertEqual([w["result"] for w in report["workers"]], ["PASS", "PASS"])
        self.assertEqual(report["build"]["result"], "PASS")
        self.assertEqual([name for name, _, _ in fake.started][0], "api-build")
        code, lines, report, _ = self.run_split(runs, {"api-w2": 2})
        self.assertEqual((code, lines[-1]), (1, "suite-split: 2 workers, 1 passed, 1 failed, 0 blocked"))
        code, lines, report, fake = self.run_split(runs, {"api-build": 4})
        self.assertEqual((code, lines), (1, ["suite-split: build FAIL (exit 4), no worker run"]))
        self.assertEqual(report["workers"], [])
        self.assertEqual([name for name, _, _ in fake.started], ["api-build"])

    def test_summarize_ranks_a_workers_steps_and_counts_each_worker_once(self):
        worker_result, summarize = self.ss["worker_result"], self.ss["summarize"]
        results = lambda *names: [{"result": name, "summary": name.lower()} for name in names]
        self.assertEqual([worker_result(results(*names)) for names in (("PASS", "PASS"), ("PASS", "FAIL", "BLOCKED"), ("PASS", "BLOCKED"))],
                         ["PASS", "FAIL", "BLOCKED"])
        context = {"row": "api", "record": str(self.tmp / "r.jsonl")}
        report = {"workers": []}
        states = [{"results": results("PASS", "PASS")}, {"results": results("BLOCKED")}, {"results": results("FAIL")}]
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(summarize(context, report, states), 1)
        self.assertEqual(out.getvalue().splitlines(), ["w1: PASS pass; pass", "w2: BLOCKED blocked", "w3: FAIL fail",
                                                       "suite-split: 3 workers, 1 passed, 1 failed, 1 blocked"])
        saved = json.loads((self.tmp / "api.workers.json").read_text())
        self.assertEqual([w["result"] for w in saved["workers"]], ["PASS", "BLOCKED", "FAIL"])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(summarize(context, {"workers": []}, states[:1]), 0)


class CoverageCheckTests(SplitBase):
    def trx(self, name, *results):
        body = "".join('<UnitTestResult testId="%s" testName="%s" outcome="%s"/>' % item for item in results)
        path = self.tmp / name
        path.write_text('<TestRun xmlns="%s"><Results>%s</Results></TestRun>' % (TRX[1:-1], body))
        return path

    def test_every_identity_must_occur_once_before_and_once_across_the_workers(self):
        coverage = self.ss["coverage"]
        self.assertEqual(coverage([("a", "A"), ("b", "B")], [[("b", "B")], [("a", "A")]]), [])
        self.assertEqual(coverage([("a", "A"), ("a", "A"), ("b", "B")], [[("a", "A"), ("a", "A")], [("c", "C")]]),
                         ["ambiguous: A (a) 2 times before the split", "repeated: A (a) 2 times across the workers",
                          "missing: B (b)", "extra: C (c)"])
        self.assertEqual(coverage([], []), [])

    def test_trx_manifests_read_executed_results_from_files_or_folders(self):
        read_trx, Refusal = self.ss["read_trx"], self.ss["Refusal"]
        one = self.trx("one.trx", ("1", "t1", "Passed"), ("2", "t2", "NotExecuted"), ("3", "t3", "Failed"))
        self.assertEqual(read_trx(str(one)), [("1", "t1"), ("3", "t3")])
        folder = self.tmp / "folder" / "deep"
        folder.mkdir(parents=True)
        self.trx("folder/deep/b.trx", ("b", "tb", "Passed"))
        self.trx("folder/a.trx", ("a", "ta", "Passed"))
        (self.tmp / "folder" / "note.txt").write_text("ignored")
        self.assertEqual(read_trx(str(self.tmp / "folder")), [("a", "ta"), ("b", "tb")])
        empty = self.tmp / "empty"
        empty.mkdir()
        broken = self.tmp / "broken.trx"
        broken.write_text("<not xml")
        noid = self.trx("noid.trx", ("", "t", "Passed"))
        for path, message in ((empty, "no TRX file at"), (broken, "can't be read as TRX"),
                              (self.tmp / "absent.trx", "no TRX file at|can't be read as TRX"), (noid, "has a result with no testId")):
            with self.subTest(path=path.name), self.assertRaisesRegex(Refusal, message):
                read_trx(str(path))

    def test_json_reports_and_listings_give_one_identity_per_run_test(self):
        read_report, read_list, listed, Refusal = (self.ss[k] for k in ("read_report", "read_list", "listed", "Refusal"))

        def spec(sid, title, *statuses, project="chromium"):
            return {"id": sid, "title": title, "file": "f.ts", "tests": [{"projectName": project, "results": [{"status": s} for s in statuses]}]}
        report = self.tmp / "report.json"
        report.write_text(json.dumps({"suites": [{"title": "top", "specs": [spec("s1", "one", "passed"), spec("s2", "skipped", "skipped"),
                                                                           {"id": "s3", "title": "bare"}],
                                                  "suites": [{"title": "inner", "specs": [spec("s4", "four", "failed", "passed", project="dev")]}]}]}))
        self.assertEqual(read_report(str(report)), [
            ("chromium s1", "[chromium] › f.ts › one"), ("dev s4", "[dev] › f.ts › inner › four"), ("dev s4", "[dev] › f.ts › inner › four")])
        for text in ("{", "[]", '{"suites": [1]}', '{"suites": [{"specs": [{"id": 1, "tests": [{"results": [{}]}]}]}]}'):
            report.write_text(text)
            with self.subTest(text=text), self.assertRaisesRegex(Refusal, "can't be read as a JSON report"):
                read_report(str(report))
        with self.assertRaisesRegex(Refusal, "can't be read as a JSON report"):
            read_report(str(self.tmp / "missing.json"))
        text = "Listing tests:\n  [chromium] › a.ts:1:2 › first test\n[dev] › b.ts:3:4 › second\nnoise\n  [x] no arrow\n"
        self.assertEqual(read_list(text), [("[chromium] › a.ts:1:2 › first test",) * 2, ("[dev] › b.ts:3:4 › second",) * 2])
        done = lambda code, out: subprocess.CompletedProcess([], code, out, "")
        with patch.object(subprocess, "run", return_value=done(0, text)) as run:
            self.assertEqual(len(listed(["pnpm", "e2e"], "/co", {"E": "1"})), 2)
        self.assertEqual(run.call_args.args[0], ["pnpm", "e2e", "--list"])
        with patch.object(subprocess, "run", return_value=done(3, "")), self.assertRaisesRegex(Refusal, "pnpm e2e --list exited 3"):
            listed(["pnpm", "e2e"], "/co", {})

    def test_check_compares_manifests_or_listings_and_reports_its_verdict(self):
        check, verdict = self.ss["check"], self.ss["verdict"]
        root = self.tmp / "co"
        (root / ".process").mkdir(parents=True)
        (root / ".process/project.json").write_text(json.dumps(PROJECT))
        before = self.trx("before.trx", ("1", "t1", "Passed"), ("2", "t2", "Passed"))
        w1, w2 = self.trx("w1.trx", ("1", "t1", "Passed")), self.trx("w2.trx", ("2", "t2", "Passed"))
        cwd = os.getcwd()
        os.chdir(root)
        self.addCleanup(os.chdir, cwd)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(check("api", str(before), [str(w1), str(w2)], False), 0)
            self.assertEqual(check("api", str(before), [str(w1)], False), 1)
        self.assertEqual(out.getvalue().splitlines(), ["suite-split: api: 2 tests, each run exactly once across 2 workers",
                                                       "missing: t2 (2)"])
        listing = "[chromium] › a.ts:1:1 › one\n[chromium] › b.ts:1:1 › two\n"
        calls = []

        def fake_run(argv, **options):
            calls.append(argv)
            shard = [w for w in argv if w.startswith("--shard=")]
            text = listing if not shard else listing.splitlines()[int(shard[0][8]) - 1] + "\n"
            text = "" if "--project=dev" in argv else text
            return subprocess.CompletedProcess(argv, 0, text, "")
        with self.kit(heavy_cap=lambda project, environ: 2), patch.object(subprocess, "run", fake_run), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(check("ui", None, [], True, {}), 0)
        self.assertIn("2 tests, each run exactly once across 3 workers", out.getvalue())
        self.assertEqual(calls[0], ["pnpm", "e2e", "--list"])
        with self.assertRaisesRegex(self.ss["Refusal"], "--list is for a row with a runner"), self.kit(heavy_cap=lambda p, e: 2):
            check("api", None, [], True, {})
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(verdict("r", [("a", "A")], [[("a", "A")]]), 0)
        self.assertIn("1 tests, each run exactly once across 1 workers", out.getvalue())


class CommandLineTests(SplitBase):
    def test_arguments_are_parsed_into_run_and_check_commands_or_refused(self):
        main, offsets_of = self.ss["main"], self.ss["offsets_of"]
        self.assertEqual(offsets_of("10500,10550"), [10500, 10550])
        for bad, message in (("x", "usage: suite-split"), ("10500,10500", "distinct reviewer-band offsets"),
                             ("10501", "distinct reviewer-band offsets"), ("", "usage: suite-split")):
            with self.subTest(bad=bad), self.assertRaisesRegex(self.ss["Refusal"], message):
                offsets_of(bad)
        seen = []
        with self.globals(run=lambda row, record, offsets: seen.append(("run", row, record, offsets)) or 0,
                          check=lambda row, before, workers, use_list: seen.append(("check", row, before, workers, use_list)) or 1):
            self.assertEqual(main(["run", "--row", "api", "--record", "r.jsonl"]), 0)
            self.assertEqual(main(["run", "--row", "api", "--record", "r.jsonl", "--offsets", "10500"]), 0)
            self.assertEqual(main(["check", "--row", "api", "--list"]), 1)
            self.assertEqual(main(["check", "--row", "api", "--before", "b", "--worker", "w1", "--worker", "w2"]), 1)
        self.assertEqual(seen, [("run", "api", "r.jsonl", None), ("run", "api", "r.jsonl", [10500]),
                                ("check", "api", None, [], True), ("check", "api", "b", ["w1", "w2"], False)])
        usage = []
        for args in ([], ["run"], ["run", "--row"], ["go", "--row", "api"], ["run", "--rows", "api"],
                     ["run", "--row", "api"], ["run", "--row", "api", "--record", "r", "--offsets"],
                     ["run", "--row", "api", "--record", "r", "--bogus", "1"], ["check", "--row", "api"],
                     ["check", "--row", "api", "--before", "b"], ["check", "--row", "api", "--before", "b", "--worker"],
                     ["check", "--row", "api", "--before", "b", "--other", "w"],
                     ["check", "--row", "api", "--before", "b", "--worker", "w", "x"]):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(main(args), 2)
                usage.append(err.getvalue())
        self.assertTrue(all(line.startswith("usage: suite-split") for line in usage))


if __name__ == "__main__":
    unittest.main()
