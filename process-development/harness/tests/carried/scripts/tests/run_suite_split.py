"""Tests for ../suite-split.py, which runs one of Codex's slowest full matrix rows as workers inside its one row and
checks that every test ran exactly once across them (#2105). The coverage tests include CLI checks on private TRX files. The run tests
run run() in a temporary git checkout whose heavy wrapper and test environment are stand-ins that keep their
contracts, with the real row-timing and the real sql-lease.py over synthetic pools in a temporary lease folder; the
configuration test loads web's test configuration with node, which starts no server and runs no test. No test runs
a matrix row, a container, the machine's own lock or lease folder, or a test suite.

Usage: python3 -I -B run_suite_split.py
"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
# G5: L2 -> ../suite-split.py:L428-L465,L492-L531
sys.dont_write_bytecode = True
here = os.path.dirname(os.path.abspath(__file__))
KIT = os.path.realpath(os.path.join(here, "..", ".."))
ROOT = os.path.dirname(KIT)
script = os.path.join(here, "..", "suite-split.py")
spec = importlib.util.spec_from_file_location("suite_split", script)
split = importlib.util.module_from_spec(spec)
spec.loader.exec_module(split)
with open(os.path.join(KIT, "project.json"), encoding="utf-8") as f:
    PROJECT = json.load(f)
IDENTITY, WORKER, E2E = "dotnet-test-identity-sql", "dotnet-test-payments-controlled-worker", "pnpm-test-e2e"
IDENTITY_TARGET = ["api/test/Api.Identity.Tests/Api.Identity.Tests.csproj", "-p:EnableLocalSqlIntegrationTests=true"]
WORKER_TARGET = ["api/test/Api.Payments.Tests/Api.Payments.Tests.csproj", "-p:EnableControlledWorkerTests=true"]
IDENTITY_CLASSES = ["LocalGroupsSqlTests", "SetupFailureMessageTests", "SqlGroupsStateTests",
                    "LocalGroupsDeliveryUpgradeTests", "LocalContactCheckpointUpgradeTests",
                    "LocalContactCheckpointUpgradeRefusalTests", "LocalContactRowVersionActualPlanTests",
                    "LocalContactRegistrationIndexUpgradeTests", "LocalContactRegistrationIndexRefusalTests",
                    "LocalContactRegistrationForeignKeyActualPlanTests", "LocalPaymentsSwitchStageTests"]
RUNNER = ["pnpm", "--filter", "web", "exec", "node", "scripts/playwright.mjs"]
FOLDER = ".row-manifests/run-a"
E2E_SPLIT = PROJECT["codex"].get("splitRows", {}).get(E2E, {})  # missing: each test that needs it fails on its own
SERVERS = next(iter(E2E_SPLIT.get("servers", {}).get("shard", {"": ""})))
MANIFEST = E2E_SPLIT.get("manifest", "")


def term(name):
    return "FullyQualifiedName~Api.Identity.Tests.%s." % name


def matrix_entry(project, row):
    return next(entry for entry in project["matrix"] if entry["id"] == row)


def worker_argv(target, k, *filter_words):
    return (["dotnet", "test"] + target + ["--no-build"] + list(filter_words)
            + ["--logger", "trx", "--results-directory", "%s/%s.w%d" % (FOLDER, IDENTITY if target == IDENTITY_TARGET
                                                                          else WORKER, k)])


class SplitRowsTests(unittest.TestCase):
    """codex.splitRows holds exactly the three suites the product owner named (criteria 1 and 8)."""

    def test_the_three_named_suites_split_and_no_other(self):
        self.assertEqual([IDENTITY, WORKER, E2E], list(PROJECT["codex"]["splitRows"]))
# G5: L68 -> L69 ../suite-split.py:L160-L185 ../suite-split.py:L134-L135,L163-L173
    def test_the_controlled_worker_classes_are_its_test_files(self):
        folder = os.path.join(ROOT, "api", "test", "Api.Payments.Tests", "ControlledWorkers")
        # Fixed-host tests run in the complement together, on one worker. They cannot be dealt to other CLR hosts.
        found = []
        for name in os.listdir(folder):
            if name.endswith("Tests.cs"):
                with open(os.path.join(folder, name), encoding="utf-8") as source:
                    if '[Collection("Controlled worker")]' not in source.read():
                        found.append("Api.Payments.Tests." + name[:-3])
        found.sort()
        self.assertEqual(found, PROJECT["codex"]["splitRows"][WORKER]["classes"])


class DealTests(unittest.TestCase):
    """Class terms are dealt in order, term i to worker i mod n."""

    def test_terms_are_dealt_in_order(self):
        self.assertEqual([["a", "d", "g"], ["b", "e"], ["c", "f"]], split.deal(list("abcdefg"), 3))


class PartsTests(unittest.TestCase):
    """parts() on the real project.json, two workers (the Codex heavy cap), as literal argument lists (criterion 1)."""

    def test_identity_sql_deals_its_eleven_filter_classes_six_and_five(self):
        build, workers = split.dotnet_parts(PROJECT["codex"]["splitRows"][IDENTITY], matrix_entry(PROJECT, IDENTITY),
                                            IDENTITY, 2, FOLDER)
        first = "|".join(term(name) for name in ["LocalGroupsSqlTests", "SqlGroupsStateTests",
                                                 "LocalContactCheckpointUpgradeTests",
                                                 "LocalContactRowVersionActualPlanTests",
                                                 "LocalContactRegistrationIndexRefusalTests",
                                                 "LocalPaymentsSwitchStageTests"])
        second = "|".join(term(name) for name in ["SetupFailureMessageTests", "LocalGroupsDeliveryUpgradeTests",
                                                  "LocalContactCheckpointUpgradeRefusalTests",
                                                  "LocalContactRegistrationIndexUpgradeTests",
                                                  "LocalContactRegistrationForeignKeyActualPlanTests"])
        self.assertEqual((["dotnet", "build"] + IDENTITY_TARGET,
                          [[worker_argv(IDENTITY_TARGET, 1, "--filter", first)],
                           [worker_argv(IDENTITY_TARGET, 2, "--filter", second)]]),
                         (build["argv"], [[each["argv"] for each in worker] for worker in workers]))

    def test_controlled_worker_gives_the_last_worker_every_test_the_others_dont_take(self):
        filters = split.class_filters(["N.A", "N.B", "N.C", "N.D", "N.E"], 3)
        self.assertEqual(["FullyQualifiedName~N.A.|FullyQualifiedName~N.D.", "FullyQualifiedName~N.B.|FullyQualifiedName~N.E.",
                          "FullyQualifiedName!~N.A.&FullyQualifiedName!~N.D.&FullyQualifiedName!~N.B.&"
                          + "FullyQualifiedName!~N.E."], filters)

    def test_controlled_worker_on_the_real_project_builds_once_and_splits_in_two(self):
        build, workers = split.dotnet_parts(PROJECT["codex"]["splitRows"][WORKER], matrix_entry(PROJECT, WORKER),
                                            WORKER, 2, FOLDER)
        names = PROJECT["codex"]["splitRows"][WORKER]["classes"]
        include = "|".join("FullyQualifiedName~%s." % name for name in names[0::2])
        exclude = "&".join("FullyQualifiedName!~%s." % name for name in names[0::2])
        paired = PROJECT["codex"]["splitRows"][WORKER]["paired"]
        ordinary = lambda term: "(" + term + ")&FullyQualifiedName!=" + paired["test"]
        self.assertEqual((["dotnet", "build"] + WORKER_TARGET, [[worker_argv(WORKER_TARGET, 1, "--filter", ordinary(include))],
                         [worker_argv(WORKER_TARGET, 2, "--filter", ordinary(exclude)), ["bash", paired["driver"]]]]),
                         (build["argv"], [[each["argv"] for each in worker] for worker in workers]))

    def test_e2e_builds_once_shards_chromium_and_runs_the_dev_project_in_worker_one(self):
        build, workers = split.runner_parts(E2E_SPLIT, E2E, 2, FOLDER, "/checkout")
        manifest = lambda name: "/checkout/%s/pnpm-test-e2e.%s.json" % (FOLDER, name)
        self.assertEqual((["pnpm", "build"], [
            [("w1", RUNNER + ["--project=chromium", "--shard=1/2"], {SERVERS: "production", MANIFEST: manifest("w1")}),
             ("dev", RUNNER + ["--project=chromium-dev"], {SERVERS: "development", MANIFEST: manifest("dev")})],
            [("w2", RUNNER + ["--project=chromium", "--shard=2/2"], {SERVERS: "production", MANIFEST: manifest("w2")})]]),
            (build["argv"], [[(each["label"], each["argv"], each["environment"]) for each in worker]
                             for worker in workers]))

    def test_no_worker_is_left_without_a_filter_when_there_are_more_workers_than_classes(self):
        _, workers = split.parts(PROJECT, IDENTITY, 12, FOLDER)
        self.assertEqual((11, True), (len(workers), all("--filter" in worker[0]["argv"] for worker in workers)))


class RealSplitStructureTests(unittest.TestCase):
    """On the real project.json, each class term parts() gives is in exactly one worker, and the controlled-worker
    complement excludes exactly the others' classes (criterion 3's structural check, no run needed)."""

    def test_each_identity_class_is_in_exactly_one_worker(self):
        shares = [text.split("|") for text in split.term_filters(matrix_entry(PROJECT, IDENTITY)["command"], 2)]
        found = sorted(item for share in shares for item in share)
        self.assertEqual(sorted(term(name) for name in IDENTITY_CLASSES), found)

    def test_the_complement_excludes_exactly_the_classes_worker_one_takes(self):
        first, last = split.filters(PROJECT["codex"]["splitRows"][WORKER], matrix_entry(PROJECT, WORKER)["command"], 2)
        taken = [item[len("FullyQualifiedName~"):] for item in first.split("|")]
        self.assertEqual(taken, [item[len("FullyQualifiedName!~"):] for item in last.split("&")])


class WholeTests(unittest.TestCase):
    """whole(): the split row unsplit, as the matrix gives it, with only its manifest added."""

    def test_dotnet_rows_add_only_the_trx_logger_and_folder(self):
        command = [entry for entry in PROJECT["matrix"] if entry["id"] == IDENTITY][0]["command"]
        self.assertEqual((command + ["--logger", "trx", "--results-directory", FOLDER + "/" + IDENTITY + ".whole"], {}),
                         split.whole(PROJECT, IDENTITY, FOLDER))

    def test_e2e_adds_only_the_manifest_variable(self):
        self.assertEqual((["pnpm", "test:e2e"], {MANIFEST: "/checkout/%s/pnpm-test-e2e.whole.json" % FOLDER}),
                         split.whole(PROJECT, E2E, FOLDER, "/checkout"))


A, B, C = ("id-a", "Suite.a"), ("id-b", "Suite.b"), ("id-c", "Suite.c")


class CoverageTests(unittest.TestCase):
    """coverage(): unique in before, unique across the workers, and the same set (criterion 2)."""

    def check_manifests(self, before, workers):
        with tempfile.TemporaryDirectory() as folder:
            command = [os.path.join(KIT, "scripts", "suite-split"), "check", "--row", IDENTITY,
                       "--before", trx(os.path.join(folder, "before.trx"), before)]
            for index, worker in enumerate(workers):
                command.extend(["--worker", trx(os.path.join(folder, "worker-%d.trx" % index), worker)])
            result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
            return result.returncode, result.stdout.splitlines(), result.stderr

    def test_unique_and_equal_passes(self):
        self.assertEqual([], split.coverage([A, B, C], [[A, C], [B]]))

    def test_a_test_twice_in_one_worker_is_repeated(self):
        self.assertEqual((1, ["repeated: Suite.a (id-a) 2 times across the workers"], ""),
                         self.check_manifests([A, B], [[A, A], [B]]))

    def test_a_test_in_two_workers_is_repeated(self):
        self.assertEqual(["repeated: Suite.a (id-a) 2 times across the workers"],
                         split.coverage([A, B], [[A], [A, B]]))

    def test_a_dropped_test_is_missing_and_an_unknown_one_extra(self):
        self.assertEqual((1, ["missing: Suite.b (id-b)", "extra: Suite.c (id-c)"], ""),
                         self.check_manifests([A, B], [[A], [C]]))

    def test_an_ambiguous_baseline_fails_even_when_the_workers_match_it(self):
        self.assertEqual(["ambiguous: Suite.a (id-a) 2 times before the split",
                          "repeated: Suite.a (id-a) 2 times across the workers"],
                         split.coverage([A, A], [[A], [A]]))


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def trx(path, results):
    """A TRX file of (testId, testName[, outcome]) results."""
    rows = "".join('<UnitTestResult testId="%s" testName="%s" outcome="%s" />' % (item + ("Passed",))[:3]
                   for item in results)
    return write(path, '<?xml version="1.0" encoding="utf-8"?><TestRun xmlns="http://microsoft.com/schemas/'
                       'VisualStudio/TeamTest/2010"><Results>%s</Results></TestRun>' % rows)


def report(path, tests):
    """A JSON report of (project, file, spec id, title, status) tests, each spec inside a describe block."""
    suites = {}
    for project, file, identity, title, status in tests:
        spec = {"title": title, "id": identity, "file": file,
                "tests": [{"projectName": project, "results": [{"status": status}]}]}
        suites.setdefault(file, []).append(spec)
    data = {"suites": [{"title": file, "file": file, "specs": [], "suites": [{"title": "group", "file": file,
                                                                              "specs": specs}]}
                       for file, specs in suites.items()]}
    return write(path, json.dumps(data))


class ReaderTests(unittest.TestCase):
    """The TRX, JSON report and --list readers."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

    def test_two_theory_cases_with_one_display_name_are_two_identities(self):
        path = trx(os.path.join(self.tmp, "a.trx"), [("t1", "Suite.case(x: 1)"), ("t2", "Suite.case(x: 1)")])
        self.assertEqual([("t1", "Suite.case(x: 1)"), ("t2", "Suite.case(x: 1)")], split.read_trx(path))

    def test_unexecuted_results_are_not_counted(self):
        path = trx(os.path.join(self.tmp, "a.trx"), [("t1", "a"), ("t2", "b", "NotExecuted")])
        self.assertEqual([("t1", "a")], split.executed(split.trx_results(path), path))

    def test_a_results_folder_is_read_whole(self):
        trx(os.path.join(self.tmp, "w1", "x.trx"), [("t1", "a")])
        trx(os.path.join(self.tmp, "w1", "y.trx"), [("t2", "b")])
        self.assertEqual([("t1", "a"), ("t2", "b")], split.read_trx(os.path.join(self.tmp, "w1")))

    def test_the_json_report_counts_each_result_that_ran_with_its_project(self):
        path = report(os.path.join(self.tmp, "r.json"), [("chromium", "a.spec.ts", "s1", "one", "passed"),
                                                         ("chromium-dev", "dev/b.spec.ts", "s2", "two", "failed"),
                                                         ("chromium", "a.spec.ts", "s3", "three", "skipped")])
        self.assertEqual([("chromium s1", "[chromium] › a.spec.ts › group › one"),
                          ("chromium-dev s2", "[chromium-dev] › dev/b.spec.ts › group › two")],
                         split.read_report(path))

    def test_the_list_reader_ignores_the_header_and_total(self):
        text = "Listing tests:\n  [chromium] › a.spec.ts:3:1 › one\n  [chromium-dev] › dev/b.spec.ts:4:1 › two\nTotal: 2 tests in 2 files\n"
        self.assertEqual(["[chromium] › a.spec.ts:3:1 › one", "[chromium-dev] › dev/b.spec.ts:4:1 › two"],
                         [identity for identity, _ in split.read_list(text)])


