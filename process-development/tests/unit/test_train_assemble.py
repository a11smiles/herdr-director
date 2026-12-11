import contextlib
import copy
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

PROJECT = {"repository": {"slug": "o/n", "defaultBranch": "main"},
           "tracker": {"owner": "org", "number": 4, "statusField": "Status",
                       "statuses": [{"name": "Todo", "setBy": ["human"]}, {"name": "Ready", "setBy": ["codex"]}]},
           "codex": {"reviewer": "codex"},
           "train": {"branchPrefix": "train/", "promotions": ["09:00", "18:00"], "timeZone": "UTC",
                     "generatedFiles": [{"path": "docs/matrix.md", "keepBothRows": "## Matrix"},
                                        {"path": "gen.md", "command": ["sh", "-c", "echo '| regenerated |' > gen.md"]}],
                     "allowDeliveryExemptions": False}}
URL = "https://github.com/o/n/pull/1#issuecomment-1"
NOW = "2026-03-02T10:00:00Z"
TRAIN = "train/2026-03-02-1800"
EXEMPTIONS = '''import re
ENTRY = re.compile(r"([0-9a-f]{8}) .*")
def parse_exemption(body):
    if not body.startswith("EXEMPT"):
        return None
    lines = body.splitlines()[1:]
    return [line for line in lines if line != "nolabel"], ["label"] if "nolabel" in lines else []
'''


def git(cwd, *args, check=True):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    done = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=check, env=env)
    return done.stdout.strip()


