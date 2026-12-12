"""Tests of .process/scripts/run-cleanup (run-cleanup.py, its wrapper and run_resources.py), criterion by criterion of #2365.

Every case builds a temporary repository holding copies of the kit files and its own .process/project.json, puts fake
commands first on PATH and sets TMPDIR to a temporary folder, so nothing reaches GitHub, docker, SQL or another host.
Run with `python3 -I -B .process/scripts/tests/run_run_cleanup.py [-v]`.
"""
import calendar
import datetime
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.realpath(__file__))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
KIT = os.path.join(ROOT, ".process", "scripts")
COPIED = ("run-cleanup.py", "run-cleanup", "run_resources.py")
WRAPPER_LINE = 'exec python3 -I -B "$(dirname "$0")/run-cleanup.py" "$@"'
OFF = "run-cleanup: project.json has no cleanup key; run cleanup is off"
USAGE = "usage: run-cleanup start | register <kind> <name> --by <who> | finish [--json]"
RUN_ID = "20260101T000000Z-aabbccdd"
LINE_FORMS = ("PROCESS_RUN_ID=", "removed ", "already gone ", "protected ", "FAILED ", "unregistered ", "... ",
              "run-cleanup: ")
FORMS_SEEN = set()

CHECK = """#!/bin/sh
echo "check $1" >> "$TEST_LOG"
echo "${TEST_POOL-unset}" >> "$TEST_STATE/pool.log"
case "$FAKE_CHECK" in
  present) exit 0;;
  gone) echo gone >&2; exit 1;;
  daemon) echo "Cannot connect to the Docker daemon" >&2; exit 1;;
  exit2) echo boom >&2; exit 2;;
  hang) exec sleep 30;;
  grandchild) sleep 300 & echo $! > "$TEST_STATE/grandchild.pid"; wait;;
  bigerr) head -c 1500000 /dev/zero | tr '\\0' x >&2; echo >&2; echo LAST-LINE-MARK >&2; exit 2;;
esac
if [ -n "$FAKE_AFTER" ]; then
  echo x >> "$TEST_STATE/count-$1"
  if [ "$(wc -l < "$TEST_STATE/count-$1")" -le 1 ]; then exit 0; fi
  case "$FAKE_AFTER" in
    absent) echo gone >&2; exit 1;;
    present) exit 0;;
    *) echo boom >&2; exit 2;;
  esac
fi
if [ -f "$TEST_STATE/present-$1" ]; then exit 0; fi
echo gone >&2
exit 1
"""
REMOVE = """#!/bin/sh
echo "rm $# $1" >> "$TEST_LOG"
if [ -n "$FAKE_BIGOUT" ]; then yes xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx | head -n 40000; fi
if [ -n "$FAKE_NOISE" ]; then for i in $(seq 500); do echo "noise line $i"; done; fi
case "$1" in stuck-*) exit 0;; esac
case "$FAKE_RM" in
  exit1) echo oops >&2; exit 1;;
  hang) exec sleep 30;;
esac
rm -f "$TEST_STATE/present-$1"
exit 0
"""
LIST = """#!/bin/sh
if [ -n "$FAKE_LIST_FAIL" ]; then exit 1; fi
if [ -n "$FAKE_LIST_BIG" ]; then yes other-name-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx | head -n 40000; fi
for n in $FAKE_LIST; do echo "$n"; done
"""
CREATED = """#!/bin/sh
if [ -n "$FAKE_CREATED_FAIL" ]; then exit 1; fi
cat "$TEST_STATE/created-$1"
"""
GH = """#!/bin/sh
echo "gh $*" >> "$TEST_STATE/gh.log"
echo "API rate limit exceeded" >&2
exit 75
"""


def base_cleanup():
    thing = {"remove": ["example-rm", "{name}"], "check": ["example-check", "{name}"], "absent": {"exit": 1, "stderr": "^gone$"}}
    return {"kinds": {"example-thing": thing, "example-pooled": dict(thing, poolEnvironment=True),
                      "example-nobin": dict(thing, remove=["example-missing-tool", "{name}"]),
                      "scratch-folder": {"builtin": "scratch-folder"}},
            "protected": ["example-protected"], "timeoutSeconds": 60,
            "discover": {"example-thing": {"list": ["example-list"], "created": ["example-created", "{name}"],
                                           "patterns": ["example-tmp-[a-z0-9]+"]}}}


def base_project(cleanup=None):
    project = {"repository": {"slug": "example/example", "defaultBranch": "main"},
               "sqlPools": {"variable": "TEST_POOL", "reviewerPool": "reviewer"}}
    if cleanup is not None:
        project["cleanup"] = cleanup
    return project