def identity_results(*names):
    return [("id-%s-%d" % (name, case), "Api.Identity.Tests.%s.Case%d" % (name, case)) for name in names
            for case in (1, 2)]


class CheckTests(unittest.TestCase):
    """suite-split check against bad splits and a good one, through main() at the checkout's root (criterion 3)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        previous = os.getcwd()
        os.chdir(ROOT)
        self.addCleanup(os.chdir, previous)

    def check(self, row, before, workers):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = split.main(["check", "--row", row, "--before", before] + [word for path in workers
                                                                            for word in ("--worker", path)])
        return code, out.getvalue().splitlines(), err.getvalue()

    def trx_check(self, before, *workers):
        paths = [trx(os.path.join(self.tmp, "w%d.trx" % k), results) for k, results in enumerate(workers, 1)]
        return self.check(IDENTITY, trx(os.path.join(self.tmp, "before.trx"), before), paths)

    def test_a_worker_that_leaves_out_a_class_fails_missing(self):
        everything = identity_results(*IDENTITY_CLASSES)
        first = identity_results(*IDENTITY_CLASSES[0::2])
        second = identity_results(*[name for name in IDENTITY_CLASSES[1::2] if name != "LocalGroupsDeliveryUpgradeTests"])
        code, lines, _ = self.trx_check(everything, first, second)
        self.assertEqual((1, ["missing: Api.Identity.Tests.LocalGroupsDeliveryUpgradeTests.Case1 "
                              + "(id-LocalGroupsDeliveryUpgradeTests-1)",
                              "missing: Api.Identity.Tests.LocalGroupsDeliveryUpgradeTests.Case2 "
                              + "(id-LocalGroupsDeliveryUpgradeTests-2)"]), (code, lines))

    def test_a_class_in_both_workers_fails_repeated(self):
        first = identity_results(*IDENTITY_CLASSES[0::2])
        second = identity_results(*(IDENTITY_CLASSES[1::2] + ["LocalGroupsSqlTests"]))
        code, lines, _ = self.trx_check(identity_results(*IDENTITY_CLASSES), first, second)
        self.assertEqual((1, ["repeated: Api.Identity.Tests.LocalGroupsSqlTests.Case1 (id-LocalGroupsSqlTests-1) 2 "
                              + "times across the workers",
                              "repeated: Api.Identity.Tests.LocalGroupsSqlTests.Case2 (id-LocalGroupsSqlTests-2) 2 "
                              + "times across the workers"]), (code, lines))

    def test_a_theory_case_run_twice_in_place_of_its_twin_fails(self):
        twins = [("t1", "Suite.case(x: 1)"), ("t2", "Suite.case(x: 1)")]
        code, lines, _ = self.trx_check(twins, [twins[0]], [twins[0]])
        self.assertEqual((1, ["repeated: Suite.case(x: 1) (t1) 2 times across the workers",
                              "missing: Suite.case(x: 1) (t2)"]), (code, lines))

    def test_the_real_shape_passes_and_names_the_count(self):
        twins = [("t1", "Suite.case(x: 1)"), ("t2", "Suite.case(x: 1)")]
        code, lines, _ = self.trx_check(twins, [twins[0]], [twins[1]])
        self.assertEqual((0, ["suite-split: %s: 2 tests, each run exactly once across 2 workers" % IDENTITY]),
                         (code, lines))

    def test_an_ambiguous_baseline_fails(self):
        code, lines, _ = self.trx_check([A, A], [A], [A])
        self.assertEqual((1, ["ambiguous: Suite.a (id-a) 2 times before the split",
                              "repeated: Suite.a (id-a) 2 times across the workers"]), (code, lines))

    def test_e2e_reports_that_lost_a_test_or_ran_one_in_two_shards_fail(self):
        one, two = ("chromium", "a.spec.ts", "s1", "one", "passed"), ("chromium", "b.spec.ts", "s2", "two", "passed")
        before = report(os.path.join(self.tmp, "before.json"), [one, two])
        lost = self.check(E2E, before, [report(os.path.join(self.tmp, "l1.json"), [one]),
                                        report(os.path.join(self.tmp, "l2.json"), [])])
        twice = self.check(E2E, before, [report(os.path.join(self.tmp, "t1.json"), [one, two]),
                                         report(os.path.join(self.tmp, "t2.json"), [two])])
        self.assertEqual(((1, ["missing: [chromium] › b.spec.ts › group › two (chromium s2)"]),
                          (1, ["repeated: [chromium] › b.spec.ts › group › two (chromium s2) 2 times across the "
                               "workers"])), (lost[:2], twice[:2]))

    def test_a_manifest_that_cant_be_read_exits_2(self):
        code, lines, err = self.check(IDENTITY, os.path.join(self.tmp, "none.trx"), [os.path.join(self.tmp, "x.trx")])
        self.assertEqual((2, []), (code, lines))
        self.assertIn("suite-split: no TRX file at", err)


LISTER = r'''import sys
# The runner's stand-in: --list prints the tests its --project and --shard select, from TESTS in tests.json.
args = sys.argv[1:]
import json
tests = json.load(open("tests.json"))
project = next((a.split("=", 1)[1] for a in args if a.startswith("--project=")), None)
shard = next((a.split("=", 1)[1] for a in args if a.startswith("--shard=")), None)
chosen = [t for t in tests if project in (None, t[0])]
if shard:
    k, n = map(int, shard.split("/"))
    chosen = chosen[k - 1::n]
print("Listing tests:")
for t in chosen:
    print("  [%s] › %s" % tuple(t))
print("Total: %d tests" % len(chosen))
'''


class ListCheckTests(unittest.TestCase):
    """check --list compares the runner's --list unsplit with each worker's, with a runner stand-in."""

    def make(self, tests, lister=LISTER):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        write(os.path.join(self.root, "lister.py"), lister)
        write(os.path.join(self.root, "tests.json"), json.dumps(tests))
        e2e = dict(E2E_SPLIT, runner=[sys.executable, "lister.py"])
        write(os.path.join(self.root, ".process", "project.json"), json.dumps(
            {"matrix": [{"id": E2E, "command": ["true"]}], "codex": {"heavyRows": 2, "splitRows": {E2E: e2e}},
             "heavyRuns": {"slots": 3}}))
        settings = os.path.join(self.root, "settings")
        write(os.path.join(settings, "heavy-lock.json"), json.dumps({"slots": 5}))
        previous = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = split.check(E2E, None, [], True, dict(os.environ, DIRECTOR_SETTINGS_DIR=settings))
        return code, out.getvalue().splitlines()

    def test_the_shards_and_the_dev_run_list_each_test_once(self):
        tests = [["chromium", "a.spec.ts:1:1 › one"], ["chromium", "a.spec.ts:2:1 › two"],
                 ["chromium", "b.spec.ts:1:1 › three"], ["chromium-dev", "dev/c.spec.ts:1:1 › four"]]
        self.assertEqual((0, ["suite-split: %s: 4 tests, each run exactly once across 3 workers" % E2E]),
                         self.make(tests))
        settings = os.path.join(self.root, "cli-settings")
        write(os.path.join(settings, "heavy-lock.json"), json.dumps({"slots": 2}))
        command = [os.path.join(KIT, "scripts", "suite-split"), "check", "--row", E2E, "--list"]
        result = subprocess.run(command, cwd=self.root, env=dict(os.environ, DIRECTOR_SETTINGS_DIR=settings),
                                text=True, capture_output=True, timeout=20)
        self.assertEqual((0, ["suite-split: %s: 4 tests, each run exactly once across 2 workers" % E2E]),
                         (result.returncode, result.stdout.splitlines()), result.stderr)

    def test_a_shard_that_lists_a_test_twice_fails(self):
        tests = [["chromium", "a.spec.ts:1:1 › one"], ["chromium-dev", "dev/c.spec.ts:1:1 › four"]]
        doubled = LISTER.replace('chosen = chosen[k - 1::n]', 'chosen = chosen if k == 1 else chosen[k - 1::n] + chosen[:1]')
        code, lines = self.make(tests, doubled)
        self.assertEqual((1, ["repeated: [chromium] › a.spec.ts:1:1 › one ([chromium] › a.spec.ts:1:1 › one) 2 times "
                              "across the workers"]), (code, lines))

# G5: L425-L427 -> L428 L428-L434
WRAPPER = r'''import json, os, sys, time
# The heavy wrapper's stand-in: drops --pool <name> --port-offset <n>; runs a dotnet or pnpm command as a stand-in that
# logs its words, its offset, its pool and its environment to SPLIT_LOG, holds for SPLIT_SECONDS and exits with the
# code of the first SPLIT_EXITS text its words hold (else 0); execs any other command.
args, offset = sys.argv[1:], None
if args[:1] == ["--pool"]:
    offset, args = args[3], args[4:]
if args[0] in ("dotnet", "pnpm"):
    behaviors = json.load(open(os.environ["SPLIT_BEHAVIORS"]))
    entry = {"argv": args, "offset": offset, "pool": os.environ.get("POOL"),
             "environment": {name: os.environ.get(name) for name in behaviors.get("show", ())}, "start": time.time()}
    time.sleep(behaviors.get("seconds", 0.3))
    entry["end"] = time.time()
    code = next((code for text, code in behaviors.get("exits", {}).items() if text in " ".join(args)), 0)
    with open(os.environ["SPLIT_LOG"], "a") as f:
        f.write(json.dumps(entry) + "\n")
    print("%s exited %d" % (args[1], code))
    sys.exit(code)
os.execv(args[0], args)
'''
# The start of every test-environment stand-in (#2640): the round fixture test-environment provisions, a run folder in
# the checkout whose clone is the checkout itself and whose private fixture/environment.json is empty, named in
# the fixture run variable so row-runner's on-fixture step runs the worker.
FIXTURE_PRELUDE = r'''import os as _os, tempfile as _tempfile
_run = _tempfile.mkdtemp(dir=_os.getcwd())
_os.symlink(_os.getcwd(), _os.path.join(_run, "clone"))
_os.mkdir(_os.path.join(_run, "fixture"), 0o700)
with open(_os.open(_os.path.join(_run, "fixture", "environment.json"), _os.O_WRONLY | _os.O_CREAT, 0o600), "w") as _f:
    _f.write("{}")
_os.environ["PROCESS_FIXTURE_RUN_DIRECTORY"] = _run
'''
ENVIRONMENT = FIXTURE_PRELUDE + r'''import os, subprocess, sys
# test-environment's stand-in: train --task <label> <command>... leases a pool with the real sql-lease (no wait): every
# pool held is 13, nothing run; the command's failure 16; else 0. Two first leases at once in a new repository can
# fail to open sql-lease's admission lock (exit 2, nothing run), a race of sql-lease's own; that attempt is retried.
args = sys.argv[1:]
lease = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "sql-lease")
for attempt in range(3):
    found = subprocess.run([lease, "run", "--task", args[2]] + args[3:], stderr=subprocess.PIPE, universal_newlines=True)
    sys.stderr.write(found.stderr)
    if not (found.returncode == 2 and "lock can't be opened" in found.stderr):
        break
code = found.returncode
sys.exit(13 if code == 3 else 0 if code == 0 else 16)
'''


class Checkout(unittest.TestCase):
    """A temporary git checkout with the given split row, the real kit scripts the run uses, and stand-ins for the
    heavy wrapper and test-environment; run() runs there in this process."""

    def make(self, row, entry, sql=False, slots=5, pools=2, behaviors=None):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.row, kit = row, split.runner()
        for name in ("row-timing", "row-timing.py", "sql-lease", "sql-lease.py", "heavy-lock", "heavy-lock.py",
                     "row-runner", "row-runner.py", "qa-matrix.py"):
            write(os.path.join(self.root, ".process", "scripts", name), "")
            shutil.copy2(os.path.join(KIT, "scripts", name), os.path.join(self.root, ".process", "scripts", name))
        project = {"matrix": [dict(entry, id=row, heavy=True)], "codex": {"heavyRows": 2, "splitRows": {row: entry.get(
            "split", {})}}, "heavyRuns": {"slots": 3, "wrapper": "tools/split-wrapper"}, "matrixFixture": {"rows": [row] if sql else []},
                   "sqlPools": {"pools": ["pool-%d" % k for k in range(1, pools + 1)], "variable": "POOL",
                                "namePattern": "^[a-z0-9][a-z0-9-]{0,31}$", "leaseDir": os.path.join(self.root, "leases")}}
        project["matrix"][0].pop("split", None)
        write(os.path.join(self.root, ".process", "project.json"), json.dumps(project))
        for name, text in (("tools/split-wrapper", WRAPPER), (kit["TEST_ENVIRONMENT"], ENVIRONMENT)):
            write(os.path.join(self.root, name), "#!%s\n%s" % (sys.executable, text))
            os.chmod(os.path.join(self.root, name), 0o755)
        self.settings = os.path.join(self.root, "settings")
        write(os.path.join(self.settings, "heavy-lock.json"), json.dumps({"slots": slots}))
        self.log = os.path.join(self.root, "split.log")
        write(os.path.join(self.root, "behaviors.json"), json.dumps(behaviors or {}))
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "init", "-q"], cwd=self.root)
        # one free call first makes the lease and admission folders, which two first leases at once can race to make
        subprocess.run([os.path.join(self.root, ".process", "scripts", "sql-lease"), "free"], stdout=subprocess.DEVNULL,
                       env=dict(os.environ, DIRECTOR_SETTINGS_DIR=self.settings))
        self.record = os.path.join(self.root, "run", "timing.jsonl")
        os.makedirs(os.path.dirname(self.record))

    def run_split(self, offsets=None):
        previous = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        environ = dict(os.environ, DIRECTOR_SETTINGS_DIR=self.settings, SPLIT_LOG=self.log,
                       SPLIT_BEHAVIORS=os.path.join(self.root, "behaviors.json"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = split.run(self.row, self.record, offsets, environ)
        return code, out.getvalue().splitlines()

    def ran(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return [json.loads(line) for line in f.read().splitlines()]


E2E_ENTRY = {"command": ["pnpm", "test:e2e"], "split": dict(E2E_SPLIT, runner=["pnpm", "exec", "runner"])}
DOTNET_ENTRY = {"command": ["dotnet", "test", "t.csproj", "--filter", "FullyQualifiedName~N.A.|FullyQualifiedName~N.B."]}


class E2eRunTests(Checkout):
    """An e2e split runs its build once before every worker, each worker on its own offset and slot, and only one
    worker's run with the development server (criteria 5 and 6)."""

    def test_one_build_then_two_shards_on_distinct_offsets_and_one_dev_run(self):
        self.make(E2E, E2E_ENTRY, behaviors={"show": [SERVERS]})
        code, lines = self.run_split([10500, 10550])
        found = self.ran()
        build = [entry for entry in found if entry["argv"] == ["pnpm", "build"]]
        steps = [entry for entry in found if entry["argv"] != ["pnpm", "build"]]
        shards = sorted((entry["argv"][-1], entry["offset"]) for entry in steps if entry["argv"][-1].startswith("--shard"))
        self.assertEqual((0, "suite-split: 2 workers, 2 passed, 0 failed, 0 blocked", 1, "10500",
                          [("--shard=1/2", "10500"), ("--shard=2/2", "10550")], ["development"], True),
                         (code, lines[-1], len(build), build[0]["offset"], shards,
                          [entry["environment"][SERVERS] for entry in steps if entry["environment"][SERVERS] != "production"],
                          all(build[0]["end"] <= entry["start"] for entry in steps)))

    def test_a_machine_with_one_development_slot_runs_one_worker(self):
        self.make(E2E, E2E_ENTRY, slots=2)
        code, lines = self.run_split([10500])
        self.assertEqual((0, "suite-split: 1 workers, 1 passed, 0 failed, 0 blocked"), (code, lines[-1]))

    def test_a_failed_shard_fails_the_row_and_the_other_workers_still_run(self):
        self.make(E2E, E2E_ENTRY, behaviors={"exits": {"--shard=2/2": 1}})
        code, lines = self.run_split([10500, 10550])
        self.assertEqual((1, "w2: FAIL exec exited 1", "suite-split: 2 workers, 1 passed, 1 failed, 0 blocked", 3),
                         (code, lines[1], lines[-1], len(self.ran()) - 1))

    def test_a_build_that_fails_runs_no_worker(self):
        self.make(E2E, E2E_ENTRY, behaviors={"exits": {"build": 1}})
        code, lines = self.run_split([10500, 10550])
        self.assertEqual((1, ["suite-split: build FAIL (exit 1), no worker run"], 1), (code, lines, len(self.ran())))

    def test_without_its_offsets_the_run_is_refused(self):
        self.make(E2E, E2E_ENTRY)
        err = io.StringIO()
        previous = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        with contextlib.redirect_stderr(err):
            code = split.main(["run", "--row", E2E, "--record", self.record])
        self.assertEqual((2, []), (code, self.ran()))


