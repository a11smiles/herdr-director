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

FAKE_GH = """#!{python}
import json, os, sys
db = json.load(open(os.environ["FAKE_GH_DB"]))
args = sys.argv[1:]
if db.get("fail"):
    sys.stderr.write("boom\\nHTTP 502\\n"); sys.exit(1)
if db.get("garbage"):
    print("not json"); sys.exit(0)
if args[:2] == ["pr", "view"]:
    print(json.dumps(db["view"].get(args[2], {{"state": "OPEN"}})))
elif args[:2] == ["pr", "list"]:
    print(json.dumps(db["list"].get(args[args.index("--search") + 1], [])))
else:
    sys.exit(3)
"""


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


class MergeReplayTests(unittest.TestCase):
    def setUp(self):
        scripts = Path(settings.__file__).resolve().parents[1] / "scripts"
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.mr = runpy.run_path(str(scripts / "merge-replay.py"))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        (self.root / "bin").mkdir()
        (self.root / "scratch").mkdir()
        gh = self.root / "bin" / "gh"
        gh.write_text(FAKE_GH.format(python=sys.executable))
        gh.chmod(0o755)
        self.db_file = self.root / "db.json"
        self.db = {"view": {}, "list": {}}
        env = {"PATH": "%s:%s" % (self.root / "bin", os.environ["PATH"]), "FAKE_GH_DB": str(self.db_file),
               "TMPDIR": str(self.root / "scratch")}
        patcher = patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)
        self.build_history()

    def commit_file(self, name, text, message):
        (self.repo / name).write_text(text)
        git(self.repo, "add", name)
        git(self.repo, "commit", "-qm", message)
        return git(self.repo, "rev-parse", "HEAD")

    def rev(self, name):
        return git(self.repo, "rev-parse", name)

    def build_history(self):
        r = self.repo
        git(r, "init", "-qb", "main")
        self.base = self.commit_file("a.txt", "a\n", "base")
        self.p1 = self.branch_commit("p1", "p1.txt", "one", "pr1")
        self.m1 = self.merge_pr(1, "p1")
        git(r, "checkout", "-q", "-b", "train/x", "main")
        git(r, "checkout", "-q", "main")
        self.p2 = self.branch_commit("p2", "a.txt", "two\n", "pr2")
        self.m2 = self.merge_pr(2, "p2")
        self.p3 = self.branch_commit("p3", "a.txt", "three\n", "pr3", start=self.m1)
        git(r, "checkout", "-q", "main")
        # the train branch: sync with main, fast-forwarded head c4, then a child merge of c5
        git(r, "checkout", "-q", "train/x")
        git(r, "merge", "--no-ff", "-qm", "Merge branch 'main' into train/x", "main")
        self.sync = self.rev("HEAD")
        self.c4 = self.commit_file("c4.txt", "4\n", "pr4 work")
        git(r, "checkout", "-q", "-b", "p5", self.sync)
        self.c5 = self.commit_file("c5.txt", "5\n", "pr5 work")
        git(r, "checkout", "-q", "train/x")
        git(r, "merge", "--no-ff", "-qm", "Merge commit '%s' into train/x" % self.c5, self.c5)
        self.child = self.rev("HEAD")
        git(r, "checkout", "-q", "main")
        git(r, "merge", "--no-ff", "-qm", "Merge pull request #9 from o/train/x", "train/x")
        self.m9 = self.rev("HEAD")
        self.p6 = self.branch_commit("p6", "a.txt", "six\n", "pr6")
        self.m6 = self.merge_pr(6, "p6")
        self.set_db(list={self.c4: [{"number": 4, "headRefOid": self.c4}, {"number": 9, "headRefOid": self.c4}],
                          self.c5: [{"number": 5, "headRefOid": self.c5}]})

    def branch_commit(self, branch, name, text, message, start=None):
        git(self.repo, "checkout", "-q", "-b", branch, start or "main")
        return self.commit_file(name, text, message)

    def merge_pr(self, number, branch):
        git(self.repo, "checkout", "-q", "main")
        git(self.repo, "merge", "--no-ff", "-qm", "Merge pull request #%d from o/%s" % (number, branch), branch)
        return self.rev("HEAD")

    def set_db(self, **kw):
        self.db.update(kw)
        self.db_file.write_text(json.dumps(self.db))

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.mr["main"](list(argv))
        return code, out.getvalue(), err.getvalue()

    def view(self, number, state, oid=None):
        self.db["view"][str(number)] = {"number": number, "state": state, "mergeCommit": {"oid": oid} if oid else None}
        self.set_db()

    # parse / default_main / pr_number / commit_of
    def test_parse_default_main_and_commit_lookup(self):
        parse, fail = self.mr["parse"], self.mr["Failure"]
        self.assertEqual(parse(["--base", "b", "--main", "m", "#1", "abc"]), ("b", "m", ["#1", "abc"]))
        self.assertEqual(parse(["--base", "b"]), ("b", None, []))
        for bad in ([], ["--base"], ["--base", "b", "--main"], ["--base", "b", "--main", ""], ["--base", "b", "-x"]):
            with self.subTest(bad=bad), self.assertRaises(fail):
                parse(bad)
        self.assertEqual(self.mr["default_main"](str(self.repo)), "main")
        (self.repo / ".process").mkdir()
        (self.repo / ".process" / "project.json").write_text(json.dumps(
            {"repository": {"slug": "o/r", "defaultBranch": "trunk"}}))
        self.assertEqual(self.mr["default_main"](str(self.repo)), "trunk")
        self.assertEqual(self.mr["pr_number"]("Merge pull request #12 from a/b"), 12)
        self.assertIsNone(self.mr["pr_number"]("Merge branch x"))
        self.assertEqual(self.mr["commit_of"](str(self.repo), "main"), self.m6)
        self.assertIsNone(self.mr["commit_of"](str(self.repo), "nope"))

    # replay / contained / run_heads / head_pr / landed_prs / to_apply / apply_all / make_scratch
    def test_full_replay_applies_merges_in_order_with_train_heads_and_matches_main_tree(self):
        code, out, err = self.run_main("--base", self.base)
        self.assertEqual((code, err), (0, ""))
        lines = out.splitlines()
        self.assertEqual(lines[0], "merge-replay: base %s, main %s" % (self.base, self.m6))
        self.assertEqual(lines[1:8], [
            "applied 1. %s #1" % self.m1,
            "applied 2. %s #2" % self.m2,
            "applied 3. %s #9" % self.m9,
            "  contains %s #4" % self.c4,
            "  contains %s #5" % self.c5,
            "applied 4. %s #6" % self.m6,
            "landed: #1 #2 #9 #4 #5 #6"])
        self.assertEqual(lines[-2:], ["summary: 4 applied, 0 skipped", "tree " + self.rev("main^{tree}")])
        self.assertEqual(list((self.root / "scratch").iterdir()), [])

    def test_inputs_are_skipped_with_reasons_and_applied_once_in_landing_order(self):
        self.view(9, "MERGED", self.m9)
        self.view(1, "MERGED", self.m1)
        names = ["#9", "1", self.m1, self.base, self.c4, self.sync, self.child]
        code, out, err = self.run_main("--base", self.base, "--main", "main", *names)
        self.assertEqual((code, err), (0, ""))
        lines = out.splitlines()
        self.assertEqual([l for l in lines if l.startswith("applied")],
                         ["applied 1. %s #1" % self.m1, "applied 2. %s #9" % self.m9])
        self.assertEqual([l for l in lines if l.startswith("skipped")], [
            "skipped %s duplicate" % self.m1,
            "skipped %s already in base" % self.base,
            "skipped %s contained in #9" % self.c4,
            "skipped %s main into train" % self.sync,
            "skipped %s not a PR merge" % self.child])
        self.assertIn("summary: 2 applied, 5 skipped", lines)

    def test_replay_refusals_name_the_input_and_print_nothing(self):
        self.view(20, "OPEN")
        self.view(21, "CLOSED")
        self.view(22, "MERGED")
        self.view(23, "DRAFT", self.m1)
        self.view(24, "MERGED", self.p3)
        self.view(25, "OPEN", self.m1)
        base = ["--base", self.base]
        cases = [
            (["--base", "nope"], "cannot resolve --base nope"),
            (base + ["--main", "nope"], "cannot resolve --main nope"),
            (base + ["deadbeef"], "deadbeef: git doesn't know this commit"),
            (base + [self.p3], "it is not on main"),
            (base + ["20"], "#20: it is open and has no merge commit"),
            (base + ["21"], "#21: it is closed and has no merge commit"),
            (base + ["22"], "#22: it is merged and has no merge commit"),
            (base + ["23"], "its state is 'DRAFT'"),
            (base + ["24"], "merge commit %s is not on main" % self.p3),
            (base + ["25"], "#25: it is open, not merged"),
            (base + [self.m6], "cannot apply %s: its change doesn't apply, it conflicts in a.txt" % self.m6),
            (["--bogus"], "usage: merge-replay"),
        ]
        for argv, message in cases:
            with self.subTest(message=message):
                code, out, err = self.run_main(*argv)
                self.assertEqual((code, out), (2, ""))
                self.assertIn(message, err)
        self.set_db(fail=True)
        code, out, err = self.run_main(*base, "#30")
        self.assertEqual((code, out, "HTTP 502" in err), (2, "", True))
        self.set_db(fail=False, garbage=True)
        code, out, err = self.run_main(*base, "#30")
        self.assertEqual((code, "gh output is not JSON" in err), (2, True))
