"""Tests for ../train-record. Each test copies train-record, train-record.py and set_status.py (with the hook library it
loads) into a scratch .process/scripts/ beside its own .process/project.json, and runs it with the fake gh
(fake-gh-train-record/) first on PATH and TMPDIR in the scratch folder, so no test calls GitHub or leaves files
behind. The data is synthetic: PR #12, the train branch train/2026-11-20-1330 in example/repo. The expected texts
are literals or built here from the fixture records with this runner's own json module, never from the script.
The script uses no git, but GitRepository builds real temporary git repositories (git init, commits and a train/
branch, with GIT_CONFIG_NOSYSTEM=1, a temporary HOME and a fixed author) and takes every SHA and the branch name from
them, so the record's values are ones git made and `git check-ref-format --branch` and `git cat-file -t` judge.
TRAIN_RECORD_SOURCE, when set, names a folder holding the train-record.py to copy instead of the real one (how the
mutants are planted).

Usage: python3 -I -B run_train_record.py
"""
import ast
import copy
import hashlib
import importlib.util
import io
import json
import math
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import attribution_fixtures as fx  # noqa: E402

SCRIPTS = os.path.dirname(HERE)
PROCESS = os.path.dirname(SCRIPTS)
REPO = os.path.dirname(PROCESS)
FAKE_GH = os.path.join(HERE, "fake-gh-train-record")
SLUG = "example/repo"
PREFIX = "train/"
BRANCH = "train/2026-11-20-1330"
PROJECT = {"repository": {"slug": SLUG}, "train": {"branchPrefix": PREFIX}}
MINIMAL = {"repository": {"slug": SLUG}}
OFF = "train-record: project.json has no train.branchPrefix; the train record is off."
HEADING = "## Matrix timing — descending wall time"
EXEMPTION = "https://github.com/example/repo/pull/102#issuecomment-5"
# Comment URLs GitHub could issue: an owner of 1 to 39 letters, digits and hyphens that starts with a letter or digit,
# a repository of 1 to 100 letters, digits, dots, underscores and hyphens that isn't . or .., issues or pull, and a
# comment id from 1.
EXEMPTIONS_ACCEPTED = (
    "https://github.com/e/repo/pull/1#issuecomment-1",
    "https://github.com/" + "a" * 39 + "/repo/issues/7#issuecomment-99",
    "https://github.com/a-b/my_repo.js/pull/1#issuecomment-1",
    "https://github.com/example/.github/pull/1#issuecomment-1",
    "https://github.com/example/" + "r" * 100 + "/pull/1#issuecomment-1")
EXEMPTIONS_REFUSED = (
    "https://github.com/$$/&&/issues/1#issuecomment-1",
    "https://github.com/a)b/repo/pull/1#issuecomment-1",
    "https://github.com/../../pull/1#issuecomment-1",
    "https://github.com/ex`ample/repo/pull/1#issuecomment-1",
    "https://github.com/<b>/repo/pull/1#issuecomment-1",
    "https://github.com/a|b/repo/pull/1#issuecomment-1",
    "https://github.com/a#b/repo/pull/1#issuecomment-1",
    "https://github.com/%65xample/repo/pull/1#issuecomment-1",
    "https://github.com/-example/repo/pull/1#issuecomment-1",
    "https://github.com/" + "a" * 40 + "/repo/pull/1#issuecomment-1",
    "https://github.com/example/./pull/1#issuecomment-1",
    "https://github.com/example/../pull/1#issuecomment-1",
    "https://github.com/example/re$po/pull/1#issuecomment-1",
    "https://github.com/example/" + "r" * 101 + "/pull/1#issuecomment-1",
    "https://github.com/example/repo/discussions/1#issuecomment-1",  # kills M14 (discussions accepted)
    "https://github.com/example/repo/issues/1#issuecomment-0",  # kills M15 (comment id 0 accepted)
    "https://github.com/example/repo/pull/1#issuecomment-0")
CAP = 1 << 20  # the most bytes of a <json file> or project.json the script reads
MAXIMUM = 9007199254740991  # the largest number (and, negated, the smallest) the record holds: 2**53 - 1
SHOWN = 200  # the most characters of one text in an error line
INTERPRETERS = [sys.executable] + (["/usr/bin/python3"] if os.path.exists("/usr/bin/python3") and
                                   os.path.realpath("/usr/bin/python3") != os.path.realpath(sys.executable) else [])


def h(char):
    return char * 40


def deep(levels):
    return "[" * levels + "]" * levels


def command(log="logs/a.txt", seconds=12.5):
    return {"cmd": "pytest", "exit": 0, "seconds": seconds, "log": log}


def run_entry(run, at, kind="build", commands=(), result="pass"):
    return {"run": run, "at": at, "kind": kind, "head": h("c"), "result": result, "commands": list(commands)}


def empty_record():
    return {"train": BRANCH, "base": h("b"), "head": h("c"), "included": [], "dropped": [], "runs": [],
            "matrix": None}


def full_record():
    return {
        "train": BRANCH, "base": h("b"), "head": h("c"),
        "included": [
            {"pr": 101, "head": h("1"), "issue": 201, "added_at": "2026-11-20T13:30:00Z", "added_by_run": "run-1",
             "exemption": None, "resolutions": ["kept --> both sides", "second | text"]},
            {"pr": 102, "head": h("2"), "issue": None, "added_at": "2026-11-20T13:40:00Z", "added_by_run": "run-2",
             "exemption": EXEMPTION, "resolutions": []},
        ],
        "dropped": [
            {"pr": 103, "head": h("3"), "reason": "conflict", "files": ["a.txt", "b.txt"], "against_pr": 101,
             "run": "run-2", "at": "2026-11-20T13:41:00Z"},
            {"pr": 104, "head": h("4"), "reason": "build", "files": [], "against_pr": None, "run": "run-3",
             "at": "2026-11-20T13:42:00Z"},
        ],
        "runs": [
            run_entry("run-2", "2026-11-20T13:40:00Z", "matrix", [command()]),
            run_entry("run-1", "2026-11-20T13:30:00Z", "build"),
            run_entry("run-3", "2026-11-20T13:40:00Z", "build", [command(), command("logs/b.txt", 3)], "fail"),
        ],
        "matrix": [
            {"id": "unit-b", "start": "s1", "end": "e1", "seconds": 30, "result": "pass", "note": None},
            {"id": "unit-a", "start": "s2", "end": "e2", "seconds": 30, "result": "pass", "note": "slow | flaky"},
            {"id": "gate", "start": "s3", "end": "e3", "seconds": 100.5, "result": "fail", "note": "x"},
        ],
    }


def block(record):
    return "<!-- train-record v1\n%s\n-->" % json.dumps(record, indent=2, ensure_ascii=False).replace(">", "\\u003e")


def ascii_block(record):
    """The block with every non-ASCII character, a lone surrogate too, written as a JSON escape."""
    return "<!-- train-record v1\n%s\n-->" % json.dumps(record, indent=2).replace(">", "\\u003e")


EMPTY_SECTIONS = ("## Included PRs\n\nnone\n\n## Dropped PRs\n\nnone\n\n## Runs\n\nnone\n\n" + HEADING +
                  "\n\nnone\n\n## Generated-text resolutions\n\nnone\n\n")
FULL_SECTIONS = (
    "## Included PRs\n\n"
    "- #101 `111111111111` issue: #201, added 2026-11-20T13:30:00Z by run run-1, exemption: none\n"
    "- #102 `222222222222` issue: none, added 2026-11-20T13:40:00Z by run run-2, exemption: "
    + EXEMPTION + "\n\n"
    "## Dropped PRs\n\n"
    "- #103 `333333333333` conflict, at 2026-11-20T13:41:00Z by run run-2, files: a.txt, b.txt, against: #101\n"
    "- #104 `444444444444` build, at 2026-11-20T13:42:00Z by run run-3, files: none, against: none\n\n"
    "## Runs\n\n"
    "- run-2 2026-11-20T13:40:00Z matrix `cccccccccccc` pass, commands: 1\n"
    "- run-3 2026-11-20T13:40:00Z build `cccccccccccc` fail, commands: 2\n"
    "- run-1 2026-11-20T13:30:00Z build `cccccccccccc` pass, commands: 0\n\n" + HEADING + "\n\n"
    "| id | seconds | start | end | result | note |\n"
    "| --- | ---: | --- | --- | --- | --- |\n"
    "| gate | 100.5 | s3 | e3 | fail | x |\n"
    "| unit-a | 30 | s2 | e2 | pass | slow \\| flaky |\n"
    "| unit-b | 30 | s1 | e1 | pass | none |\n\n"
    "## Generated-text resolutions\n\n"
    "- #101: kept --> both sides\n"
    "- #101: second \\| text\n\n")
EMPTY_DESCRIPTION = EMPTY_SECTIONS + block(empty_record())
FULL_DESCRIPTION = FULL_SECTIONS + block(full_record())
# render's lines for full_record() (one per section heading, then the summary, whose %s is the saved path) and read's.
RENDER_ITEMS = ["train-record: Included PRs: 2", "train-record: Dropped PRs: 2", "train-record: Runs: 3",
                "train-record: Matrix timing: 3", "train-record: Generated-text resolutions: 2"]
RENDER_SUMMARY = ("train-record: rendered %d characters, %d lines; runs shown 3, folded 0; saved " %
                  (len(FULL_DESCRIPTION), FULL_DESCRIPTION.count("\n") + 1)) + "%s"
READ_ITEMS = ["train-record: train: " + BRANCH, "train-record: base: " + "b" * 40, "train-record: head: " + "c" * 40,
              "train-record: included: 2", "train-record: dropped: 2", "train-record: runs: 3",
              "train-record: matrix rows: 3"]
PROMO = "Promoted by the product owner: \"ship it\".\n\n"
OLD_SECTIONS = "## Included PRs\n\n- #1 old\n\n## Dropped PRs\n\nnone\n\n"
OLD_BLOCK = "<!-- train-record v1\n{}\n-->"


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def pr_state(body, branch=BRANCH, number="12"):
    return {"prs": {number: {"body": body, "headRefName": branch, "headRefOid": h("d")}}}


def schema_valid(schema, value, root=None):
    """A small JSON Schema evaluator for the keywords train-record.schema.json uses (it never reads the script)."""
    root = root or schema
    if "$ref" in schema:
        node = root
        for part in schema["$ref"].lstrip("#/").split("/"):
            node = node[part]
        return schema_valid(node, value, root)
    if "oneOf" in schema:
        return sum(schema_valid(s, value, root) for s in schema["oneOf"]) == 1
    kinds = schema.get("type")
    if kinds is not None:
        names = kinds if isinstance(kinds, list) else [kinds]
        if not any(type_is(name, value) for name in names):
            return False
    if "const" in schema and (value != schema["const"] or type(value) is not type(schema["const"])):
        return False
    if "enum" in schema and value not in schema["enum"]:
        return False
    if isinstance(value, str):
        if "pattern" in schema and not re.search(schema["pattern"], value):
            return False
        if len(value) < schema.get("minLength", 0):
            return False
    if type_is("number", value) and (value < schema.get("minimum", value) or value > schema.get("maximum", value)):
        return False
    if isinstance(value, dict):
        if any(key not in value for key in schema.get("required", [])):
            return False
        properties = schema.get("properties", {})
        if schema.get("additionalProperties") is False and any(key not in properties for key in value):
            return False
        if any(not schema_valid(properties[key], item, root) for key, item in value.items() if key in properties):
            return False
    if isinstance(value, list):
        if "items" in schema and not all(schema_valid(schema["items"], item, root) for item in value):
            return False
        if "contains" in schema:
            count = sum(schema_valid(schema["contains"], item, root) for item in value)
            if count < schema.get("minContains", 1) or count > schema.get("maxContains", len(value)):
                return False
    return True


def type_is(name, value):
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":  # JSON has no Infinity or NaN, so a non-finite float is no JSON number; an int is always finite
        return isinstance(value, (int, float)) and not isinstance(value, bool) and (
            isinstance(value, int) or math.isfinite(value))
    return {"string": str, "null": type(None), "object": dict, "array": list, "boolean": bool}[name] is type(value)


class Result:
    def __init__(self, done, calls):
        self.rc, self.out, self.err, self.calls = done.returncode, done.stdout, done.stderr, calls

    @property
    def lines(self):
        return self.out.splitlines()