class SqlRunTests(Checkout):
    """Each SQL worker leases its own pool through test-environment with the real sql-lease; a refused worker hasn't
    run and runs once later; every pool is free after the run (criterion 7)."""

    def setUp(self):
        kit = split.runner()
        retry = kit["RETRY"]
        kit["RETRY"] = 0.2
        self.addCleanup(kit.__setitem__, "RETRY", retry)

    def free(self):
        found = subprocess.run([os.path.join(self.root, ".process", "scripts", "sql-lease"), "free"],
                               env=dict(os.environ, DIRECTOR_SETTINGS_DIR=self.settings), stdout=subprocess.PIPE,
                               universal_newlines=True)
        return found.stdout.strip()

    def test_two_workers_hold_different_pools_at_once(self):
        self.make("sql-row", DOTNET_ENTRY, sql=True, behaviors={"seconds": 1.0})
        code, lines = self.run_split()
        workers = [entry for entry in self.ran() if entry["argv"][1] == "test"]
        overlap = workers[0]["start"] < workers[1]["end"] and workers[1]["start"] < workers[0]["end"]
        self.assertEqual((0, 2, True, None, "free: 2 of 2 pools"),
                         (code, len({entry["pool"] for entry in workers}), overlap,
                          [entry for entry in self.ran() if entry["argv"][1] == "build"][0]["pool"], self.free()))

    def test_with_one_pool_the_second_worker_is_refused_then_runs_once_after_the_first(self):
        self.make("sql-row", DOTNET_ENTRY, sql=True, pools=1, behaviors={"seconds": 0.6})
        code, lines = self.run_split()
        workers = sorted((entry for entry in self.ran() if entry["argv"][1] == "test"), key=lambda e: e["start"])
        filters = sorted(entry["argv"][entry["argv"].index("--filter") + 1] for entry in workers)
        self.assertEqual((0, ["FullyQualifiedName~N.A.", "FullyQualifiedName~N.B."], True, "free: 1 of 1 pools"),
                         (code, filters, workers[0]["end"] <= workers[1]["start"], self.free()))

    def test_a_worker_whose_environment_fails_before_it_runs_is_blocked(self):
        self.make("sql-row", DOTNET_ENTRY, sql=True)
        kit = split.runner()
        with open(os.path.join(self.root, kit["TEST_ENVIRONMENT"]), "w") as f:
            f.write("#!%s\n" % sys.executable + FIXTURE_PRELUDE + "import sys\nif 'sql-row-w2' in sys.argv:\n"
                    "    sys.exit(31)\nimport os\nos.execv(sys.argv[4], sys.argv[4:])\n")
        code, lines = self.run_split()
        self.assertEqual((1, "suite-split: 2 workers, 1 passed, 0 failed, 1 blocked"), (code, lines[-1]))

    def test_a_sql_split_worker_runs_through_the_in_place_step(self):
        self.make("sql-row", DOTNET_ENTRY, sql=True)
        kit, log = split.runner(), os.path.join(self.root, "argv.log")
        with open(os.path.join(self.root, kit["TEST_ENVIRONMENT"]), "w") as f:
            f.write("#!%s\nimport json, sys\nopen(%r, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
                    % (sys.executable, log))
        self.run_split()
        with open(log) as f:
            steps = [json.loads(line)[3:7] for line in f.read().splitlines()]
        self.assertEqual([[os.path.join(self.root, ".process", "scripts", "row-runner"), "on-fixture", "--in-place",
                           "--"]] * 2, steps)