def pair(text):
    """(UTC epoch seconds, nanoseconds) of an RFC 3339 time, computed here independently of the script."""
    match = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(Z|[+-]\d\d:\d\d)", text)
    seconds = calendar.timegm(datetime.datetime.strptime(match.group(1), "%Y-%m-%dT%H:%M:%S").timetuple())
    if match.group(3) != "Z":
        sign = -1 if match.group(3)[0] == "-" else 1
        seconds -= sign * (int(match.group(3)[1:3]) * 3600 + int(match.group(3)[4:6]) * 60)
    return seconds, int((match.group(2) or "0").ljust(9, "0"))


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.scripts = os.path.join(self.dir, "repo", ".process", "scripts")
        self.bin, self.tmp, self.state = (os.path.join(self.dir, name) for name in ("bin", "tmp", "state"))
        self.log = os.path.join(self.dir, "calls.log")
        for folder in (self.scripts, self.bin, self.tmp, self.state):
            os.makedirs(folder)
        for name in COPIED:
            if os.path.exists(os.path.join(KIT, name)):
                shutil.copy(os.path.join(KIT, name), self.scripts)
        for name, body in (("example-check", CHECK), ("example-rm", REMOVE), ("example-list", LIST),
                           ("example-created", CREATED), ("gh", GH)):
            self.write_executable(name, body)
        self.write_project(base_project(base_cleanup()))
        self.env_extra = {}

    def write_executable(self, name, body):
        path = os.path.join(self.bin, name)
        with open(path, "w") as f:
            f.write(body)
        os.chmod(path, 0o755)

    def write_project(self, project):
        with open(os.path.join(self.scripts, "..", "project.json"), "w") as f:
            json.dump(project, f)

    def edit_cleanup(self, **changes):
        project = base_project(base_cleanup())
        project["cleanup"].update(changes)
        self.write_project(project)
        return project

    def environment(self, run_id=None, **extra):
        env = {"PATH": self.bin + ":/usr/bin:/bin", "TMPDIR": self.tmp, "TEST_STATE": self.state, "TEST_LOG": self.log,
               "HOME": self.dir}
        if run_id:
            env["PROCESS_RUN_ID"] = run_id
        env.update(self.env_extra)
        env.update(extra)
        return env

    def cleanup(self, *args, run_id=None, **extra):
        """(exit code, stdout, stderr) of one run of run-cleanup.py."""
        done = subprocess.run([sys.executable, "-I", "-B", os.path.join(self.scripts, "run-cleanup.py"), *args],
                              env=self.environment(run_id, **extra), capture_output=True, text=True, timeout=600)
        for line in done.stdout.splitlines():
            FORMS_SEEN.update(form for form in LINE_FORMS if line.startswith(form))
        return done.returncode, done.stdout, done.stderr

    def make_run(self, start="2026-01-01T00:00:00Z", run_id=RUN_ID):
        folder = os.path.join(self.tmp, "process", "runs", run_id)
        os.makedirs(folder, mode=0o700)
        seconds, nanoseconds = pair(start)
        with open(os.path.join(folder, "run.json"), "w") as f:
            json.dump({"runId": run_id, "startedAt": start, "start": {"seconds": seconds, "nanoseconds": nanoseconds}}, f)
        open(os.path.join(folder, "resources.jsonl"), "a").close()
        return run_id

    def registry(self, *entries, run_id=RUN_ID):
        """Write registry lines: (kind, name) pairs, or raw strings."""
        with open(os.path.join(self.tmp, "process", "runs", run_id, "resources.jsonl"), "w") as f:
            for entry in entries:
                f.write(entry if isinstance(entry, str) else json.dumps(
                    {"kind": entry[0], "name": entry[1], "created_by": "test", "at": "2026-01-01T00:00:01.000000Z"}))
                f.write("\n")

    def present(self, *names):
        for name in names:
            open(os.path.join(self.state, "present-" + name), "w").close()

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return f.read().splitlines()

    def finish(self, *args, **extra):
        return self.cleanup("finish", *args, run_id=RUN_ID, **extra)

    def module(self, code, run_id=None):
        """stdout of `code` run with run_resources importable (python3 -I leaves the folder off sys.path)."""
        done = subprocess.run([sys.executable, "-I", "-B", "-c", "import sys; sys.path.insert(0, %r)\nimport run_resources\n%s"
                               % (self.scripts, code)], env=self.environment(run_id), capture_output=True, text=True, timeout=600)
        return done.returncode, done.stdout.strip(), done.stderr

    def lines(self, *args, **extra):
        code, out, err = self.finish(*args, **extra)
        return code, out.splitlines()

    def registry_lines(self, run_id=RUN_ID):
        with open(os.path.join(self.tmp, "process", "runs", run_id, "resources.jsonl")) as f:
            return [line for line in f.read().splitlines() if line]

    def discovered(self, start, created, listed=("example-tmp-a1",), **extra):
        """(exit code, the unregistered lines, all lines) of a finish whose list command prints `listed`."""
        shutil.rmtree(os.path.join(self.tmp, "process"), ignore_errors=True)
        self.make_run(start)
        self.registry()
        for name in listed:
            with open(os.path.join(self.state, "created-" + name), "w") as f:
                f.write(created + "\n")
        if os.path.exists(self.log):
            os.remove(self.log)
        code, lines = self.lines(FAKE_LIST=" ".join(listed), **extra)
        return code, [line for line in lines if line.startswith("unregistered ")], lines

    def grandchild(self, wait=60):
        """The pid the fake command's sleeping grandchild wrote (waiting for the file); killed again when the test ends."""
        path = os.path.join(self.state, "grandchild.pid")
        deadline = time.time() + wait
        while time.time() < deadline and not (os.path.exists(path) and os.path.getsize(path)):
            time.sleep(0.05)
        with open(path) as f:
            pid = int(f.read())
        self.addCleanup(self.kill, pid)
        return pid

    def kill(self, pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def assert_gone(self, pid):
        """The process is gone: polled until a deadline and returned from as soon as it is, so a zombie that a loaded machine's
        init is slow to reap is given time (a 5 second wait failed at load 75 with the grandchild still listed) and a real
        survivor still fails, with its state."""
        deadline = time.time() + 60
        while time.time() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        self.fail("process %d is still running (ps state %r)" % (pid, state))


class Register(Case):
    def test_c1_register_appends_one_well_formed_line(self):
        code, out, _ = self.cleanup("start")
        self.assertEqual(0, code)
        self.assertRegex(out, r"\APROCESS_RUN_ID=[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}\n\Z")
        run_id = out.strip().split("=", 1)[1]
        code, out, _ = self.cleanup("register", "example-thing", "item-1", "--by", "tester", run_id=run_id)
        self.assertEqual(0, code)
        lines = self.registry_lines(run_id)
        self.assertEqual(1, len(lines))
        record = json.loads(lines[0])
        self.assertEqual(["at", "created_by", "kind", "name"], sorted(record))
        self.assertEqual(("example-thing", "item-1", "tester"), (record["kind"], record["name"], record["created_by"]))
        self.assertRegex(record["at"], r"\A\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z\Z")

    def test_c1_module_register_returns_true_and_appends(self):
        self.make_run()
        code, out, err = self.module("print(run_resources.register('example-thing', 'item-2', 'tester'))", RUN_ID)
        self.assertEqual((0, "True"), (code, out), err)
        self.assertEqual("item-2", json.loads(self.registry_lines()[0])["name"])

    def test_c1_unset_run_id_writes_nothing_and_returns_false(self):
        self.make_run()
        code, out, err = self.module("print(run_resources.register('example-thing', 'item-3', 'tester'))")
        self.assertEqual((0, "False"), (code, out), err)
        self.assertEqual([], self.registry_lines())
        code, out, err = self.module("print(run_resources.register('example-thing', 'item-3', 'tester'))", RUN_ID)
        self.assertEqual("True", out, err)

    def test_c1_bad_id_unknown_kind_and_missing_folder_are_refused_with_nothing_written(self):
        self.make_run()
        code, out, err = self.module("print(run_resources.register('example-thing', 'good', 'tester'))", RUN_ID)
        self.assertEqual("True", out, err)
        for kind, run_id in (("example-thing", "../x"), ("example-unknown", RUN_ID), ("example-thing", "20260101T000000Z-00000000")):
            code, out, err = self.module("""try:
    run_resources.register(%r, 'bad', 'tester')
    print('registered')
except ValueError as error:
    print('ValueError')""" % kind, run_id)
            self.assertEqual("ValueError", out, (kind, run_id, err))
        self.assertEqual(["good"], [json.loads(line)["name"] for line in self.registry_lines()])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "process", "runs", "20260101T000000Z-00000000")))

    def test_c1_two_writers_of_200_lines_each_give_400_parseable_lines(self):
        self.make_run()
        code = ("import sys; sys.path.insert(0, %r)\nimport run_resources\n"
                "for n in range(200): run_resources.register('example-thing', sys.argv[1] + str(n), 'tester')" % self.scripts)
        procs = [subprocess.Popen([sys.executable, "-I", "-B", "-c", code, tag], env=self.environment(RUN_ID)) for tag in ("a", "b")]
        self.assertEqual([0, 0], [p.wait(timeout=600) for p in procs])
        names = [json.loads(line)["name"] for line in self.registry_lines()]
        self.assertEqual(400, len(names))
        self.assertEqual(400, len(set(names)))

    def test_c1_start_makes_the_run_folder_private_with_run_json(self):
        code, out, _ = self.cleanup("start")
        self.assertEqual(0, code)
        folder = os.path.join(self.tmp, "process", "runs", out.strip().split("=", 1)[1])
        self.assertEqual(0o700, os.stat(folder).st_mode & 0o777)
        with open(os.path.join(folder, "run.json")) as f:
            record = json.load(f)
        self.assertEqual(["nanoseconds", "seconds"], sorted(record["start"]))
        self.assertEqual(1, len(out.splitlines()))