class Base(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(prefix="train-record-")
        self.root = self.scratch.name
        self.home = os.path.join(self.root, "home")
        self.tmp = os.path.join(self.root, "tmp")
        os.makedirs(self.tmp)
        self.state_file = os.path.join(self.root, "state.json")
        self.log_file = os.path.join(self.root, "calls.log")
        self.install(PROJECT)
        self.set_state({})

    def tearDown(self):
        self.scratch.cleanup()

    def install(self, project):
        scripts = os.path.join(self.root, ".process", "scripts")
        os.makedirs(scripts, exist_ok=True)
        source = os.environ.get("TRAIN_RECORD_SOURCE", SCRIPTS)
        # pr-metadata.py and agent_logs.py are copied only so Independence can show the script needs neither.
        for name in ("train-record", "set_status.py", "criteria.py", "train_record_block.py", "pr-metadata.py",
                     "agent_logs.py", "train_project.py", "gh_process.py"):
            shutil.copy2(os.path.join(SCRIPTS, name), scripts)
        shutil.copy2(os.path.join(source, "train-record.py"), scripts)
        library = os.path.join(self.root, ".claude", "hooks", "lib")
        if not os.path.isdir(library):
            shutil.copytree(os.path.join(REPO, ".claude", "hooks", "lib"), library,
                            ignore=shutil.ignore_patterns("__pycache__", "tests"))
        with open(os.path.join(self.root, ".process", "project.json"), "w", encoding="utf-8") as f:
            json.dump(project, f)
        self.script = os.path.join(scripts, "train-record")

    def set_state(self, state):
        with open(self.state_file, "w", encoding="utf-8") as f:
            json.dump(state, f)

    def state(self):
        with open(self.state_file, encoding="utf-8") as f:
            return json.load(f)

    def env(self):
        return fx.environment(self.home, {"TMPDIR": self.tmp, "FAKE_GH_STATE": self.state_file,
                                          "FAKE_GH_LOG": self.log_file}, path_first=[FAKE_GH])

    def calls(self):
        if not os.path.exists(self.log_file):
            return []
        with open(self.log_file, encoding="utf-8") as f:
            return [json.loads(line)["argv"] for line in f]

    def run_script(self, *args, timeout=60):
        return self.finish(lambda: subprocess.run([self.script, *args], env=self.env(), capture_output=True,
                                                  text=True, cwd=self.root, timeout=timeout), timeout)

    def run_python(self, interpreter, *args, timeout=60):
        """The script run straight by `interpreter -I -B` (the wrapper finds python3 on PATH)."""
        path = os.path.join(os.path.dirname(self.script), "train-record.py")
        return self.finish(lambda: subprocess.run([interpreter, "-I", "-B", path, *args], env=self.env(),
                                                  capture_output=True, text=True, cwd=self.root, timeout=timeout),
                           timeout)

    def finish(self, start, timeout):
        try:
            done = start()
        except subprocess.TimeoutExpired:
            self.fail("the script was still running after %d seconds" % timeout)
        return Result(done, self.calls())

    def file(self, name, content):
        path = os.path.join(self.root, name)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(content if isinstance(content, str) else json.dumps(content))
        return path

    def write_args(self, record, body, pr="12"):
        return ("write", pr, self.file("record.json", record), "--expect-sha256", digest(body))

    def stored(self, body, record=None):
        """The description write stores over `body` (the one edit call's body)."""
        self.set_state(pr_state(body))
        done = self.run_script(*self.write_args(record or empty_record(), body))
        self.assertEqual(done.rc, 0, done.out)
        return self.state()["prs"]["12"]["body"]

    def runs_folders(self):
        folder = os.path.join(self.tmp, "process", "train-record")
        return os.listdir(folder) if os.path.isdir(folder) else []

    def run_folder(self):
        """The one run folder the run made, or a failure naming how many exist."""
        names = self.runs_folders()
        self.assertEqual(len(names), 1, "run folders: %r" % names)
        return os.path.join(self.tmp, "process", "train-record", names[0])

    def described(self, record, expect=0, name="r.json"):
        """render --json of `record` (a record or a file's text): the Result, with .out the description it carries
        when the run is exit 0 (the description is no longer on stdout by default). It asserts the exit code."""
        done = self.run_script("render", self.file(name, record), "--json")
        self.assertEqual(done.rc, expect, done.out)
        if expect == 0:
            done.out = json.loads(done.out)["description"]
        return done


class Render(Base):
    """Criteria 1, 2 (render), 4 (the 24-run cut) and 5."""

    def test_full_record_renders_the_exact_description(self):
        done = self.described(full_record())
        self.assertEqual((done.rc, done.out, done.calls), (0, FULL_DESCRIPTION, []))

    def test_same_record_renders_the_same_bytes_with_keys_in_any_order(self):
        reordered = {key: value for key, value in reversed(list(full_record().items()))}
        first = self.described(full_record())
        second = self.described(reordered)
        self.assertEqual((first.rc, second.rc, first.out), (0, 0, second.out))
        self.assertEqual(second.out, FULL_DESCRIPTION)

    def test_empty_record_renders_none_in_every_section(self):
        done = self.described(empty_record())
        self.assertEqual((done.rc, done.out), (0, EMPTY_DESCRIPTION))

    def test_text_cannot_open_a_second_block(self):
        record = full_record()
        record["included"][1]["resolutions"] = ["<!-- train-record v1\n{}\n-->"]
        done = self.described(record)
        self.assertEqual(done.rc, 0)
        self.assertEqual(len(re.findall(r"<!-- train-record v1[ \t]*\r?\n", done.out)), 1)
        self.assertIn("- #102: &lt;!-- train-record v1 {} -->\n", done.out)

    def test_block_json_has_no_closing_marker_inside(self):
        done = self.described(full_record())
        self.assertEqual(done.rc, 0)
        inside =done.out.split("<!-- train-record v1")[1]
        self.assertEqual(inside.count("-->"), 1)
        self.assertIn("kept --\\u003e both sides", inside)

    def runs_record(self, count):
        record = empty_record()
        record["runs"] = [run_entry("run-%02d" % n, "2026-11-20T13:%02d:00Z" % n) for n in range(count)]
        return record

    def shown(self, output):
        return [line for line in output.splitlines() if line.startswith("- run-")]

    def test_25_runs_show_the_newest_24_and_count_the_older_one(self):
        done = self.described(self.runs_record(25))
        shown = self.shown(done.out)
        self.assertEqual((len(shown), [s[:8] for s in shown[:1] + shown[-1:]]), (24, ["- run-24", "- run-01"]))
        self.assertIn("\n1 older runs not shown\n", done.out)

    def test_runs_with_the_same_time_are_listed_in_run_order(self):
        record = empty_record()
        record["runs"] = [run_entry("run-b", "2026-11-20T13:40:00Z"), run_entry("run-a", "2026-11-20T13:40:00Z"),
                          run_entry("run-c", "2026-11-20T13:41:00Z")]
        done = self.described(record)
        self.assertEqual([line[:7] for line in self.shown(done.out)], ["- run-c", "- run-a", "- run-b"])

    def test_24_runs_show_all_with_no_older_line(self):
        done = self.described(self.runs_record(24))
        self.assertEqual(len(self.shown(done.out)), 24)
        self.assertNotIn("older runs not shown", done.out)

    def test_the_older_count_includes_the_folded_entry(self):
        record = self.runs_record(25)
        record["runs"].insert(0, {"folded": 5, "kind": "build", "from": "2026-11-19T01:00:00Z",
                                  "to": "2026-11-19T02:00:00Z"})
        done = self.described(record)
        self.assertIn("\n6 older runs not shown\n", done.out)


class Size(Base):
    """Criterion 4's 60,000-character limit and the folding."""

    def big(self, kinds, log_length):
        record = empty_record()
        record["runs"] = [run_entry("run-%d" % n, "2026-11-20T10:0%d:00Z" % n, kind, [command("L" * log_length)])
                          for n, kind in enumerate(kinds)]
        return record

    def rendered(self, record, expect=0):
        return self.described(record, expect)

    def exactly(self, kind, extra=0):
        """A one-run record whose description is 60,000 characters long, plus `extra`."""
        base = len(self.rendered(self.big([kind], 1)).out)
        return self.big([kind], 1 + 60000 - base + extra)

    def test_a_description_of_exactly_60000_characters_is_not_folded(self):
        done = self.rendered(self.exactly("build"))
        self.assertEqual((done.rc, len(done.out)), (0, 60000))
        self.assertNotIn('"folded"', done.out)

    def test_one_character_over_folds_the_build_run(self):
        done = self.rendered(self.exactly("build", 1))
        self.assertEqual(done.rc, 0)
        self.assertIn('"folded": 1,\n      "kind": "build",\n      "from": "2026-11-20T10:00:00Z",', done.out)
        self.assertLess(len(done.out), 60000)

    def test_the_oldest_build_run_by_time_folds_first(self):
        record = self.big(["build", "build", "build"], 22000)
        record["runs"].append(record["runs"].pop(0))
        done = self.rendered(record)
        self.assertEqual(done.rc, 0)
        self.assertIn('"folded": 1,\n      "kind": "build",\n      "from": "2026-11-20T10:00:00Z",\n      "to": '
                      '"2026-11-20T10:00:00Z"', done.out)
        self.assertIn('"run": "run-1"', done.out)
        self.assertNotIn('"run": "run-0"', done.out)

    def test_an_existing_folded_entry_grows_and_stays_first(self):
        record = self.big(["build", "build", "build"], 22000)
        record["runs"].insert(0, {"folded": 3, "kind": "build", "from": "2026-11-19T00:00:00Z",
                                  "to": "2026-11-19T01:00:00Z"})
        done = self.rendered(record)
        self.assertEqual(done.rc, 0)
        self.assertIn('"runs": [\n    {\n      "folded": 4,\n      "kind": "build",\n      "from": '
                      '"2026-11-19T00:00:00Z",\n      "to": "2026-11-20T10:00:00Z"', done.out)

    def test_an_existing_folded_entry_widens_to_a_folded_run_that_is_earlier(self):
        record = self.big(["build", "build", "build"], 22000)
        record["runs"].insert(0, {"folded": 3, "kind": "build", "from": "2026-11-21T00:00:00Z",
                                  "to": "2026-11-22T00:00:00Z"})
        done = self.rendered(record)
        self.assertEqual(done.rc, 0)
        self.assertIn('"folded": 4,\n      "kind": "build",\n      "from": "2026-11-20T10:00:00Z",\n      "to": '
                      '"2026-11-22T00:00:00Z"', done.out)

    def test_matrix_runs_never_fold_and_a_long_description_is_exit_2(self):
        calibrate = len(self.rendered(self.big(["matrix"], 1)).out)
        done = self.rendered(self.big(["matrix"], 61000), expect=2)
        size = calibrate + 61000 - 1
        self.assertEqual((done.rc, done.lines), (2, ["train-record: the description is %d characters after "
                                                     "folding; the limit is 60000; nothing written." % size]))

    def test_write_counts_the_preamble_and_stores_the_folded_record(self):
        preamble = "P" * 30000 + "\n"
        record = self.big(["build", "build", "build"], 12000)
        stored = self.stored(preamble, record)
        self.assertEqual((stored[:30001], len(stored) <= 60000), (preamble, True))
        self.assertIn('"folded": 1', stored)

    def test_write_over_the_limit_after_folding_writes_nothing(self):
        record = self.big(["matrix"], 61000)
        self.set_state(pr_state(PROMO))
        done = self.run_script(*self.write_args(record, PROMO))
        self.assertEqual(done.rc, 2)
        self.assertRegex(done.out, r"train-record: the description is [0-9]+ characters after folding")
        self.assertEqual([c[:2] for c in done.calls], [["api", "graphql"]])


class Schema(Base):
    """The hand-written checker and train-record.schema.json agree: criterion 1's definition."""

    def cases(self):
        valid = {"full": full_record(), "empty": empty_record()}
        folded = full_record()
        folded["runs"].insert(0, {"folded": 2, "kind": "build", "from": "a", "to": "b"})
        valid["folded entry"] = folded
        issue_comment = full_record()
        issue_comment["included"][1]["exemption"] = "https://github.com/example/repo/issues/7#issuecomment-99"
        valid["exemption on an issue"] = issue_comment
        broken = {}

        def mutate(name, change):
            record = copy.deepcopy(full_record())
            change(record)
            broken[name] = record

        def accept(name, change):
            record = copy.deepcopy(full_record())
            change(record)
            valid[name] = record

        for url in EXEMPTIONS_ACCEPTED:
            accept("exemption " + url, lambda r, u=url: r["included"][1].update(exemption=u))
        for url in EXEMPTIONS_REFUSED:
            mutate("exemption " + url, lambda r, u=url: r["included"][1].update(exemption=u))
        accept("seconds at the maximum", lambda r: r["matrix"][0].update(seconds=MAXIMUM))
        accept("seconds as a float below the maximum", lambda r: r["matrix"][0].update(seconds=1e15))
        accept("exit at the maximum", lambda r: r["runs"][0]["commands"][0].update(exit=MAXIMUM))
        accept("exit at minus the maximum", lambda r: r["runs"][0]["commands"][0].update(exit=-MAXIMUM))
        accept("pr at the maximum", lambda r: r["included"][0].update(pr=MAXIMUM))
        mutate("seconds of 400 digits", lambda r: r["matrix"][0].update(seconds=10 ** 400))
        mutate("command seconds of 400 digits", lambda r: r["runs"][0]["commands"][0].update(seconds=10 ** 400))
        mutate("exit of 400 digits", lambda r: r["runs"][0]["commands"][0].update(exit=10 ** 400))
        mutate("exit of minus 400 digits", lambda r: r["runs"][0]["commands"][0].update(exit=-10 ** 400))
        mutate("pr of 400 digits", lambda r: r["included"][0].update(pr=10 ** 400))
        mutate("issue of 400 digits", lambda r: r["included"][0].update(issue=10 ** 400))
        mutate("against_pr of 400 digits", lambda r: r["dropped"][0].update(against_pr=10 ** 400))
        mutate("folded count of 400 digits", lambda r: r["runs"].insert(
            0, {"folded": 10 ** 400, "kind": "build", "from": "a", "to": "b"}))
        mutate("seconds above the maximum", lambda r: r["matrix"][0].update(seconds=MAXIMUM + 1))
        mutate("seconds as a float above the maximum", lambda r: r["matrix"][0].update(seconds=1e300))
        mutate("exit above the maximum", lambda r: r["runs"][0]["commands"][0].update(exit=MAXIMUM + 1))
        mutate("exit below minus the maximum", lambda r: r["runs"][0]["commands"][0].update(exit=-MAXIMUM - 1))
        mutate("pr above the maximum", lambda r: r["included"][0].update(pr=MAXIMUM + 1))

        for key in full_record():
            mutate("no " + key, lambda r, k=key: r.pop(k))
        mutate("extra top key", lambda r: r.update(extra=1))
        mutate("short base", lambda r: r.update(base="a" * 39))
        mutate("uppercase head", lambda r: r.update(head="A" * 40))
        mutate("train not text", lambda r: r.update(train=3))
        mutate("train with a space", lambda r: r.update(train="train/a b"))
        mutate("train with two dots", lambda r: r.update(train="train/a..b"))
        mutate("train ending .lock", lambda r: r.update(train="train/a.lock"))
        accept("train with an at sign and a dot", lambda r: r.update(train="train/x@y.z"))
        mutate("pr as text", lambda r: r["included"][0].update(pr="101"))
        mutate("pr as bool", lambda r: r["included"][0].update(pr=True))
        mutate("pr zero", lambda r: r["included"][0].update(pr=0))
        mutate("included extra", lambda r: r["included"][0].update(extra=1))
        mutate("included no issue", lambda r: r["included"][0].pop("issue"))
        mutate("resolutions not list", lambda r: r["included"][0].update(resolutions="x"))
        mutate("exemption number", lambda r: r["included"][0].update(exemption=4))
        mutate("exemption not a url", lambda r: r["included"][1].update(exemption="not a url"))
        mutate("exemption http", lambda r: r["included"][1].update(exemption=EXEMPTION.replace("https", "http")))
        mutate("exemption no fragment", lambda r: r["included"][1].update(exemption=EXEMPTION.split("#")[0]))
        mutate("exemption trailing space", lambda r: r["included"][1].update(exemption=EXEMPTION + " "))
        mutate("exemption empty", lambda r: r["included"][1].update(exemption=""))
        mutate("bad reason", lambda r: r["dropped"][0].update(reason="other"))
        mutate("reason merge", lambda r: r["dropped"][0].update(reason="merge"))
        mutate("reason upper case", lambda r: r["dropped"][0].update(reason="Conflict"))
        mutate("files not list", lambda r: r["dropped"][0].update(files="a"))
        mutate("against as text", lambda r: r["dropped"][0].update(against_pr="101"))
        mutate("dropped no run", lambda r: r["dropped"][0].pop("run"))
        mutate("bad kind", lambda r: r["runs"][0].update(kind="other"))
        mutate("run no commands", lambda r: r["runs"][0].pop("commands"))
        mutate("exit as text", lambda r: r["runs"][0]["commands"][0].update(exit="0"))
        mutate("seconds negative", lambda r: r["runs"][0]["commands"][0].update(seconds=-1))
        mutate("command extra", lambda r: r["runs"][0]["commands"][0].update(extra=1))
        mutate("folded kind matrix", lambda r: r["runs"].insert(0, {"folded": 2, "kind": "matrix", "from": "a",
                                                                    "to": "b"}))
        mutate("two folded entries", lambda r: r["runs"].extend(
            [{"folded": 2, "kind": "build", "from": "a", "to": "b"},
             {"folded": 3, "kind": "build", "from": "c", "to": "d"}]))
        mutate("folded zero", lambda r: r["runs"].insert(0, {"folded": 0, "kind": "build", "from": "a", "to": "b"}))
        mutate("folded no to", lambda r: r["runs"].insert(0, {"folded": 1, "kind": "build", "from": "a"}))
        mutate("run is text", lambda r: r["runs"].append("run"))
        mutate("matrix is object", lambda r: r.update(matrix={}))
        mutate("matrix no note", lambda r: r["matrix"][0].pop("note"))
        mutate("matrix seconds text", lambda r: r["matrix"][0].update(seconds="1"))
        mutate("matrix note number", lambda r: r["matrix"][0].update(note=1))
        return valid, broken

    def non_finite(self):
        """JSON texts whose number Python reads as inf or nan: the same record with each one as a matrix row's seconds
        (valid JSON has no such number, so the schema refuses them and so must the script)."""
        text = json.dumps(full_record())
        return {"seconds Infinity": text.replace("100.5", "Infinity"), "seconds -Infinity": text.replace(
            "100.5", "-Infinity"), "seconds NaN": text.replace("100.5", "NaN"), "seconds 1e999": text.replace(
            "100.5", "1e999")}

    def test_checker_and_schema_agree_on_every_fixture(self):
        with open(os.path.join(SCRIPTS, "train-record.schema.json"), encoding="utf-8") as f:
            schema = json.load(f)
        valid, broken = self.cases()
        for expected, group in ((True, valid), (False, broken)):
            for name, record in group.items():
                with self.subTest(name):
                    done = self.run_script("render", self.file("r.json", record))
                    self.assertEqual(schema_valid(schema, record), expected, "schema")
                    self.assertEqual(done.rc == 0, expected, done.out)
                    self.assertNotIn("Traceback", done.err)  # a refusal is exit 1 either way, so a crash must not pass
        for name, text in self.non_finite().items():
            with self.subTest(name):
                done = self.run_script("render", self.file("r.json", text))
                self.assertFalse(schema_valid(schema, json.loads(text)), "schema")
                self.assertEqual(done.rc, 1, done.out)

    def test_the_schema_names_its_draft_and_every_top_key(self):
        with open(os.path.join(SCRIPTS, "train-record.schema.json"), encoding="utf-8") as f:
            schema = json.load(f)
        self.assertEqual(schema.get("$schema"), "https://json-schema.org/draft/2020-12/schema")
        self.assertEqual(list(schema.get("properties", {})), ["train", "base", "head", "included", "dropped", "runs",
                                                      "matrix"])


class Arguments(Base):
    """Exit 1: bad arguments, files and configuration (criterion 11)."""

    def usage(self, done):
        self.assertEqual((done.rc, done.out.startswith("train-record: usage: "), len(done.lines), done.calls),
                         (1, True, 1, []), done.out)

    def test_no_command_and_unknown_command_print_the_usage(self):
        self.usage(self.run_script())
        self.usage(self.run_script("rename", "12"))

    def test_a_pr_that_is_not_a_number_prints_the_usage(self):
        self.usage(self.run_script("read", "twelve"))
        self.usage(self.run_script("read", "0"))

    def test_write_needs_the_expected_sha_in_hex(self):
        path = self.file("r.json", empty_record())
        self.usage(self.run_script("write", "12", path))
        self.usage(self.run_script("write", "12", path, "--expect-sha256", "abc"))

    def test_an_unknown_option_prints_the_usage(self):
        self.usage(self.run_script("render", self.file("r.json", empty_record()), "--bogus"))
        self.usage(self.run_script("read", "12", "--bogus"))
        self.usage(self.run_script("read", "12", "--expect-sha256", "a" * 64))

    def test_an_unreadable_json_file_is_exit_1(self):
        done = self.run_script("render", os.path.join(self.root, "missing.json"))
        self.assertEqual((done.rc, len(done.lines)), (1, 1))
        self.assertRegex(done.out, r"^train-record: can't read .*missing\.json")

    def test_a_json_file_that_is_not_json_is_exit_1(self):
        done = self.run_script("render", self.file("r.json", "{nope"))
        self.assertEqual((done.rc, len(done.lines)), (1, 1))
        self.assertRegex(done.out, r"^train-record: .*r\.json isn't JSON")

    def test_an_invalid_record_names_each_problem(self):
        record = empty_record()
        record["base"] = "short"
        del record["matrix"]
        done = self.run_script("render", self.file("r.json", record))
        self.assertEqual(done.rc, 1)
        self.assertEqual(done.lines, ["train-record: r.json: base isn't 40 lowercase hex characters",
                                      "train-record: r.json: matrix is missing"])

    def test_problems_print_at_most_40_lines(self):
        record = full_record()
        record["included"] = [{"pr": n} for n in range(100)]
        done = self.run_script("render", self.file("r.json", record))
        self.assertEqual(done.rc, 1)
        self.assertEqual(len(done.lines), 40)
        self.assertRegex(done.lines[-1], r"^train-record: and [0-9]+ more problems$")

    def test_a_project_json_that_can_not_be_read_is_exit_1(self):
        os.unlink(os.path.join(self.root, ".process", "project.json"))
        done = self.run_script("render", self.file("r.json", empty_record()))
        self.assertEqual((done.rc, len(done.lines)), (1, 1))
        self.assertRegex(done.out, r"^train-record: can't read .*project\.json")

    def test_a_prefix_with_no_repository_slug_is_exit_1_for_read_and_write(self):
        self.install({"train": {"branchPrefix": PREFIX}})
        path = self.file("r.json", empty_record())
        for args in (("read", "12"), ("write", "12", path, "--expect-sha256", "a" * 64)):
            with self.subTest(args[0]):
                done = self.run_script(*args)
                self.assertEqual((done.rc, done.calls), (1, []))
                self.assertEqual(done.lines, ["train-record: project.json has no repository.slug."])

    def test_a_prefix_that_is_not_a_non_empty_text_is_exit_1(self):
        path = self.file("r.json", empty_record())
        for prefix in ("", 5, ["train/"]):
            with self.subTest(repr(prefix)):
                self.install({"repository": {"slug": SLUG}, "train": {"branchPrefix": prefix}})
                done = self.run_script("render", path)
                self.assertEqual((done.rc, done.calls), (1, []))
                self.assertEqual(done.lines, ["train-record: train.branchPrefix in project.json isn't a non-empty "
                                              "text."])

    def test_an_out_file_that_can_not_be_written_is_exit_1(self):
        done = self.run_script("render", self.file("r.json", empty_record()), "--out", self.root)
        self.assertEqual((done.rc, len(done.lines)), (1, 1))
        self.assertRegex(done.out, r"^train-record: can't write ")

    def test_an_out_file_that_is_not_a_regular_file_is_exit_1(self):
        done = self.run_script("render", self.file("r.json", empty_record()), "--out", os.devnull)
        self.assertEqual((done.rc, done.lines), (1, ["train-record: %s isn't a regular file" % os.devnull]))

    def test_an_upper_case_sha_is_refused_as_usage(self):
        self.usage(self.run_script("write", "12", self.file("r.json", empty_record()), "--expect-sha256",
                                   digest("x").upper()))

    def test_two_folded_entries_are_exit_1_naming_the_field(self):
        record = empty_record()
        record["runs"] = [{"folded": 2, "kind": "build", "from": "a", "to": "b"},
                          {"folded": 3, "kind": "build", "from": "c", "to": "d"}]
        done = self.run_script("render", self.file("r.json", record))
        self.assertEqual((done.rc, done.lines), (1, ["train-record: r.json: runs holds more than one folded entry"]))

    def test_a_number_that_is_not_finite_is_exit_1(self):
        text = json.dumps(full_record())
        for word, line in (("Infinity", "r.json isn't JSON"), ("-Infinity", "r.json isn't JSON"),
                           ("NaN", "r.json isn't JSON"),
                           ("1e999", "r.json: matrix[2].seconds isn't a number from 0")):
            with self.subTest(word):
                done = self.run_script("render", self.file("r.json", text.replace("100.5", word)))
                self.assertEqual((done.rc, done.lines), (1, ["train-record: " + line]))

    def test_project_json_with_a_constant_that_is_not_json_is_exit_1(self):
        self.install(PROJECT)
        with open(os.path.join(self.root, ".process", "project.json"), "w", encoding="utf-8") as f:
            f.write('{"repository": {"slug": "example/repo"}, "train": {"branchPrefix": "train/"}, "other": NaN}')
        done = self.run_script("render", self.file("r.json", empty_record()))
        self.assertEqual((done.rc, len(done.lines)), (1, 1))
        self.assertRegex(done.out, r"^train-record: can't read .*project\.json")

    def test_json_nested_too_deep_is_one_line_and_exit_1_for_the_file_and_project_json(self):
        done = self.run_script("render", self.file("r.json", deep(150000)))
        self.assertEqual((done.rc, done.lines, done.err), (1, ["train-record: r.json isn't JSON"], ""))
        with open(os.path.join(self.root, ".process", "project.json"), "w", encoding="utf-8") as f:
            f.write(deep(150000))
        done = self.run_script("render", self.file("r.json", empty_record()))
        self.assertEqual((done.rc, len(done.lines), done.err), (1, 1, ""))
        self.assertRegex(done.out, r"^train-record: can't read .*project\.json")

    def test_a_lone_surrogate_in_a_text_of_the_file_is_exit_1_before_any_output_for_render(self):
        for line, change in (("train isn't a non-empty text", lambda r: r.update(train="train/\ud800")),
                             ("matrix[0].note isn't text or null",
                              lambda r: r["matrix"][0].update(note="bad \udfff")),
                             ("included[1].exemption isn't a GitHub comment URL or null",
                              lambda r: r["included"][1].update(exemption=EXEMPTION.replace("example", "\ud800")))):
            with self.subTest(line):
                record = full_record()
                change(record)
                target = os.path.join(self.root, "out.md")
                done = self.run_script("render", self.file("r.json", record), "--out", target)
                self.assertEqual((done.rc, done.lines, done.err), (1, ["train-record: r.json: " + line], ""))
                self.assertFalse(os.path.exists(target))

    def test_a_lone_surrogate_in_a_text_of_the_file_is_exit_1_before_any_gh_call_for_write(self):
        record = full_record()
        record["included"][0]["resolutions"] = ["bad \ud83d"]
        self.set_state(pr_state(PROMO))
        done = self.run_script(*self.write_args(record, PROMO))
        self.assertEqual((done.rc, done.calls, done.err), (1, [], ""))
        self.assertEqual(done.lines, ["train-record: record.json: included[0].resolutions[0] isn't a non-empty "
                                      "text"])
        self.assertEqual(self.state()["prs"]["12"]["body"], PROMO)

    def test_a_fifo_with_no_writer_is_refused_at_once_for_the_json_file_project_json_and_out(self):
        fifo = os.path.join(self.root, "pipe")
        os.mkfifo(fifo)
        project = os.path.join(self.root, ".process", "project.json")
        record = self.file("r.json", empty_record())
        with self.subTest("json file"):
            done = self.run_script("render", fifo, timeout=10)
            self.assertEqual((done.rc, done.lines), (1, ["train-record: %s isn't a regular file" % fifo]))
        with self.subTest("project.json"):
            os.unlink(project)
            os.mkfifo(project)
            done = self.run_script("render", record, timeout=10)
            self.assertEqual((done.rc, len(done.lines)), (1, 1))
            self.assertRegex(done.out, r"^train-record: .*project\.json isn't a regular file$")
        with self.subTest("--out"):
            if os.path.exists(project):
                os.unlink(project)  # install() writes project.json, which would wait on a FIFO with no reader
            self.install(PROJECT)
            done = self.run_script("render", record, "--out", fifo, timeout=10)
            self.assertEqual((done.rc, len(done.lines)), (1, 1))
            self.assertRegex(done.out, r"^train-record: can't write ")

    def test_a_json_file_or_project_json_over_one_mebibyte_is_refused_and_exactly_that_size_is_read(self):
        text = json.dumps(empty_record())
        exact = text + " " * (CAP - len(text))
        done = self.described(exact)
        self.assertEqual((done.rc, done.out), (0, EMPTY_DESCRIPTION))
        done = self.run_script("render", self.file("r.json", exact + " "))
        self.assertEqual((done.rc, done.lines), (1, ["train-record: %s is over %d bytes" % (
            os.path.join(self.root, "r.json"), CAP)]))
        project = json.dumps(PROJECT)
        path = os.path.join(self.root, ".process", "project.json")
        for extra, rc in ((0, 0), (1, 1)):
            with self.subTest("project.json %d over" % extra):
                with open(path, "w", encoding="utf-8") as f:
                    f.write(project + " " * (CAP - len(project) + extra))
                done = self.run_script("render", self.file("r.json", empty_record()))
                self.assertEqual(done.rc, rc, done.out)
                if rc:
                    self.assertRegex(done.out, r"project\.json is over %d bytes$" % CAP)

    def test_a_project_json_that_is_not_an_object_is_exit_1(self):
        for value in ([], None, "train/", 5):
            with self.subTest(repr(value)):
                self.install(value)
                done = self.run_script("render", self.file("r.json", empty_record()))
                self.assertEqual((done.rc, done.lines, done.calls), (1, ["train-record: project.json isn't a JSON "
                                                                          "object."], []))

    def test_a_train_that_is_not_an_object_is_exit_1_and_is_not_the_capability_off(self):
        for value in ([], None, "train/", 5):
            with self.subTest(repr(value)):
                self.install({"repository": {"slug": SLUG}, "train": value})
                done = self.run_script("render", self.file("r.json", empty_record()))
                self.assertEqual((done.rc, done.lines, done.calls), (1, ["train-record: train in project.json isn't "
                                                                          "an object."], []))

    def test_a_prefix_that_is_blank_or_null_is_exit_1(self):
        for prefix in (" ", "\t \n", None):
            with self.subTest(repr(prefix)):
                self.install({"repository": {"slug": SLUG}, "train": {"branchPrefix": prefix}})
                done = self.run_script("render", self.file("r.json", empty_record()))
                self.assertEqual((done.rc, done.calls), (1, []))
                self.assertEqual(done.lines, ["train-record: train.branchPrefix in project.json isn't a non-empty "
                                              "text."])


class Limits(Base):
    """Criterion 11 (N1): a number no float can hold is a problem on one line for every command, never a traceback."""

    PLACES = (("matrix row seconds", lambda r: r["matrix"][0].update(seconds=10 ** 400),
               "matrix[0].seconds isn't a number from 0"),
              ("command seconds", lambda r: r["runs"][0]["commands"][0].update(seconds=10 ** 400),
               "runs[0].commands[0].seconds isn't a number from 0"),
              ("command exit", lambda r: r["runs"][0]["commands"][0].update(exit=10 ** 400),
               "runs[0].commands[0].exit isn't a whole number"),
              ("pr", lambda r: r["included"][0].update(pr=10 ** 400), "included[0].pr isn't a whole number from 1"))

    def record(self, change):
        record = full_record()
        change(record)
        return record

    def test_render_is_exit_1_with_one_line_and_no_traceback(self):
        for name, change, line in self.PLACES:
            with self.subTest(name):
                done = self.run_script("render", self.file("r.json", self.record(change)))
                self.assertEqual((done.rc, done.lines, done.err), (1, ["train-record: r.json: " + line], ""))

    def test_write_is_exit_1_with_one_line_before_any_gh_call(self):
        for name, change, line in self.PLACES:
            with self.subTest(name):
                self.set_state(pr_state(PROMO))
                done = self.run_script(*self.write_args(self.record(change), PROMO))
                self.assertEqual((done.rc, done.lines, done.err, done.calls),
                                 (1, ["train-record: record.json: " + line], "", []))

    def test_read_of_a_block_holding_one_is_exit_3_with_one_line(self):
        for name, change, line in self.PLACES:
            with self.subTest(name):
                self.set_state(pr_state(block(self.record(change))))
                done = self.run_script("read", "12")
                self.assertEqual((done.rc, done.lines, done.err), (3, ["train-record: #12's block: " + line], ""))

    def test_the_docstring_and_the_schema_name_the_same_maximum(self):
        with open(os.path.join(SCRIPTS, "train-record.py"), encoding="utf-8") as f:
            doc = " ".join(ast.get_docstring(ast.parse(f.read())).split())
        self.assertIn("from -%d to %d" % (MAXIMUM, MAXIMUM), doc)
        with open(os.path.join(SCRIPTS, "train-record.schema.json"), encoding="utf-8") as f:
            schema = json.load(f)
        self.assertEqual(schema["$defs"]["number"]["maximum"], MAXIMUM)


class Bounded(Base):
    """Criterion 10 (N4): every text in an error line is cleaned (whitespace runs one space, `|` and `<` escaped) and cut
    to 200 characters, so a refusal is short and its 40 lines are 40 physical lines."""

    PLACES = (("the record", lambda r, key: r.update({key: 1}), ""),
              ("an included PR", lambda r, key: r["included"][0].update({key: 1}), "included[0]."))

    def keyed(self, change, key):
        record = full_record()
        change(record, key)
        return record

    def refusals(self, key, shown):
        """For each place a record can hold an unknown key, render's and read's one line for it."""
        for name, change, where in self.PLACES:
            with self.subTest("render, " + name):
                done = self.run_script("render", self.file("r.json", self.keyed(change, key)))
                self.assertEqual((done.rc, done.lines, done.err),
                                 (1, ["train-record: r.json: %s%s isn't a known key" % (where, shown)], ""))
            with self.subTest("read, " + name):
                self.set_state(pr_state(block(self.keyed(change, key))))
                done = self.run_script("read", "12")
                self.assertEqual((done.rc, done.lines, done.err),
                                 (3, ["train-record: #12's block: %s%s isn't a known key" % (where, shown)], ""))

    def test_an_unknown_key_of_100_newlines_is_one_line(self):
        self.refusals("\n" * 100 + "x", "x")

    def test_an_unknown_key_of_300000_characters_is_cut_to_200(self):
        self.refusals("k" * 300000, "k" * SHOWN)

    def test_an_unknown_key_with_a_pipe_and_an_angle_bracket_is_escaped(self):
        self.refusals("a | <b>", "a \\| &lt;b>")

    def test_many_unknown_keys_with_newlines_print_40_lines(self):
        record = empty_record()
        for n in range(100):
            record["k%d\n\n\nz" % n] = 1
        done = self.run_script("render", self.file("r.json", record))
        self.assertEqual((done.rc, len(done.lines), done.err), (1, 40, ""))
        self.assertEqual((done.lines[0], done.lines[-1]),
                         ("train-record: r.json: k0 z isn't a known key", "train-record: and 61 more problems"))

    def test_a_head_branch_with_newlines_or_100000_characters_is_cleaned_and_cut_for_read_and_write(self):
        for name, branch, shown in (("newlines", "feature/a\n\n b|c<d", "feature/a b\\|c&lt;d"),
                                    ("long", "feature/" + "x" * 300000, ("feature/" + "x" * 300000)[:SHOWN])):
            with self.subTest("read, " + name):
                self.set_state(pr_state(PROMO, branch=branch))
                done = self.run_script("read", "12")
                self.assertEqual((done.rc, done.lines, done.err), (2, [
                    "train-record: #12's head branch %s isn't under train.branchPrefix train/." % shown], ""))
            with self.subTest("write, " + name):
                self.set_state(pr_state(PROMO, branch=branch))
                done = self.run_script(*self.write_args(empty_record(), PROMO))
                self.assertEqual((done.rc, done.lines, done.err), (2, [
                    "train-record: #12's head branch %s isn't under train.branchPrefix train/; nothing written." %
                    shown], ""))

    def test_a_record_train_with_newlines_or_300000_characters_is_cleaned_and_cut(self):
        # A train with whitespace is no git branch name (GitRepository), so the cleaning is shown with `|` and `<`.
        for name, train, shown in (("pipe and angle bracket", "feature/a|b<c", "feature/a\\|b&lt;c"),
                                   ("long", "feature/" + "x" * 300000, ("feature/" + "x" * 300000)[:SHOWN])):
            with self.subTest(name):
                record = empty_record()
                record["train"] = train
                done = self.run_script(*self.write_args(record, PROMO))
                self.assertEqual((done.rc, done.lines, done.err, done.calls), (2, [
                    "train-record: the record's train %s isn't under train.branchPrefix train/; nothing written." %
                    shown], "", []))

    def test_a_branch_prefix_of_300000_characters_is_cut(self):
        prefix = "p/" + "y" * 300000
        self.install({"repository": {"slug": SLUG}, "train": {"branchPrefix": prefix}})
        self.set_state(pr_state(PROMO))
        done = self.run_script("read", "12")
        self.assertEqual((done.rc, done.lines), (2, ["train-record: #12's head branch %s isn't under "
                                                     "train.branchPrefix %s." % (BRANCH, prefix[:SHOWN])]))

    def test_a_repository_slug_of_50000_characters_is_cut(self):
        slug = "example/" + "r" * 50000
        self.install({"repository": {"slug": slug}, "train": {"branchPrefix": PREFIX}})
        self.set_state(pr_state(PROMO))
        done = self.run_script("read", "99")
        self.assertEqual((done.rc, done.lines), (3, ["train-record: no pull request #99 in %s." % slug[:SHOWN]]))

    def test_a_gh_message_is_cleaned_and_cut_to_200(self):
        self.set_state(dict(pr_state(PROMO), failRead="HTTP <500> | " + "m" * 300 + "\nsecond line"))
        done = self.run_script("read", "12")
        self.assertEqual(done.rc, 3)
        self.assertEqual(done.lines[0], "train-record: " + ("gh api graphql failed (exit 1): HTTP &lt;500> \\| " +
                                                           "m" * 300)[:SHOWN])
        self.assertEqual(len(done.lines), 2)

    def test_a_file_name_with_a_newline_is_one_line_in_every_error(self):
        name = os.path.join(self.root, "r\nbad.json")
        self.file("r\nbad.json", "{nope")
        done = self.run_script("render", name)
        self.assertEqual((done.rc, done.lines), (1, ["train-record: r bad.json isn't JSON"]))
        missing = os.path.join(self.root, "m\nissing.json")
        done = self.run_script("render", missing)
        self.assertEqual((done.rc, len(done.lines)), (1, 1))
        self.assertTrue(done.lines[0].startswith("train-record: can't read %s/m issing.json: " % self.root), done.out)
        target = os.path.join(self.root, "d\nir", "o.md")
        done = self.run_script("render", self.file("ok.json", empty_record()), "--out", target)
        self.assertEqual((done.rc, len(done.lines)), (1, 1))
        self.assertTrue(done.lines[0].startswith("train-record: can't write %s/d ir/o.md: " % self.root), done.out)


class ClosedOutput(Base):
    """Criterion 11 (N5): a reader that closed before the product is written is exit 3 with one line on stderr, never a
    traceback or Python's exit 120."""

    def closed_reader(self, *args):
        """The script run with stdout a pipe whose reader is already closed."""
        reader, writer = os.pipe()
        os.close(reader)
        try:
            return subprocess.run([self.script, *args], env=self.env(), stdout=writer, stderr=subprocess.PIPE,
                                  text=True, cwd=self.root, timeout=60)
        finally:
            os.close(writer)

    def refused(self, done):
        self.assertEqual(done.returncode, 3, done.stderr)
        lines = done.stderr.splitlines()
        self.assertEqual(len(lines), 1, done.stderr)
        self.assertRegex(lines[0], r"^train-record: can't write to standard output: ")
        self.assertNotIn("Traceback", done.stderr)

    def test_render_with_a_closed_reader_is_exit_3_with_one_line(self):
        self.refused(self.closed_reader("render", self.file("r.json", full_record())))

    def test_read_with_a_closed_reader_is_exit_3_with_one_line(self):
        self.set_state(pr_state(PROMO + block(full_record())))
        self.refused(self.closed_reader("read", "12"))

    def test_emit_leaves_no_descriptor_open_after_it_points_a_broken_stdout_at_dev_null(self):
        spec = importlib.util.spec_from_file_location("train_record_emit", os.path.join(SCRIPTS, "train-record.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        class Broken:
            """A stdout whose write fails, over a real descriptor that /dev/null can replace."""
            def __init__(self, descriptor):
                self.descriptor = descriptor
                self.buffer = self

            def write(self, data):
                raise OSError(32, "Broken pipe")

            def fileno(self):
                return self.descriptor

        null = os.open(os.devnull, os.O_WRONLY)
        try:
            spare = os.dup(null)
        finally:
            os.close(null)
        saved = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = Broken(spare), io.TextIOWrapper(io.BytesIO())
        before = sorted(os.listdir("/dev/fd"))
        try:
            with self.assertRaises(SystemExit) as raised:
                module.emit(b"product")
            after = sorted(os.listdir("/dev/fd"))
        finally:
            sys.stdout, sys.stderr = saved
            os.close(spare)
        self.assertEqual(raised.exception.code, 3)
        self.assertEqual(after, before)

    def test_the_docstring_gives_exit_3_for_a_closed_output(self):
        with open(os.path.join(SCRIPTS, "train-record.py"), encoding="utf-8") as f:
            doc = " ".join(ast.get_docstring(ast.parse(f.read())).split())
        self.assertIn("a closed standard output", doc)


class OutFile(Base):
    """Criterion 10 (N6): --out with an empty path is a file that can't be written, exit 1."""

    EXPECTED = ["train-record: can't write : [Errno 2] No such file or directory: ''"]

    def test_render_with_an_empty_out_is_exit_1_and_prints_no_product(self):
        done = self.run_script("render", self.file("r.json", full_record()), "--out", "")
        self.assertEqual((done.rc, done.lines, done.err), (1, self.EXPECTED, ""))

    def test_read_with_an_empty_out_is_exit_1_and_prints_no_product(self):
        self.set_state(pr_state(PROMO + block(full_record())))
        done = self.run_script("read", "12", "--out", "")
        self.assertEqual((done.rc, done.lines, done.err), (1, self.EXPECTED, ""))


class Quoting(Base):
    """Criterion 9 (N7): every printed path and the rerun line are shell-quoted, so a path with a space still works."""

    def spaced(self):
        self.tmp = os.path.join(self.root, "tmp dir")
        os.makedirs(self.tmp)

    def test_a_rate_limited_write_prints_a_rerun_line_that_resumes_with_exit_0(self):
        self.spaced()
        self.set_state(dict(pr_state(PROMO), failEdit="HTTP 429"))
        done = self.run_script(*self.write_args(empty_record(), PROMO))
        saved = os.path.join(self.run_folder(), "input.json")
        self.assertIn(" ", saved)
        self.assertEqual((done.rc, done.lines), (75, [
            "train-record: rate limited; input saved: " + shlex.quote(saved),
            "train-record: rerun: train-record write 12 %s --expect-sha256 %s" % (shlex.quote(saved), digest(PROMO))]))
        words = shlex.split(done.lines[1][len("train-record: rerun: "):])
        self.assertEqual((words[0], len(words)), ("train-record", 6))  # write, 12, the path, the option and its sha
        self.set_state(pr_state(PROMO))
        again = self.run_script(*words[1:])
        self.assertEqual((again.rc, again.err), (0, ""), again.out)
        self.assertEqual(self.state()["prs"]["12"]["body"], PROMO + EMPTY_DESCRIPTION)

    def test_write_prints_the_saved_description_path_quoted(self):
        self.spaced()
        self.set_state(pr_state(PROMO))
        done = self.run_script(*self.write_args(empty_record(), PROMO))
        self.assertEqual(done.rc, 0, done.out)
        self.assertEqual(done.lines[4], "train-record: description saved: " + shlex.quote(
            os.path.join(self.run_folder(), "description.md")))

    def test_read_prints_the_saved_record_and_body_paths_and_the_out_path_quoted(self):
        self.spaced()
        self.set_state(pr_state(PROMO + block(full_record())))
        done = self.run_script("read", "12")
        self.assertRegex(done.lines[-1], r" record saved '%s/process/train-record/[^']+/record\.json'; description "
                                         r"saved '%s/process/train-record/[^']+/body\.md'$" % (
                                             re.escape(self.tmp), re.escape(self.tmp)))
        target = os.path.join(self.root, "out dir.json")
        done = self.run_script("read", "12", "--out", target)
        self.assertIn(" record saved %s; " % shlex.quote(target), done.lines[-1])

    def test_render_prints_the_out_path_quoted_and_the_default_path_quoted(self):
        target = os.path.join(self.root, "out dir.md")
        done = self.run_script("render", self.file("r.json", empty_record()), "--out", target)
        self.assertEqual(done.lines[-1], "train-record: rendered %d characters, %d lines; runs shown 0, folded 0; "
                                         "saved %s" % (len(EMPTY_DESCRIPTION), EMPTY_DESCRIPTION.count("\n") + 1,
                                                       shlex.quote(target)))
        self.spaced()
        done = self.run_script("render", self.file("r.json", empty_record()))
        self.assertTrue(done.lines[-1].endswith(" saved " + shlex.quote(os.path.join(self.run_folder(),
                                                                                      "description.md"))), done.out)

    def test_read_with_no_record_prints_the_saved_path_quoted(self):
        self.spaced()
        self.set_state(pr_state(PROMO))
        done = self.run_script("read", "12")
        self.assertEqual(done.rc, 2)
        self.assertRegex(done.lines[1], r" saved '%s/process/train-record/[^']+/body\.md'$" % re.escape(self.tmp))

    def test_a_failed_gh_call_prints_the_message_path_quoted(self):
        self.spaced()
        self.set_state(dict(pr_state(PROMO), failRead="HTTP 500"))
        done = self.run_script("read", "12")
        self.assertEqual(done.lines[1], "train-record: gh message saved: " + shlex.quote(
            os.path.join(self.run_folder(), "gh-error.txt")))

    def test_a_read_back_that_differs_prints_the_description_path_quoted(self):
        self.spaced()
        self.set_state(dict(pr_state(PROMO), ignoreEdit=True))
        done = self.run_script(*self.write_args(empty_record(), PROMO))
        self.assertEqual((done.rc, done.lines[1]), (3, "train-record: what was written is saved: " + shlex.quote(
            os.path.join(self.run_folder(), "description.md"))))


class Survivors(Base):
    """Tests for the mutants round 2 left alive (N9): M32, M39 and M47. Each passes on the code as it was, which was right;
    it fails on the mutant."""

    def test_a_head_branch_that_contains_the_prefix_but_does_not_start_with_it_is_exit_2(self):  # M32
        self.set_state(pr_state(PROMO + block(full_record()), branch="xtrain/x"))
        done = self.run_script("read", "12")
        self.assertEqual((done.rc, done.lines), (2, [
            "train-record: #12's head branch xtrain/x isn't under train.branchPrefix train/."]))
        self.set_state(pr_state(PROMO, branch="xtrain/x"))
        done = self.run_script(*self.write_args(empty_record(), PROMO))
        self.assertEqual((done.rc, done.lines), (2, [
            "train-record: #12's head branch xtrain/x isn't under train.branchPrefix train/; nothing written."]))

    def test_a_record_train_that_contains_the_prefix_but_does_not_start_with_it_is_exit_2(self):
        record = empty_record()
        record["train"] = "xtrain/x"
        done = self.run_script(*self.write_args(record, PROMO))
        self.assertEqual((done.rc, done.calls), (2, []))

    def test_a_pr_number_of_nine_digits_is_read_and_ten_digits_is_the_usage(self):  # M39
        done = self.run_script("read", "999999999")
        self.assertEqual((done.rc, done.lines), (3, ["train-record: no pull request #999999999 in %s." % SLUG]))
        done = self.run_script("read", "1000000000")
        self.assertEqual((done.rc, done.out.startswith("train-record: usage: "), len(done.calls)), (1, True, 1))

    def test_an_option_given_twice_prints_the_usage(self):  # M47
        record = self.file("r.json", empty_record())
        for args in (("read", "12", "--out", "a", "--out", "b"), ("render", record, "--out", "a", "--out", "b"),
                     ("read", "12", "--json", "--json"), ("render", record, "--json", "--json"),
                     ("write", "12", record, "--expect-sha256", "a" * 64, "--json", "--json"),
                     ("write", "12", record, "--expect-sha256", "a" * 64, "--expect-sha256", "b" * 64)):
            with self.subTest(args[0] + " " + args[-1]):
                done = self.run_script(*args)
                self.assertEqual((done.rc, done.out.startswith("train-record: usage: "), len(done.lines), done.calls),
                                 (1, True, 1, []))


class OptIn(Base):
    """Criterion 8: a project.json without train.branchPrefix turns the capability off."""

    def test_every_command_prints_the_one_line_and_exits_0(self):
        self.install(MINIMAL)
        path = self.file("r.json", empty_record())
        for args in (("read", "12"), ("render", path), ("write", "12", path, "--expect-sha256", "a" * 64)):
            with self.subTest(args[0]):
                done = self.run_script(*args)
                self.assertEqual((done.rc, done.lines, done.calls), (0, [OFF], []))

    def test_a_project_json_with_nothing_in_it_is_also_off(self):
        self.install({})
        done = self.run_script("read", "12")
        self.assertEqual((done.rc, done.lines), (0, [OFF]))

    def test_a_train_object_with_no_branch_prefix_is_off_for_every_command(self):
        self.install({"repository": {"slug": SLUG}, "train": {}})
        path = self.file("r.json", empty_record())
        for args in (("read", "12"), ("render", path), ("write", "12", path, "--expect-sha256", "a" * 64)):
            with self.subTest(args[0]):
                done = self.run_script(*args)
                self.assertEqual((done.rc, done.lines, done.calls), (0, [OFF], []))

    def test_the_prefix_is_checked_before_the_repository_slug(self):
        self.install({"name": "x"})
        done = self.run_script("write", "12", self.file("r.json", empty_record()), "--expect-sha256", "a" * 64)
        self.assertEqual((done.rc, done.lines), (0, [OFF]))


class Read(Base):
    """Criterion 2's read."""

    def description(self):
        return PROMO + OLD_SECTIONS + block(full_record())

    def test_read_json_prints_the_record_on_one_line_and_its_sha_on_stderr(self):
        body = self.description()
        self.set_state(pr_state(body))
        done = self.run_script("read", "12", "--json")
        self.assertEqual((done.rc, len(done.lines)), (0, 1), done.out)
        self.assertEqual(json.loads(done.out), full_record())
        self.assertEqual(len(done.calls), 1)
        self.assertRegex(done.err, r"^train-record: read #12; description sha256 %s; saved %s/process/train-record/"
                         % (digest(body), re.escape(self.tmp)))
        saved = re.search(r"saved (\S+)$", done.err.strip()).group(1)
        with open(saved, encoding="utf-8") as f:
            self.assertEqual(f.read(), body)

    def test_a_description_with_no_block_is_exit_2_with_the_sha_to_rebuild_from(self):
        self.set_state(pr_state(PROMO))
        done = self.run_script("read", "12")
        self.assertEqual(done.rc, 2)
        self.assertEqual(done.lines[:1], ["train-record: no record in #12; rebuild it"])
        self.assertRegex("\n".join(done.lines[1:]), r"^train-record: description sha256 %s; saved " % digest(PROMO))
        self.assertEqual(len(done.lines), 2)

    def test_a_null_description_is_no_record(self):
        state = pr_state(None)
        self.set_state(state)
        done = self.run_script("read", "12")
        self.assertEqual((done.rc, done.lines[:1]), (2, ["train-record: no record in #12; rebuild it"]))
        self.assertIn(digest(""), "\n".join(done.lines[1:]))

    def test_two_blocks_are_exit_3(self):
        self.set_state(pr_state(block(empty_record()) + "\n" + block(empty_record())))
        done = self.run_script("read", "12")
        self.assertEqual((done.rc, done.lines), (3, ["train-record: #12 holds 2 train-record blocks."]))

    def test_a_block_that_is_not_json_is_exit_3(self):
        self.set_state(pr_state("<!-- train-record v1\n{nope\n-->"))
        done = self.run_script("read", "12")
        self.assertEqual((done.rc, done.lines), (3, ["train-record: #12's train-record block isn't JSON."]))

    def test_a_block_that_breaks_the_schema_is_exit_3_naming_the_problem(self):
        record = empty_record()
        record["head"] = "x"
        self.set_state(pr_state(block(record)))
        done = self.run_script("read", "12")
        self.assertEqual((done.rc, done.lines),
                         (3, ["train-record: #12's block: head isn't 40 lowercase hex characters"]))

    def test_a_block_nested_too_deep_is_one_line_and_exit_3_on_every_interpreter(self):
        for interpreter in INTERPRETERS:
            for levels in (1000, 150000):
                with self.subTest("%s, %d levels" % (interpreter, levels)):
                    self.set_state(pr_state("<!-- train-record v1\n%s\n-->" % deep(levels)))
                    done = self.run_python(interpreter, "read", "12")
                    self.assertEqual((done.rc, len(done.lines)), (3, 1))
                    self.assertNotIn("Traceback", done.err)  # /usr/bin/python3's shim may add its own cache lines

    def test_a_lone_surrogate_in_a_text_of_the_block_is_exit_3_before_any_output(self):
        for line, change in (("train isn't a non-empty text", lambda r: r.update(train="train/\ud800")),
                             ("matrix[0].note isn't text or null",
                              lambda r: r["matrix"][0].update(note="bad \udfff"))):
            with self.subTest(line):
                record = full_record()
                change(record)
                self.set_state(pr_state(ascii_block(record)))
                done = self.run_script("read", "12")
                self.assertEqual((done.rc, done.lines, done.err), (3, ["train-record: #12's block: " + line], ""))

    def test_a_block_with_windows_line_endings_is_read(self):
        self.set_state(pr_state(block(empty_record()).replace("\n", "\r\n")))
        done = self.run_script("read", "12", "--json")
        self.assertEqual(done.rc, 0, done.out)
        self.assertEqual(json.loads(done.out), empty_record())

    def test_a_head_branch_outside_the_prefix_prints_one_line_and_no_json(self):
        self.set_state(pr_state(self.description(), branch="feature/x"))
        done = self.run_script("read", "12")
        self.assertEqual((done.rc, done.lines),
                         (2, ["train-record: #12's head branch feature/x isn't under train.branchPrefix train/."]))

    def test_out_writes_the_record_to_the_file_and_prints_the_summary(self):
        self.set_state(pr_state(self.description()))
        target = os.path.join(self.root, "out.json")
        done = self.run_script("read", "12", "--out", target)
        self.assertEqual((done.rc, done.lines[:-1]), (0, READ_ITEMS))
        self.assertRegex(done.lines[-1], r"^train-record: read #12; description sha256 %s; record saved %s; "
                                         r"description saved " % (digest(self.description()), re.escape(target)))
        with open(target, encoding="utf-8") as f:
            self.assertEqual(f.read(), json.dumps(full_record(), indent=2, ensure_ascii=False) + "\n")
        self.assertEqual(os.listdir(self.run_folder()), ["body.md"])


class RenderOut(Base):
    def test_out_writes_the_description_to_the_file_and_prints_the_summary(self):
        target = os.path.join(self.root, "out.md")
        done = self.run_script("render", self.file("r.json", full_record()), "--out", target)
        self.assertEqual((done.rc, done.lines), (0, RENDER_ITEMS + [RENDER_SUMMARY % target]))
        with open(target, encoding="utf-8", newline="") as f:
            self.assertEqual(f.read(), FULL_DESCRIPTION)
        self.assertEqual(self.runs_folders(), [])


class ShortOutput(Base):
    """Criterion 10: by default stdout is at most 40 lines (one per item and a summary line), the product goes to a file
    under $TMPDIR/process/train-record/<run id>/ whose path is printed, and --json carries the detail."""

    def saved(self, name):
        with open(os.path.join(self.run_folder(), name), encoding="utf-8", newline="") as f:
            return f.read()

    def big_record(self):
        record = empty_record()
        record["runs"] = [run_entry("run-0", "2026-11-20T10:00:00Z", "matrix", [command("L" * 59000)])]
        return record

    def test_render_prints_one_line_per_section_and_a_summary_and_keeps_the_description_in_a_file(self):
        done = self.run_script("render", self.file("r.json", full_record()))
        path = os.path.join(self.run_folder(), "description.md")
        self.assertEqual((done.rc, done.lines, done.err, done.calls),
                         (0, RENDER_ITEMS + [RENDER_SUMMARY % shlex.quote(path)], "", []))
        self.assertEqual(self.saved("description.md"), FULL_DESCRIPTION)

    def test_render_of_a_description_of_59000_characters_still_prints_at_most_40_short_lines(self):
        done = self.run_script("render", self.file("r.json", self.big_record()))
        self.assertEqual(done.rc, 0, done.err)
        self.assertLessEqual(len(done.lines), 40)
        self.assertLess(len(done.out), 2000)
        self.assertGreater(len(self.saved("description.md")), 59000)

    def test_render_json_prints_one_object_with_the_detail_and_the_whole_description(self):
        done = self.run_script("render", self.file("r.json", full_record()), "--json")
        path = os.path.join(self.run_folder(), "description.md")
        self.assertEqual((done.rc, len(done.lines), done.err), (0, 1, ""), done.out)
        self.assertEqual(json.loads(done.out), {
            "path": path, "characters": len(FULL_DESCRIPTION), "lines": FULL_DESCRIPTION.count("\n") + 1,
            "sections": [{"heading": "Included PRs", "items": 2}, {"heading": "Dropped PRs", "items": 2},
                         {"heading": "Runs", "items": 3}, {"heading": "Matrix timing", "items": 3},
                         {"heading": "Generated-text resolutions", "items": 2}],
            "runs_shown": 3, "runs_folded": 0, "description": FULL_DESCRIPTION})
        self.assertEqual(list(json.loads(done.out)), ["path", "characters", "lines", "sections", "runs_shown",
                                                      "runs_folded", "description"])
        self.assertEqual(self.saved("description.md"), FULL_DESCRIPTION)

    def test_render_json_counts_the_24_runs_shown_and_the_folded_ones(self):
        record = empty_record()
        record["runs"] = [{"folded": 5, "kind": "build", "from": "2026-11-19T01:00:00Z",
                           "to": "2026-11-19T02:00:00Z"}] + [
            run_entry("run-%02d" % n, "2026-11-20T13:%02d:00Z" % n) for n in range(25)]
        done = self.run_script("render", self.file("r.json", record), "--json")
        self.assertEqual(done.rc, 0, done.out)
        data = json.loads(done.out)
        self.assertEqual((data["runs_shown"], data["runs_folded"]), (24, 5))

    def test_render_json_with_out_names_that_file_and_makes_no_run_folder(self):
        target = os.path.join(self.root, "out.md")
        done = self.run_script("render", self.file("r.json", full_record()), "--json", "--out", target)
        self.assertEqual(done.rc, 0, done.out)
        self.assertEqual((json.loads(done.out)["path"], self.runs_folders()), (target, []))
        with open(target, encoding="utf-8", newline="") as f:
            self.assertEqual(f.read(), FULL_DESCRIPTION)

    def test_read_prints_one_line_per_item_and_a_summary_and_keeps_the_record_in_a_file(self):
        body = PROMO + block(full_record())
        self.set_state(pr_state(body))
        done = self.run_script("read", "12")
        folder = self.run_folder()
        self.assertEqual((done.rc, done.lines[:-1], done.err), (0, READ_ITEMS, ""))
        self.assertEqual(done.lines[-1], "train-record: read #12; description sha256 %s; record saved %s; description "
                                         "saved %s" % (digest(body), shlex.quote(os.path.join(folder, "record.json")),
                                                       shlex.quote(os.path.join(folder, "body.md"))))
        self.assertEqual(self.saved("record.json"), json.dumps(full_record(), indent=2, ensure_ascii=False) + "\n")
        self.assertEqual(len(done.calls), 1)

    def distinct_record(self):
        """full_record() with a different count in every item: 1 included, 2 dropped, 4 runs, 3 matrix rows and 5
        resolutions, so a line that shows another section's count is told apart."""
        record = full_record()
        del record["included"][1]
        record["included"][0]["resolutions"] += ["a", "b", "c"]
        record["runs"].append(run_entry("run-4", "2026-11-20T13:50:00Z"))
        return record

    def test_render_shows_each_sections_own_count(self):  # mutation-red: kills a section showing another's count
        done = self.run_script("render", self.file("r.json", self.distinct_record()))
        self.assertEqual((done.rc, done.lines[:5]), (0, ["train-record: Included PRs: 1", "train-record: Dropped PRs: 2",
                                                          "train-record: Runs: 4", "train-record: Matrix timing: 3",
                                                          "train-record: Generated-text resolutions: 5"]))
        done = self.run_script("render", self.file("r.json", self.distinct_record()), "--json")
        self.assertEqual([item["items"] for item in json.loads(done.out)["sections"]], [1, 2, 4, 3, 5])

    def test_read_shows_each_items_own_count(self):  # mutation-red: kills an item showing another's count
        self.set_state(pr_state(block(self.distinct_record())))
        done = self.run_script("read", "12")
        self.assertEqual((done.rc, done.lines[3:7]), (0, ["train-record: included: 1", "train-record: dropped: 2",
                                                          "train-record: runs: 4", "train-record: matrix rows: 3"]))

    def test_read_json_prints_the_whole_record_on_one_line(self):
        self.set_state(pr_state(PROMO + block(full_record())))
        done = self.run_script("read", "12", "--json")
        self.assertEqual((done.rc, done.out), (0, json.dumps(full_record(), separators=(",", ":")) + "\n"))
        target = os.path.join(self.root, "out.json")
        done = self.run_script("read", "12", "--json", "--out", target)
        self.assertEqual((done.rc, len(done.lines)), (0, 1))
        with open(target, encoding="utf-8") as f:
            self.assertEqual(json.load(f), full_record())

    def test_read_of_a_record_that_makes_a_long_description_still_prints_at_most_40_lines(self):
        self.set_state(pr_state(block(self.big_record())))
        done = self.run_script("read", "12")
        self.assertEqual(done.rc, 0, done.err)
        self.assertLessEqual(len(done.lines), 40)
        self.assertLess(len(done.out), 2000)

    def test_the_docstring_names_the_files_and_the_options(self):
        with open(os.path.join(SCRIPTS, "train-record.py"), encoding="utf-8") as f:
            doc = " ".join(ast.get_docstring(ast.parse(f.read())).split())
        for words in ("train-record read <pr> [--json] [--out <file>]",
                      "train-record render <json file> [--json] [--out <file>]", "record.json", "description.md",
                      "runs shown", "git check-ref-format"):
            self.assertIn(words, doc)


class GitRepository(Base):
    """Criterion 12: the values come from a real temporary git repository (git init, commits and a train/ branch),
    never from this runner, and survive render, write (through the fake gh) and read byte for byte."""

    INVALID = ("train/a..b", "train/a b", "train/x.lock", "train/.hidden", "train/a/", "train//a", "train/a.",
               "train/a~1", "train/a^b", "train/a:b", "train/a?b", "train/a*b", "train/a[b", "train/a\\b",
               "train/@{x", "train/a\tb", "train/a\nb", "train/a\x7fb", "-train/x", "/train/x",
               "train/a.lock/b", "train/a/.b", ".train/x")
    VALID = ("train/2026-11-20-1330", "train/a.b", "train/é", "train/x@y", "train/a.lockx", "train/a-b_c",
             "train/@", "train/a{b", "train/a}b", "train/a#b", "train/a.b/c")

    def setUp(self):
        Base.setUp(self)
        self.repo = os.path.join(self.root, "repo")
        os.makedirs(self.repo)
        self.git_env = {"PATH": os.environ["PATH"], "HOME": os.path.join(self.root, "git-home"), "TMPDIR": self.tmp,
                        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "LC_ALL": "C",
                        "GIT_AUTHOR_NAME": "Fixed Author", "GIT_AUTHOR_EMAIL": "author@example.com",
                        "GIT_COMMITTER_NAME": "Fixed Author", "GIT_COMMITTER_EMAIL": "author@example.com",
                        "GIT_AUTHOR_DATE": "2026-11-20T13:00:00Z", "GIT_COMMITTER_DATE": "2026-11-20T13:00:00Z"}
        os.makedirs(self.git_env["HOME"])
        self.git("init", "-q", "--initial-branch=main")
        self.git("commit", "-q", "--allow-empty", "-m", "base")
        self.git("branch", BRANCH)
        self.git("symbolic-ref", "HEAD", "refs/heads/" + BRANCH)
        for message in ("first", "second", "third"):
            self.git("commit", "-q", "--allow-empty", "-m", message)

    def git(self, *args, rc=0):
        done = subprocess.run(["git", *args], cwd=self.repo, env=self.git_env, capture_output=True, text=True)
        self.assertEqual(done.returncode, rc, done.stderr)
        return done.stdout.strip()

    def git_record(self):
        """full_record() with every SHA and the train taken from the repository."""
        record = full_record()
        base, head = self.git("rev-parse", "main"), self.git("rev-parse", "HEAD")
        record["train"], record["base"], record["head"] = self.git("branch", "--show-current"), base, head
        for item, rev in zip(record["included"], ("HEAD~2", "HEAD~1")):
            item["head"] = self.git("rev-parse", rev)
        for item, rev in zip(record["dropped"], ("HEAD~2", "HEAD~1")):
            item["head"] = self.git("rev-parse", rev)
        for run in record["runs"]:
            run["head"] = head
        return record

    def shas(self, record):
        return [record["base"], record["head"]] + [item["head"] for item in record["included"]]

    def test_every_sha_and_the_branch_survive_render_write_and_read_byte_for_byte(self):
        record = self.git_record()
        self.assertEqual(record["train"], BRANCH)
        self.assertEqual(len(set(self.shas(record))), 4)
        self.set_state(pr_state(PROMO, branch=record["train"]))
        rendered = self.described(record)
        wrote = self.run_script(*self.write_args(record, PROMO))
        self.assertEqual(wrote.rc, 0, wrote.out)
        self.assertEqual(self.state()["prs"]["12"]["body"], PROMO + rendered.out)
        read = self.run_script("read", "12", "--json")
        self.assertEqual(read.rc, 0, read.out)
        back = json.loads(read.out)
        self.assertEqual(back["train"].encode(), self.git("branch", "--show-current").encode())
        self.assertEqual([item.encode() for item in self.shas(back)], [sha.encode() for sha in self.shas(record)])
        self.assertEqual(back, record)
        for sha in self.shas(back):
            self.assertEqual(self.git("cat-file", "-t", sha), "commit")
            self.assertIn(sha[:12], rendered.out)

    def test_a_sha_cut_to_39_characters_is_refused_by_render_write_and_read(self):
        places = (("base", lambda r, v: r.update(base=v)), ("head", lambda r, v: r.update(head=v)),
                  ("included[0].head", lambda r, v: r["included"][0].update(head=v)),
                  ("included[1].head", lambda r, v: r["included"][1].update(head=v)),
                  ("dropped[0].head", lambda r, v: r["dropped"][0].update(head=v)),
                  ("runs[0].head", lambda r, v: r["runs"][0].update(head=v)))
        for place, change in places:
            record = self.git_record()
            change(record, self.git("rev-parse", "HEAD")[:39])
            line = "%s isn't 40 lowercase hex characters" % place
            with self.subTest("render " + place):
                done = self.run_script("render", self.file("r.json", record))
                self.assertEqual((done.rc, done.lines), (1, ["train-record: r.json: " + line]))
            with self.subTest("write " + place):
                if os.path.exists(self.log_file):
                    os.unlink(self.log_file)  # each case counts its own gh calls
                self.set_state(pr_state(PROMO, branch=BRANCH))
                done = self.run_script(*self.write_args(record, PROMO))
                self.assertEqual((done.rc, done.lines, done.calls), (1, ["train-record: record.json: " + line], []))
            with self.subTest("read " + place):
                self.set_state(pr_state(block(record), branch=BRANCH))
                done = self.run_script("read", "12")
                self.assertEqual((done.rc, done.lines), (3, ["train-record: #12's block: " + line]))

    def test_git_and_the_script_agree_on_which_branch_names_are_valid(self):
        for name in self.INVALID + self.VALID:
            valid = name in self.VALID
            self.git("check-ref-format", "--branch", name, rc=0 if valid else 128)  # the repository's git judges first (it is fatal: 128)
            record = self.git_record()
            record["train"] = name
            with self.subTest("render " + repr(name)):
                done = self.run_script("render", self.file("r.json", record))
                self.assertEqual(done.rc, 0 if valid else 1, done.out)
                if not valid:
                    self.assertEqual(done.lines, ["train-record: r.json: train isn't a valid git branch name"])
            if not valid:
                with self.subTest("write " + repr(name)):
                    if os.path.exists(self.log_file):
                        os.unlink(self.log_file)  # each case counts its own gh calls
                    self.set_state(pr_state(PROMO, branch=BRANCH))
                    done = self.run_script(*self.write_args(record, PROMO))
                    self.assertEqual((done.rc, done.lines, done.calls), (
                        1, ["train-record: record.json: train isn't a valid git branch name"], []))
                with self.subTest("read " + repr(name)):
                    self.set_state(pr_state(block(record), branch=BRANCH))
                    done = self.run_script("read", "12")
                    self.assertEqual((done.rc, done.lines), (
                        3, ["train-record: #12's block: train isn't a valid git branch name"]))


class Preamble(Base):
    """Criterion 3: the text before `## Included PRs` survives write."""

    def test_the_text_before_the_first_included_heading_is_kept(self):
        body = PROMO + OLD_SECTIONS + "## Included PRs\n\nlater\n" + OLD_BLOCK + "\nafter\n"
        self.assertEqual(self.stored(body), PROMO + EMPTY_DESCRIPTION)

    def test_with_no_heading_the_text_before_the_block_is_kept(self):
        self.assertEqual(self.stored(PROMO + OLD_BLOCK + "\nafter\n"), PROMO + EMPTY_DESCRIPTION)

    def test_with_neither_the_whole_description_is_kept(self):
        self.assertEqual(self.stored(PROMO + "More.\n"), PROMO + "More.\n" + EMPTY_DESCRIPTION)

    def test_an_empty_description_gets_only_the_record(self):
        self.assertEqual(self.stored(""), EMPTY_DESCRIPTION)

    def test_a_heading_with_a_carriage_return_still_ends_the_preamble(self):
        body = PROMO.replace("\n", "\r\n") + "## Included PRs\r\n\r\nold\r\n"
        self.assertEqual(self.stored(body), PROMO.replace("\n", "\r\n") + EMPTY_DESCRIPTION)

    def test_a_heading_that_is_not_the_whole_line_is_not_the_boundary(self):
        body = PROMO + "## Included PRs (old)\n\nold\n"
        self.assertEqual(self.stored(body), body + EMPTY_DESCRIPTION)

    def test_a_heading_with_a_trailing_space_still_ends_the_preamble(self):
        self.assertEqual(self.stored(PROMO + "## Included PRs \n\nold\n"), PROMO + EMPTY_DESCRIPTION)

    def test_a_heading_with_a_trailing_tab_still_ends_the_preamble(self):
        self.assertEqual(self.stored(PROMO + "## Included PRs\t\n\nold\n"), PROMO + EMPTY_DESCRIPTION)

    def test_a_heading_indented_by_one_to_three_spaces_still_ends_the_preamble(self):
        for indent in (" ", "  ", "   "):
            with self.subTest(repr(indent)):
                self.assertEqual(self.stored(PROMO + indent + "## Included PRs\n\nold\n"), PROMO + EMPTY_DESCRIPTION)

    def test_a_heading_indented_by_four_spaces_is_not_the_boundary(self):
        body = PROMO + "    ## Included PRs\n\nold\n"
        self.assertEqual(self.stored(body), body + EMPTY_DESCRIPTION)

    def test_a_lower_case_heading_is_not_the_boundary(self):
        body = PROMO + "## included prs\n\nold\n"
        self.assertEqual(self.stored(body), body + EMPTY_DESCRIPTION)

    def test_a_heading_of_three_hashes_is_not_the_boundary(self):
        body = PROMO + "### Included PRs\n\nold\n"
        self.assertEqual(self.stored(body), body + EMPTY_DESCRIPTION)

    def test_a_preamble_with_no_final_newline_gets_one(self):
        self.assertEqual(self.stored("No newline"), "No newline\n" + EMPTY_DESCRIPTION)

    def test_the_stored_description_ends_with_the_block_alone(self):
        stored = self.stored(PROMO + OLD_SECTIONS + OLD_BLOCK, full_record())
        self.assertEqual(stored, PROMO + FULL_DESCRIPTION)
        self.assertTrue(stored.endswith("\n-->"))

    def test_a_description_that_starts_and_ends_with_whitespace_is_kept_byte_for_byte(self):
        body = "\n \tIntro \n\n \n"
        self.assertEqual(self.stored(body), body + EMPTY_DESCRIPTION)

    def test_a_block_in_the_kept_text_is_exit_3_and_nothing_is_written(self):
        body = "<!-- train-record v1\nxx\n-->\n" + OLD_SECTIONS + OLD_BLOCK
        self.set_state(pr_state(body))
        done = self.run_script(*self.write_args(empty_record(), body))
        self.assertEqual((done.rc, done.lines), (3, ["train-record: #12's description holds a train-record block "
                                                     "before its ## Included PRs heading; nothing written."]))
        self.assertEqual([c[:2] for c in done.calls], [["api", "graphql"]])
        self.assertEqual(self.state()["prs"]["12"]["body"], body)

    def test_a_marker_in_the_kept_text_with_no_closing_line_is_exit_3_and_nothing_is_written(self):
        for name, body in (("unclosed, with a heading", "Intro\n<!-- train-record v1\nnotes\n\n" + OLD_SECTIONS),
                           ("unclosed, with no heading", "Intro\n<!-- train-record v1\nnotes\n\n"),
                           ("unclosed, last line", "Intro\n<!-- train-record v1"),
                           ("a prose line that ends with it", "See the record: <!-- train-record v1\nmore\n"),
                           ("a prose line that ends with it, last line", "See the record: <!-- train-record v1"),
                           ("a prose line that ends with it, above an old block",
                            "See <!-- train-record v1\n" + OLD_SECTIONS + OLD_BLOCK)):
            with self.subTest(name):
                self.set_state(pr_state(body))
                if os.path.exists(self.log_file):
                    os.unlink(self.log_file)  # each case counts its own gh calls
                done = self.run_script(*self.write_args(empty_record(), body))
                self.assertEqual((done.rc, done.lines), (3, ["train-record: #12's description holds a train-record "
                                                             "block before its ## Included PRs heading; nothing "
                                                             "written."]))
                self.assertEqual([c[:2] for c in done.calls], [["api", "graphql"]])
                self.assertEqual(self.state()["prs"]["12"]["body"], body)


class Write(Base):
    """Criterion 2's write, 9 and 10."""

    def test_write_makes_three_gh_calls_all_graphql_or_pr_edit(self):
        body = PROMO + OLD_SECTIONS
        self.set_state(pr_state(body))
        done = self.run_script(*self.write_args(full_record(), body))
        self.assertEqual(done.rc, 0, done.out)
        self.assertEqual([c[:2] for c in done.calls], [["api", "graphql"], ["pr", "edit"], ["api", "graphql"]])
        self.assertEqual(done.calls[1][2:5], ["12", "-R", SLUG])
        self.assertEqual(done.calls[1][5], "--body-file")
        self.assertIn("owner=example", done.calls[0])
        self.assertIn("name=repo", done.calls[0])
        self.assertTrue(any("pr: pullRequest(number: 12) { body headRefName headRefOid }" in a
                            for a in done.calls[0]))

    def test_write_prints_one_line_per_section_and_a_summary(self):
        body = PROMO
        self.set_state(pr_state(body))
        done = self.run_script(*self.write_args(full_record(), body))
        folder = self.run_folder()
        self.assertEqual(done.lines, [
            "train-record: Included PRs: 2", "train-record: Dropped PRs: 2", "train-record: Runs: 3 (0 folded)",
            "train-record: Matrix rows: 3", "train-record: description saved: %s/description.md" % folder,
            "train-record: wrote #12 (%d characters)" % len(PROMO + FULL_DESCRIPTION)])
        with open(os.path.join(folder, "description.md"), encoding="utf-8", newline="") as f:
            self.assertEqual(f.read(), PROMO + FULL_DESCRIPTION)

    def test_json_prints_one_object_with_the_detail(self):
        self.set_state(pr_state(PROMO))
        done = self.run_script(*self.write_args(full_record(), PROMO), "--json")
        self.assertEqual(done.rc, 0, done.out)
        detail = json.loads(done.out)
        self.assertEqual((detail["pr"], detail["result"], detail["characters"], detail["included"], detail["folded"]),
                         (12, "written", len(PROMO + FULL_DESCRIPTION), 2, 0))
        self.assertEqual(detail["description"], os.path.join(os.path.dirname(detail["body"]), "description.md"))

    def test_a_hundred_included_prs_print_at_most_40_lines(self):
        record = empty_record()
        record["included"] = [{"pr": 1000 + n, "head": h("e"), "issue": None, "added_at": "t", "added_by_run": "r",
                               "exemption": None, "resolutions": ["x"]} for n in range(100)]
        self.set_state(pr_state(PROMO))
        done = self.run_script(*self.write_args(record, PROMO))
        self.assertEqual(done.rc, 0, done.out)
        self.assertLessEqual(len(done.lines), 40)

    def test_a_changed_description_is_exit_2_and_nothing_is_written(self):
        self.set_state(pr_state(PROMO + "edited since\n"))
        done = self.run_script(*self.write_args(empty_record(), PROMO))
        self.assertEqual(done.rc, 2)
        self.assertEqual(done.lines[:1], ["train-record: #12's description changed since it was read; nothing "
                                          "written."])
        self.assertEqual([c[:2] for c in done.calls], [["api", "graphql"]])
        self.assertEqual(self.state()["prs"]["12"]["body"], PROMO + "edited since\n")

    def test_an_already_written_description_is_exit_0_whatever_the_sha(self):
        body = PROMO + EMPTY_DESCRIPTION
        self.set_state(pr_state(body))
        done = self.run_script("write", "12", self.file("r.json", empty_record()), "--expect-sha256", "f" * 64)
        self.assertEqual((done.rc, done.lines), (0, ["train-record: #12 already written."]))
        self.assertEqual(len(done.calls), 1)

    def test_a_record_outside_the_prefix_is_exit_2_before_any_gh_call(self):
        record = empty_record()
        record["train"] = "feature/x"
        done = self.run_script(*self.write_args(record, PROMO))
        self.assertEqual((done.rc, done.calls), (2, []))
        self.assertEqual(done.lines, ["train-record: the record's train feature/x isn't under train.branchPrefix "
                                      "train/; nothing written."])

    def test_a_pr_head_branch_outside_the_prefix_is_exit_2_and_nothing_is_written(self):
        self.set_state(pr_state(PROMO, branch="feature/x"))
        done = self.run_script(*self.write_args(empty_record(), PROMO))
        self.assertEqual(done.rc, 2)
        self.assertEqual(done.lines, ["train-record: #12's head branch feature/x isn't under train.branchPrefix "
                                      "train/; nothing written."])
        self.assertEqual(len(done.calls), 1)

    def test_a_read_back_that_differs_is_exit_3(self):
        state = pr_state(PROMO)
        state["ignoreEdit"] = True
        self.set_state(state)
        done = self.run_script(*self.write_args(empty_record(), PROMO))
        self.assertEqual((done.rc, len(done.calls)), (3, 3))
        self.assertEqual(done.lines[:1],
                         ["train-record: #12's description read back differs from what was written."])


class Github(Base):
    """Criteria 9 and 11: gh failures, wrong shapes and the rate limit."""

    def test_a_failed_read_is_exit_3_with_the_message_in_a_file(self):
        state = pr_state(PROMO)
        state["failRead"] = "HTTP 500\nsecond line"
        self.set_state(state)
        done = self.run_script("read", "12")
        self.assertEqual((done.rc, done.lines[:1]), (3, ["train-record: gh api graphql failed (exit 1): HTTP 500"]))
        self.assertEqual(len(done.lines), 2)
        self.assertEqual(done.lines[1], "train-record: gh message saved: %s/gh-error.txt" % self.run_folder())
        with open(os.path.join(self.run_folder(), "gh-error.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "gh api graphql failed (exit 1): HTTP 500\nsecond line")

    def test_a_failed_edit_is_exit_3(self):
        state = pr_state(PROMO)
        state["failEdit"] = "HTTP 422"
        self.set_state(state)
        done = self.run_script(*self.write_args(empty_record(), PROMO))
        self.assertEqual((done.rc, len(done.calls)), (3, 2))
        self.assertEqual(done.lines[:1], ["train-record: gh pr edit failed (exit 1): HTTP 422"])

    def test_a_reply_with_no_repository_is_exit_3(self):
        state = pr_state(PROMO)
        state["badReply"] = True
        self.set_state(state)
        done = self.run_script("read", "12")
        self.assertEqual((done.rc, done.lines), (3, ["train-record: gh api graphql returned no pull request data."]))

    def test_a_missing_pr_is_exit_3(self):
        self.set_state(pr_state(PROMO))
        done = self.run_script("read", "99")
        self.assertEqual((done.rc, done.lines), (3, ["train-record: no pull request #99 in %s." % SLUG]))

    def test_a_rate_limited_read_is_exit_75_with_the_rerun_line(self):
        state = pr_state(PROMO)
        state["failRead"] = "API rate limit exceeded for user"
        self.set_state(state)
        done = self.run_script("read", "12")
        self.assertEqual((done.rc, done.lines), (75, ["train-record: rate limited; rerun: train-record read 12"]))

    RATE_LIMITS = ("API rate limit exceeded for user ID 1", "API rate limit already exceeded",
                   "You have exceeded a secondary rate limit", "Your request was submitted too quickly",
                   "HTTP 429", "gh: Too Many Requests", "GraphQL: RATE_LIMITED", "HTTP 403: rate-limit",
                   "rate limit", "rate  limit", "rate \t limit", "rate---limit", "rate - limit", "RATE LIMIT",
                   "Rate-Limit", "SUBMITTED TOO QUICKLY", "too many requests", "http 429", "rate_limited")

    def test_every_rate_limit_spelling_is_exit_75_for_a_read_and_an_edit(self):
        for text in self.RATE_LIMITS:
            with self.subTest("read: " + text):
                self.set_state(dict(pr_state(PROMO), failRead=text))
                done = self.run_script("read", "12")
                self.assertEqual((done.rc, done.lines), (75, ["train-record: rate limited; rerun: train-record read "
                                                              "12"]))
            with self.subTest("edit: " + text):
                self.set_state(dict(pr_state(PROMO), failEdit=text))
                done = self.run_script(*self.write_args(empty_record(), PROMO))
                self.assertEqual((done.rc, len(done.lines)), (75, 2))
                self.assertRegex(done.lines[1], r"^train-record: rerun: train-record write 12 ")

    def test_a_failure_that_is_not_a_rate_limit_is_exit_3(self):
        for text in ("HTTP 404: Not Found", "HTTP 403: Resource not accessible by integration", "HTTP 500", "rate",
                     "limit exceeded"):
            with self.subTest(text):
                self.set_state(dict(pr_state(PROMO), failRead=text))
                done = self.run_script("read", "12")
                self.assertEqual(done.rc, 3)
                self.assertEqual(len(done.lines), 2)

    def test_a_reply_with_a_lone_surrogate_in_the_description_is_exit_3(self):
        self.set_state(pr_state("Intro \ud800\n" + block(empty_record())))
        done = self.run_script("read", "12")
        self.assertEqual((done.rc, done.lines, done.err), (3, ["train-record: gh api graphql returned a pull request "
                                                               "of the wrong shape."], ""))

    def test_a_reply_with_a_lone_surrogate_in_the_head_branch_is_exit_3(self):
        self.set_state(pr_state(PROMO, branch="train/\ud800"))
        done = self.run_script("read", "12")
        self.assertEqual((done.rc, done.lines, done.err), (3, ["train-record: gh api graphql returned a pull request "
                                                               "of the wrong shape."], ""))

    def test_a_rate_limit_in_other_case_still_counts(self):
        state = pr_state(PROMO)
        state["failRead"] = "HTTP 403: Rate Limit hit"
        self.set_state(state)
        done = self.run_script("read", "12")
        self.assertEqual(done.rc, 75)

    def test_a_rate_limited_edit_keeps_the_input_and_names_the_rerun(self):
        state = pr_state(PROMO)
        state["failEdit"] = "secondary rate limit"
        self.set_state(state)
        record_path = self.file("r.json", empty_record())
        done = self.run_script("write", "12", record_path, "--expect-sha256", digest(PROMO))
        saved = os.path.join(self.run_folder(), "input.json")
        self.assertEqual(done.rc, 75)
        self.assertEqual(done.lines, [
            "train-record: rate limited; input saved: %s" % saved,
            "train-record: rerun: train-record write 12 %s --expect-sha256 %s" % (saved, digest(PROMO))])
        with open(saved, encoding="utf-8") as f, open(record_path, encoding="utf-8") as g:
            self.assertEqual(f.read(), g.read())

    def test_the_input_is_copied_before_the_first_gh_call(self):
        state = pr_state(PROMO)
        state["failRead"] = "API rate limit exceeded"
        self.set_state(state)
        done = self.run_script(*self.write_args(empty_record(), PROMO))
        self.assertEqual(done.rc, 75)
        self.assertTrue(os.path.exists(os.path.join(self.run_folder(), "input.json")))
        self.assertEqual(len(done.calls), 1)


class Interrupt(Base):
    """Criterion 11: SIGINT 130, SIGTERM 143 and SIGHUP 129, each with one line, no traceback and no run folder left."""

    def interrupted_by(self, signal_number):
        marker = os.path.join(self.root, "marker")
        state = pr_state(PROMO)
        state["sleepOnRead"] = marker
        self.set_state(state)
        process = subprocess.Popen([self.script, *self.write_args(empty_record(), PROMO)], env=self.env(),
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=self.root,
                                   start_new_session=True)
        deadline = time.time() + 10
        while process.poll() is None and time.time() < deadline:
            if os.path.exists(marker) and os.path.getsize(marker):
                break
            time.sleep(0.05)
        self.assertTrue(os.path.exists(marker) and os.path.getsize(marker), "the run never reached its first gh call")
        time.sleep(0.3)  # a first gh call that returned at once would be gone by now, and the run on to its next
        with open(marker, encoding="utf-8") as f:
            fake_gh, parent = (int(word) for word in f.read().split())
        try:
            os.kill(fake_gh, 0)
        except ProcessLookupError:
            process.kill()
            process.communicate()
            self.fail("the first gh call had already returned when the signal was sent")
        # F05: the id the fake gh wrote is the live gh child's only if that process's parent is the run itself (gh
        # runs in a session of its own, so its process group is no proof; the test's own pid, which a written 0
        # would name, is another one)
        self.assertNotEqual(fake_gh, process.pid)
        self.assertEqual(parent, process.pid, "the process id the fake gh wrote isn't the run's child")
        self.assertIsNone(process.poll(), "the run had already ended when the signal was sent")
        process.send_signal(signal_number)
        out, err = process.communicate(timeout=20)
        self.assertEqual(process.returncode, 128 + signal_number)
        self.assertNotIn("Traceback", out + err)
        self.assertEqual(err.strip(), "train-record: interrupted by %s" % signal.Signals(signal_number).name)
        self.assertEqual(self.runs_folders(), [])

    def test_sigint_is_exit_130_with_no_traceback_and_the_run_folder_removed(self):
        self.interrupted_by(signal.SIGINT)

    def test_sigterm_is_exit_143_with_no_traceback_and_the_run_folder_removed(self):
        self.interrupted_by(signal.SIGTERM)

    def test_sighup_is_exit_129_with_no_traceback_and_the_run_folder_removed(self):
        self.interrupted_by(signal.SIGHUP)


class Independence(Base):
    """Criterion 6: the script runs from a scripts folder that has neither pr-metadata.py nor agent_logs.py."""

    def test_render_read_and_the_capability_off_run_need_neither_pr_metadata_nor_agent_logs(self):
        for name, project, args in (("render", PROJECT, ("render", "r.json", "--json")),
                                    ("read", PROJECT, ("read", "12")),
                                    ("off", MINIMAL, ("read", "12"))):
            with self.subTest(name):
                self.install(project)
                for sibling in ("pr-metadata.py", "agent_logs.py"):
                    os.unlink(os.path.join(os.path.dirname(self.script), sibling))
                self.file("r.json", empty_record())
                self.set_state(pr_state(PROMO + OLD_SECTIONS + block(empty_record())))
                if os.path.exists(self.log_file):
                    os.unlink(self.log_file)  # each case counts its own gh calls
                done = self.run_script(*args)
                self.assertEqual((done.rc, done.err.count("Traceback")), (0, 0), done.err)
                self.assertEqual(len(done.calls), 1 if name == "read" else 0)
                if name == "render":
                    self.assertEqual(json.loads(done.out)["description"], EMPTY_DESCRIPTION)
                if name == "off":
                    self.assertEqual(done.out, OFF + "\n")


def load(name, filename):
    """The module in SCRIPTS/filename, registered as `name` so a script that imports it by that name gets this one."""
    spec = importlib.util.spec_from_file_location(name, os.path.join(SCRIPTS, filename))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class Block(unittest.TestCase):
    """train_record_block.py, the one definition of the block pattern train-record.py reads."""

    def module(self):
        return load("train_record_block", "train_record_block.py")

    def test_the_pattern_finds_the_block_and_its_json_whatever_the_line_endings(self):
        pattern = self.module().RECORD_BLOCK
        for newline in ("\n", "\r\n"):
            with self.subTest(repr(newline)):
                found = pattern.search("intro\n<!-- train-record v1 \t" + newline + '{"a": 1}' + newline +
                                       " \t-->\ntail")
                self.assertIsNotNone(found)
                self.assertEqual(found.group(1), '{"a": 1}')

    def test_the_pattern_leaves_other_blocks_and_other_versions_alone(self):
        pattern = self.module().RECORD_BLOCK
        self.assertIsNotNone(pattern.search("<!-- train-record v1\n{}\n-->"))
        for text in ("<!-- train-metadata:\n{}\n-->", "<!-- train-record v2\n{}\n-->",
                     "<!-- Train-Record v1\n{}\n-->"):
            with self.subTest(text):
                self.assertIsNone(pattern.search(text))

    def test_the_docstring_says_what_the_pattern_matches(self):
        doc = " ".join((self.module().__doc__ or "").split())
        for phrase in ("`<!-- train-record v1`", "the JSON text is its first group", "`-->`"):
            with self.subTest(phrase):
                self.assertIn(phrase, doc)


class Definition(unittest.TestCase):
    """Criterion 6: the wrapper's exact form and the module docstring as the one definition."""

    def source(self, name):
        with open(os.path.join(os.environ.get("TRAIN_RECORD_SOURCE", SCRIPTS), name), encoding="utf-8") as f:
            return f.read()

    def test_the_wrapper_execs_the_python_file_beside_it_with_isolation(self):
        lines = [line for line in self.source("train-record").splitlines() if line and not line.startswith("#")]
        self.assertEqual(lines, ['exec python3 -I -B "$(dirname "$0")/train-record.py" "$@"'])
        self.assertTrue(self.source("train-record").startswith("#!/usr/bin/env bash\n"))

    def test_the_docstring_states_the_gh_call_count_and_each_exit_code(self):
        doc = " ".join(ast.get_docstring(ast.parse(self.source("train-record.py"))).split())
        for phrase in ("Usage:", "Most gh calls one run makes: 3 (write: read, edit, read-back); read: 1; render: 0.",
                       "Exit codes: 0 done", "75 rate limited", "130 (SIGINT", "1 bad arguments or config",
                       "2 something an agent must act on", "3 a gh call failed"):
            with self.subTest(phrase):
                self.assertIn(phrase, doc)

    def test_the_docstring_names_the_block_module_the_size_cap_and_the_heading_boundary(self):
        doc = " ".join(ast.get_docstring(ast.parse(self.source("train-record.py"))).split())
        for phrase in ("train_record_block.py", "over 1 MiB (1,048,576 bytes)", "isn't a regular file",
                       "a line of `## Included PRs` with up to three spaces before it and spaces or tabs after it"):
            with self.subTest(phrase):
                self.assertIn(phrase, doc)


class Project(unittest.TestCase):
    """Criteria 7 and 14: this project's values and the schema's optional key."""

    def test_project_json_holds_the_train_prefix_and_its_source(self):
        with open(os.path.join(PROCESS, "project.json"), encoding="utf-8") as f:
            project = json.load(f)
        self.assertEqual(project.get("train", {}).get("branchPrefix"), "train/")
        self.assertIn("2346", project["sources"].get("train", ""))

    def test_project_schema_describes_the_optional_train_key(self):
        with open(os.path.join(PROCESS, "project.schema.json"), encoding="utf-8") as f:
            schema = json.load(f)
        train = schema["properties"].get("train", {})
        self.assertNotIn("train", schema["required"])
        self.assertEqual(train.get("additionalProperties"), False)
        self.assertTrue(train.get("description") and train.get("properties", {}).get("branchPrefix", {}).get(
            "description"))


if __name__ == "__main__":
    unittest.main()