class ConfigTests(unittest.TestCase):
    """web/playwright.config.ts, loaded with node (no server starts, no test runs): the servers variable keeps both
    servers unset and one for each value, the manifest variable adds a JSON reporter after the two (criterion 6)."""

    def load(self, **environment):
        """The configuration's servers and reporters, loaded with node's type stripping; a resolve hook stands in
        for the test package (defineConfig gives its argument back), so no installed package is needed."""
        stand_in = "export const defineConfig = (config) => config; export const devices = {'Desktop Chrome': {}};"
        hook = ("export async function resolve(specifier, context, next) { if (specifier === '@playwright/test') "
                "return {url: 'data:text/javascript,' + encodeURIComponent(%s), shortCircuit: true}; "
                "return next(specifier, context); }" % json.dumps(stand_in))
        code = ("import { register } from 'node:module'; register('data:text/javascript,' + encodeURIComponent(%s)); "
                "const m = await import('./playwright.config.ts'); const c = m.default; console.log(JSON.stringify("
                "{servers: c.webServer.map(s => s.url), reporter: c.reporter}))" % json.dumps(hook))
        found = subprocess.run(["node", "--input-type=module", "-e", code], cwd=os.path.join(ROOT, "web"),
                               env=dict({k: v for k, v in os.environ.items() if k not in (SERVERS, MANIFEST)},
                                        **environment), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               universal_newlines=True)
        return json.loads(found.stdout) if found.returncode == 0 else found.stderr

    def servers(self, **environment):
        return [url.rsplit("/", 1)[-1] for url in self.load(**environment)["servers"]]

    def test_unset_keeps_both_servers_and_the_two_reporters(self):
        found = self.load()
        self.assertEqual((2, [["list"], ["./tests/reporters/fail-on-skipped-playwright-reporter.ts"]]),
                         (len(found["servers"]), found["reporter"]))

    def test_each_value_keeps_one_server(self):
        self.assertEqual((["health"], ["design-system"]), (self.servers(**{SERVERS: "production"}),
                                                            self.servers(**{SERVERS: "development"})))

    def test_another_value_throws(self):
        self.assertIn("must be production or development", self.load(**{SERVERS: "both"}))

    def test_an_absolute_manifest_adds_the_json_reporter_after_the_two(self):
        found = self.load(**{MANIFEST: "/tmp/run/report.json"})
        self.assertEqual(["json", {"outputFile": "/tmp/run/report.json"}], found["reporter"][2])

    def test_a_relative_manifest_throws(self):
        self.assertIn("must be an absolute path", self.load(**{MANIFEST: "run/report.json"}))