class Kinds(Case):
    def test_c2_name_with_spaces_semicolon_and_substitution_reaches_the_command_as_one_argument(self):
        name = "a b;c $(x)"
        self.make_run()
        self.registry(("example-thing", name))
        self.present(name)
        code, lines = self.lines()
        self.assertEqual("removed example-thing " + name, lines[0])
        self.assertIn("rm 1 " + name, self.calls())
        self.assertEqual(0, code)

    def test_c2_name_placeholder_inside_a_longer_element_is_refused_at_load(self):
        self.make_run()
        self.assertEqual(0, self.finish()[0])
        project = base_project(base_cleanup())
        project["cleanup"]["kinds"]["example-thing"]["remove"] = ["example-rm", "x{name}"]
        self.write_project(project)
        code, out, err = self.finish()
        self.assertEqual(1, code)
        self.assertIn("cleanup.kinds.example-thing.remove", err)

    def test_c2_check_outcomes_are_never_read_as_absence(self):
        self.make_run()
        self.registry(("example-thing", "item"))
        cases = (("", "removed example-thing item", 0, True), ("gone", "already gone example-thing item", 0, False),
                 ("daemon", "FAILED example-thing item: check failed", 3, False), ("exit2", "FAILED example-thing item: check failed", 3, False),
                 ("hang", "FAILED example-thing item: check failed", 3, False))
        for mode, expected, exit_code, removes in cases:
            if os.path.exists(self.log):
                os.remove(self.log)
            for name in os.listdir(self.state):
                os.remove(os.path.join(self.state, name))
            self.present("item")
            self.edit_cleanup(timeoutSeconds=2 if mode == "hang" else 60)
            code, lines = self.lines(**({"FAKE_CHECK": mode} if mode else {}))
            self.assertTrue(lines[0].startswith(expected), (mode, lines))
            self.assertEqual(exit_code, code, mode)
            self.assertEqual(removes, "rm 1 item" in self.calls(), mode)
            if mode == "daemon":
                self.assertNotIn("already gone", lines[0])

    def test_c2_pool_variable_is_set_only_for_pool_environment_kinds(self):
        self.make_run()
        self.registry(("example-pooled", "p1"), ("example-thing", "t1"))
        code, lines = self.lines(FAKE_CHECK="gone")
        self.assertEqual(["already gone example-thing t1", "already gone example-pooled p1"], lines[:2])
        with open(os.path.join(self.state, "pool.log")) as f:
            self.assertEqual(["unset", "reviewer"], f.read().splitlines())

    def test_c2_scratch_folder_is_removed_only_strictly_under_tmpdir(self):
        self.make_run()
        inside = os.path.join(self.tmp, "scratch", "one")
        outside = os.path.join(self.dir, "outside")
        link = os.path.join(self.tmp, "scratch", "link")
        for folder in (inside, outside):
            os.makedirs(folder)
        os.symlink(outside, link)
        self.registry(("scratch-folder", inside), ("scratch-folder", outside), ("scratch-folder", self.tmp),
                      ("scratch-folder", link))
        code, lines = self.lines()
        self.assertEqual(3, code)
        self.assertEqual("removed scratch-folder " + inside, lines[3])
        self.assertFalse(os.path.exists(inside))
        for kept in (outside, self.tmp, link):
            self.assertTrue(os.path.lexists(kept), kept)
        self.assertEqual(3, sum(line.startswith("FAILED scratch-folder") and "not under $TMPDIR" in line for line in lines))
        self.assertEqual(3, code)


