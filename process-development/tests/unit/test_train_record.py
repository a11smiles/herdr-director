import contextlib
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kit.runtime import settings

SHA = "a" * 40
RUN = {"run": "r1", "at": "2026-01-01T00:00:00Z", "kind": "build", "head": SHA, "result": "pass",
       "commands": [{"cmd": "make", "exit": 0, "seconds": 1.5, "log": "l.txt"}]}
RECORD = {"train": "train/one", "base": SHA, "head": "b" * 40,
          "included": [{"pr": 5, "head": "c" * 40, "issue": None, "added_at": "t1", "added_by_run": "r1",
                        "exemption": None, "resolutions": ["took theirs | a<b"]}],
          "dropped": [{"pr": 6, "head": "d" * 40, "reason": "build", "files": ["x.py"], "against_pr": 5,
                       "run": "r1", "at": "t2"}],
          "runs": [RUN],
          "matrix": [{"id": "m1", "start": "s", "end": "e", "seconds": 3, "result": "pass", "note": None},
                     {"id": "m0", "start": "s", "end": "e", "seconds": 9, "result": "fail", "note": "slow"}]}


class FakeGh:
    """The set_status.gh boundary: scripted replies, recorded calls."""

    def __init__(self, module, replies):
        self.Failure = module["Failure"]
        self.replies, self.calls = list(replies), []

    def gh(self, *args, parse=True):
        self.calls.append(args)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def pull(body, branch="train/one"):
    return {"data": {"repository": {"pr": {"body": body, "headRefName": branch}}}}