SYNTHETIC = {"matrix": [{"id": "d", "command": ["dotnet", "test", "t.csproj", "--filter", "A|B"]},
                        {"id": "c", "command": ["dotnet", "test", "t.csproj"]},
                        {"id": "e", "command": ["pnpm", "test:e2e"]}],
             "codex": {"splitRows": {"d": {}, "c": {"classes": ["N.A", "N.B"]},
                                     "e": dict(E2E_SPLIT, runner=["pnpm", "exec", "runner"])}}}

# G5: L656 -> L658-L670 ../suite-split.py:L89-L92,L97-L100
class SplitEntryTests(unittest.TestCase):
    """split_rows and entry_of refuse a project whose codex.splitRows or matrix doesn't name the row once."""

    def test_split_rows_refuses_a_split_rows_that_isnt_an_object(self):
        with self.assertRaises(split.Refusal):
            split.split_rows({"codex": {"splitRows": ["d"]}})

    def test_entry_of_refuses_a_row_not_split_or_not_once_in_the_matrix(self):
        for project, row in (({"matrix": [{"id": "x", "command": ["true"]}], "codex": {"splitRows": {}}}, "x"),
                             (dict(SYNTHETIC, matrix=[]), "d"),
                             (dict(SYNTHETIC, matrix=SYNTHETIC["matrix"] + SYNTHETIC["matrix"][:1]), "d")):
            with self.subTest(project=project, row=row), self.assertRaises(split.Refusal):
                split.entry_of(project, row)

    def test_entry_of_passes_over_a_matrix_entry_that_isnt_an_object(self):
        self.assertEqual(({}, SYNTHETIC["matrix"][0]), split.entry_of(dict(SYNTHETIC, matrix=["d"] + SYNTHETIC["matrix"]), "d"))