class ScratchCheck(Case):
    @unittest.skipIf(os.geteuid() == 0, "root can search a folder of mode 0, so no permission error can be made")
    def test_c2_a_scratch_folder_that_cannot_be_checked_is_failed_never_absent(self):
        self.make_run()
        parent = os.path.join(self.tmp, "scratch", "locked")
        child = os.path.join(parent, "child")
        os.makedirs(child)
        self.registry(("scratch-folder", child))
        os.chmod(parent, 0)
        self.addCleanup(os.chmod, parent, 0o700)
        code, lines = self.lines()
        os.chmod(parent, 0o700)
        self.assertEqual(3, code)
        self.assertTrue(lines[0].startswith("FAILED scratch-folder %s: check failed: " % child), lines[0])
        self.assertTrue(os.path.isdir(child))


class Protected(Case):
    def test_c3_protected_name_is_reported_and_left_alone(self):
        self.make_run()
        self.registry(("example-thing", "example-protected"), ("example-thing", "plain"))
        self.present("example-protected", "plain")
        code, lines = self.lines()
        self.assertEqual(["removed example-thing plain", "protected example-thing example-protected"], lines[:2])
        self.assertEqual(0, code)
        self.assertEqual(["check plain", "rm 1 plain", "check plain"], self.calls())

    def test_c3_a_different_protected_list_protects_that_name_instead(self):
        self.make_run()
        self.edit_cleanup(protected=["plain"])
        self.registry(("example-thing", "example-protected"), ("example-thing", "plain"))
        self.present("example-protected", "plain")
        code, lines = self.lines()
        self.assertEqual(["protected example-thing plain", "removed example-thing example-protected"], lines[:2])
        self.assertNotIn("rm 1 plain", self.calls())


class Finish(Case):
    def test_c4_resources_are_removed_in_reverse_order_and_absent_ones_are_already_gone(self):
        self.make_run()
        self.registry(("example-thing", "A"), ("example-thing", "B"), ("example-thing", "C"))
        self.present("A", "C")
        code, lines = self.lines()
        self.assertEqual(["removed example-thing C", "already gone example-thing B", "removed example-thing A"], lines[:3])
        self.assertEqual(["rm 1 C", "rm 1 A"], [call for call in self.calls() if call.startswith("rm")])
        self.assertEqual(0, code)

    def test_c4_first_check_failing_means_failed_and_no_remove(self):
        self.make_run()
        self.registry(("example-thing", "A"))
        self.present("A")
        code, lines = self.lines(FAKE_CHECK="exit2")
        self.assertRegex(lines[0], r"\AFAILED example-thing A: check failed: .*\(log .+\)\Z")
        self.assertEqual((3, []), (code, [call for call in self.calls() if call.startswith("rm")]))

    def test_c4_every_remove_outcome_with_every_verification_result(self):
        outcomes = (("ok", {}, "example-thing"), ("exit1", {"FAKE_RM": "exit1"}, "example-thing"),
                    ("timeout", {"FAKE_RM": "hang"}, "example-thing"), ("missing", {}, "example-nobin"))
        for outcome, extra, kind in outcomes:
            for after, line_start, exit_code in (("absent", "removed", 0 if outcome == "ok" else 3),
                                                 ("present", "FAILED", 2), ("failed", "FAILED", 3)):
                with self.subTest(outcome=outcome, after=after):
                    self.edit_cleanup(timeoutSeconds=2 if outcome == "timeout" else 60)
                    for name in os.listdir(self.state):
                        os.remove(os.path.join(self.state, name))
                    shutil.rmtree(os.path.join(self.tmp, "process"), ignore_errors=True)
                    self.make_run()
                    self.registry((kind, "item"))
                    code, lines = self.lines(FAKE_AFTER=after, **extra)
                    line = lines[0]
                    self.assertTrue(line.startswith(line_start + " " + kind + " item"), line)
                    if after == "absent" and outcome != "ok":
                        self.assertIn("(remove failed: ", line)
                        self.assertRegex(line, r"log .+\)\Z")
                    if after == "absent" and outcome == "ok":
                        self.assertNotIn("remove failed", line)
                    if after == "present":
                        self.assertIn("still present after remove", line)
                    if after == "failed":
                        self.assertIn("verification failed after remove", line)
                    self.assertEqual(exit_code, code, line)

    def test_c4_present_with_failed_gives_2_and_failed_with_removed_gives_3(self):
        self.make_run()
        self.registry(("example-unknown", "u"), ("example-thing", "stuck-a"))
        self.present("stuck-a")
        code, lines = self.lines()
        self.assertEqual(2, code)
        self.assertTrue(any(line.startswith("FAILED example-unknown u: unknown kind") for line in lines), lines)
        self.registry(("example-unknown", "u"), ("example-thing", "ok-a"))
        self.present("ok-a")
        code, lines = self.lines()
        self.assertEqual(3, code)
        self.assertIn("removed example-thing ok-a", lines)

    def test_c4_empty_registry_prints_the_summary_only_and_exits_0(self):
        self.make_run()
        code, out, _ = self.finish()
        self.assertEqual(0, code)
        self.assertRegex(out, r"\Arun-cleanup: 0 removed, 0 already gone, 0 protected, 0 unregistered, 0 failed; detail in .+finish\.json\n\Z")

    def test_c4_a_rerun_after_a_partial_finish_resumes(self):
        self.make_run()
        self.registry(("example-thing", "A"), ("example-thing", "stuck-b"))
        self.present("A", "stuck-b")
        code, lines = self.lines()
        self.assertEqual(2, code)
        self.assertEqual("removed example-thing A", lines[1])
        os.remove(os.path.join(self.state, "present-stuck-b"))
        code, lines = self.lines()
        self.assertEqual(["already gone example-thing stuck-b", "already gone example-thing A"], lines[:2])
        self.assertEqual(0, code)


