"""Tests for ../provenance-check. Each test runs the wrapper from a copy of the scripts it needs, built once in a temporary
tree beside a fixture .process/project.json (slug example/repo), inside a temporary git repository the test builds, with
the fake gh (fake-gh-provenance-check/) first on PATH, so no test calls the tracker. The python3 the wrapper runs is this
runner's own interpreter. The claims are listed by the copied provenance-claims from synthetic bodies, so the format is
the real one. The fake counts its calls in a log.

Usage: python3 -I -B run_provenance_check.py
"""
import hashlib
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

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
PROCESS = os.path.dirname(SCRIPTS)
CHECKOUT = os.path.dirname(PROCESS)
FAKE_GH = os.path.join(HERE, "fake-gh-provenance-check")
SLUG = "example/repo"
PROJECT = {"repository": {"host": "github", "slug": SLUG, "defaultBranch": "main"},
           "labels": {"type": ["enhancement", "bug", "debt"], "question": "question"}}
HEADER = "provenance-check: location only; authorship is not checked"
USAGE = "usage: provenance-check (--pr <n> | --claims <file>) [--json]"
PR = 7
EM = "—"
COPIED = [(".process/scripts", name) for name in ("provenance-check", "provenance-check.py", "provenance-claims",
                                                 "provenance-claims.py", "commit-check.py", "set_status.py",
                                                 "criteria.py", "train_project.py", "board.py", "gh_process.py")] + [
    (".claude/scripts", name) for name in ("delivery_check.py", "start_task.py", "resume_check.py", "select_next.py", "set_status.py")]
ROW = re.compile(r'^(C[0-9]+) ([a-z]+(?:/[a-z-]+)?) (VERIFIED|FAILED|UNVERIFIABLE) (.*) ("(?:[^"\\]|\\.)*")$')
SUMMARY = re.compile(r"^([0-9]+) verified, ([0-9]+) failed, ([0-9]+) unverifiable$")
EXTRA_KEYS = ["verdict", "location", "others", "reason", "comment_created_at", "attributed"]

TREE = None
REPO = None
SCRATCH = None


def git(cwd, *args, input=None):
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, HOME=SCRATCH,
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@example.com", GIT_AUTHOR_DATE="2026-01-01T00:00:00Z",
               GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")
    done = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, input=input)
    if done.returncode != 0:
        raise RuntimeError("git %s: %s" % (" ".join(args), done.stderr))
    return done.stdout.strip()


def put(root, path, text):
    full = os.path.join(root, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8") as f:
        f.write(text)


def commit(root, message, **files):
    for path, text in files.items():
        put(root, path.replace("__", "/").replace("_dot_", "."), text)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)
    return git(root, "rev-parse", "HEAD")


def blob_prefix_collision():
    """Two distinct blob contents whose object names share their first 7 hex digits (not all decimal), found in memory."""
    seen = {}
    for number in range(2000000):
        data = b"collide %d" % number
        name = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
        if name[:7].isdigit():
            continue
        if name[:7] in seen:
            return name[:7], seen[name[:7]], data
        seen[name[:7]] = data
    raise RuntimeError("no collision found")


DOC = """# Doc

## Sources

- Product owner ruling: "ship the docs first" and
  "split across
  a line break".
- Q-doc: Yes
"""


def build_repo(root):
    """A repository with: base B on both lines; main: m1 then a merge mm of side commit s1; the PR branch: p1, p2 (the
    head H); a stray commit X on neither; origin/main at mm. Files under origin/main hold quotes."""
    git(root, "init", "-q", "-b", "main")
    shas = {}
    shas["B"] = commit(root, "base", **{".process__doc.md": DOC, ".claude__notes.md": 'Owner said "ship the docs first".\n',
                                         "wiki__page.md": "plain\n* * *\n"})
    git(root, "checkout", "-q", "-b", "side")
    shas["s1"] = commit(root, "side", side_dot_txt="s\n")
    git(root, "checkout", "-q", "main")
    shas["m1"] = commit(root, "main one", main1_dot_txt="m\n")
    git(root, "merge", "-q", "--no-ff", "-m", "merge side", "side")
    shas["mm"] = git(root, "rev-parse", "HEAD")
    git(root, "checkout", "-q", "-b", "pr", shas["B"])
    shas["p1"] = commit(root, "pr one", p1_dot_txt="1\n")
    shas["H"] = commit(root, "pr two", p2_dot_txt="2\n")
    git(root, "checkout", "-q", "--orphan", "stray")
    shas["X"] = commit(root, "stray", x_dot_txt="x\n")
    git(root, "update-ref", "refs/remotes/origin/main", shas["mm"])
    prefix, first, second = blob_prefix_collision()
    shas["ambiguous"] = prefix
    for data in (first, second):
        git(root, "hash-object", "-w", "--stdin", input=data.decode())
    blob = git(root, "hash-object", "-w", "--stdin", input="solo blob\n")
    shas["blob7"] = blob[:7]
    shas["tree"] = git(root, "rev-parse", "H^{tree}".replace("H", shas["H"]))
    shas["missing"] = "0" * 6 + "1" + "ab" * 16 + "c"
    return shas


def build_tree(root):
    for folder, name in COPIED:
        os.makedirs(os.path.join(root, folder), exist_ok=True)
        shutil.copy2(os.path.join(CHECKOUT, folder, name), os.path.join(root, folder, name))
    shutil.copytree(os.path.join(CHECKOUT, ".claude", "hooks", "lib"), os.path.join(root, ".claude", "hooks", "lib"),
                    ignore=shutil.ignore_patterns("__pycache__"))
    with open(os.path.join(root, ".process", "project.json"), "w", encoding="utf-8") as f:
        json.dump(PROJECT, f)


def setUpModule():
    global TREE, REPO, SCRATCH
    SCRATCH = tempfile.mkdtemp(prefix="provenance-check-")
    TREE = os.path.join(SCRATCH, "tree")
    os.mkdir(TREE)
    build_tree(TREE)
    root = os.path.join(SCRATCH, "repo")
    os.mkdir(root)
    REPO = {"root": root, **build_repo(root)}
    bare = os.path.join(SCRATCH, "no-origin")
    os.mkdir(bare)
    git(bare, "init", "-q", "-b", "main")
    REPO["no_origin"] = bare
    REPO["no_origin_sha"] = commit(bare, "only", a_dot_txt="a\n")
    REPO["plain"] = os.path.join(SCRATCH, "plain")
    os.mkdir(REPO["plain"])


def tearDownModule():
    shutil.rmtree(SCRATCH, True)


def issue(body="", state="OPEN", labels=(), parent=None, comments=()):
    return {"kind": "issue", "state": state, "body": body, "labels": list(labels), "parent": parent,
            "comments": list(comments)}


def pull(body="", head=None, state="OPEN", closing=(), comments=(), labels=()):
    return {"kind": "pr", "state": state, "body": body, "labels": list(labels), "head": head or REPO["H"],
            "closing": list(closing), "comments": list(comments)}


def note(body, number=PR, ident=1, created="2026-11-20T10:00:00Z"):
    """A comment as the issue read lists it."""
    return {"body": body, "createdAt": created, "url": "https://github.com/%s/issues/%d#issuecomment-%d" % (SLUG, number, ident)}


def link(number, ident):
    return "https://github.com/%s/issues/%d#issuecomment-%d" % (SLUG, number, ident)


def record(body, number=PR, created="2026-11-20T10:00:00Z", review=False):
    """What `gh api repos/<slug>/issues/comments/<id>` (or pulls/comments) prints."""
    base = "https://api.github.com/repos/" + SLUG
    data = {"body": body, "created_at": created}
    data["pull_request_url" if review else "issue_url"] = "%s/%s/%d" % (base, "pulls" if review else "issues", number)
    return data


class Result:
    def __init__(self, process, calls, doc, root):
        self.code, self.out, self.err = process.returncode, process.stdout, process.stderr
        self.calls, self.doc, self.root = calls, doc, root
        self.lines = self.out.splitlines()

    def rows(self):
        return [ROW.match(line) for line in self.lines if line[:1] == "C" and ROW.match(line)]

    def row(self, kind=None, index=0):
        """The `index`th claim line of `kind`; a missing one is a failed assertion that shows the whole output."""
        rows = [m for m in self.rows() if kind is None or m.group(2).split("/")[0] == kind]
        if index >= len(rows):
            raise AssertionError("no %s claim line %d in:\n%s%s (exit %d)" % (kind, index, self.out, self.err, self.code))
        return rows[index]

    def line(self, index):
        if not -len(self.lines) <= index < len(self.lines):
            raise AssertionError("no output line %d in:\n%s%s (exit %d)" % (index, self.out, self.err, self.code))
        return self.lines[index]

    def summary(self):
        """The three counts of the summary line, as strings."""
        match = SUMMARY.match(self.line(-1))
        if match is None:
            raise AssertionError("no summary line in:\n%s%s (exit %d)" % (self.out, self.err, self.code))
        return match.groups()

    def json(self):
        try:
            return json.loads(self.out)
        except ValueError:
            raise AssertionError("stdout is not JSON:\n%s%s (exit %d)" % (self.out, self.err, self.code)) from None

    def verdict(self, kind=None, index=0):
        return self.row(kind, index).group(3)

    def detail(self, kind=None, index=0):
        return self.row(kind, index).group(4)