# G5: L674 -> L676-L693 L27-L27 ../suite-split.py:L151-L157,L163-L173,L179-L182
class SplitShapeTests(unittest.TestCase):
    """parts and its dispatchers on a synthetic project: one row of each kind of split."""

    def test_more_workers_than_classes_give_each_class_its_own_worker_and_the_rest_one_more(self):
        self.assertEqual(["FullyQualifiedName~N.A.", "FullyQualifiedName~N.B.",
                          "FullyQualifiedName!~N.A.&FullyQualifiedName!~N.B."], split.class_filters(["N.A", "N.B"], 5))

    def test_a_classes_split_in_one_worker_runs_every_test_with_no_filter(self):
        self.assertEqual([None], split.class_filters(["N.A", "N.B"], 1))
        _, workers = split.dotnet_parts(SYNTHETIC["codex"]["splitRows"]["c"], matrix_entry(SYNTHETIC, "c"), "c", 1, "f")
        self.assertEqual([["dotnet", "test", "t.csproj", "--no-build", "--logger", "trx", "--results-directory",
                           "f/c.w1"]], [each["argv"] for worker in workers for each in worker])

    def test_parts_gives_a_runner_row_its_runner_build_and_any_other_row_a_dotnet_build(self):
        self.assertEqual([["pnpm", "build"], ["dotnet", "build", "t.csproj"], ["dotnet", "build", "t.csproj"]],
                         [split.parts(SYNTHETIC, row, 2, "f")[0]["argv"] for row in ("e", "d", "c")])

    def test_filters_gives_a_classes_split_its_class_filters_and_any_other_its_own_terms(self):
        command = SYNTHETIC["matrix"][0]["command"]
        self.assertEqual((["FullyQualifiedName~N.A.", "FullyQualifiedName!~N.A."], ["A", "B"]),
                         (split.filters({"classes": ["N.A"]}, command, 2), split.filters({}, command, 2)))

# G5: L697 -> L699-L709 ../suite-split.py:L197,L224-L227,L203-L219
class FolderTests(unittest.TestCase):
    """relative, artifact_folder and admits' folder rule."""

    def test_relative_takes_only_plain_relative_parts(self):
        self.assertEqual([True, False, False, False, False, False, False, False, False],
                         [split.relative(folder) for folder in ("a/b.c_d-e", "", ".", "..", "a/../b", "/a", "a$", "-a",
                                                                "a/")])

    def test_the_artifact_folder_is_named_for_the_records_folder(self):
        self.assertEqual(".row-manifests/run-a", split.artifact_folder("/somewhere/run-a/timing.jsonl"))

    def test_a_record_folder_that_isnt_one_plain_part_is_refused(self):
        with self.assertRaises(split.Refusal):
            split.artifact_folder("/somewhere/run a/timing.jsonl")