class Discover(Case):
    def test_c5_times_after_the_start_are_unregistered_and_the_rest_ignored(self):
        fraction = "2026-11-24T12:00:00.100000000Z"
        whole = "2026-11-24T12:00:00Z"
        cases = [(fraction, "2026-11-24T12:00:00.900000000Z", True), (fraction, "2026-11-24T12:00:00.100000001Z", True),
                 (fraction, "2026-11-24T12:00:00.1Z", False), (fraction, "2026-11-24T12:00:00.100000000Z", False),
                 (fraction, "2026-11-24T12:00:00.099999999Z", False), (fraction, "2026-11-24T12:00:00.050Z", False),
                 (fraction, "2026-11-24T07:00:00.900-05:00", True),
                 (whole, "2026-11-24T12:00:01Z", True), (whole, "2026-11-24T12:00:00Z", False), (whole, "2026-11-24T11:59:59Z", False),
                 ("2026-11-24T12:00:00.5Z", "2026-11-24T12:00:00Z", False), ("2026-11-24T12:00:00.5Z", "2026-11-24T12:00:01-00:00", True)]
        for start, created, expected in cases:
            with self.subTest(start=start, created=created):
                code, found, lines = self.discovered(start, created)
                self.assertEqual(["unregistered example-thing example-tmp-a1"] if expected else [], found, lines)
                self.assertEqual(2 if expected else 0, code)
                self.assertEqual([], [call for call in self.calls() if call.startswith(("rm", "check"))])

    def test_c5_non_matching_registered_and_prefix_only_names_are_ignored(self):
        code, found, lines = self.discovered("2026-11-24T12:00:00Z", "2026-11-24T12:00:05Z", ("example-tmp-a1",))
        self.assertEqual((2, 1), (code, len(found)))
        code, found, lines = self.discovered("2026-11-24T12:00:00Z", "2026-11-24T12:00:05Z",
                                             ("other-name", "example-tmp-a1.extra", "example-tmp-"))
        self.assertEqual((0, []), (code, found))
        shutil.rmtree(os.path.join(self.tmp, "process"))
        self.make_run("2026-11-24T12:00:00Z")
        self.registry(("example-thing", "example-tmp-a1"))
        self.present("example-tmp-a1")
        code, lines = self.lines(FAKE_LIST="example-tmp-a1")
        self.assertEqual("removed example-thing example-tmp-a1", lines[0])
        self.assertEqual([], [line for line in lines if line.startswith("unregistered")])
        self.assertEqual(0, code)

    def test_c5_malformed_times_and_failing_commands_are_failed_discover(self):
        for created in ("12:00", "2026-11-24 12:00:00", "2026-11-24T12:00:00", "2026-11-24T12:00:00.1234567890Z"):
            code, found, lines = self.discovered("2026-11-24T12:00:00Z", created)
            self.assertEqual(3, code, created)
            self.assertRegex(lines[0], r"\AFAILED discover example-thing: .+\(log .+\)\Z")
        self.discovered("2026-11-24T12:00:00Z", "2026-11-24T12:00:05Z")
        code, lines = self.lines(FAKE_LIST="example-tmp-a1", FAKE_LIST_FAIL="1")
        self.assertEqual(3, code)
        self.assertTrue(lines[0].startswith("FAILED discover example-thing: "), lines)
        code, lines = self.lines(FAKE_LIST="example-tmp-a1", FAKE_CREATED_FAIL="1")
        self.assertEqual(3, code)
        self.assertTrue(lines[0].startswith("FAILED discover example-thing: "), lines)


class DiscoveryLimits(Case):
    def test_c5_a_listing_longer_than_the_output_limit_is_never_read_as_complete(self):
        code, found, lines = self.discovered("2026-11-24T12:00:00Z", "2026-11-24T12:00:05Z", FAKE_LIST_BIG="1")
        self.assertEqual(3, code)
        self.assertRegex(lines[0], r"\AFAILED discover example-thing: .+\(log .+\)\Z")

    def test_c5_an_output_over_the_limit_does_not_fail_a_remove(self):
        self.make_run()
        self.registry(("example-thing", "item"))
        self.present("item")
        code, lines = self.lines(FAKE_BIGOUT="1")
        self.assertEqual((0, "removed example-thing item"), (code, lines[0]))

    def test_c5_an_offset_outside_00_00_to_23_59_is_failed_discover_and_the_edges_compare_exactly(self):
        start = "2026-11-24T12:00:00Z"
        for created in ("2026-11-24T12:00:05+24:00", "2026-11-24T12:00:05+00:60", "2026-11-24T12:00:05-99:99"):
            with self.subTest(created=created):
                code, found, lines = self.discovered(start, created)
                self.assertEqual(3, code)
                self.assertRegex(lines[0], r"\AFAILED discover example-thing: .+\(log .+\)\Z")
        for created, expected in (("2026-11-25T12:00:00+23:59", True), ("2026-11-25T11:59:00+23:59", False),
                                  ("2026-11-23T12:01:01-23:59", True), ("2026-11-23T12:01:00-23:59", False)):
            with self.subTest(created=created):
                code, found, lines = self.discovered(start, created)
                self.assertEqual((2 if expected else 0, 1 if expected else 0), (code, len(found)), lines)