class TrainRecordTests(unittest.TestCase):
    def setUp(self):
        scripts = Path(settings.__file__).resolve().parents[1] / "scripts"
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.tool = runpy.run_path(str(scripts / "train-record.py"))
            import gh_process
            self.Failure = gh_process.Failure
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.dir, True)
        (self.dir / ".process").mkdir()
        self.project(train={"branchPrefix": "train/"}, repository={"slug": "o/n"})
        env = patch.dict(os.environ, {"PROCESS_PROJECT_ROOT": str(self.dir), "TMPDIR": str(self.dir)})
        env.start()
        self.addCleanup(env.stop)
        tempfile.tempdir = None
        self.addCleanup(setattr, tempfile, "tempdir", None)
        self.g = self.tool["main"].__globals__
        self.g["install_interrupt"] = lambda: None
        self.fake = None

    def project(self, **value):
        (self.dir / ".process/project.json").write_text(json.dumps(value))

    def use_gh(self, *replies):
        self.fake = FakeGh({"Failure": self.Failure}, replies)
        self.g["github"] = lambda: self.fake

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        out.buffer = io.BytesIO()
        err.buffer = io.BytesIO()
        with patch.object(sys, "stdout", out), patch.object(sys, "stderr", err):
            code = self.tool["main"](list(argv))
        return code, out.buffer.getvalue().decode(), err.buffer.getvalue().decode()

    def record_file(self, record=None, name="rec.json"):
        path = self.dir / name
        path.write_text(json.dumps(RECORD if record is None else record))
        return str(path)

    def description(self, record=None, preamble="intro\n"):
        return self.tool["description"](self.tool["arrange"](record or RECORD), preamble)

    def test_commands_refuse_bad_arguments_and_bad_project_config(self):
        usage = self.tool["USAGE"]
        for argv in ([], ["bogus"], ["read"], ["read", "x"], ["read", "1", "--nope"], ["read", "1", "--out"],
                     ["read", "1", "--json", "--json"], ["write", "1", "f"], ["write", "1", "f", "--expect-sha256", "zz"],
                     ["render", "a", "b"]):
            with self.subTest(argv=argv):
                code, out, _ = self.run_main(*argv)
                self.assertEqual((code, out.strip()), (1, usage))
        cases = [({"train": []}, "train in project.json isn't an object"),
                 ({"train": {"branchPrefix": "  "}}, "isn't a non-empty text"),
                 ({"train": {"branchPrefix": "t/"}}, "no repository.slug")]
        for value, message in cases:
            with self.subTest(project=value):
                self.project(**value)
                code, out, _ = self.run_main("read", "3")
                self.assertEqual(code, 1)
                self.assertIn(message, out)
        self.g["effective_project"] = lambda value: value  # without the kit's shared release settings
        for value in ({}, {"train": {}}):
            self.project(**value)
            self.assertEqual(self.run_main("read", "3"), (0, self.tool["OFF"] + "\n", ""))
        (self.dir / ".process/project.json").write_text("[1]")
        self.assertIn("isn't a JSON object", self.run_main("read", "3")[1])
        (self.dir / ".process/project.json").write_text("{nope")
        self.assertIn("can't read", self.run_main("read", "3")[1])

    def test_read_saves_the_record_and_reports_each_refusal(self):
        body = self.description()
        self.use_gh(pull(body))
        code, out, err = self.run_main("read", "7")
        sha = hashlib.sha256(body.encode()).hexdigest()
        self.assertEqual((code, err), (0, ""))
        lines = out.splitlines()
        self.assertEqual(lines[:7], ["train-record: train: train/one", "train-record: base: " + SHA,
                                     "train-record: head: " + "b" * 40, "train-record: included: 1",
                                     "train-record: dropped: 1", "train-record: runs: 1",
                                     "train-record: matrix rows: 2"])
        self.assertIn("description sha256 " + sha, lines[7])
        self.assertEqual(self.fake.calls[0][:2], ("api", "graphql"))
        saved = list((self.dir / "process/train-record").glob("*/record.json"))
        self.assertEqual(json.loads(saved[0].read_text()), RECORD)
        # --json and --out
        self.use_gh(pull(body))
        target = self.dir / "out.json"
        code, out, err = self.run_main("read", "7", "--json", "--out", str(target))
        self.assertEqual(json.loads(out), RECORD)
        self.assertEqual(json.loads(target.read_text()), RECORD)
        self.assertIn("description sha256 " + sha, err)
        self.use_gh(pull(body))
        code, out, _ = self.run_main("read", "7", "--out", str(target))
        self.assertIn("record saved " + str(target), out)
        # refusals
        two = body + "\n" + self.tool["block"](RECORD)
        broken = "<!-- train-record v1\n{nope\n-->"
        invalid = self.tool["block"]({**RECORD, "base": "x"})
        for reply, branch, want_code, want in (
                ("no block here", "train/one", 2, "no record in #7; rebuild it"),
                (body, "other/x", 2, "isn't under train.branchPrefix"),
                (two, "train/one", 3, "holds 2 train-record blocks"),
                (broken, "train/one", 3, "block isn't JSON"),
                (invalid, "train/one", 3, "base isn't 40 lowercase hex"),
                (None, "train/one", 2, "no record in #7")):
            with self.subTest(want=want):
                self.use_gh(pull(reply, branch))
                code, out, _ = self.run_main("read", "7")
                self.assertEqual(code, want_code)
                self.assertIn(want, out)

    def test_gh_failures_and_wrong_shapes_map_to_exit_codes(self):
        F = self.Failure
        cases = [(F("API rate limit exceeded"), 75, "rate limited; rerun: train-record read 7"),
                 (F("HTTP 500\nsecond line"), 3, "train-record: HTTP 500"),
                 ({"data": None}, 3, "returned no pull request data"),
                 ({"data": {"repository": {"pr": None}}}, 3, "no pull request #7 in o/n"),
                 ({"data": {"repository": {"pr": {"body": 5, "headRefName": "x"}}}}, 3, "wrong shape"),
                 ({"data": {"repository": {"pr": {"body": "\ud800", "headRefName": "x"}}}}, 3, "wrong shape"),
                 ({"data": {"repository": {"pr": []}}}, 3, "wrong shape")]
        for reply, want_code, want in cases:
            with self.subTest(want=want):
                self.use_gh(reply)
                code, out, _ = self.run_main("read", "7")
                self.assertEqual(code, want_code)
                self.assertIn(want, out)

    def test_render_builds_the_description_and_folds_oldest_builds_to_fit(self):
        path = self.record_file()
        code, out, _ = self.run_main("render", path)
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual(lines[:5], ["train-record: Included PRs: 1", "train-record: Dropped PRs: 1",
                                     "train-record: Runs: 1", "train-record: Matrix timing: 2",
                                     "train-record: Generated-text resolutions: 1"])
        written = next((self.dir / "process/train-record").glob("*/description.md")).read_text()
        self.assertEqual(written, self.description(preamble=""))
        self.assertIn("- #5: took theirs \\| a&lt;b", written)
        self.assertLess(written.index("| m0 |"), written.index("| m1 |"))  # slowest row first
        target = self.dir / "d.md"
        code, out, _ = self.run_main("render", path, "--json", "--out", str(target))
        facts = json.loads(out)
        self.assertEqual((facts["path"], facts["runs_shown"], facts["runs_folded"]), (str(target), 1, 0))
        self.assertEqual(facts["description"], target.read_text())
        # 30 runs: 24 shown and "6 older runs not shown"
        many = copy.deepcopy(RECORD)
        many["runs"] = [dict(RUN, run="r%02d" % n, at="2026-01-%02dT00:00:00Z" % (n + 1)) for n in range(30)]
        many["matrix"] = None
        code, out, _ = self.run_main("render", self.record_file(many), "--out", str(target))
        self.assertIn("runs shown 24, folded 0", out)
        self.assertIn("6 older runs not shown", target.read_text())
        # an oversize record folds oldest build runs; matrix runs are never folded
        huge = copy.deepcopy(RECORD)
        big = dict(RUN["commands"][0], cmd="c" * 3000)
        huge["runs"] = [dict(RUN, run="m", at="0", kind="matrix", commands=[big])] + [
            dict(RUN, run="b%02d" % n, at="2026-02-%02d" % (n + 1), commands=[big]) for n in range(30)]
        code, out, _ = self.run_main("render", self.record_file(huge), "--json", "--out", str(target))
        self.assertEqual(code, 0)
        facts = json.loads(out)
        self.assertGreater(facts["runs_folded"], 5)
        self.assertLessEqual(facts["characters"], self.tool["LIMIT"])
        self.assertIn('"kind": "matrix"', facts["description"])  # a matrix run is never folded
        self.assertIn('"folded": %d' % facts["runs_folded"], facts["description"])
        huge["included"][0]["resolutions"] = ["w " * 40000]
        code, out, _ = self.run_main("render", self.record_file(huge), "--out", str(target))
        self.assertEqual(code, 2)
        self.assertIn("characters after folding", out)

    def test_render_refuses_unreadable_or_invalid_record_files(self):
        bad = copy.deepcopy(RECORD)
        bad["included"][0]["exemption"] = "nope"
        bad["runs"] = [RUN, {"folded": 1, "kind": "build", "from": "a", "to": "b"},
                       {"folded": 1, "kind": "build", "from": "a", "to": "b"}]
        bad["extra"] = 1
        bad["matrix"] = [{"id": "", "start": "s"}]
        bad["dropped"] = "x"
        listing = self.run_main("render", self.record_file(bad))
        self.assertEqual(listing[0], 1)
        for want in ("exemption isn't a GitHub comment URL", "more than one folded entry", "extra isn't a known key",
                     "matrix[0].id isn't a non-empty text", "matrix[0].end is missing", "dropped isn't a list"):
            self.assertIn(want, listing[1])
        flood = {"train": 1, "base": 2, "head": 3, "included": [{}] * 30, "dropped": [], "runs": [], "matrix": None}
        out = self.run_main("render", self.record_file(flood))[1]
        self.assertEqual(len(out.splitlines()), 40)
        self.assertIn("and ", out.splitlines()[-1])
        for text, want in (("[1,", "isn't JSON"), ("NaN", "isn't JSON"), ("[" * 100000, "isn't JSON"),
                           ("[]", "the record isn't an object")):
            with self.subTest(text=text[:5]):
                path = self.dir / "t.json"
                path.write_text(text)
                code, out, _ = self.run_main("render", str(path))
                self.assertEqual(code, 1)
                self.assertIn(want, out)
        for path, want in ((str(self.dir / "missing"), "can't read"), (os.devnull, "isn't a regular file")):
            code, out, _ = self.run_main("render", path)
            self.assertEqual(code, 1)
            self.assertIn(want, out)
        big = self.dir / "big.json"
        big.write_bytes(b" " * ((1 << 20) + 1))
        self.assertIn("is over 1048576 bytes", self.run_main("render", str(big))[1])
        big.write_bytes(b"\xff")
        self.assertIn("can't read", self.run_main("render", str(big))[1])
        code, out, _ = self.run_main("render", self.record_file(), "--out", str(self.dir / "no/such/dir/x"))
        self.assertEqual(code, 1)
        self.assertIn("can't write", out)
        self.assertEqual(self.run_main("render", self.record_file(), "--out", os.devnull)[0], 1)

    def test_write_replaces_the_description_and_resumes_after_each_refusal(self):
        old = "intro\n\n## Included PRs\n\nstale\n"
        sha = hashlib.sha256(old.encode()).hexdigest()
        want = self.description(preamble="intro\n\n")
        path = self.record_file()
        self.use_gh(pull(old), {}, pull(want))
        code, out, _ = self.run_main("write", "7", path, "--expect-sha256", sha)
        self.assertEqual(code, 0)
        self.assertIn("train-record: wrote #7 (%d characters)" % len(want), out)
        self.assertIn("Runs: 1 (0 folded)", out)
        self.assertEqual([call[:2] for call in self.fake.calls], [("api", "graphql"), ("pr", "edit"), ("api", "graphql")])
        edit = self.fake.calls[1]
        self.assertEqual(edit[2:5], ("7", "-R", "o/n"))
        self.assertEqual(Path(edit[6]).read_text(), want)
        self.use_gh(pull(old), {}, pull(want))
        code, out, _ = self.run_main("write", "7", path, "--json", "--expect-sha256", sha)
        self.assertEqual((json.loads(out)["result"], json.loads(out)["included"]), ("written", 1))
        # already written wins over a stale sha
        self.use_gh(pull(want))
        self.assertEqual(self.run_main("write", "7", path, "--expect-sha256", "0" * 64)[1].strip(),
                         "train-record: #7 already written.")
        refusals = [
            ([pull(old + "x")], 2, "changed since it was read"),
            ([pull(old, "other")], 2, "nothing written"),
            ([pull("<!-- train-record v1\nold\n-->\n## Included PRs\n")], 3, "block before its ## Included PRs"),
            ([pull(old), {}, pull("different")], 3, "read back differs"),
            ([pull(old), self.Failure("API rate limit exceeded")], 75, "rerun: train-record write 7"),
            ([pull(old), self.Failure("boom")], 3, "train-record: boom"),
            ([self.Failure("secondary rate limit")], 75, "input saved:")]
        for replies, want_code, text in refusals:
            with self.subTest(text=text):
                self.use_gh(*replies)
                code, out, _ = self.run_main("write", "7", path, "--expect-sha256", sha)
                self.assertEqual(code, want_code)
                self.assertIn(text, out)
        code, out, _ = self.run_main("write", "7", self.record_file(dict(RECORD, train="x/y")),
                                     "--expect-sha256", sha)
        self.assertEqual(code, 2)
        self.assertIn("isn't under train.branchPrefix", out)
        self.assertEqual(self.tool["kept_text"]("pre\n<!-- train-record v1\n{}\n-->"), "pre\n")
        self.assertEqual(self.tool["preamble_of"]("abc"), "abc\n")

    def test_output_helpers_handle_a_closed_stdout_and_interrupts(self):
        class Broken:
            def __init__(self, fileno=None):
                self.fileno_value = fileno

            @property
            def buffer(self):
                raise AttributeError("no buffer")

            def fileno(self):
                raise ValueError("closed")

        err = io.StringIO()
        err.buffer = io.BytesIO()
        with patch.object(sys, "stdout", Broken()), patch.object(sys, "stderr", err):
            with self.assertRaises(SystemExit) as stop:
                self.tool["emit"](b"x")
        self.assertEqual(stop.exception.code, 3)
        self.assertIn(b"can't write to standard output", err.buffer.getvalue())
        with patch.object(sys, "stdout", Broken()), patch.object(sys, "stderr", Broken()):
            self.assertIsNone(self.tool["emit"](b"x", err=True))
        folder = self.dir / "run"
        folder.mkdir()
        self.g["RUN_DIR"] = str(folder)
        err = io.StringIO()
        err.buffer = io.BytesIO()
        with patch.object(sys, "stderr", err), self.assertRaises(SystemExit) as stop:
            self.tool["interrupt"](2, None)
        self.assertEqual(stop.exception.code, 130)
        self.assertFalse(folder.exists())
        self.assertIn(b"interrupted by SIGINT", err.buffer.getvalue())
        real = runpy.run_path(str(Path(settings.__file__).resolve().parents[1] / "scripts/train-record.py"))
        with patch.object(real["signal"], "signal") as install:
            real["install_interrupt"]()
        self.assertEqual(install.call_count, 3)
        with patch.object(os, "makedirs", side_effect=OSError("denied")):
            with self.assertRaises(self.tool["Exit"]) as stop:
                self.tool["run_folder"]()
        self.assertIn("can't make", stop.exception.lines[0])


if __name__ == "__main__":
    unittest.main()