class Case(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="case-", dir=SCRATCH)
        self.addCleanup(shutil.rmtree, self.root, True)
        self.bin = os.path.join(self.root, "bin")
        os.mkdir(self.bin)
        os.symlink(sys.executable, os.path.join(self.bin, "python3"))
        self.log = os.path.join(self.root, "gh.log")
        self.state_path = os.path.join(self.root, "state.json")

    def env(self, **extra):
        env = dict(os.environ, PATH=os.pathsep.join([FAKE_GH, self.bin, os.environ.get("PATH", "")]),
                   FAKE_GH_STATE=self.state_path, FAKE_GH_LOG=self.log, HOME=SCRATCH, GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_CONFIG_NOSYSTEM="1")
        for name in ("FAKE_GH_HANG", "FAKE_GH_PID", "FAKE_GH_BODY_CHANGED"):
            env.pop(name, None)
        env.update(extra)
        return env

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as f:
            return f.read().splitlines()

    def listing(self, body, head, pr):
        """The claims document the copied provenance-claims lists for `body`, with `pr` and `head` set."""
        path = os.path.join(self.root, "body.md")
        with open(path, "w", encoding="utf-8") as f:
            f.write(body)
        done = subprocess.run([sys.executable, "-I", "-B", os.path.join(TREE, ".process", "scripts", "provenance-claims.py"),
                               "--body-file", path], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        document = json.loads(done.stdout)
        document["pr"], document["head"] = pr, head
        return document

    def project(self, value):
        """Replaces the copied project.json (a dict, or raw text) until the test ends."""
        path = os.path.join(TREE, ".process", "project.json")
        with open(path, encoding="utf-8") as f:
            original = f.read()

        def restore():
            with open(path, "w", encoding="utf-8") as f:
                f.write(original)

        self.addCleanup(restore)
        with open(path, "w", encoding="utf-8") as f:
            f.write(value if isinstance(value, str) else json.dumps(value))

    def run_case(self, body, items=None, pr=PR, head="H", state=None, cwd=None, args=None, document=None, env=None,
                 mode="claims", as_json=False, timeout=60, own=True):
        """Runs the wrapper on the claims of `body` (listed with `pr` and `head`; head names a REPO key or is None)
        against the fake gh holding `items`; the PR itself, with `body`, is added when `pr` is set and `own` is true."""
        head = REPO[head] if head in REPO else head
        document = document if document is not None else self.listing(body, head, pr)
        if os.path.exists(self.log):  # each run counts its own calls (a fail_after counts from this run's first)
            os.remove(self.log)
        everything = {}
        if pr is not None and own:
            everything[str(pr)] = pull(body)
        everything.update({str(number): value for number, value in (items or {}).items()})
        data = {"slug": SLUG, "items": everything}
        data.update(state or {})
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        path = os.path.join(self.root, "claims.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(document, f)
        wrapper = os.path.join(TREE, ".process", "scripts", "provenance-check")
        if mode == "pr":
            arguments = [wrapper, "--pr", str(pr)]
        else:
            arguments = [wrapper, "--claims", path]
        arguments += list(args or []) + (["--json"] if as_json else [])
        process = subprocess.run(arguments, cwd=cwd or REPO["root"], env=self.env(**(env or {})), capture_output=True,
                                 text=True, timeout=timeout)
        return Result(process, self.calls(), document, self.root)

    def one(self, body, **kwargs):
        """The result of a body that holds exactly one claim."""
        result = self.run_case(body, **kwargs)
        self.assertEqual(len(result.rows()), 1, result.out + result.err)
        return result

    def expect(self, result, kind, verdict, *words, index=0):
        self.assertEqual(result.verdict(kind, index), verdict, result.out + result.err)
        for word in words:
            self.assertIn(word, result.detail(kind, index), result.out)


class ArgumentTests(Case):
    """Criterion 2, 8: the arguments."""

    def refused(self, args):
        process = subprocess.run([os.path.join(TREE, ".process", "scripts", "provenance-check"), *args], cwd=REPO["root"],
                                 env=self.env(), capture_output=True, text=True)
        self.assertEqual((process.returncode, process.stdout, process.stderr), (1, "", USAGE + "\n"), args)
        self.assertEqual(self.calls(), [])

    def test_no_input_both_inputs_and_bad_flags_are_usage_errors(self):
        for args in ([], ["--json"], ["--pr", "7", "--claims", "x"], ["--pr"], ["--pr", "x"], ["--pr", "0"],
                     ["--pr", "7", "--pr", "7"], ["--claims", "a", "--claims", "a"], ["--bogus"], ["--claims"],
                     ["--pr", "7", "--json", "--json"], ["7"]):
            with self.subTest(args=args):
                self.refused(args)

    def test_a_claims_file_that_is_missing_a_directory_or_not_utf8_is_refused(self):
        bad = os.path.join(self.root, "bad.json")
        with open(bad, "wb") as f:
            f.write(b"\xff\xfe{}")
        for path in (os.path.join(self.root, "missing.json"), self.root, bad):
            with self.subTest(path=path):
                self.refused(["--claims", path])


class ClaimsInputTests(Case):
    """Criterion 2: the claims JSON is refused with exit 1 when it is not provenance-claims' format or its body changed."""

    def refused(self, edit, body="See %s\n", calls=False, **kwargs):
        """Edits the claims document of `body` and runs it: exit 1, one stderr line and, unless `calls`, no gh call."""
        body = body % REPO["p1"]
        document = self.listing(body, REPO["H"], PR)
        edit(document)
        result = self.run_case(body, document=document, **kwargs)
        self.assertEqual(result.code, 1, result.out + result.err)
        self.assertEqual(result.out, "")
        self.assertEqual(len(result.err.strip().splitlines()), 1, result.err)
        if not calls:
            self.assertEqual(result.calls, [])

    def test_a_missing_top_key_or_extra_key_is_refused(self):
        for key in ("pr", "head", "body_sha256", "claims"):
            with self.subTest(key=key):
                self.refused(lambda d, key=key: d.pop(key))
        self.refused(lambda d: d.update(extra=1))

    def test_a_wrong_top_type_is_refused(self):
        self.refused(lambda d: d.update(pr="7"))
        self.refused(lambda d: d.update(pr=True))
        self.refused(lambda d: d.update(head=5))
        self.refused(lambda d: d.update(body_sha256="XYZ"))
        self.refused(lambda d: d.update(claims={}))

    def test_a_claim_with_a_missing_key_a_wrong_type_or_an_unknown_kind_is_refused(self):
        self.refused(lambda d: d["claims"][0].pop("sentence"))
        self.refused(lambda d: d["claims"][0].update(start="0"))
        self.refused(lambda d: d["claims"][0].update(kind="other"))
        self.refused(lambda d: d["claims"][0].update(role=3))
        self.refused(lambda d: d["claims"].__setitem__(0, 5))
        self.refused(lambda d: d["claims"][0].pop("pr"))
        self.refused(lambda d: d["claims"][0].update(pr="x"))

    def test_the_kinds_own_fields_are_checked(self):
        link_body = "See https://github.com/example/repo/pull/9 and %s\n"
        self.refused(lambda d: d["claims"][0].update(target="1"), body=link_body)
        self.refused(lambda d: d["claims"][0].update(comment="1"), body=link_body)
        self.refused(lambda d: d["claims"][0].pop("target"), body=link_body)
        self.refused(lambda d: d["claims"][0].update(attributed=1), body='Owner said "x y" and %s\n')
        self.refused(lambda d: d["claims"][0].update(name=1), body="The ruling is Q-a: Yes and %s\n")
        self.refused(lambda d: d["claims"][0].update(word=None), body="The ruling is Q-a: Yes and %s\n")
        self.refused(lambda d: d["claims"][0].update(extra=1))
        self.refused(lambda d: d["claims"][0].update(target=9), body='Owner said "x y" and %s\n')

    def test_a_role_that_is_not_one_of_its_kinds_is_refused(self):
        self.refused(lambda d: d["claims"][0].update(role="bogus"))
        self.refused(lambda d: d["claims"][0].update(role=None))
        self.refused(lambda d: d["claims"][0].update(role="closing"))
        self.refused(lambda d: d["claims"][0].update(role="bogus"), body="See #9 and %s\n")
        self.refused(lambda d: d["claims"][0].update(role=None), body="See #9 and %s\n")
        self.refused(lambda d: d["claims"][0].update(role="head"), body="See #9 and %s\n")
        self.refused(lambda d: d["claims"][0].update(role="other"), body='Owner said "x y" and %s\n')
        self.refused(lambda d: d["claims"][0].update(role="other"), body="See https://github.com/example/repo/pull/9 %s\n")

    def test_an_included_sha_with_no_pr_is_refused(self):
        self.refused(lambda d: d["claims"][0].update(role="included", pr=None))

    def unlisted(self, **changes):
        """An edit of the first claim that also drops the pr, so the text-equals-body-slice check can't be what refuses."""
        def edit(document):
            document["pr"] = None
            document["claims"][0].update(changes)
        return edit

    def test_a_ref_text_that_is_not_a_number_provenance_claims_lists_is_refused(self):
        for text in ("#abc", "x", "#", "#٥", "#1_0", "#007", "#0", "#-1", "#1 ", "9", "#9\n"):
            with self.subTest(text=text):
                self.refused(self.unlisted(text=text), body="See #9 and %s\n")

    def test_a_sha_text_that_is_not_seven_to_forty_lowercase_hex_digits_is_refused(self):
        for text in ("xyz1234", "ABCDEF1", "abcdef", "a" * 41, "abcdef1\n", " abcdef1", "abc def1", "-abcdef1", "abcdef1-"):
            with self.subTest(text=text):
                self.refused(self.unlisted(text=text))

    def test_a_negative_start_is_refused(self):
        self.refused(self.unlisted(start=-1))

    def test_an_end_smaller_than_the_start_is_refused(self):
        def edit(document):
            document["pr"] = None
            document["claims"][0]["end"] = document["claims"][0]["start"] - 1
        self.refused(edit)
        self.refused(self.unlisted(end=0))

    def test_an_end_equal_to_the_start_is_not_refused(self):
        document = self.listing('Owner said "x y" and %s\n' % REPO["p1"], REPO["H"], None)
        document["claims"][0].update(text="", start=10, end=10)
        result = self.run_case("", document=document, pr=None)
        self.assertEqual(result.code, 0, result.out + result.err)

    def test_a_duplicated_id_is_refused(self):
        self.refused(lambda d: d["claims"][1].update(id=d["claims"][0]["id"]), body="See #9 and %s\n")

    def test_a_deeply_nested_claims_file_is_refused_with_one_line(self):
        path = os.path.join(self.root, "deep.json")
        with open(path, "w") as f:
            f.write("[" * 100000)
        process = subprocess.run([os.path.join(TREE, ".process", "scripts", "provenance-check"), "--claims", path],
                                 cwd=REPO["root"], env=self.env(), capture_output=True, text=True)
        self.assertEqual((process.returncode, process.stdout), (1, ""), process.stderr)
        self.assertEqual(len(process.stderr.strip().splitlines()), 1, process.stderr)
        self.assertEqual(self.calls(), [])

    def test_a_text_that_is_not_its_body_slice_is_refused_when_the_body_is_available(self):
        self.refused(lambda d: d["claims"][0].update(text="deadbee"), calls=True)
        self.refused(lambda d: d["claims"][0].update(end=d["claims"][0]["end"] + 1), calls=True)

    def test_the_text_is_not_checked_when_no_body_is_available(self):
        document = self.listing("See %s\n" % REPO["p1"], REPO["H"], None)
        document["claims"][0].update(start=99, end=106)
        result = self.run_case("See %s\n" % REPO["p1"], document=document, pr=None)
        self.assertEqual(result.code, 0, result.out + result.err)

    def test_a_changed_body_is_refused(self):
        result = self.run_case("See %s\n" % REPO["p1"], state={"changed_body": {str(PR): "edited"}},
                               env={"FAKE_GH_BODY_CHANGED": "1"})
        self.assertEqual((result.code, result.out), (1, ""), result.err)
        self.assertIn("body", result.err)

    def test_a_changed_body_is_refused_even_when_no_claim_is_left(self):
        result = self.run_case("nothing here\n", state={"changed_body": {str(PR): "edited"}},
                               env={"FAKE_GH_BODY_CHANGED": "1"})
        self.assertEqual((result.code, result.out), (1, ""), result.err)

    def test_an_unchanged_body_passes(self):
        result = self.run_case("See %s\n" % REPO["p1"])
        self.assertEqual(result.code, 0, result.out + result.err)

    def test_a_claims_file_that_is_not_json_is_refused(self):
        path = os.path.join(self.root, "x.json")
        with open(path, "w") as f:
            f.write("{")
        process = subprocess.run([os.path.join(TREE, ".process", "scripts", "provenance-check"), "--claims", path],
                                 cwd=REPO["root"], env=self.env(), capture_output=True, text=True)
        self.assertEqual((process.returncode, process.stdout), (1, ""))


class OutputTests(Case):
    """Criteria 5 and 6: the header, the lines, the summary and --json."""

    def test_text_output_is_the_header_the_lines_in_claim_order_and_the_summary(self):
        body = "Head: %s\nBase: %s\nSee %s\n" % (REPO["H"], REPO["B"], REPO["X"])
        result = self.run_case(body)
        self.assertEqual(result.line(0), HEADER)
        self.assertEqual([m.group(1) for m in result.rows()], ["C1", "C2", "C3"])
        self.assertEqual([m.group(2) for m in result.rows()], ["sha/head", "sha/base", "sha/other"])
        self.assertEqual(result.summary(), ("2", "1", "0"), result.out)
        self.assertEqual(len(result.lines), 5)
        self.assertEqual(result.row().group(5), json.dumps(REPO["H"]))
        self.assertEqual(result.err, "")

    def test_a_text_longer_than_eighty_characters_is_cut_to_79_and_an_ellipsis(self):
        words = " ".join("word%02d" % n for n in range(30))
        result = self.run_case('Owner said "%s" here.\n' % words)
        self.assertEqual(result.row().group(5), json.dumps(words[:79] + "…", ensure_ascii=False))
        result = self.run_case('Owner said "%s" here.\n' % ("a" * 80))
        self.assertEqual(result.row().group(5), json.dumps("a" * 80))
        result = self.run_case('Owner said "%s" here.\n' % ("a" * 81))
        self.assertEqual(result.row().group(5), json.dumps("a" * 79 + "…", ensure_ascii=False))

    def test_a_text_holding_a_line_break_stays_on_one_line(self):
        result = self.run_case('Owner said "first line\nsecond line" here.\n')
        self.assertEqual(len(result.lines), 3, result.out)
        self.assertEqual(result.row().group(5), json.dumps("first line\nsecond line"))

    def test_json_prints_the_claims_keys_and_the_new_keys_and_the_header_on_stderr(self):
        body = "Head: %s\nOwner said \"x y\" there.\n" % REPO["H"]
        result = self.run_case(body, as_json=True)
        document = result.json()
        self.assertEqual(list(document), ["pr", "head", "body_sha256", "claims"])
        self.assertEqual(result.err.strip(), HEADER)
        self.assertEqual(result.out, json.dumps(document, ensure_ascii=False, indent=1) + "\n")
        sha, quote = document["claims"]
        self.assertEqual(list(sha), list(result.doc["claims"][0]) + EXTRA_KEYS)
        self.assertEqual(list(quote), list(result.doc["claims"][1]) + EXTRA_KEYS[:-1])
        self.assertEqual((sha["verdict"], sha["others"], sha["reason"], sha["attributed"]), ("VERIFIED", 0, None, None))
        self.assertEqual(sha["location"], "commit " + REPO["H"])
        self.assertEqual((quote["verdict"], quote["location"], quote["comment_created_at"]), ("UNVERIFIABLE", None, None))
        self.assertEqual(quote["reason"], "no GitHub or repository record")

    def test_the_exit_code_is_0_with_only_verified_and_unverifiable_and_2_with_a_failed(self):
        self.assertEqual(self.run_case("Head: %s\n" % REPO["H"]).code, 0)
        self.assertEqual(self.run_case('Owner said "nowhere at all" here.\n').code, 0)
        result = self.run_case("Base: %s\n" % REPO["m1"])
        self.assertEqual(result.code, 2, result.out)
        self.assertEqual(result.summary(), ("0", "1", "0"))

    def test_no_claims_is_exit_0_with_an_empty_summary(self):
        result = self.run_case("nothing here\n")
        self.assertEqual((result.code, result.line(-1)), (0, "0 verified, 0 failed, 0 unverifiable"))


class ShaTests(Case):
    """Criterion 4, sha: existence, ambiguity, and each role."""

    def test_a_sha_that_is_not_in_the_repository_is_failed(self):
        self.expect(self.one("See %s\n" % REPO["missing"]), "sha", "FAILED", "no such commit")

    def test_a_short_sha_that_names_no_object_is_no_such_commit(self):
        self.expect(self.one("See abcdef0\n"), "sha", "FAILED", "no such commit")

    def test_a_short_sha_matching_two_objects_is_ambiguous(self):
        self.expect(self.one("See %s\n" % REPO["ambiguous"]), "sha", "FAILED", "ambiguous")

    def test_a_short_sha_naming_a_blob_and_a_full_tree_sha_are_not_commits(self):
        self.expect(self.one("See %s\n" % REPO["blob7"]), "sha", "FAILED", "not a commit")
        self.expect(self.one("See %s\n" % REPO["tree"]), "sha", "FAILED", "commit")

    def test_a_short_sha_that_names_a_commit_is_verified(self):
        result = self.one("See %s\n" % REPO["p1"][:8])
        self.expect(result, "sha", "VERIFIED", "commit " + REPO["p1"])

    def test_every_role_checks_existence_first(self):
        for body in ("Head: %s\n", "Base: %s\n", "- #8 %s %s\n" % (EM, "%s"), "pnpm fails on main %s\n"):
            with self.subTest(body=body):
                result = self.run_case(body % REPO["missing"], items={8: pull(head=REPO["missing"])})
                self.assertEqual(result.verdict("sha"), "FAILED")
                self.assertIn("no such commit", result.detail("sha"))

    def test_head_is_verified_when_it_equals_the_prs_head_and_a_prefix_is_enough(self):
        self.expect(self.one("Head: %s\n" % REPO["H"]), "sha", "VERIFIED", "commit " + REPO["H"])
        self.expect(self.one("Head: %s\n" % REPO["H"][:9]), "sha", "VERIFIED", "commit " + REPO["H"])

    def test_head_that_is_another_commit_is_failed_and_names_the_head(self):
        self.expect(self.one("Head: %s\n" % REPO["p1"]), "sha", "FAILED", REPO["H"])

    def test_head_of_seven_digits_that_is_a_prefix_is_verified(self):
        self.expect(self.one("Head: %s\n" % REPO["H"][:7]), "sha", "VERIFIED", "commit " + REPO["H"])

    def test_head_with_no_pr_is_unverifiable(self):
        result = self.one("Head: %s\n" % REPO["H"], pr=None)
        self.expect(result, "sha", "UNVERIFIABLE", "no PR in the claims")

    def test_head_uses_the_current_head_of_the_pr_not_the_files(self):
        result = self.run_case("Head: %s\n" % REPO["p1"], items={PR: pull("Head: %s\n" % REPO["p1"], head=REPO["p1"])},
                               head="H")
        self.assertEqual(result.verdict("sha"), "VERIFIED", result.out)

    def test_base_is_verified_when_an_ancestor_of_the_head_and_of_main(self):
        self.expect(self.one("Base: %s\n" % REPO["B"]), "sha", "VERIFIED", "commit " + REPO["B"])

    def test_base_that_is_not_an_ancestor_of_the_head_is_failed(self):
        self.expect(self.one("Base: %s\n" % REPO["m1"]), "sha", "FAILED", "ancestor of the head")

    def test_base_that_is_not_an_ancestor_of_main_is_failed(self):
        self.expect(self.one("Base: %s\n" % REPO["p1"]), "sha", "FAILED", "origin/main")

    def test_base_with_no_head_is_unverifiable(self):
        self.expect(self.one("Base: %s\n" % REPO["B"], pr=None, head=None), "sha", "UNVERIFIABLE", "no head in the claims")

    def test_base_equal_to_the_head_and_to_main_is_verified(self):
        result = self.one("Base: %s\n" % REPO["mm"], pr=None, head="mm")
        self.expect(result, "sha", "VERIFIED")

    def test_included_is_verified_when_it_is_the_listed_prs_head_and_an_ancestor_of_the_head(self):
        result = self.run_case("- #8 %s %s\n" % (EM, REPO["p1"]), items={8: pull(head=REPO["p1"])})
        self.expect(result, "sha", "VERIFIED", "commit " + REPO["p1"])
        short = self.run_case("- #8 %s %s\n" % (EM, REPO["p1"][:9]), items={8: pull(head=REPO["p1"])})
        self.assertEqual(short.verdict("sha"), "VERIFIED")

    def test_included_whose_pr_head_has_moved_is_failed_and_names_the_current_head(self):
        result = self.run_case("- #8 %s %s\n" % (EM, REPO["p1"]), items={8: pull(head=REPO["H"])})
        self.expect(result, "sha", "FAILED", REPO["H"])

    def test_included_that_is_not_an_ancestor_of_the_head_is_failed(self):
        result = self.run_case("- #8 %s %s\n" % (EM, REPO["m1"]), items={8: pull(head=REPO["m1"])})
        self.expect(result, "sha", "FAILED", "ancestor of or equal to the head")

    def test_included_equal_to_the_head_is_verified(self):
        result = self.run_case("- #8 %s %s\n" % (EM, REPO["H"]), items={8: pull(head=REPO["H"])})
        self.assertEqual(result.verdict("sha"), "VERIFIED", result.out)

    def test_included_with_no_head_still_checks_the_moved_head_then_is_unverifiable(self):
        moved = self.run_case("- #8 %s %s\n" % (EM, REPO["p1"]), items={8: pull(head=REPO["H"])}, pr=None, head=None)
        self.expect(moved, "sha", "FAILED", REPO["H"])
        same = self.run_case("- #8 %s %s\n" % (EM, REPO["p1"]), items={8: pull(head=REPO["p1"])}, pr=None, head=None)
        self.expect(same, "sha", "UNVERIFIABLE", "no head in the claims")

    def test_included_naming_a_missing_pr_or_an_issue_is_failed(self):
        self.expect(self.run_case("- #8 %s %s\n" % (EM, REPO["p1"])), "sha", "FAILED", "#8")
        self.expect(self.run_case("- #8 %s %s\n" % (EM, REPO["p1"]), items={8: issue()}), "sha", "FAILED", "#8")

    def test_main_baseline_is_verified_on_main_and_failed_off_it(self):
        self.expect(self.one("pnpm test fails on main %s\n" % REPO["m1"]), "sha", "VERIFIED", REPO["m1"])
        self.expect(self.one("pnpm test fails on main %s\n" % REPO["mm"]), "sha", "VERIFIED")
        self.expect(self.one("pnpm test fails on main %s\n" % REPO["p1"]), "sha", "FAILED", "origin/main")

    def test_main_baseline_needs_no_head(self):
        self.expect(self.one("pnpm test fails on main %s\n" % REPO["m1"], pr=None, head=None), "sha", "VERIFIED")

    def test_other_is_verified_as_an_ancestor_of_the_head(self):
        self.expect(self.one("See %s\n" % REPO["p1"]), "sha", "VERIFIED", REPO["p1"])

    def test_other_is_verified_as_a_merge_commit_in_main(self):
        self.expect(self.one("See %s\n" % REPO["mm"]), "sha", "VERIFIED", REPO["mm"])

    def test_other_that_is_neither_is_failed(self):
        self.expect(self.one("See %s\n" % REPO["m1"]), "sha", "FAILED", "merge commit")
        self.expect(self.one("See %s\n" % REPO["X"]), "sha", "FAILED")

    def test_other_with_no_head_is_a_merge_or_unverifiable(self):
        self.expect(self.one("See %s\n" % REPO["mm"], pr=None, head=None), "sha", "VERIFIED")
        self.expect(self.one("See %s\n" % REPO["p1"], pr=None, head=None), "sha", "UNVERIFIABLE", "no head")

    def test_a_non_merge_commit_in_main_is_not_a_merge_even_when_main_holds_it(self):
        self.expect(self.one("See %s\n" % REPO["s1"], pr=None, head=None), "sha", "UNVERIFIABLE")


class RefTests(Case):
    """Criterion 4, ref: existence and each role."""

    def test_a_ref_that_exists_is_verified_as_an_issue_or_a_pr(self):
        self.expect(self.run_case("See #9\n", items={9: issue()}), "ref", "VERIFIED", "issue #9")
        self.expect(self.run_case("See #9\n", items={9: pull()}), "ref", "VERIFIED", "PR #9")

    def test_a_ref_to_a_missing_issue_is_failed_not_exit_3(self):
        result = self.run_case("See #9\n")
        self.assertEqual(result.code, 2, result.out + result.err)
        self.expect(result, "ref", "FAILED", "#9 doesn't exist")

    def test_included_must_be_a_pr(self):
        body = "- #8 %s %s\n" % (EM, REPO["p1"])
        self.expect(self.run_case(body, items={8: pull(head=REPO["p1"])}), "ref", "VERIFIED", "PR #8")
        self.expect(self.run_case(body, items={8: issue()}), "ref", "FAILED", "issue, not a PR")

    def test_closing_must_be_an_issue(self):
        self.expect(self.run_case("Closes #9\n", items={9: issue()}), "ref", "VERIFIED", "issue #9")
        self.expect(self.run_case("Closes #9\n", items={9: pull()}), "ref", "FAILED", "PR, not an issue")

    def test_baseline_must_be_an_open_issue_with_the_bug_label(self):
        body = "BASELINE %s #9\n" % EM
        self.expect(self.run_case(body, items={9: issue(labels=["bug", "tooling"])}), "ref", "VERIFIED", "issue #9")

    def test_a_closed_baseline_issue_is_failed_and_names_its_state_and_labels(self):
        body = "BASELINE %s #9\n" % EM
        self.expect(self.run_case(body, items={9: issue(state="CLOSED", labels=["bug", "tooling"])}), "ref", "FAILED",
                    "CLOSED", "bug, tooling")

    def test_an_unlabelled_baseline_issue_is_failed_and_names_its_state_and_labels(self):
        body = "BASELINE %s #9\n" % EM
        self.expect(self.run_case(body, items={9: issue(labels=["debt"])}), "ref", "FAILED", "OPEN", "debt")
        self.expect(self.run_case(body, items={9: issue()}), "ref", "FAILED", "OPEN", "none")

    def test_a_baseline_that_is_a_pr_is_failed(self):
        body = "BASELINE %s #9\n" % EM
        self.expect(self.run_case(body, items={9: pull(labels=["bug"])}), "ref", "FAILED", "PR")

    def test_exemption_and_other_refs_only_need_to_exist(self):
        self.expect(self.run_case("An exemption for #9\n", items={9: issue()}), "ref", "VERIFIED")

    def test_the_bug_label_is_the_one_the_project_holds_in_labels_type(self):
        self.project(dict(PROJECT, labels={"type": ["enhancement", "defect", "bug"], "question": "question"}))
        body = "BASELINE %s #9\n" % EM
        self.expect(self.run_case(body, items={9: issue(labels=["bug"])}), "ref", "VERIFIED")

    def test_a_project_without_the_bug_label_or_unreadable_is_exit_1(self):
        document = self.listing("See #9\n", REPO["H"], PR)
        for text in ('{"repository": {"slug": "example/repo", "defaultBranch": "main"}, "labels": {"type": ["debt"], '
                     '"question": "question"}}', "{", '{"labels": {}}',
                     '{"repository": {"slug": "example/repo"}, "labels": {"type": ["bug"], "question": "question"}}',
                     '{"repository": {"slug": "example/repo", "defaultBranch": "main"}, "labels": {"type": ["bug"]}}',
                     '{"repository": {"slug": 5, "defaultBranch": "main"}, "labels": {"type": ["bug"], "question": "q"}}'):
            with self.subTest(text=text):
                self.project(text)
                result = self.run_case("See #9\n", items={9: issue()}, document=document)
                self.assertEqual((result.code, result.out), (1, ""), result.err)
                self.assertEqual(len(result.err.strip().splitlines()), 1)


class UrlTests(Case):
    """Criterion 4, url."""

    def test_a_comment_url_that_resolves_and_belongs_to_its_number_is_verified(self):
        url = link(PR, 555)
        result = self.one("See %s\n" % url, state={"comments": {"issues": {"555": record("hello")}}})
        self.expect(result, "url", "VERIFIED", url)

    def test_a_review_comment_is_read_from_pulls_comments(self):
        url = "https://github.com/%s/pull/%d#discussion_r777" % (SLUG, PR)
        result = self.one("See %s\n" % url, state={"comments": {"pulls": {"777": record("hello", review=True)}}})
        self.expect(result, "url", "VERIFIED")
        self.assertIn("api repos/%s/pulls/comments/777" % SLUG, result.calls)

    def test_a_comment_url_that_404s_is_failed(self):
        result = self.one("See %s\n" % link(PR, 555))
        self.assertEqual(result.code, 2, result.out + result.err)
        self.expect(result, "url", "FAILED", "555 doesn't exist")

    def test_a_comment_of_another_number_is_failed_naming_both(self):
        result = self.one("See %s\n" % link(PR, 555), state={"comments": {"issues": {"555": record("x", number=8)}}})
        self.expect(result, "url", "FAILED", "#8", "#%d" % PR)

    def test_another_link_to_an_issue_or_pr_must_exist(self):
        url = "https://github.com/%s/pull/9" % SLUG
        self.expect(self.run_case("See %s\n" % url, items={9: pull()}), "url", "VERIFIED", "PR #9")
        self.expect(self.run_case("See https://github.com/%s/issues/9\n" % SLUG, items={9: issue()}), "url", "VERIFIED",
                    "issue #9")
        self.expect(self.run_case("See %s\n" % url), "url", "FAILED", "#9 doesn't exist")

    def test_a_link_that_names_no_issue_or_pr_is_unverifiable(self):
        self.expect(self.one("See https://github.com/%s/tree/main\n" % SLUG), "url", "UNVERIFIABLE", "no issue, PR or comment")


class QuoteLocationTests(Case):
    """Criterion 4, quote, step 2: the sources in order, the stop, the matching, the times."""

    QUOTE = "ship the widget first"

    def quote_body(self, text=None, extra=""):
        return 'Product owner said "%s" today.\n%s' % (text or self.QUOTE, extra)

    def found(self, source_items, text=None, **kwargs):
        return self.run_case(self.quote_body(text), items=source_items, **kwargs)

    def test_a_quote_found_nowhere_is_unverifiable(self):
        result = self.one(self.quote_body())
        self.expect(result, "quote", "UNVERIFIABLE", "no GitHub or repository record")
        self.assertEqual(result.code, 0)

    def test_the_quote_does_not_verify_itself_in_the_prs_own_body(self):
        self.expect(self.one(self.quote_body()), "quote", "UNVERIFIABLE")

    def test_two_copies_of_one_quote_in_the_body_do_not_verify_each_other(self):
        body = 'Product owner said "%s" today.\n\nOwner ruling "%s" again.\n' % (self.QUOTE, self.QUOTE)
        result = self.run_case(body)
        self.assertEqual([m.group(3) for m in result.rows()], ["UNVERIFIABLE", "UNVERIFIABLE"], result.out)

    def test_a_copy_outside_every_claim_in_the_body_verifies(self):
        body = 'Product owner said "%s" today.\n\nThe widget: ship the widget first.\n' % self.QUOTE
        result = self.run_case(body)
        self.expect(result, "quote", "VERIFIED", "#%d body" % PR)

    def test_a_pr_comment_is_the_first_source_and_its_location_is_the_comment_url(self):
        pr = pull(self.quote_body(), comments=[note("we agreed: ship the widget first!", ident=3)])
        result = self.run_case(self.quote_body(), items={PR: pr})
        self.expect(result, "quote", "VERIFIED", link(PR, 3))
        self.assertEqual(result.detail("quote").count("(+"), 0)

    def test_the_search_stops_at_the_first_source_and_counts_the_others_in_it(self):
        body = self.quote_body(extra="See #9\n")
        pr = pull(body, comments=[note("ship the widget first", ident=3), note("ship the widget first", ident=4)])
        result = self.run_case(body, items={PR: pr, 9: issue("ship the widget first")})
        self.expect(result, "quote", "VERIFIED", link(PR, 3), "(+1 others)")

    def test_a_closing_issue_and_its_parent_chain_are_searched_after_the_pr(self):
        pr = pull(self.quote_body(), closing=[21])
        items = {PR: pr, 21: issue("child", parent=20), 20: issue("middle", parent=2280),
                 2280: issue("root says ship the widget first")}
        result = self.run_case(self.quote_body(), items=items)
        self.expect(result, "quote", "VERIFIED", "#2280 body")

    def test_the_pr_comes_before_its_closing_issue(self):
        body = self.quote_body(extra="Closes #21\n")
        pr = pull(body, comments=[note("ship the widget first", ident=3)])
        result = self.run_case(body, items={PR: pr, 21: issue("ship the widget first")})
        self.expect(result, "quote", "VERIFIED", link(PR, 3))
        self.assertNotIn("others", result.detail("quote"))

    def test_a_referenced_issue_comes_before_the_repository_files(self):
        body = self.quote_body("ship the docs first", extra="See #30\n")
        result = self.run_case(body, items={30: issue("we ship the docs first")})
        self.expect(result, "quote", "VERIFIED", "#30 body")
        self.assertNotIn("others", result.detail("quote"))

    def test_a_missing_closing_issue_is_skipped_not_fatal(self):
        body = self.quote_body(extra="Closes #21\n")
        result = self.run_case(body, items={PR: pull(body, closing=[22])})
        self.expect(result, "quote", "UNVERIFIABLE")
        self.assertEqual(result.code, 2, result.out)

    def test_the_closing_issues_of_the_pr_itself_are_searched(self):
        body = self.quote_body()
        result = self.run_case(body, items={PR: pull(body, closing=[22]), 22: issue("ship the widget first")})
        self.expect(result, "quote", "VERIFIED", "#22 body")

    def test_the_parent_chain_of_a_closing_ref_claim_is_searched(self):
        body = self.quote_body(extra="Closes #21\n")
        result = self.run_case(body, items={21: issue("child", parent=20), 20: issue("ship the widget first")})
        self.expect(result, "quote", "VERIFIED", "#20 body")

    def test_a_closing_ref_claim_is_a_closing_issue_too(self):
        body = self.quote_body(extra="Closes #21\n")
        result = self.run_case(body, items={21: issue("ship the widget first")})
        self.expect(result, "quote", "VERIFIED", "#21 body")

    def test_a_parent_cycle_is_read_once_and_ends(self):
        pr = pull(self.quote_body(), closing=[21])
        items = {PR: pr, 21: issue("a", parent=20), 20: issue("b", parent=21)}
        result = self.run_case(self.quote_body(), items=items, timeout=30)
        self.expect(result, "quote", "UNVERIFIABLE")
        graphql = [call for call in result.calls if "graphql" in call]
        self.assertEqual(len(graphql), len(set(graphql)), result.calls)
        self.assertEqual(len(graphql), 3)

    def test_every_issue_the_body_references_is_searched_after_the_closing_chain(self):
        body = self.quote_body(extra="See #30 and #31\n")
        result = self.run_case(body, items={30: issue("none"), 31: issue("then ship the widget first", labels=[])})
        self.expect(result, "quote", "VERIFIED", "#31 body")

    def test_a_referenced_comment_is_searched_too(self):
        body = self.quote_body(extra="See #30\n")
        result = self.run_case(body, items={30: issue("none", comments=[note("ship the widget first", number=30, ident=9)])})
        self.expect(result, "quote", "VERIFIED", link(30, 9))

    def test_a_missing_referenced_issue_is_skipped_not_fatal(self):
        body = self.quote_body(extra="See #30 and #31\n")
        result = self.run_case(body, items={31: issue("ship the widget first")})
        self.expect(result, "quote", "VERIFIED", "#31 body")
        self.assertEqual(result.verdict("ref", 0), "FAILED")

    def test_the_closing_source_comes_before_the_referenced_one(self):
        body = self.quote_body(extra="Closes #21 and see #30\n")
        result = self.run_case(body, items={21: issue("ship the widget first"), 30: issue("ship the widget first")})
        self.expect(result, "quote", "VERIFIED", "#21 body")
        self.assertNotIn("others", result.detail("quote"))

    def test_the_prs_own_number_is_not_searched_again_as_a_reference(self):
        body = self.quote_body(extra="See #%d\n" % PR)
        self.expect(self.run_case(body), "quote", "UNVERIFIABLE")

    def test_a_quote_found_only_in_a_process_file_is_verified_with_path_and_line(self):
        result = self.one(self.quote_body("ship the docs first"))
        self.expect(result, "quote", "VERIFIED", ".claude/notes.md:1", "(+1 others)")

    def test_a_quote_in_a_sources_section_gives_its_line(self):
        result = self.one(self.quote_body("split across a line break"))
        self.expect(result, "quote", "VERIFIED", ".process/doc.md:6")

    def test_the_files_searched_are_only_those_of_origin_main_under_the_three_folders(self):
        self.expect(self.one(self.quote_body("a line you will not find")), "quote", "UNVERIFIABLE")
        self.expect(self.one(self.quote_body("plain")), "quote", "VERIFIED", "wiki/page.md:1")
        self.expect(self.one(self.quote_body("main one")), "quote", "UNVERIFIABLE")
        self.expect(self.one(self.quote_body("x")), "quote", "UNVERIFIABLE")

    def test_a_quote_with_no_letter_or_digit_searches_every_text_file(self):
        self.expect(self.one(self.quote_body("* * *")), "quote", "VERIFIED", "wiki/page.md:2")

    def test_a_missing_origin_main_is_exit_3(self):
        result = self.run_case(self.quote_body("ship the docs first"), cwd=REPO["no_origin"], pr=None, head=None)
        self.assertEqual((result.code, result.out), (3, ""), result.err)
        self.assertIn("origin/main", result.err)

    def test_a_git_grep_that_fails_is_exit_3_not_no_match(self):
        result = self.run_case(self.quote_body("ship the docs first"), pr=None, head=None, env={
            "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "grep.threads", "GIT_CONFIG_VALUE_0": "many"})
        self.assertEqual((result.code, result.out), (3, ""), result.err)
        self.assertIn("git grep", result.err)

    def test_the_files_are_found_from_a_subfolder_of_the_repository(self):
        result = self.run_case(self.quote_body("ship the docs first"), pr=None, head=None,
                               cwd=os.path.join(REPO["root"], "wiki"))
        self.expect(result, "quote", "VERIFIED", ".claude/notes.md:1")

    def test_a_binary_file_is_not_searched(self):
        root = os.path.join(self.root, "binary")
        os.mkdir(root)
        git(root, "init", "-q", "-b", "main")
        commit(root, "bin", **{".process__data.bin": "ship the binary first\0\n"})
        git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
        result = self.run_case(self.quote_body("ship the binary first"), cwd=root, pr=None, head=None)
        self.expect(result, "quote", "UNVERIFIABLE")

    def test_times_are_shown_and_never_change_the_verdict(self):
        body = 'The product owner, received by 10:00:00 EST on 2026-11-19: "%s".\n' % self.QUOTE
        pr = pull(body, comments=[note(self.QUOTE, created="2026-11-20T10:00:00Z", ident=3)])
        result = self.run_case(body, items={PR: pr})
        self.expect(result, "quote", "VERIFIED", "(comment 2026-11-20T10:00:00Z; attributed 2026-11-19 10:00:00 EST)")
        document = self.run_case(body, items={PR: pr}, as_json=True).json()
        self.assertEqual(document["claims"][0]["comment_created_at"], "2026-11-20T10:00:00Z")
        self.assertEqual(document["claims"][0]["attributed"], "2026-11-19 10:00:00 EST")
        early = self.run_case(body.replace("2026-11-19", "2026-12-25"), items={PR: pull(body.replace("2026-11-19", "2026-12-25"),
                              comments=[note(self.QUOTE, ident=3)])})
        self.assertEqual(early.verdict("quote"), "VERIFIED")

    def test_a_time_with_no_attribution_reads_none(self):
        pr = pull(self.quote_body(), comments=[note(self.QUOTE, ident=3)])
        self.expect(self.run_case(self.quote_body(), items={PR: pr}), "quote", "VERIFIED", "attributed none)")


class QuoteMatchingTests(Case):
    """Criterion 4, quote, step 3: exactly three normalizations."""

    def verdict_of(self, quote, source):
        body = 'Product owner said "%s" today.\n' % quote
        pr = pull(body, comments=[note(source, ident=3)])
        result = self.run_case(body, items={PR: pr})
        return result.verdict("quote")

    def test_curly_double_quotes_match_straight_ones(self):
        body = 'Product owner said “say "hi" now” today.\n'
        pr = pull(body, comments=[note("they say “hi” now", ident=3)])
        result = self.run_case(body, items={PR: pr})
        self.assertEqual(result.verdict("quote", 0), "VERIFIED", result.out)
        self.assertEqual(result.row("quote", 0).group(5), json.dumps('say "hi" now'))

    def test_curly_single_quotes_match_straight_ones_both_ways(self):
        self.assertEqual(self.verdict_of("say 'hi' now", "say ‘hi’ now"), "VERIFIED")
        self.assertEqual(self.verdict_of("it’s done", "it's done"), "VERIFIED")
        self.assertEqual(self.verdict_of("it's done", "it’s done"), "VERIFIED")

    def test_a_curly_quote_in_the_quote_matches_a_straight_one_in_the_source(self):
        body = 'Product owner said “call it ‘done’ now” today.\n'
        pr = pull(body, comments=[note("call it 'done' now", ident=3)])
        self.assertEqual(self.run_case(body, items={PR: pr}).verdict("quote"), "VERIFIED")

    def test_a_line_break_or_other_whitespace_run_matches_one_space(self):
        self.assertEqual(self.verdict_of("ship the widget", "ship\nthe   widget"), "VERIFIED")
        self.assertEqual(self.verdict_of("ship the\nwidget", "ship the widget"), "VERIFIED")
        self.assertEqual(self.verdict_of("ship the widget", "ship\t\r\n the\u00a0widget"), "VERIFIED")

    def test_emphasis_markers_around_words_are_ignored(self):
        self.assertEqual(self.verdict_of("ship the widget", "ship **the** widget"), "VERIFIED")
        self.assertEqual(self.verdict_of("ship the widget", "_ship_ the *widget*"), "VERIFIED")
        self.assertEqual(self.verdict_of("ship **the** widget", "ship the widget"), "VERIFIED")
        self.assertEqual(self.verdict_of("ship the widget", "__ship the widget__"), "VERIFIED")

    def test_an_underscore_inside_a_word_is_kept(self):
        self.assertEqual(self.verdict_of("use snake_case names", "use snake_case names"), "VERIFIED")
        self.assertEqual(self.verdict_of("use snake_case names", "use snakecase names"), "UNVERIFIABLE")
        self.assertEqual(self.verdict_of("use snakecase names", "use snake_case names"), "UNVERIFIABLE")
        self.assertEqual(self.verdict_of("a*b c", "ab c"), "UNVERIFIABLE")

    def test_a_marker_with_no_word_beside_it_is_kept(self):
        self.assertEqual(self.verdict_of("list * item", "list * item"), "VERIFIED")
        self.assertEqual(self.verdict_of("list * item", "list item"), "UNVERIFIABLE")

    def test_a_quote_differing_by_one_word_is_not_verified(self):
        self.assertEqual(self.verdict_of("ship the widget first", "ship the gadget first"), "UNVERIFIABLE")

    def test_a_quote_differing_only_by_case_is_not_verified(self):
        self.assertEqual(self.verdict_of("ship the widget first", "Ship The Widget First"), "UNVERIFIABLE")

    def test_a_truncated_or_longer_quote_is_not_verified(self):
        self.assertEqual(self.verdict_of("ship the widget first", "ship the widget"), "UNVERIFIABLE")
        self.assertEqual(self.verdict_of("ship the widget", "ship the widget first"), "VERIFIED")

    def test_nothing_else_is_normalized(self):
        self.assertEqual(self.verdict_of("ship the widget", "ship the widget."), "VERIFIED")
        self.assertEqual(self.verdict_of("ship the widget.", "ship the widget"), "UNVERIFIABLE")
        self.assertEqual(self.verdict_of("ship the widget", "ship, the widget"), "UNVERIFIABLE")
        self.assertEqual(self.verdict_of("a—b", "a-b"), "UNVERIFIABLE")
        self.assertEqual(self.verdict_of("caf\u00e9 time", "cafe\u0301 time"), "UNVERIFIABLE")

    def test_a_quote_across_a_line_break_in_a_repository_file_is_found(self):
        body = 'Product owner said "split across\na line break" today.\n'
        self.assertEqual(self.run_case(body).verdict("quote"), "VERIFIED")

    def test_emphasis_beside_punctuation_in_a_repository_file_is_found(self):
        root = os.path.join(self.root, "emph")
        os.mkdir(root)
        git(root, "init", "-q", "-b", "main")
        commit(root, "emph", **{".process__emph.md": "The **owner**: said **yes**\n"})
        git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
        result = self.run_case('Product owner said "owner: said yes" today.\n', cwd=root, pr=None, head=None)
        self.expect(result, "quote", "VERIFIED", ".process/emph.md:1")


class CommentUrlQuoteTests(Case):
    """Criterion 4, quote, step 1: a comment link in the sentence (else the paragraph) is the source."""

    Q = "ship the gadget"

    def body(self, *urls, paragraph=False):
        joined = " ".join(urls)
        if paragraph:
            return 'Product owner said "%s" today.\nSee %s\n' % (self.Q, joined)
        return 'Product owner said "%s" today, see %s.\n' % (self.Q, joined)

    def comments(self, *pairs):
        return {"comments": {"issues": {str(ident): record(text, number=number) for ident, number, text in pairs}}}

    def test_the_quote_in_the_comment_is_verified_with_the_comment_url(self):
        url = link(PR, 555)
        result = self.run_case(self.body(url), state=self.comments((555, PR, "yes: " + self.Q)))
        self.expect(result, "quote", "VERIFIED", url)

    def test_the_comment_resolving_without_the_quote_is_failed(self):
        url = link(PR, 555)
        result = self.run_case(self.body(url), state=self.comments((555, PR, "nothing")))
        self.assertEqual(result.code, 2, result.out)
        self.expect(result, "quote", "FAILED", url, "doesn't hold")

    def test_the_other_sources_are_not_searched_when_the_comment_lacks_the_quote(self):
        url = link(PR, 555)
        pr = pull(self.body(url), comments=[note(self.Q, ident=3)])
        result = self.run_case(self.body(url), items={PR: pr}, state=self.comments((555, PR, "nothing")))
        self.expect(result, "quote", "FAILED")

    def test_a_link_in_the_paragraph_counts_when_the_sentence_has_none(self):
        url = link(PR, 555)
        result = self.run_case(self.body(url, paragraph=True), state=self.comments((555, PR, self.Q)))
        self.expect(result, "quote", "VERIFIED", url)

    def repeated(self, quote_first):
        """A body that writes one comment link twice, in two paragraphs, with the quote beside the first or the second."""
        url = link(PR, 555)
        quoted = 'Product owner said "%s" today, see %s.' % (self.Q, url)
        plain = "Also see %s again." % url
        return url, ("%s\n\n%s\n" % (quoted, plain)) if quote_first else ("%s\n\n%s\n" % (plain, quoted))

    def test_a_comment_link_written_twice_is_still_the_link_of_the_quote_beside_its_first_copy(self):
        url, body = self.repeated(True)
        result = self.run_case(body, state=self.comments((555, PR, "nothing")))
        self.expect(result, "quote", "FAILED", url, "doesn't hold")

    def test_a_comment_link_written_twice_verifies_a_quote_beside_its_first_copy(self):
        url, body = self.repeated(True)
        result = self.run_case(body, state=self.comments((555, PR, self.Q)))
        self.expect(result, "quote", "VERIFIED", url)

    def test_a_comment_link_written_twice_verifies_a_quote_beside_its_second_copy(self):
        url, body = self.repeated(False)
        result = self.run_case(body, state=self.comments((555, PR, self.Q)))
        self.expect(result, "quote", "VERIFIED", url)

    def test_a_comment_link_written_twice_in_one_sentence_is_named_once(self):
        url = link(PR, 555)
        result = self.run_case(self.body(url, url), state=self.comments((555, PR, self.Q)))
        self.assertEqual(result.detail("quote").count(url), 1, result.out)

    def test_a_link_in_another_paragraph_does_not_count(self):
        url = link(PR, 555)
        body = 'Product owner said "%s" today.\n\nSee %s\n' % (self.Q, url)
        result = self.run_case(body, state=self.comments((555, PR, self.Q)))
        self.expect(result, "quote", "UNVERIFIABLE", "no GitHub or repository record")

    def test_a_link_in_another_sentence_of_the_paragraph_is_not_used_when_the_sentence_has_one(self):
        first, second = link(PR, 555), link(PR, 556)
        body = 'Product owner said "%s" today, see %s. Also %s.\n' % (self.Q, first, second)
        result = self.run_case(body, state=self.comments((555, PR, "nothing"), (556, PR, self.Q)))
        self.expect(result, "quote", "FAILED")

    def test_a_comment_url_that_404s_makes_the_quote_unverifiable_and_the_url_failed(self):
        url = link(PR, 555)
        result = self.run_case(self.body(url))
        self.expect(result, "quote", "UNVERIFIABLE", "comment %s doesn't resolve" % url)
        self.expect(result, "url", "FAILED")

    def test_a_404_does_not_hide_a_comment_that_holds_the_quote(self):
        first, second = link(PR, 555), link(PR, 556)
        result = self.run_case(self.body(first, second), state=self.comments((556, PR, self.Q)))
        self.expect(result, "quote", "VERIFIED", second)

    def test_several_links_name_each_comment_that_holds_the_quote(self):
        first, second = link(PR, 555), link(PR, 556)
        result = self.run_case(self.body(first, second), state=self.comments((555, PR, self.Q), (556, PR, self.Q)))
        self.expect(result, "quote", "VERIFIED", first, second)

    def test_a_comment_of_another_number_does_not_hold_the_quote_and_both_are_failed(self):
        url = link(PR, 555)
        result = self.run_case(self.body(url), state=self.comments((555, 8, self.Q)))
        self.expect(result, "quote", "FAILED", "#8")
        self.expect(result, "url", "FAILED", "#8")

    def test_a_404_and_a_failed_match_is_unverifiable(self):
        first, second = link(PR, 555), link(PR, 556)
        result = self.run_case(self.body(first, second), state=self.comments((555, PR, "nothing")))
        self.expect(result, "quote", "UNVERIFIABLE", second)

    def test_the_comment_url_quote_matches_after_normalization(self):
        url = link(PR, 555)
        result = self.run_case(self.body(url), state=self.comments((555, PR, "**ship**\nthe  gadget")))
        self.expect(result, "quote", "VERIFIED")

    def test_the_comment_time_is_shown(self):
        url = link(PR, 555)
        state = {"comments": {"issues": {"555": record(self.Q, created="2026-11-18T01:02:03Z")}}}
        result = self.run_case(self.body(url), state=state)
        self.expect(result, "quote", "VERIFIED", "(comment 2026-11-18T01:02:03Z; attributed none)")

    def test_a_review_comment_link_is_read_from_pulls_comments(self):
        url = "https://github.com/%s/pull/%d#discussion_r777" % (SLUG, PR)
        state = {"comments": {"pulls": {"777": record(self.Q, review=True)}}}
        self.expect(self.run_case(self.body(url), state=state), "quote", "VERIFIED", url)


class RulingTests(Case):
    """Criterion 4, ruling."""

    BODY = "The ruling is Q-a: Yes\n"

    def test_a_ruling_in_a_comment_is_verified(self):
        pr = pull(self.BODY, comments=[note("Q-a: Yes", ident=3)])
        self.expect(self.run_case(self.BODY, items={PR: pr}), "ruling", "VERIFIED", link(PR, 3))

    def test_a_ruling_in_the_body_is_its_own_claim_and_does_not_verify_itself(self):
        self.expect(self.run_case(self.BODY), "ruling", "UNVERIFIABLE", "no GitHub or repository record")

    def test_a_longer_word_does_not_verify_a_shorter_one(self):
        pr = pull(self.BODY, comments=[note("Q-a: Yesterday", ident=3)])
        self.expect(self.run_case(self.BODY, items={PR: pr}), "ruling", "UNVERIFIABLE")

    def test_a_longer_name_or_a_joined_prefix_does_not_verify(self):
        for text in ("Q-a-b: Yes", "XQ-a: Yes", "Q-a: Yes1", "-Q-a: Yes", "a_Q-a: Yes", "1Q-a: Yes", "Q-a: Yes_x"):
            with self.subTest(text=text):
                pr = pull(self.BODY, comments=[note(text, ident=3)])
                self.expect(self.run_case(self.BODY, items={PR: pr}), "ruling", "UNVERIFIABLE")

    def test_a_hyphen_joined_letter_continues_the_word_so_a_longer_word_does_not_verify_a_shorter_one(self):
        for text in ("Q-a: Yes-no", "Q-a: Yes-No-x", "Q-a: Yes-n"):
            with self.subTest(text=text):
                pr = pull(self.BODY, comments=[note(text, ident=3)])
                self.expect(self.run_case(self.BODY, items={PR: pr}), "ruling", "UNVERIFIABLE")

    def test_a_hyphen_not_followed_by_an_ascii_letter_ends_the_word(self):
        for text in ("Q-a: Yes-", "Q-a: Yes.", "Q-a: Yes-1", "Q-a: Yes--no", "Q-a: Yes-é", "Q-a: Yes - no"):
            with self.subTest(text=text):
                pr = pull(self.BODY, comments=[note(text, ident=3)])
                self.expect(self.run_case(self.BODY, items={PR: pr}), "ruling", "VERIFIED")

    def test_a_ruling_with_a_marker_or_whitespace_difference_is_found(self):
        for text in ("**Q-a**: Yes", "Q-a:\n  Yes", "(Q-a: Yes)", "Q-a: Yes."):
            with self.subTest(text=text):
                pr = pull(self.BODY, comments=[note(text, ident=3)])
                self.expect(self.run_case(self.BODY, items={PR: pr}), "ruling", "VERIFIED")

    def test_a_ruling_in_a_repository_file_is_verified_with_path_and_line(self):
        body = "The ruling is Q-doc: Yes\n"
        self.expect(self.run_case(body), "ruling", "VERIFIED", ".process/doc.md:8")

    def test_the_case_of_the_word_matters(self):
        pr = pull(self.BODY, comments=[note("Q-a: yes", ident=3)])
        self.expect(self.run_case(self.BODY, items={PR: pr}), "ruling", "UNVERIFIABLE")

    def test_a_match_in_a_question_issue_is_listed_first(self):
        body = self.BODY + "See #30 and #31\n"
        items = {30: issue("Q-a: Yes"), 31: issue("Q-a: Yes", labels=["question"])}
        result = self.run_case(body, items=items)
        self.expect(result, "ruling", "VERIFIED", "#31 body", "(+1 others)")

    def test_without_a_question_issue_the_first_match_is_listed_first(self):
        body = self.BODY + "See #30 and #31\n"
        result = self.run_case(body, items={30: issue("Q-a: Yes"), 31: issue("Q-a: Yes")})
        self.expect(result, "ruling", "VERIFIED", "#30 body", "(+1 others)")

    def test_the_question_label_is_read_from_the_project(self):
        self.project(dict(PROJECT, labels={"type": ["bug"], "question": "ask"}))
        body = self.BODY + "See #30 and #31\n"
        result = self.run_case(body, items={30: issue("Q-a: Yes"), 31: issue("Q-a: Yes", labels=["ask"])})
        self.expect(result, "ruling", "VERIFIED", "#31 body")

    def test_a_ruling_link_in_the_sentence_names_the_comment_to_read(self):
        url = link(PR, 555)
        body = "The ruling is Q-a: Yes, see %s.\n" % url
        state = {"comments": {"issues": {"555": record("Q-a: Yes")}}}
        self.expect(self.run_case(body, state=state), "ruling", "VERIFIED", url)


class GhUseTests(Case):
    """Criterion 7: the gh call path, the cache, the pages and the bound."""

    def test_every_issue_pr_and_comment_is_fetched_once_and_the_calls_stay_in_the_bound(self):
        url = link(PR, 555)
        body = ("Closes #21\nSee #21 and #30\n\nProduct owner said \"never found anywhere\" today.\n\n"
                "Owner said \"also never found\" in %s.\n\nSee %s\n" % (url, url))
        items = {21: issue("a", parent=20), 20: issue("b", parent=2280), 2280: issue("c"), 30: issue("d")}
        state = {"comments": {"issues": {"555": record("nothing")}}}
        result = self.run_case(body, items=items, state=state)
        claims = len(result.doc["claims"])
        graphql = sorted(call.split(" -F number=")[1].split()[0] for call in result.calls if "graphql" in call)
        self.assertEqual(graphql, sorted(["7", "21", "20", "2280", "30"]), result.calls)
        comments = [call for call in result.calls if call.startswith("api repos/")]
        self.assertEqual(comments, ["api repos/%s/issues/comments/555" % SLUG])
        self.assertEqual(len(result.calls), 6)
        bound = claims + 5 + 1
        self.assertLessEqual(len(result.calls), bound)
        self.assertEqual(len(result.calls), len(set(result.calls)))

    def test_the_documented_bound_is_claims_plus_distinct_issues_plus_distinct_comment_urls(self):
        with open(os.path.join(SCRIPTS, "provenance-check.py"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn("C claims, plus I distinct issues and PRs, plus L distinct comment URLs", text)

    def test_the_calls_are_the_gh_the_slug_of_the_project_and_slurp(self):
        result = self.run_case("See #9\n", items={9: issue()})
        self.assertEqual(len(result.calls), 2, result.calls)
        for call in result.calls:
            self.assertIn("api graphql --paginate --slurp -f owner=example -f name=repo", call)

    def test_a_paginated_comment_listing_is_read_with_every_page(self):
        body = 'Product owner said "found on the third page" today.\n'
        comments = [note("page %d" % n, ident=n) for n in range(1, 5)] + [note("found on the third page", ident=5)]
        result = self.run_case(body, items={PR: pull(body, comments=comments)}, state={"page_size": 2})
        self.expect(result, "quote", "VERIFIED", link(PR, 5))

    def test_zero_claims_under_pr_makes_one_gh_call(self):
        body = "nothing to check\n"
        result = self.run_case(body, mode="pr", items={PR: pull(body)})
        self.assertEqual((result.code, len(result.calls)), (0, 1), result.err)
        self.assertTrue(result.calls[0].startswith("pr view"))

    def test_pr_runs_provenance_claims_and_reads_the_pr_once_more(self):
        body = "Head: %s\n" % REPO["H"]
        result = self.run_case(body, mode="pr", items={PR: pull(body)})
        self.assertEqual(result.code, 0, result.out + result.err)
        self.assertEqual(result.verdict("sha"), "VERIFIED")
        self.assertEqual(len(result.calls), 2, result.calls)
        self.assertTrue(result.calls[0].startswith("pr view %d " % PR))
        self.assertLessEqual(len(result.calls), 1 + 1 + 0)  # claims + distinct issues and PRs + distinct comment URLs

    def test_pr_with_a_body_that_changed_between_the_two_reads_is_refused(self):
        body = "Head: %s\n" % REPO["H"]
        state = {"changed_body": {str(PR): "other"}}
        # the claims listing sees the original; the second read sees the change
        result = self.run_case(body, mode="pr", items={PR: pull(body)}, state=state, env={"FAKE_GH_BODY_CHANGED": "1"})
        self.assertEqual(result.code, 1, result.out + result.err)

    def test_a_gh_failure_is_exit_3_with_one_line(self):
        result = self.run_case("See #9\n", items={9: issue()}, state={"fail_after": 0, "fail": {"stderr": "gh: HTTP 500"}})
        self.assertEqual((result.code, result.out), (3, ""), result.err)
        self.assertEqual(len(result.err.strip().splitlines()), 1, result.err)

    def test_a_wrong_shaped_answer_is_exit_3(self):
        for raw in ("not json", '{"data": 1}', '[{"data": {"repository": {"issueOrPullRequest": {"state": 1}}}}]', "[]"):
            with self.subTest(raw=raw):
                result = self.run_case("See #9\n", items={9: issue()}, state={"raw": raw})
                self.assertEqual((result.code, result.out), (3, ""), result.err)

    def test_a_comment_call_that_fails_other_than_not_found_is_exit_3(self):
        result = self.run_case("See %s\n" % link(PR, 555), state={"fail_after": 1, "fail": {"stderr": "gh: boom"}})
        self.assertEqual((result.code, result.out), (3, ""), result.err)

    def test_a_missing_issue_is_failed_but_any_other_gh_failure_is_exit_3(self):
        self.assertEqual(self.run_case("See #9\n").code, 2)
        result = self.run_case("See #9\n", items={9: issue()}, state={"fail_after": 1, "fail": {"stderr": "gh: boom"}})
        self.assertEqual(result.code, 3)

    def test_a_rate_limit_is_exit_75(self):
        for fail in ({"code": 75, "stderr": "gh-gate: wait until 12:00"},
                     {"code": 1, "stderr": "gh: API rate limit exceeded for user ID 1."},
                     {"code": 1, "stderr": "gh: You have exceeded a secondary rate limit."}):
            with self.subTest(fail=fail):
                result = self.run_case("See #9\n", items={9: issue()}, state={"fail_after": 0, "fail": fail})
                self.assertEqual((result.code, result.out), (75, ""), result.err)
                self.assertEqual(len(result.err.strip().splitlines()), 1, result.err)

    def test_a_rate_limit_on_a_comment_call_and_on_a_later_call_is_exit_75(self):
        url = link(PR, 555)
        result = self.run_case("See %s\n" % url, state={"fail_after": 1, "fail": {"code": 75, "stderr": "wait"}})
        self.assertEqual(result.code, 75, result.err)
        result = self.run_case("See #9 and #10\n", items={9: issue(), 10: issue()},
                               state={"fail_after": 2, "fail": {"code": 75, "stderr": "wait"}})
        self.assertEqual(result.code, 75, result.err)

    def test_a_rate_limit_in_provenance_claims_call_is_exit_75(self):
        body = "Head: %s\n" % REPO["H"]
        result = self.run_case(body, mode="pr", items={PR: pull(body)}, state={"fail_after": 0, "fail": {"code": 75}})
        self.assertEqual((result.code, result.out), (75, ""), result.err)

    def test_a_failing_provenance_claims_is_exit_3(self):
        body = "Head: %s\n" % REPO["H"]
        result = self.run_case(body, mode="pr", own=False)
        self.assertEqual((result.code, result.out), (3, ""), result.err)


class RepositoryTests(Case):
    """Criteria 2 and 8: the repository the checks run in."""

    def test_a_head_that_is_not_in_the_repository_is_exit_3_a_stale_clone(self):
        result = self.run_case("Head: %s\n" % REPO["H"], head="missing", pr=None)
        self.assertEqual((result.code, result.out), (3, ""), result.err)
        self.assertIn("a stale clone; fetch it", result.err)

    def test_the_prs_head_that_is_not_in_the_repository_is_exit_3(self):
        body = "Head: %s\n" % REPO["H"]
        result = self.run_case(body, items={PR: pull(body, head=REPO["missing"])})
        self.assertEqual((result.code, result.out), (3, ""), result.err)
        self.assertIn("a stale clone; fetch it", result.err)

    def test_a_folder_that_is_not_a_repository_is_exit_3(self):
        result = self.run_case("See %s\n" % REPO["p1"], cwd=REPO["plain"], pr=None, head=None)
        self.assertEqual((result.code, result.out), (3, ""), result.err)

    def test_a_missing_origin_main_is_exit_3_for_a_claim_that_needs_it(self):
        body = "pnpm fails on main %s\n" % REPO["no_origin_sha"]
        result = self.run_case(body, cwd=REPO["no_origin"], pr=None, head=None)
        self.assertEqual((result.code, result.out), (3, ""), result.err)
        self.assertIn("origin/main", result.err)

    def test_the_default_branch_is_read_from_the_project(self):
        self.project(dict(PROJECT, repository=dict(PROJECT["repository"], defaultBranch="trunk")))
        git(REPO["root"], "update-ref", "refs/remotes/origin/trunk", REPO["B"])
        self.addCleanup(git, REPO["root"], "update-ref", "-d", "refs/remotes/origin/trunk")
        self.expect(self.one("pnpm fails on main %s\n" % REPO["B"]), "sha", "VERIFIED")
        self.expect(self.one("pnpm fails on main %s\n" % REPO["m1"]), "sha", "FAILED", "origin/trunk")


class SignalTests(Case):
    """Criterion 8: 130 and no traceback."""

    def interrupted(self, signal_number):
        body = "See #9\n"
        document = self.listing(body, REPO["H"], PR)
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump({"slug": SLUG, "items": {"9": issue(), str(PR): pull(body)}}, f)
        path = os.path.join(self.root, "claims.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(document, f)
        pid_file = os.path.join(self.root, "gh.pid")
        process = subprocess.Popen([os.path.join(TREE, ".process", "scripts", "provenance-check"), "--claims", path],
                                   cwd=REPO["root"], env=self.env(FAKE_GH_HANG="1", FAKE_GH_PID=pid_file),
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.time() + 20
        while not os.path.exists(pid_file) and time.time() < deadline:
            time.sleep(0.05)
        self.assertTrue(os.path.exists(pid_file), "gh was never called")
        time.sleep(0.2)
        process.send_signal(signal_number)
        try:
            out, err = process.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            self.fail("the run did not end")
        with open(pid_file) as f:
            child = int(f.read())
        time.sleep(0.3)
        try:
            os.kill(child, 0)
            alive = True
        except ProcessLookupError:
            alive = False
        if alive:
            os.kill(child, signal.SIGKILL)
        self.assertEqual((process.returncode, out), (130, ""), err)
        self.assertNotIn("Traceback", err)
        self.assertFalse(alive, "the running gh call was left running")

    def test_sigint_mid_run_is_exit_130_with_no_traceback_and_kills_gh(self):
        self.interrupted(signal.SIGINT)

    def test_sigterm_mid_run_is_exit_130_too(self):
        self.interrupted(signal.SIGTERM)


class DocstringTests(unittest.TestCase):
    """Criterion 1: the module docstring is the definition; it lists what the code does."""

    def docstring(self):
        with open(os.path.join(SCRIPTS, "provenance-check.py"), encoding="utf-8") as f:
            text = f.read()
        return text.split('"""')[1]

    def test_it_names_every_exit_code_verdict_and_the_header(self):
        text = self.docstring()
        for code in ("0 ", "1 ", "2 ", "3 ", "75 ", "130 "):
            self.assertRegex(text, r"(?m)^  %s" % re.escape(code))
        for word in ("VERIFIED", "FAILED", "UNVERIFIABLE", HEADER, "--json", "origin/<defaultBranch>"):
            self.assertIn(word, text)

    def test_it_lists_exactly_three_normalizations(self):
        text = self.docstring()
        self.assertIn("exactly these three normalizations", text)
        self.assertIn("no case folding", text)

    def test_the_wrapper_is_the_five_line_form_of_provenance_claims(self):
        with open(os.path.join(SCRIPTS, "provenance-check"), encoding="utf-8") as f:
            lines = f.read().splitlines()
        self.assertEqual(lines[0], "#!/usr/bin/env bash")
        self.assertEqual(lines[-1], 'exec python3 -I -B "$(dirname "$0")/provenance-check.py" "$@"')
        self.assertTrue(os.access(os.path.join(SCRIPTS, "provenance-check"), os.X_OK))


if __name__ == "__main__":
    unittest.main(verbosity=2)