class OneDefinition(Case):
    def docstring(self):
        with open(os.path.join(KIT, "run-cleanup.py")) as f:
            source = f.read()
        return source.split('"""')[1] if source.lstrip().startswith('"""') else ""

    def test_c6_the_wrapper_holds_the_required_exec_line(self):
        path = os.path.join(KIT, "run-cleanup")
        self.assertTrue(os.path.isfile(path), "the wrapper file exists")
        with open(path) as f:
            text = f.read()
        self.assertIn(WRAPPER_LINE, text.splitlines())
        self.assertTrue(text.startswith("#!/usr/bin/env bash\n"))
        self.assertTrue(os.access(path, os.X_OK))

    def test_c6_a_bad_argument_prints_the_docstrings_usage_line(self):
        self.make_run()
        self.assertEqual(0, self.finish()[0])
        in_docstring = [line for line in self.docstring().splitlines() if line.startswith("usage: run-cleanup")]
        self.assertEqual([USAGE], in_docstring)
        code, out, err = self.cleanup("bogus")
        self.assertEqual((1, USAGE), (code, err.strip()))

    def test_c6_every_output_line_form_produced_is_in_the_docstring(self):
        self.make_run()
        self.registry(("example-thing", "A"), ("example-thing", "example-protected"), ("example-unknown", "u"))
        self.present("A")
        self.cleanup("start")
        self.finish(FAKE_LIST="example-tmp-a1")
        text = self.docstring()
        self.assertTrue({"PROCESS_RUN_ID=", "removed ", "protected ", "FAILED ", "run-cleanup: "} <= FORMS_SEEN, FORMS_SEEN)
        for form in sorted(FORMS_SEEN) + list(LINE_FORMS) + [OFF, "130"]:
            self.assertIn(form.strip() if form.endswith(" ") else form, text, form)


class ProjectValues(Case):
    def test_c7_a_different_project_json_changes_the_behavior(self):
        self.write_executable("other-rm", REMOVE)
        self.write_executable("other-check", CHECK)
        project = base_project(base_cleanup())
        thing = project["cleanup"]["kinds"]["example-thing"]
        thing.update(remove=["other-rm", "{name}"], check=["other-check", "{name}"], poolEnvironment=True)
        project["cleanup"]["protected"] = ["swapped"]
        project["sqlPools"] = {"variable": "OTHER_POOL", "reviewerPool": "other"}
        self.write_project(project)
        self.make_run()
        self.registry(("example-thing", "swapped"), ("example-thing", "plain"))
        self.present("swapped", "plain")
        code, lines = self.lines()
        self.assertEqual(["removed example-thing plain", "protected example-thing swapped"], lines[:2])
        self.assertIn("rm 1 plain", self.calls())
        self.assertNotIn("check swapped", self.calls())

    def test_c7_the_pool_variable_comes_from_the_project(self):
        project = base_project(base_cleanup())
        project["sqlPools"] = {"variable": "OTHER_POOL", "reviewerPool": "other"}
        project["cleanup"]["kinds"]["example-thing"]["poolEnvironment"] = True
        self.write_project(project)
        self.write_executable("example-check", "#!/bin/sh\necho \"${OTHER_POOL-unset}|${TEST_POOL-unset}\" >> \"$TEST_STATE/pool.log\"\necho gone >&2\nexit 1\n")
        self.make_run()
        self.registry(("example-thing", "p"))
        self.assertEqual(0, self.finish()[0])
        with open(os.path.join(self.state, "pool.log")) as f:
            self.assertEqual(["other|unset"], f.read().splitlines())

    def test_c7_a_malformed_kind_exits_1_with_one_line_naming_the_key(self):
        self.make_run()
        self.assertEqual(0, self.finish()[0])
        project = base_project(base_cleanup())
        project["cleanup"]["kinds"]["example-thing"]["remove"] = "example-rm {name}"
        self.write_project(project)
        code, out, err = self.finish()
        self.assertEqual((1, ""), (code, out))
        self.assertEqual(1, len(err.strip().splitlines()))
        self.assertIn("cleanup.kinds.example-thing.remove", err)

    def test_c7_project_owned_literals_are_absent_from_the_kit_files(self):
        with open(os.path.join(ROOT, ".process", "project.json")) as f:
            project = json.load(f)
        self.assertTrue("cleanup" in project, "project.json has a cleanup key")
        cleanup = project["cleanup"]
        literals = list(cleanup["protected"]) + [cleanup["sql"]["fixture"], cleanup["sql"]["markerProperty"],
                                                 cleanup["sql"]["queryCommand"], project["sqlPools"]["variable"],
                                                 project["sqlPools"]["reviewerPool"]] + list(cleanup["sql"]["owners"])
        for entry in cleanup["discover"].values():
            literals += [re.split(r"[\[\\(.*+?]", pattern)[0] for pattern in entry["patterns"]]
        literals += project["portability"]["terms"]
        files = [os.path.join(KIT, name) for name in COPIED] + [os.path.join(ROOT, ".process", "project", "sql_cleanup.py")]
        for path in files:
            with open(path) as f:
                text = f.read().lower()
            for literal in literals:
                self.assertTrue(literal, "an empty literal in project.json")
                self.assertNotIn(literal.lower(), text, "%s names %r" % (os.path.basename(path), literal))


class OptIn(Case):
    def test_c8_without_the_cleanup_key_every_subcommand_prints_one_line_and_exits_0(self):
        self.write_project({"repository": {"slug": "example/example"}})
        for args in (("start",), ("register", "example-thing", "x", "--by", "me"), ("finish",)):
            code, out, err = self.cleanup(*args, run_id=RUN_ID)
            self.assertEqual((0, OFF + "\n", ""), (code, out, err), args)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "process")))
        self.assertEqual((False,), (self.module("print(run_resources.register('example-thing', 'x', 'me'))", RUN_ID)[1] == "True",))

    def test_c8_with_the_key_the_line_does_not_appear(self):
        code, out, err = self.cleanup("start")
        self.assertEqual(0, code)
        self.assertNotIn(OFF, out + err)
        self.assertIn("PROCESS_RUN_ID=", out)