# G5: L713 -> L715-L734 L27-L27 ../suite-split.py:L203-L219,L197
class AdmitsTests(unittest.TestCase):
    """The generic admission accepts split commands in a relative folder and leaves the paired driver to its project hook."""

    def test_every_part_and_whole_command_for_one_to_twelve_workers_is_admitted(self):
        commands = [split.whole(PROJECT, row, FOLDER)[0] for row in PROJECT["codex"]["splitRows"]]
        for row in PROJECT["codex"]["splitRows"]:
            for n in (1, 12):
                build, workers = split.parts(PROJECT, row, n, FOLDER)
                commands += [build["argv"]] + [each["argv"] for worker in workers for each in worker]
        pair = ["bash", PROJECT["codex"]["splitRows"][WORKER]["paired"]["driver"]]
        self.assertEqual({tuple(pair)}, {tuple(command) for command in commands if not split.admits(PROJECT, command)})

    def test_a_part_whose_folder_isnt_relative_is_refused(self):
        for folder in ("../outside", "/outside"):
            with self.subTest(folder=folder):
                first = "|".join(term(name) for name in IDENTITY_CLASSES[::2])
                command = worker_argv(IDENTITY_TARGET, 1, "--filter", first)
                command[-1] = folder + "/" + IDENTITY + ".w1"
                self.assertFalse(split.admits(PROJECT, command))

    def test_a_command_no_split_row_gives_is_refused(self):
        self.assertEqual([False, False], [split.admits(PROJECT, command) for command in (
            ["dotnet", "test", "other.csproj"], ["pnpm", "build", "--debug"])])

# G5: L738 -> L740-L767 ../suite-split.py:L231-L235,L246-L248,L240-L241,L531-L538
class RunInputTests(unittest.TestCase):
    """read_project, run_record, worker_result and offsets_of on their own."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)

    def test_a_checkout_with_no_project_json_is_refused(self):
        with self.assertRaises(split.Refusal):
            split.read_project(self.tmp)

    def test_a_record_that_isnt_a_jsonl_file_in_a_folder_that_exists_is_refused(self):
        for record in (os.path.join(self.tmp, "timing.txt"), os.path.join(self.tmp, "none", "timing.jsonl")):
            with self.subTest(record=record), self.assertRaises(split.Refusal):
                split.run_record(record)

    def test_a_worker_passes_only_when_every_step_passed(self):
        self.assertEqual("BLOCKED", split.worker_result([{"result": "PASS"}, {"result": "BLOCKED"}]))

    def test_offsets_that_arent_numbers_are_refused_with_the_usage(self):
        with self.assertRaises(split.Refusal) as refused:
            split.offsets_of("10500,a")
        self.assertEqual(split.USAGE, str(refused.exception))

    def test_duplicate_or_out_of_band_offsets_are_refused(self):
        for text in ("10500,10500", "10501"):
            with self.subTest(text=text), self.assertRaises(split.Refusal):
                split.offsets_of(text)

    def test_distinct_band_offsets_are_taken_in_order(self):
        self.assertEqual([10550, 10500], split.offsets_of("10550,10500"))

# G5: L771 -> L773-L807 ../suite-split.py:L430-L433,L438-L444,L467-L475
class ReaderInputTests(unittest.TestCase):
    """The readers refuse a manifest they can't use and read only what they take."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

    def test_a_results_folder_is_read_for_its_trx_files_only(self):
        trx(os.path.join(self.tmp, "w1", "x.trx"), [("t1", "a")])
        write(os.path.join(self.tmp, "w1", "notes.txt"), "not xml")
        self.assertEqual([("t1", "a")], split.read_trx(os.path.join(self.tmp, "w1")))

    def test_a_trx_file_that_isnt_xml_is_refused(self):
        with self.assertRaises(split.Refusal):
            split.trx_results(write(os.path.join(self.tmp, "a.trx"), "not xml"))

    def test_a_result_with_no_test_id_is_refused(self):
        with self.assertRaises(split.Refusal):
            path = trx(os.path.join(self.tmp, "a.trx"), [("", "a")])
            split.executed(split.trx_results(path), path)

    def test_a_report_test_with_no_project_is_refused(self):
        path = write(os.path.join(self.tmp, "r.json"), json.dumps({"suites": [{"specs": [
            {"title": "one", "id": "s1", "tests": [{"results": [{"status": "passed"}]}]}]}]}))
        with self.assertRaises(split.Refusal):
            split.read_report(path)

    def test_the_list_reader_takes_only_listed_lines_without_the_spaces_around_them(self):
        text = "  [chromium] › a.spec.ts:3:1 › one   \n[chromium]  stray text\n"
        self.assertEqual(["[chromium] › a.spec.ts:3:1 › one"], [identity for identity, _ in split.read_list(text)])

    def test_a_list_run_that_fails_is_refused(self):
        with self.assertRaises(split.Refusal):
            split.listed([sys.executable, "-c", "import sys; sys.exit(1)"], self.tmp, dict(os.environ))

    def test_list_shares_are_refused_for_a_row_with_no_runner(self):
        with self.assertRaises(split.Refusal):
            split.listed_shares(PROJECT, IDENTITY, PROJECT["codex"]["splitRows"][IDENTITY], ROOT, dict(os.environ))

# G5: L811 -> L813-L833 ../suite-split.py:L558-L565,L543-L545,L550-L554
class ArgumentTests(unittest.TestCase):
    """main refuses, with exit 2 and the usage line, every form but run's and check's, before reading anything."""

    def main(self, *args):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = split.main(list(args))
        return code, err.getvalue().strip()

    def test_run_refuses_each_malformed_form_with_the_usage_line(self):
        for rest in (["--log", "r.jsonl"], ["--record", "r.jsonl", "--offsets"], ["--record", "r.jsonl", "--x", "10500"]):
            with self.subTest(rest=rest):
                self.assertEqual((2, split.USAGE), self.main("run", "--row", "nosuch", *rest))

    def test_check_refuses_each_malformed_form_with_the_usage_line(self):
        for rest in (["--before", "b"], ["--before", "b", "--wrk", "w"], ["--after", "b", "--worker", "w"]):
            with self.subTest(rest=rest):
                self.assertEqual((2, split.USAGE), self.main("check", "--row", "nosuch", *rest))

    def test_an_unknown_action_or_a_missing_row_flag_is_refused_with_the_usage_line(self):
        for args in (["go", "--row", "nosuch"], ["go", "--row", "nosuch", "--list"],
                     ["run", "--rows", "nosuch", "--record", "r.jsonl"], ["run"], ["run", "--row"]):
            with self.subTest(args=args):
                self.assertEqual((2, split.USAGE), self.main(*args))

# G5: L837 -> L839-L879 ../suite-split.py:L280-L295,L324-L340
class SqlStepTests(Checkout):
    """A SQL row's build runs in the wrapper with no pool or offset, and a refused worker waits RETRY seconds."""

    def setUp(self):
        kit = split.runner()
        retry = kit["RETRY"]
        kit["RETRY"] = 1.0
        self.addCleanup(kit.__setitem__, "RETRY", retry)

    def test_a_sql_build_runs_in_the_wrapper_with_no_pool_or_offset(self):
        self.make("sql-row", DOTNET_ENTRY, sql=True)
        self.run_split()
        self.assertEqual([None], [entry["offset"] for entry in self.ran() if entry["argv"][1] == "build"])