class TrainAssembleTests(unittest.TestCase):
    def setUp(self):
        scripts = Path(settings.__file__).resolve().parents[1] / "scripts"
        for each in (patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules)):
            each.start()
            self.addCleanup(each.stop)
        self.tool = runpy.run_path(str(scripts / "train-assemble.py"))
        import gh_process
        self.Failure, self.RateLimited = gh_process.Failure, gh_process.RateLimited
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        env = patch.dict(os.environ, {"PROCESS_PROJECT_ROOT": str(self.dir / "root"), "TMPDIR": str(self.dir),
                                      "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                                      "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})
        env.start()
        self.addCleanup(env.stop)
        tempfile.tempdir = None
        self.addCleanup(setattr, tempfile, "tempdir", None)
        self.g = self.tool["main"].__globals__
        self.g["effective_project"] = lambda value: value
        self.g["install_interrupt"] = lambda: None
        self.pages, self.calls, self.failure = [], [], None
        gh = patch.object(gh_process, "gh", self.fake_gh)
        gh.start()
        self.addCleanup(gh.stop)
        self.prs = {}
        self.train_pr = None
        git(self.dir, "init", "-q", "--bare", "-b", "main", "origin.git")
        git(self.dir, "clone", "-q", "origin.git", "seed")
        self.seed = self.dir / "seed"
        self.write(self.seed, "base.txt", "base\n")
        self.write(self.seed, "docs/matrix.md", "# Doc\n\n## Matrix\n\n| id | s |\n| --- | --- |\n| m0 | 1 |\n\n## Other\n")
        self.write(self.seed, "gen.md", "| a |\n")
        self.write(self.seed, ".process/project.json", json.dumps({"productOwnerLogin": "boss"}))
        git(self.seed, "add", "-A")
        git(self.seed, "commit", "-qm", "base")
        git(self.seed, "branch", "-M", "main")
        git(self.seed, "push", "-q", "origin", "main")
        git(self.dir, "clone", "-q", "origin.git", "root")
        self.project(PROJECT)

    def project(self, value):
        path = self.dir / "root/.process/project.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(value))

    @staticmethod
    def write(root, name, text):
        path = Path(root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def pr(self, number, files, created=None, ready_marker="match", status="Ready", comments=(), **node):
        """A PR whose head is a commit on main carrying `files`, published as refs/pull/<n>/head."""
        git(self.seed, "checkout", "-q", "-B", "pr%d" % number, "origin/main")
        for name, text in files.items():
            self.write(self.seed, name, text)
        git(self.seed, "add", "-A")
        git(self.seed, "commit", "-qm", "pr %d" % number)
        head = git(self.seed, "rev-parse", "HEAD")
        git(self.seed, "push", "-q", "origin", "HEAD:refs/pull/%d/head" % number)
        verdict = {"match": "<!-- review-verdict head=%s verdict=Ready at=t -->" % head,
                   "other": "<!-- review-verdict head=%s verdict=Ready at=t -->" % ("e" * 40),
                   "none": "unrelated"}[ready_marker]
        item = {"project": {"number": 4, "owner": {"login": "org"}},
                "fieldValueByName": {"name": status, "updatedAt": "2026-03-01T12:00:00Z"}}
        raw = {"number": number, "state": "OPEN", "createdAt": created or "2026-03-01T00:%02d:00Z" % number,
               "isDraft": False, "baseRefName": "main", "headRefName": "b%d" % number, "headRefOid": head,
               "commits": {"nodes": [{"commit": {"committedDate": "2026-03-01T08:00:00Z"}}]},
               "comments": {"nodes": [{"url": "https://github.com/o/n/pull/%d#issuecomment-%d" % (number, n + 1), "body": body, "author": {"login": login}}
                                      for n, (login, body) in enumerate(comments)]},
               "closingIssuesReferences": {"nodes": [{"number": 100 + number, "comments": {"nodes": [{"body": verdict}]},
                                                      "projectItems": {"nodes": [item]}}]}}
        raw.update(node)
        self.prs[number] = raw
        git(self.seed, "checkout", "-q", "main")
        return head

    def fake_gh(self, *args, parse=True):
        self.calls.append(args)
        if self.failure:
            raise self.failure
        query = {a.split("=", 1)[0]: a.split("=", 1)[1] for a in args if "=" in a and not a.startswith("query=")}
        page = int(query.get("cursor", "0") or 0)
        nodes = copy.deepcopy(list(self.prs.values()))
        size = self.size
        chunk = nodes[page * size:(page + 1) * size]
        more = (page + 1) * size < len(nodes)
        return {"data": {"prs": {"pageInfo": {"hasNextPage": more, "endCursor": str(page + 1) if more else None},
                                 "nodes": chunk},
                         "train": {"pullRequests": {"nodes": [copy.deepcopy(self.train_pr)] if self.train_pr else []}}}}

    size = 50

    def assemble(self, *argv, at=NOW):
        self.g["RUN_DIR"] = None
        for old in (self.dir / "process/train-assemble").glob("*/"):
            if old.is_dir():  # a run's id is its second and pid: a rerun in the same second starts clean
                shutil.rmtree(old)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.tool["main"](["--at", at, *argv] if at else list(argv))
        return code, out.getvalue()

    def record(self, out):
        return json.loads(Path(next(line for line in out.splitlines() if "record " in line).split("record ")[1].split(";")[0]).read_text())

    def test_arguments_and_project_config_are_refused_before_any_gh_call(self):
        for argv, text in ((["--bogus"], "bad argument: --bogus"), (["--json", "--json"], "bad argument: --json"),
                           (["--at"], "bad argument: --at"), (["--at", "yesterday"], "--at isn't YYYY-MM-DDTHH:MM:SSZ"),
                           (["--at", "2026-13-45T00:00:00Z"], "--at isn't"),
                           (["--train", "other/x"], "--train isn't a branch name under train/")):
            with self.subTest(argv=argv):
                code, out = self.assemble(*argv, at=None)
                self.assertEqual(code, 1)
                self.assertIn(text, out)
                self.assertIn("usage: train-assemble", out)
        cases = [(lambda p: p["train"].pop("promotions"), 0, "has no train.promotions; train assembly is off"),
                 (lambda p: p["train"].pop("branchPrefix"), 0, "has no train.branchPrefix"),
                 (lambda p: p.update(train=[]), 1, "train isn't an object"),
                 (lambda p: p["train"].update(exemptionCheck="x.py"), 1, "denying delivery exemptions cannot configure"),
                 (lambda p: p["train"].update(allowDeliveryExemptions=True), 0, "has no train.exemptionCheck"),
                 (lambda p: p.pop("repository"), 1, "repository isn't an object"),
                 (lambda p: p["repository"].update(slug="bad"), 1, "wrong shape"),
                 (lambda p: p["tracker"].update(number=True), 1, "wrong shape"),
                 (lambda p: p["tracker"].update(statuses=[]), 1, "no tracker status is set by codex.reviewer"),
                 (lambda p: p["train"].update(promotions=["9:00"]), 1, "HH:MM texts"),
                 (lambda p: p["train"].update(promotions=["18:00", "09:00"]), 1, "sorted and distinct"),
                 (lambda p: p["train"].update(timeZone="Mars/Base"), 1, "known time zone"),
                 (lambda p: p["train"].update(generatedFiles={}), 1, "isn't a list"),
                 (lambda p: p["train"].update(generatedFiles=[{"path": "a", "command": ["x"], "keepBothRows": "h"}]), 1,
                  "holds an entry"),
                 (lambda p: p["train"].update(generatedFiles=[{"path": "a", "command": []}]), 1, "is the wrong shape"),
                 (lambda p: p["train"].update(generatedFiles=[{"path": "a", "keepBothRows": ""}]), 1, "is the wrong shape")]
        for mutate, code, text in cases:
            with self.subTest(text=text):
                project = copy.deepcopy(PROJECT)
                mutate(project)
                self.project(project)
                got, out = self.assemble()
                self.assertEqual(got, code)
                self.assertIn(text, out)
        for raw, text in (("[]", "isn't a JSON object"), ("{", "can't read project.json"),
                          (" " * ((1 << 20) + 1), "over 1 MiB")):
            (self.dir / "root/.process/project.json").write_text(raw)
            code, out = self.assemble()
            self.assertEqual(code, 1)
            self.assertIn(text, out)
        self.assertEqual(self.calls, [])

    def test_train_is_named_for_the_next_promotion_in_its_zone(self):
        name = lambda now, zone="UTC", promotions=("09:00", "18:00"): self.tool["train_name"](  # noqa: E731
            self.tool["parse_time"](now), __import__("types").SimpleNamespace(
                zone=__import__("zoneinfo").ZoneInfo(zone), promotions=list(promotions), prefix="train/"))
        self.assertEqual(name("2026-03-02T10:00:00Z"), TRAIN)
        self.assertEqual(name("2026-03-02T18:00:00Z"), "train/2026-03-03-0900")  # strictly after the clock
        self.assertEqual(name("2026-03-02T23:30:00Z", "Asia/Tokyo"), "train/2026-03-03-0900")  # Tokyo is already on the 3rd
        self.assertEqual(name("2026-03-02T23:01:00Z", "America/Chicago", ["17:00"]), "train/2026-03-03-1700")
        for text in ("2026-03-02 10:00:00", "2026-03-02T10:00:00", None, 5, "2026-02-30T00:00:00Z"):
            self.assertIsNone(self.tool["parse_time"](text))

    def test_gh_failures_wrong_shapes_and_the_page_limit_end_the_read(self):
        self.pr(1, {"a.txt": "a\n"})
        for failure, code, text in ((self.RateLimited("slow down"), 75, "rate limited; state saved"),
                                    (self.Failure("API rate limit exceeded"), 75, "rate limited"),
                                    (self.Failure("HTTP 502\nmore"), 3, "failed: HTTP 502; log")):
            self.failure = failure
            got, out = self.assemble()
            self.assertEqual((got, text in out), (code, True), out)
        state = self.dir / "process/train-assemble/state-train-2026-03-02-1800.json"
        self.assertEqual(json.loads(state.read_text()), {"train": TRAIN, "at": NOW})
        self.failure = None
        code, out = self.assemble()  # a clean read removes the state a rate limit left
        self.assertEqual(code, 0, out)
        self.assertFalse(state.exists())
        shapes = {"pageInfo": lambda r: r["data"]["prs"].update(pageInfo={"hasNextPage": "yes"}),
                  "cursor": lambda r: r["data"]["prs"].update(pageInfo={"hasNextPage": True, "endCursor": ""}),
                  "nodes": lambda r: r["data"]["prs"].update(nodes="x"),
                  "pr": lambda r: r["data"]["prs"]["nodes"][0].update(headRefOid="zz"),
                  "train": lambda r: r["data"]["train"].update(pullRequests={}),
                  "data": lambda r: r.pop("data")}
        real = self.fake_gh
        for name, mutate in shapes.items():
            def broken(*args, parse=True, mutate=mutate):
                reply = real(*args, parse=parse)
                mutate(reply)
                return reply
            with self.subTest(name), patch.object(sys.modules["gh_process"], "gh", broken):
                code, out = self.assemble()
                self.assertEqual(code, 3, out)
                self.assertIn("wrong shape", out)
        # pages are read until the last one, and a read that never ends is refused after 25 pages
        for number in range(2, 4):
            self.pr(number, {"f%d.txt" % number: "x\n"})
        self.size, self.calls[:] = 1, []
        code, out = self.assemble()
        self.assertEqual(code, 0, out)
        self.assertEqual(len(self.calls), 3)
        self.prs = {n: dict(self.prs[1], number=n) for n in range(30)}
        code, out = self.assemble()
        self.assertEqual(code, 3)
        self.assertIn("more than 25 pages", out)

    def test_assembly_merges_ready_prs_and_reports_moved_and_conflicting_ones(self):
        self.pr(1, {"a.txt": "a\n", "shared.txt": "one\n"}, ready_marker="match")
        self.pr(2, {"b.txt": "b\n"}, ready_marker="none")  # no marker and committed before Ready: inferred
        self.pr(3, {"shared.txt": "three\n"})  # conflicts with #1
        self.pr(4, {"c.txt": "c\n"}, ready_marker="other")  # head moved since Ready
        self.pr(5, {"d.txt": "d\n"}, status="Todo")  # not Ready: ignored
        self.pr(6, {"e.txt": "e\n"}, state="CLOSED")  # not open
        self.pr(7, {"docs/matrix.md": "# Doc\n\n## Matrix\n\n| id | s |\n| --- | --- |\n| m0 | 1 |\n| m7 | 7 |\n\n## Other\n"})
        self.pr(8, {"docs/matrix.md": "# Doc\n\n## Matrix\n\n| id | s |\n| --- | --- |\n| m0 | 1 |\n| m8 | 8 |\n\n## Other\n"})
        self.pr(9, {"gen.md": "| nine |\n"})
        self.pr(10, {"gen.md": "| ten |\n"})
        self.pr(11, {"gen.md": "plain text\n"})  # a generated file, but a conflict no resolver may settle
        moved_head = self.prs[1]["headRefOid"]
        # the head the read saw is not what refs/pull holds after the fetch
        self.prs[2]["headRefOid"] = "a" * 40
        code, out = self.assemble("--json")
        self.assertEqual(code, 2, out)
        detail = json.loads(out)
        self.assertEqual(detail["train"], TRAIN)
        included = [item["pr"] for item in detail["included"]]
        self.assertEqual(included, [1, 7, 8, 9, 10])
        dropped = {item["pr"]: item for item in detail["dropped"]}
        self.assertEqual(dropped[3]["reason"], "conflict")
        self.assertEqual((dropped[3]["files"], dropped[3]["against_pr"]), (["shared.txt"], 1))
        moved = {item["pr"] for item in detail["moved"]}
        self.assertEqual(moved, {2, 4})
        self.assertEqual((dropped[11]["files"], dropped[11]["against_pr"]), (["gen.md"], 10))
        texts = " ".join(detail["resolutions"])
        self.assertIn("#8 docs/matrix.md: keepBothRows", texts)
        self.assertIn("#10 gen.md: command sh -c", texts)
        self.assertEqual(self.read_in(detail, "docs/matrix.md").count("| m7 | 7 |"), 1)
        self.assertEqual(self.read_in(detail, "docs/matrix.md").count("| m8 | 8 |"), 1)
        self.assertEqual(self.read_in(detail, "gen.md"), "| regenerated |\n")
        lines = json.loads((Path(detail["folder"]) / "detail.json").read_text())["lines"]
        base = git(self.seed, "rev-parse", "origin/main")[:12]
        self.assertIn("train-assemble: new train %s from base %s" % (TRAIN, base), lines)
        self.assertTrue(any("moved #2 head" in line and "fetched head differs" in line for line in lines))
        self.assertTrue(any("moved #4" in line and "Ready at eeeeeeeeeeee" in line for line in lines))
        self.assertTrue(any(line.startswith("train-assemble: dropped #3") and "against #1" in line for line in lines))
        self.assertTrue(any("included #1" in line and "ready-head" not in line for line in lines))
        self.assertEqual(moved_head, detail["included"][0]["head"])
        self.assertEqual(self.calls[0][:2], ("api", "graphql"))
        self.assertEqual(len(self.calls), 1)

    def read_in(self, detail, name):
        return (Path(detail["folder"]) / "clone" / name).read_text()

    def publish_train(self, detail, draft=True, body=None):
        """What train-publish leaves behind: the train branch on origin and its PR carrying the record."""
        git(Path(detail["folder"]) / "clone", "push", "-q", "-f", "origin", "%s:%s" % (TRAIN, TRAIN))
        text = Path(detail["record"]).read_text()
        self.train_pr = {"number": 20, "isDraft": draft, "headRefOid": detail["head"],
                         "body": "intro\n<!-- train-record v1\n%s-->" % text if body is None else body}

    def built_train(self):
        self.pr(1, {"a.txt": "a\n"})
        self.pr(2, {"b.txt": "b\n"})
        code, out = self.assemble("--json")
        first = json.loads(out)
        self.assertEqual((code, [item["pr"] for item in first["included"]]), (0, [1, 2]))
        self.publish_train(first)
        return first

    def test_a_published_train_is_reused_with_its_original_entries_and_the_new_ready_prs(self):
        first = self.built_train()
        base = first["base"][:12]
        code, out = self.assemble()
        self.assertEqual(code, 0, out)
        self.assertIn("train-assemble: reuse %s: base %s, 2 included" % (TRAIN, base), out)
        self.assertIn("included 0 new, 2 kept; dropped 0 (none); moved 0; resolutions 0", out)
        reused = self.record(out)
        self.assertEqual(reused["head"], first["head"])
        self.assertEqual([item["added_by_run"] for item in reused["included"]],
                         [item["added_by_run"] for item in first["included"]])
        self.pr(3, {"c.txt": "c\n"})  # a new Ready PR joins the reused branch
        code, out = self.assemble()
        self.assertIn("included #3 head", out)
        self.assertIn("included 1 new, 2 kept", out)
        # the train PR is under test unless the merge loop itself runs
        self.train_pr["isDraft"] = False
        code, out = self.assemble()
        self.assertEqual(code, 2)
        self.assertIn("train %s is under test (#20 is not a draft); nothing changed" % TRAIN, out)
        self.assertEqual(self.assemble("--operator")[0], 0)

    def test_a_record_that_cannot_be_used_rebuilds_the_train_and_says_why(self):
        self.built_train()
        body = self.train_pr["body"]
        block = body[body.index("<!-- train-record"):]
        broken = {"": "no record in #20", "intro\n" + block + "\n" + block: "#20 holds 2 records",
                  "<!-- train-record v1\n{nope\n-->": "isn't JSON",
                  "<!-- train-record v1\n{}\n-->": "fails the checker",
                  block.replace(TRAIN, "train/other"): "is for another train"}
        for text, reason in broken.items():
            with self.subTest(reason=reason):
                self.train_pr["body"] = text
                code, out = self.assemble()
                self.assertIn("train-assemble: rebuild %s: " % TRAIN, out)
                self.assertIn(reason, out)

    def test_a_changed_candidate_set_or_base_rebuilds_instead_of_reusing_the_branch(self):
        first = self.built_train()
        base, body = first["base"][:12], self.train_pr["body"]
        removed = self.prs.pop(2)
        code, out = self.assemble()
        self.assertIn("rebuild %s: #2 is no longer a candidate" % TRAIN, out)
        self.assertIn("left #2 out: no longer a candidate", out)
        self.prs[2] = removed
        # an included PR whose head moved, though it is no longer picked, rebuilds the train
        good = copy.deepcopy(self.prs[1])
        self.prs[1]["headRefOid"] = "9" * 40
        self.prs[1]["closingIssuesReferences"]["nodes"][0]["comments"]["nodes"] = [{"body": "none"}]
        self.prs[1]["commits"]["nodes"][0]["commit"]["committedDate"] = "2026-03-05T00:00:00Z"
        code, out = self.assemble()
        self.assertIn("rebuild %s: head of #1 changed" % TRAIN, out)
        self.assertIn("moved #1", out)
        self.prs[1] = good
        # the default branch moved on
        self.write(self.seed, "later.txt", "x\n")
        git(self.seed, "add", "-A")
        git(self.seed, "commit", "-qm", "later")
        git(self.seed, "push", "-q", "origin", "main")
        code, out = self.assemble("--json")
        moved_base = json.loads(out)
        self.assertIn("rebuild %s: base moved from %s to " % (TRAIN, base),
                      (Path(moved_base["folder"]) / "detail.json").read_text())
        self.publish_train(moved_base)
        body = self.train_pr["body"]
        # a branch that is missing or isn't at the record's head can't be reused either
        git(self.origin_path, "update-ref", "-d", "refs/heads/" + TRAIN)
        self.assertIn("train branch is missing", self.assemble()[1])
        git(self.origin_path, "update-ref", "refs/heads/" + TRAIN, git(self.origin_path, "rev-parse", "main"))
        self.assertIn("isn't at the record's head", self.assemble()[1])

    @property
    def origin_path(self):
        return self.dir / "origin.git"

    def with_exemptions(self, **train):
        project = copy.deepcopy(PROJECT)
        project["train"].pop("allowDeliveryExemptions")
        project["train"]["exemptionCheck"] = ".process/exemptions.py"
        project["train"].update(train)
        self.project(project)
        self.write(self.dir / "root", ".process/exemptions.py", EXEMPTIONS)

    def test_exemption_claims_are_accepted_or_the_pr_is_dropped_with_the_failed_rule(self):
        self.with_exemptions()
        head = self.pr(1, {"a.txt": "a\n"})
        self.prs[1]["comments"]["nodes"] = [{"url": URL, "body": "EXEMPT\n%s ok" % head[:8], "author": {"login": "boss"}}]
        self.pr(2, {"b.txt": "b\n"}, comments=[("someone", "EXEMPT\n%s ok" % head[:8])])
        self.pr(3, {"c.txt": "c\n"}, comments=[("boss", "EXEMPT\nnolabel")])
        self.pr(4, {"d.txt": "d\n"}, comments=[("boss", "EXEMPT\nbad entry")])
        self.pr(5, {"e.txt": "e\n"}, comments=[("boss", "EXEMPT\nffffffff ok")])
        self.pr(6, {"f.txt": "f\n"}, comments=[("boss", "just words")])
        code, out = self.assemble("--json")
        self.assertEqual(code, 2, out)
        detail = json.loads(out)
        self.assertEqual([(item["pr"], item["exemption"]) for item in detail["included"]], [(1, URL), (6, None)])
        self.assertEqual({item["pr"]: item["reason"] for item in detail["dropped"]}, {n: "exemption" for n in (2, 3, 4, 5)})
        lines = json.loads((Path(detail["folder"]) / "detail.json").read_text())["lines"]
        text = "\n".join(lines)
        self.assertIn("exemption #1 " + URL, text)
        self.assertIn("exemption: https://github.com/o/n/pull/2#issuecomment-1 is not posted by boss", text)
        self.assertIn("exemption: https://github.com/o/n/pull/3#issuecomment-1 has no label", text)
        self.assertIn("exemption: https://github.com/o/n/pull/4#issuecomment-1 has a malformed entry", text)
        self.assertIn("exemption: https://github.com/o/n/pull/5#issuecomment-1 entry names no commit of the PR", text)
        self.assertEqual(head, detail["included"][0]["head"])

    def test_exemption_checks_refuse_a_missing_owner_a_bad_module_and_a_project_that_denies_them(self):
        self.with_exemptions()
        self.pr(1, {"a.txt": "a\n"}, comments=[("boss", "EXEMPT\nxx ok")])
        git(self.seed, "checkout", "-q", "main")
        self.write(self.seed, ".process/project.json", "{}")  # the default branch names no owner
        git(self.seed, "commit", "-qam", "owner gone")
        git(self.seed, "push", "-q", "origin", "main")
        code, out = self.assemble("--json")
        self.assertEqual(code, 2)
        self.assertIn("names no productOwnerLogin", (Path(json.loads(out)["folder"]) / "detail.json").read_text())
        self.write(self.seed, ".process/project.json", "{bad")
        git(self.seed, "commit", "-qam", "bad json")
        git(self.seed, "push", "-q", "origin", "main")
        code, out = self.assemble()
        self.assertEqual(code, 3)
        self.assertIn("the default branch's project.json", out)
        for module, want in (("def parse_exemption(b): return None\n", "has no parse_exemption and ENTRY"),
                             ("raise RuntimeError('boom')\n", "can't load train.exemptionCheck")):
            self.write(self.dir / "root", ".process/exemptions.py", module)
            code, out = self.assemble()
            self.assertIn(want, out)
            self.assertEqual(code, 1 if "has no" in want else 3)
        (self.dir / "root/.process/exemptions.py").unlink()
        code, out = self.assemble()
        self.assertEqual(code, 1)
        self.assertIn("isn't a file", out)
        self.with_exemptions(exemptionCheck="@process/scripts/nowhere.py")
        self.assertEqual(self.assemble()[0], 1)
        # a project that grants none drops a PR claiming one
        project = copy.deepcopy(PROJECT)
        self.project(project)
        self.prs.clear()
        self.pr(2, {"b.txt": "b\n"}, comments=[("boss", "## Product-owner delivery exemption\nanything")])
        code, out = self.assemble("--json")
        detail = json.loads(out)
        self.assertEqual(code, 2)
        self.assertEqual([(item["pr"], item["reason"]) for item in detail["dropped"]], [(2, "exemption")])
        self.assertIn("project does not grant delivery exemptions",
                      (Path(detail["folder"]) / "detail.json").read_text())

    def test_conflict_resolvers_are_pure_text_transformations(self):
        tool = self.tool
        hunk = "pre\n<<<<<<< HEAD\n| a |\n=======\n| b |\n>>>>>>> pr\npost\n"
        self.assertEqual(tool["resolve_hunks"](hunk, lambda first, close, ours, theirs: ours + theirs),
                         ("pre\n| a |\n| b |\npost\n", 1))
        self.assertEqual(tool["resolve_hunks"]("no hunk\n", lambda *a: None), ("no hunk\n", 0))
        for broken in ("<<<<<<< x\na\n", "<<<<<<< x\na\n=======\nb\n", "<<<<<<< x\n<<<<<<< y\n=======\n>>>>>>> z\n"):
            self.assertIsNone(tool["resolve_hunks"](broken, lambda *a: []))
        self.assertIsNone(tool["resolve_hunks"](hunk, lambda *a: None))
        self.assertEqual(tool["ours_table_lines"](hunk), "pre\n| a |\npost\n")
        self.assertIsNone(tool["ours_table_lines"]("<<<<<<< x\ntext\n=======\n| b |\n>>>>>>> y\n"))
        self.assertEqual(tool["ours_table_lines"]("none\n"), "none\n")
        table = "## Matrix\n\n| id |\n| --- |\n<<<<<<< HEAD\n| x |\n| y |\n=======\n| y |\n| z |\n>>>>>>> pr\n\n## Other\n"
        self.assertEqual(tool["keep_both_rows"](table, "## Matrix"),
                         "## Matrix\n\n| id |\n| --- |\n| x |\n| y |\n| z |\n\n## Other\n")
        for text, heading in ((table, "## Absent"), (table, "## Other"), ("## Matrix\n| id |\n", "## Matrix"),
                              (table.replace("| z |", "prose"), "## Matrix")):
            self.assertIsNone(tool["keep_both_rows"](text, heading))
        self.assertTrue(tool["has_marker"]("a\n<<<<<<< x\n"))
        self.assertFalse(tool["has_marker"]("a <<<<<<< x\n"))
        self.assertEqual(tool["reasons_text"]([{"reason": "conflict"}, {"reason": "build"}, {"reason": "conflict"}]),
                         "build 1, conflict 2")
        self.assertEqual(tool["reasons_text"]([]), "none")

    def test_runs_report_clone_failures_interrupts_and_overlong_output(self):
        self.pr(1, {"a.txt": "a\n"})
        git(self.dir / "root", "remote", "remove", "origin")
        code, out = self.assemble()
        self.assertEqual((code, "the repository has no origin remote" in out), (3, True))
        git(self.dir / "root", "remote", "add", "origin", str(self.origin_path))
        with patch.object(subprocess, "run", side_effect=OSError("no git")):
            code, out = self.assemble()
        self.assertEqual(code, 3)
        self.assertIn("failed: no git", out)
        self.assertEqual(git(self.dir / "root", "remote", "get-url", "origin"), str(self.origin_path))
        # more than 38 report lines are cut with a pointer to detail.json
        for number in range(2, 42):
            self.prs[number] = dict(copy.deepcopy(self.prs[1]), number=number, createdAt="2026-03-01T01:%02d:00Z" % number,
                                    headRefOid="e" * 40)
        code, out = self.assemble()
        lines = out.splitlines()
        self.assertEqual((code, len(lines)), (2, 40))
        self.assertRegex(lines[-2], r"train-assemble: \d+ more lines in ")
        # the interrupt handler removes the run folder and exits with 128 plus the signal
        folder = self.dir / "doomed"
        folder.mkdir()
        self.g["RUN_DIR"] = str(folder)
        err = io.StringIO()
        with patch.object(sys, "stderr", err), self.assertRaises(SystemExit) as stop:
            self.tool["interrupt"](signal.SIGINT, None)
        self.assertEqual((stop.exception.code, folder.exists(), err.getvalue()), (130, False, "train-assemble: interrupted\n"))
        real = runpy.run_path(str(Path(settings.__file__).resolve().parents[1] / "scripts/train-assemble.py"))
        with patch.object(real["signal"], "signal") as install:
            real["install_interrupt"]()
        self.assertEqual(install.call_count, 3)


if __name__ == "__main__":
    unittest.main()