class GitHubUse(Case):
    def test_c9_no_gh_call_is_made_by_any_subcommand(self):
        code, out, _ = self.cleanup("start")
        self.assertEqual(0, code)
        run_id = out.strip().split("=", 1)[1]
        self.assertEqual(0, self.cleanup("register", "example-thing", "x", "--by", "me", run_id=run_id)[0])
        code, out, _ = self.cleanup("finish", run_id=run_id, FAKE_CHECK="gone")
        self.assertEqual(0, code)
        self.assertRegex(out, r"run-cleanup: 0 removed, 1 already gone")
        self.assertFalse(os.path.exists(os.path.join(self.state, "gh.log")))

    def test_c9_the_script_has_no_gh_argv_and_no_set_status_import(self):
        for name in ("run-cleanup.py", "run_resources.py"):
            with open(os.path.join(KIT, name)) as f:
                source = f.read()
            self.assertGreater(len(source), 200, name)
            self.assertIsNone(re.search(r"""["']gh["']""", source), name)
            self.assertNotIn("import set_status", source, name)
        with open(os.path.join(KIT, "run-cleanup.py")) as f:
            self.assertIn("at most 0 gh calls", f.read())


class ShortOutput(Case):
    def test_c10_a_hundred_resources_print_exactly_40_lines_ending_with_the_summary(self):
        self.make_run()
        self.registry(*[("example-thing", "n%03d" % n) for n in range(100)])
        code, out, _ = self.finish(FAKE_CHECK="gone")
        lines = out.splitlines()
        self.assertEqual(40, len(lines))
        self.assertRegex(lines[38], r"\A\.\.\. 62 more in .+finish\.json\Z")
        self.assertRegex(lines[39], r"\Arun-cleanup: 0 removed, 100 already gone, 0 protected, 0 unregistered, 0 failed; detail in ")
        code, out, _ = self.finish("--json", FAKE_CHECK="gone")
        self.assertEqual(100, len(json.loads(out)["items"]))

    def test_c10_command_output_goes_to_its_log_never_to_stdout(self):
        self.make_run()
        self.registry(("example-thing", "noisy"))
        self.present("noisy")
        code, out, _ = self.finish("--json", FAKE_NOISE="1")
        self.assertEqual(0, code)
        document = json.loads(out)
        self.assertEqual("removed", document["items"][0]["state"])
        self.assertNotIn("noise line", out)
        logs = [path for path in document["items"][0]["logs"] if os.path.isfile(path)]
        self.assertEqual(3, len(logs))
        texts = []
        for path in logs:
            with open(path) as f:
                texts.append(f.read())
        self.assertEqual(1, sum("noise line 500" in text for text in texts))
        self.assertLessEqual(len(out.splitlines()), 40)

    def test_c10_register_refuses_control_characters_and_writes_nothing(self):
        self.make_run()
        self.assertEqual(0, self.cleanup("register", "example-thing", "fine", "--by", "me", run_id=RUN_ID)[0])
        for name in ("bad\nname", "bad\x1bname", "bad\u2028name", "x" * 513):
            code, out, err = self.cleanup("register", "example-thing", name, "--by", "me", run_id=RUN_ID)
            self.assertEqual(1, code, repr(name))
        self.assertEqual(1, self.cleanup("register", "example-thing", "ok", "--by", "a\nb", run_id=RUN_ID)[0])
        self.assertEqual(1, len(self.registry_lines()))

    def test_c10_a_hand_edited_name_with_a_newline_is_one_escaped_line(self):
        self.make_run()
        self.registry(json.dumps({"kind": "example-thing", "name": "x\nremoved example-thing forged", "created_by": "t", "at": "a"}))
        code, out, _ = self.finish(FAKE_CHECK="gone")
        lines = out.splitlines()
        self.assertEqual(2, len(lines))
        self.assertEqual("already gone example-thing x\\nremoved example-thing forged", lines[0])