# G5: L852 -> L853
    def test_the_paired_http_step_selects_the_provisioned_clone(self):
        with tempfile.TemporaryDirectory() as checkout:
            # Capture what the real launcher passes to its outer wrapper.
            wrapper = os.path.join(checkout, "capture")
            write(wrapper, "#!%s\nimport json,sys\nprint(json.dumps(sys.argv[1:]), file=sys.stderr)\n"
                  % sys.executable)
            os.chmod(wrapper, 0o700)
            context = {"checkout": checkout, "kit": split.runner(), "row": WORKER,
                       "record": os.path.join(checkout, "timing.jsonl"), "environ": {},
                       "wrapper": wrapper, "supervisor": split.runner()["TEST_ENVIRONMENT"]}
            step = split.step("pair", ["bash", ".process/project/controlled-bff-pair.sh"])
            _, process = split.launch_step(context, step, None, True)
            self.assertEqual(0, process.wait(timeout=10))
            with open(split.beside(context, WORKER + ".pair.err")) as receipt:
                args = json.load(receipt)
            self.assertEqual(["on-fixture", "--"], args[args.index("on-fixture"):args.index("--") + 1])

    def test_a_refused_worker_starts_again_only_after_retry_seconds(self):
        self.make("sql-row", DOTNET_ENTRY, sql=True)
        kit, log = split.runner(), os.path.join(self.root, "attempts.log")
        with open(os.path.join(self.root, kit["TEST_ENVIRONMENT"]), "w") as f:
            f.write("#!%s\n" % sys.executable + FIXTURE_PRELUDE + "import json, os, sys, time\n"
                    "open(%r, 'a').write(json.dumps([sys.argv[3], time.time()]) + '\\n')\n"
                    "if sys.argv[3] == 'sql-row-w2' and not os.path.exists(%r):\n"
                    "    open(%r, 'w').close()\n    sys.exit(13)\n"
                    "os.execv(sys.argv[4], sys.argv[4:])\n" % (log, log + ".refused", log + ".refused"))
        code, _ = self.run_split()
        with open(log) as f:
            times = [at for name, at in map(json.loads, f.read().splitlines()) if name == "sql-row-w2"]
        self.assertEqual((0, 2, True), (code, len(times), times[1] - times[0] >= 1.0))

# G5: L883 -> L885-L893 ../suite-split.py:L357-L366,L385-L386
class WorkerReportTests(Checkout):
    """<row>.workers.json beside the record holds the build's result and each worker's steps."""

    def test_the_workers_report_holds_the_build_and_each_workers_steps(self):
        self.make(E2E, E2E_ENTRY)
        self.run_split([10500, 10550])
        with open(os.path.join(os.path.dirname(self.record), E2E + ".workers.json"), encoding="utf-8") as f:
            report = json.load(f)
        self.assertEqual((("build", "PASS"), [(1, "PASS", ["w1", "dev"]), (2, "PASS", ["w2"])]),
                         ((report["build"]["label"], report["build"]["result"]),
                          [(each["worker"], each["result"], [step["label"] for step in each["steps"]])
                           for each in report["workers"]]))

# G5: L897 -> L899-L903
class Ended:
    """A step's process that has ended with `code`."""

    def __init__(self, code):
        self.code = code

    def poll(self):
        return self.code

# G5: L907-L908 -> L910-L914 ../suite-split.py:L306-L318
class StepContext(unittest.TestCase):
    """A run's context for one row whose record folder holds no record line or log, so every step outcome is read
    from its exit alone."""

    def context(self, sql):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        return {"row": "row", "record": os.path.join(folder, "timing.jsonl"), "kit": split.runner(), "sql": sql,
                "environ": {}}

# G5: L918 -> L920-L930 ../suite-split.py:L301
class LeaseRefusedTests(unittest.TestCase):
    """lease_refused: a step's lease was refused only when it exited LEASE_REFUSED with no record line."""

    def test_lease_refused_with_no_record_line_is_refused(self):
        kit = split.runner()
        self.assertTrue(split.lease_refused(kit, kit["LEASE_REFUSED"], None))

    def test_lease_refused_with_a_record_line_is_the_steps_own_exit(self):
        kit = split.runner()
        self.assertFalse(split.lease_refused(kit, kit["LEASE_REFUSED"], {"exit": kit["LEASE_REFUSED"]}))

    def test_another_exit_with_no_record_line_isnt_refused(self):
        kit = split.runner()
        self.assertFalse(split.lease_refused(kit, kit["LEASE_REFUSED"] + 1, None))

# G5: L934 -> L936-L944 ../suite-split.py:L306-L318
class StepOutcomeTests(StepContext):
    """step_outcome: only a SQL worker is retried after a refused lease; any other step's exit is its result."""

    def test_a_step_of_a_row_that_isnt_sql_exiting_lease_refused_is_blocked(self):
        each, kit = {"label": "w1", "argv": ["dotnet", "test"], "environment": {}}, split.runner()
        found = split.step_outcome(self.context(False), each, each["argv"], kit["LEASE_REFUSED"])
        self.assertEqual(("w1", "BLOCKED"), (found["label"], found["result"]))

    def test_a_sql_build_exiting_lease_refused_is_blocked(self):
        each, kit = {"label": "build", "argv": ["dotnet", "build"], "environment": {}}, split.runner()
        found = split.step_outcome(self.context(True), each, each["argv"], kit["LEASE_REFUSED"])
        self.assertEqual(("build", "BLOCKED"), (found["label"], found["result"]))

# G5: L948 -> L950-L973 ../suite-split.py:L324-L340
class AdvanceTests(StepContext):
    """advance: a worker's step starts once it is due, and one that ended moves the worker on with its outcome."""

    def state(self, process, after=0.0):
        return {"steps": [{"label": "w1", "argv": ["dotnet", "test"], "environment": {}}], "at": 0,
                "process": process, "after": after, "results": [], "offset": None}

    def test_a_step_that_ended_moves_its_worker_on_with_its_outcome(self):
        state = self.state((["dotnet", "test"], Ended(1)))
        split.advance(self.context(False), state, lambda: 0.0)
        self.assertEqual((1, None, ["BLOCKED"]), (state["at"], state["process"],
                                                  [each["result"] for each in state["results"]]))
        context = self.context(False)
        context["checkout"] = os.path.dirname(context["record"])
        context["environ"]["PROCESS_MATRIX_HEAD"] = "0" * 40
        state = self.state((["dotnet", "test"], Ended(0)))
        split.advance(context, state, lambda: 0.0)
        result, = state["results"]
        self.assertEqual(("BLOCKED", "suite-split: could not verify the checkout at " + "0" * 40),
                         (result["result"], result["summary"]))

    def test_a_step_starts_when_its_time_has_come(self):
        self.addCleanup(setattr, split, "launch_step", split.launch_step)
        split.launch_step = lambda context, each, offset, chained: ("argv", "process")
        state = self.state(None, after=5.0)
        split.advance(self.context(False), state, lambda: 5.0)
        self.assertEqual(("argv", "process"), state["process"])


if __name__ == "__main__":
    unittest.main()