class ExitCodes(Case):
    def test_c11_zero_and_each_bad_argument_form_exits_1(self):
        self.make_run()
        self.assertEqual(0, self.finish()[0])
        forms = (("bogus",), (), ("start", "extra"), ("finish", "--bogus"), ("register", "example-thing", "x"),
                 ("register", "example-thing", "--by", "me"), ("register", "example-thing", "x", "--by", "me", "extra"))
        for form in forms:
            code, out, err = self.cleanup(*form, run_id=RUN_ID)
            self.assertEqual(1, code, form)
            self.assertEqual(USAGE, err.strip(), form)
        self.assertEqual(1, self.cleanup("register", "example-unknown", "x", "--by", "me", run_id=RUN_ID)[0])
        self.assertEqual(1, self.cleanup("register", "example-thing", "x", "--by", "me")[0])
        self.assertEqual(1, self.cleanup("finish", run_id="20260101T000000Z-00000000")[0])
        self.assertEqual(1, self.cleanup("finish", run_id="../x")[0])
        self.assertEqual(1, self.cleanup("finish")[0])

    def test_c11_two_is_a_present_resource_and_three_a_failure(self):
        self.make_run()
        self.registry(("example-thing", "stuck-a"))
        self.present("stuck-a")
        self.assertEqual(2, self.finish()[0])
        self.registry(("example-thing", "q"))
        self.assertEqual(3, self.finish(FAKE_CHECK="exit2")[0])
        self.registry(("example-nobin", "r"))
        code, lines = self.lines(FAKE_AFTER="absent")
        self.assertEqual(3, code)
        self.assertRegex(lines[0], r"\Aremoved example-nobin r \(remove failed: cannot start")

    def test_c11_a_signal_ends_the_run_with_130_no_traceback_and_keeps_the_registry(self):
        self.edit_cleanup(timeoutSeconds=60)
        self.make_run()
        self.registry(("example-thing", "slow"))
        self.present("slow")
        output = os.path.join(self.tmp, "process", "run-cleanup", RUN_ID)
        os.makedirs(output)
        partial = os.path.join(output, "finish.json.tmp")
        open(partial, "w").close()
        proc = subprocess.Popen([sys.executable, "-I", "-B", os.path.join(self.scripts, "run-cleanup.py"), "finish"],
                                env=self.environment(RUN_ID, FAKE_RM="hang"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.time() + 20
        while "rm 1 slow" not in self.calls() and time.time() < deadline and proc.poll() is None:
            time.sleep(0.05)
        self.assertEqual(None, proc.poll(), "the run is waiting on the slow remove")
        proc.send_signal(signal.SIGINT)
        out, err = proc.communicate(timeout=20)
        self.assertEqual(130, proc.returncode)
        self.assertNotIn("Traceback", err)
        self.assertIn("interrupted", err)
        self.assertFalse(os.path.exists(partial))
        self.assertEqual(1, len(self.registry_lines()))


class Commands(Case):
    def test_c2_a_timeout_stops_the_whole_process_group_of_the_command(self):
        self.edit_cleanup(timeoutSeconds=10)
        self.make_run()
        self.registry(("example-thing", "item"))
        code, lines = self.lines(FAKE_CHECK="grandchild")
        self.assertEqual(3, code)
        self.assertIn("timeout after 10 s", lines[0])
        self.assert_gone(self.grandchild(wait=1))

    def test_c11_a_signal_stops_the_whole_process_group_of_the_running_command(self):
        self.edit_cleanup(timeoutSeconds=120)
        self.make_run()
        self.registry(("example-thing", "item"))
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=number.name):
                pid_file = os.path.join(self.state, "grandchild.pid")
                if os.path.exists(pid_file):
                    os.remove(pid_file)
                proc = subprocess.Popen([sys.executable, "-I", "-B", os.path.join(self.scripts, "run-cleanup.py"), "finish"],
                                        env=self.environment(RUN_ID, FAKE_CHECK="grandchild"), stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True)
                pid = self.grandchild()
                proc.send_signal(number)
                try:
                    out, err = proc.communicate(timeout=600)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    out, err = proc.communicate()
                    self.fail("run-cleanup did not exit 600 s after %s; stderr: %r" % (number.name, err[-500:]))
                self.assertEqual(130, proc.returncode)
                self.assert_gone(pid)

    def test_c2_the_whole_stderr_of_a_command_reaches_its_log(self):
        self.make_run()
        self.registry(("example-thing", "item"))
        code, lines = self.lines(FAKE_CHECK="bigerr")
        self.assertEqual(3, code)
        log = re.search(r"\(log (.+)\)", lines[0]).group(1)
        with open(log, "rb") as f:
            content = f.read()
        self.assertGreater(len(content), 1024 * 1024)
        self.assertTrue(content.rstrip().endswith(b"LAST-LINE-MARK"), content[-80:])


class Route(unittest.TestCase):
    """Existing infrastructure: run-checks reaches both runners through its neutral entries (expected to pass at red and green)."""

    def checks(self):
        spec = importlib.util.spec_from_file_location("run_checks_under_test", os.path.join(KIT, "run_checks.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_c12_run_checks_lists_and_selects_both_runners(self):
        checks = self.checks()
        folder = os.path.join(".process", "scripts", "tests")
        names = checks.preflight.runner_names(checks.CHECKOUT, folder)
        for name in ("run_run_cleanup.py", "run_sql_cleanup.py"):
            self.assertIn(name, names)
            self.assertTrue(checks.wanted(os.path.join(folder, name), [".process/scripts/run-cleanup.py"]), name)

    def test_c12_run_runner_runs_the_entry_isolated_and_propagates_failure(self):
        checks = self.checks()
        root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        entry_folder = os.path.join(root, ".process", "scripts", "tests")
        project_folder = os.path.join(root, ".process", "project", "tests")
        os.makedirs(entry_folder)
        os.makedirs(project_folder)
        entry = os.path.join(entry_folder, "run_sql_cleanup.py")
        shutil.copy(os.path.join(KIT, "tests", "run_sql_cleanup.py"), entry)
        record = os.path.join(root, "flags.json")
        body = "import json, sys\nwith open(%r, 'w') as f:\n    json.dump([sys.flags.isolated, sys.flags.dont_write_bytecode, sys.argv], f)\nsys.exit(%d)\n"
        for code, expected in ((0, True), (1, False)):
            with open(os.path.join(project_folder, "run_sql_cleanup.py"), "w") as f:
                f.write(body % (record, code))
            result = checks.run_runner("process/run_sql_cleanup.py", entry, os.path.join(root, "log-%d" % code))
            self.assertIs(expected, result)
            with open(record) as f:
                isolated, no_bytecode, argv = json.load(f)
            self.assertEqual((1, 1), (isolated, no_bytecode))
            self.assertEqual(1, len(argv))


class Portability(unittest.TestCase):
    def test_c14_no_portability_term_appears_in_the_new_kit_files(self):
        with open(os.path.join(ROOT, ".process", "project.json")) as f:
            terms = json.load(f)["portability"]["terms"]
        files = [os.path.join(KIT, name) for name in COPIED] + [os.path.join(HERE, "run_run_cleanup.py"),
                                                              os.path.join(HERE, "run_sql_cleanup.py")]
        for path in files:
            self.assertTrue(os.path.isfile(path), path)
            with open(path) as f:
                text = f.read().lower()
            for term in terms:
                self.assertNotIn(term.lower(), text, "%s names %r" % (os.path.basename(path), term))


if __name__ == "__main__":
    unittest.main()
