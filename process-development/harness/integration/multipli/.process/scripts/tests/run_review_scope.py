"""Tests for ../review-scope. Each test copies review-scope, review-scope.py and set_status.py into a scratch
.process/scripts/ beside its own .process/project.json (and the hook library set_status loads), builds temporary git
repositories (a bare origin, the author's clone that makes the pull request, and the clone the script runs in), and
runs the script with the fake gh (fake-gh-review-scope/) first on PATH, so no test reaches GitHub or any host. The
python3 the wrapper runs is this runner's own interpreter. The data is synthetic: PR #7 in example-org/example-repo.
Each TestCase class covers one criterion of #2354, named in its docstring.

Usage: python3 -I -B run_review_scope.py
"""
import ast
import collections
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
REPO_ROOT = os.path.dirname(os.path.dirname(SCRIPTS))
FAKE_GH = os.path.join(HERE, "fake-gh-review-scope")
REAL_PROJECT = os.path.join(REPO_ROOT, ".process", "project.json")
SLUG = "example-org/example-repo"
PR = "7"
HEADER = "candidates; the reviewer decides what to run"
DOCS_ONLY = "docs-only: review the text; run only these checks"
OFF = "review-scope: project.json has no review.scopes; the capability is off."
LIMIT_TEXTS = ("API rate limit exceeded", "secondary rate limit")
Result = collections.namedtuple("Result", "code out err calls tmp")


def check(name, command=None, note="n"):
    return {"id": name, "command": command or ["echo", name], "note": note}


SCOPES = [
    {"id": "web", "paths": ["web/**"], "checks": [check("web-a"), check("web-b")]},
    {"id": "ddl", "paths": ["ddl/**", "web/schema/*.sql"], "checks": [check("ddl-a")]},
    {"id": "tool", "paths": [".claude/scripts/**"], "checks": [check("tool-a")]},
    {"id": "docs", "paths": ["**/*.md"], "docsOnly": True, "checks": [check("docs-a")]},
]
PROJECT = {"repository": {"slug": SLUG, "defaultBranch": "main"}, "review": {"scopes": SCOPES}}
DOCS_GLOBS = [
    "wiki/**", "*.md",
    ".coaching/**/*.md", ".githooks/**/*.md", ".github/**/*.md", "api/**/*.md", "app/**/*.md",
    "context/**/*.md", "shared/**/*.md", "web/**/*.md", "web.pinned/**/*.md",
    ".claude/*.md", ".claude/agents/**/*.md", ".claude/rules/**/*.md", ".claude/skills/**/*.md",
    ".process/*.md", ".process/adapters/**/*.md", ".process/definitions/**/*.md",
    ".process/evidence/**/*.md", ".process/project/**/*.md", ".process/roles/**/*.md",
    ".process/templates/**/*.md", ".process/workflows/**/*.md",
]
MINIMAL = {"repository": {"slug": SLUG, "defaultBranch": "main"}}


def git(cwd, *args):
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env).stdout.strip()


class Fixture:
    """origin.git (bare), author (makes the PR) and work (the clone the script runs in, left at the base commit)."""

    def __init__(self, root, default="main"):
        self.default = default
        self.origin, self.author, self.work = (os.path.join(root, name) for name in ("origin.git", "author", "work"))
        git(root, "init", "--bare", "-q", "-b", default, self.origin)
        git(self.origin, "config", "uploadpack.allowAnySHA1InWant", "true")
        os.mkdir(self.author)
        git(self.author, "init", "-q", "-b", default)
        for key, value in (("user.name", "t"), ("user.email", "t@example.org"), ("commit.gpgsign", "false")):
            git(self.author, "config", key, value)
        git(self.author, "remote", "add", "origin", self.origin)
        self.commit({"README.txt": "base"})
        git(self.author, "push", "-q", "origin", default)
        git(root, "clone", "-q", self.origin, self.work)

    def commit(self, files, message="c"):
        for name, text in files.items():
            path = os.path.join(self.author, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        git(self.author, "add", "-A")
        git(self.author, "commit", "-q", "-m", message)
        return git(self.author, "rev-parse", "HEAD")

    def pull_request(self, *commits):
        """Branch `pr` from the default branch with one commit per dict of files, pushed; the SHA of each commit."""
        git(self.author, "checkout", "-q", "-b", "pr")
        shas = [self.commit(files) for files in commits]
        git(self.author, "push", "-q", "origin", "pr")
        return shas

    def advance_default(self, files):
        """The default branch gains `files`; the PR branch is left as it was."""
        git(self.author, "checkout", "-q", self.default)
        self.commit(files, "main only")
        git(self.author, "push", "-q", "origin", self.default)
        git(self.author, "checkout", "-q", "pr")

    def merge_default(self, files):
        """The default branch gains `files` and the PR branch merges it, as a PR does by updating from main."""
        self.advance_default(files)
        git(self.author, "merge", "-q", "--no-edit", self.default)
        git(self.author, "push", "-q", "origin", "pr")
        return git(self.author, "rev-parse", "HEAD")

    @property
    def head(self):
        """The PR branch's head; forty zeros before there is a PR."""
        try:
            return git(self.author, "rev-parse", "pr")
        except subprocess.CalledProcessError:
            return "0" * 40


class ScopeCase(unittest.TestCase):
    """A scratch project and repositories per test, and run() for the wrapper."""

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory(prefix="review-scope-")
        self.addCleanup(self._dir.cleanup)
        self.root = os.path.realpath(self._dir.name)
        self.scripts = os.path.join(self.root, "proj", ".process", "scripts")
        os.makedirs(self.scripts)
        for name in ("review-scope", "review-scope.py", "set_status.py", "criteria.py", "train_project.py", "gh_process.py"):
            shutil.copy2(os.path.join(SCRIPTS, name), self.scripts)
        shutil.copytree(os.path.join(REPO_ROOT, ".claude", "hooks", "lib"),
                        os.path.join(self.root, "proj", ".claude", "hooks", "lib"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        self.bin = os.path.join(self.root, "bin")
        os.mkdir(self.bin)
        os.symlink(sys.executable, os.path.join(self.bin, "python3"))
        self.tmp = os.path.join(self.root, "tmp")
        os.mkdir(self.tmp)
        self.log = os.path.join(self.root, "calls.jsonl")
        self.fx = None

    def repository(self, default="main"):
        self.fx = Fixture(self.root, default)
        return self.fx

    def write_project(self, project):
        with open(os.path.join(self.root, "proj", ".process", "project.json"), "w", encoding="utf-8") as f:
            f.write(project if isinstance(project, str) else json.dumps(project))

    def env(self, mode="ok", head=None, extra=None):
        head = head or (self.fx.head if self.fx else "0" * 40)
        env = dict(os.environ, PATH=os.pathsep.join([FAKE_GH, self.bin, os.environ.get("PATH", "")]),
                   TMPDIR=self.tmp, FAKE_GH_LOG=self.log, FAKE_GH_MODE=mode, FAKE_GH_HEAD=head,
                   GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        env.update(extra or {})
        return env

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as f:
            lines = [json.loads(line) for line in f if line.strip()]
        os.remove(self.log)
        return lines

    def run_script(self, args, project=PROJECT, mode="ok", head=None, cwd=None, extra=None, wrapper=None):
        if project is not None:
            self.write_project(project)
        wrapper = wrapper or os.path.join(self.scripts, "review-scope")
        cwd = cwd or (self.fx.work if self.fx else self.root)
        done = subprocess.run([wrapper, *args], cwd=cwd, capture_output=True, text=True,
                              env=self.env(mode, head, extra), timeout=60)
        return Result(done.returncode, done.stdout, done.stderr, self.calls(), self.tmp)

    def scoped(self, *commits, args=(), project=PROJECT, **keywords):
        """A PR of `commits` (dicts of files) run through review-scope; the Result."""
        self.repository()
        self.fx.pull_request(*commits)
        return self.run_script([PR, *args], project=project, **keywords)

    def detail(self, since="base"):
        path = os.path.join(self.tmp, "process", "review-scope", "%s-%s" % (PR, since), "scope.json")
        self.assertTrue(os.path.exists(path), "no detail file at " + path)
        with open(path, encoding="utf-8") as f:
            return json.load(f)


def real_review():
    """The review key of this repository's project.json; its absence is a failed assertion."""
    with open(REAL_PROJECT, encoding="utf-8") as f:
        project = json.load(f)
    if "review" not in project:
        raise AssertionError("the real project.json has no review key")
    return project["review"]


def lines(result):
    return result.out.splitlines()


def scope_lines(result):
    return [line for line in lines(result) if " paths -> " in line]


class OwnPaths(ScopeCase):
    """Criterion 1: the PR's own paths, by the merge base, and with --since only those also changed since."""

    def test_merge_from_default_branch_is_never_counted(self):
        self.repository()
        self.fx.pull_request({"web/a.ts": "1"})
        self.fx.merge_default({"ddl/main-only.sql": "x"})
        result = self.run_script([PR])
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(self.detail()["scopes"][0]["paths"], ["web/a.ts"])
        self.assertEqual(len(self.detail()["scopes"]), 1)
        self.assertIn("rule: merge-base ", result.out)

    def test_default_branch_ahead_of_the_pr_is_never_counted(self):
        self.repository()
        self.fx.pull_request({"web/a.ts": "1"})
        self.fx.advance_default({"ddl/main-only.sql": "x"})
        result = self.run_script([PR])
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual([scope["paths"] for scope in self.detail()["scopes"]], [["web/a.ts"]])

    def test_since_keeps_the_paths_changed_in_both_lists(self):
        self.repository()
        first, _ = self.fx.pull_request({"web/old.ts": "1", "web/both.ts": "1"}, {"web/both.ts": "2", "web/new.ts": "1"})
        result = self.run_script([PR, "--since", first])
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(sorted(self.detail_since(first)["scopes"][0]["paths"]), ["web/both.ts", "web/new.ts"])
        self.assertIn("rule: since %s..%s within merge-base" % (first[:12], self.fx.head[:12]), result.out)

    def test_since_does_not_bring_back_main_merged_paths(self):
        self.repository()
        first, = self.fx.pull_request({"web/a.ts": "1"})
        head = self.fx.merge_default({"ddl/main-only.sql": "x"})
        result = self.run_script([PR, "--since", first], head=head)
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(self.detail_since(first)["unmapped"], [])
        self.assertEqual(self.detail_since(first)["scopes"], [])

    def test_since_that_is_not_a_commit_is_refused(self):
        self.repository()
        self.fx.pull_request({"web/a.ts": "1"})
        result = self.run_script([PR, "--since", "deadbeefdeadbeef"])
        self.assertEqual(result.code, 1)
        self.assertIn("--since", result.out + result.err)

    def detail_since(self, since):
        return self.detail(since)


class Mapping(ScopeCase):
    """Criterion 2: the mapping is data; a path matches every scope it fits; unmapped is listed."""

    def test_a_path_can_match_several_scopes(self):
        result = self.scoped({"web/schema/a.sql": "1"})
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual([line.split(" ")[0] for line in scope_lines(result)], ["web", "ddl"])

    def test_unmapped_path_is_listed_and_exits_2(self):
        result = self.scoped({"web/a.ts": "1", "stray/file.txt": "1", "stray/other.txt": "1"})
        self.assertEqual(result.code, 2)
        self.assertIn("unmapped: 2", lines(result))
        self.assertEqual(self.detail()["unmapped"], ["stray/file.txt", "stray/other.txt"])

    def test_glob_star_stays_in_a_segment_and_double_star_crosses(self):
        result = self.scoped({"web/schema/deep/a.sql": "1", "web/schema/a.sql": "1", "web/schema/a.txt": "1"})
        self.assertEqual(result.code, 0, result.err)
        by_id = {scope["id"]: scope["paths"] for scope in self.detail()["scopes"]}
        self.assertEqual(sorted(by_id["web"]), ["web/schema/a.sql", "web/schema/a.txt", "web/schema/deep/a.sql"])
        self.assertEqual(by_id["ddl"], ["web/schema/a.sql"])


class DocsOnly(ScopeCase):
    """Criterion 3: the docs-only first line, only when every path matches only docsOnly scopes."""

    def test_docs_only_line_comes_first(self):
        result = self.scoped({"README.md": "1", "notes/a.md": "1"})
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(lines(result)[:1], [DOCS_ONLY])
        self.assertEqual(scope_lines(result), ["docs 2 paths -> docs-a"])

    def test_one_other_path_is_not_docs_only(self):
        result = self.scoped({"README.md": "1", "web/a.ts": "1"})
        self.assertNotIn(DOCS_ONLY, lines(result))

    def test_a_docs_path_and_an_unmapped_path_is_not_docs_only(self):
        result = self.scoped({"README.md": "1", "stray/file.txt": "1"})
        self.assertEqual(result.code, 2)
        self.assertNotIn(DOCS_ONLY, lines(result))
        self.assertIn("unmapped: 1", lines(result))
        self.assertFalse(self.detail()["docsOnly"])

    def test_a_tooling_markdown_file_is_not_docs_only(self):
        result = self.scoped({".claude/scripts/README.md": "1"})
        self.assertNotIn(DOCS_ONLY, lines(result))

    def test_a_path_in_a_docs_scope_and_another_scope_is_not_docs_only(self):
        result = self.scoped({"web/notes.md": "1"})
        self.assertEqual([line.split(" ")[0] for line in scope_lines(result)], ["web", "docs"])
        self.assertNotIn(DOCS_ONLY, lines(result))

    def test_no_paths_is_not_docs_only_and_exits_0(self):
        self.repository()
        head, = self.fx.pull_request({"README.md": "1"})
        result = self.run_script([PR, "--since", head])
        self.assertEqual(result.code, 0, result.err)
        self.assertNotIn(DOCS_ONLY, lines(result))
        self.assertIn("unmapped: 0", lines(result))
        self.assertRegex(lines(result)[-1], r"^0 paths, 0 scopes hit, 0 unmapped; details ")


class NeverRuns(ScopeCase):
    """Criterion 4: candidates only; no check runs; a broad suite is listed only when a scope names it."""

    def test_header_says_the_reviewer_decides(self):
        result = self.scoped({"web/a.ts": "1"})
        self.assertEqual(lines(result)[:1], ["review-scope #%s %s: %s" % (PR, self.fx.head[:12], HEADER)])

    def test_no_check_command_runs(self):
        marker = os.path.join(self.root, "ran")
        scopes = [{"id": "web", "paths": ["web/**"], "checks": [check("touch", ["touch", marker])]}]
        result = self.scoped({"web/a.ts": "1"}, project={**PROJECT, "review": {"scopes": scopes}})
        self.assertEqual(result.code, 0, result.err)
        self.assertFalse(os.path.exists(marker))
        self.assertNotIn("unnecessary", result.out.lower())
        self.assertNotIn("skip", result.out.lower())

    def test_a_broad_suite_is_listed_when_a_scope_names_it(self):
        broad = ["bash", ".claude/scripts/run-checks.sh", "--gate"]
        scopes = [{"id": "all", "paths": ["web/**"], "checks": [check("gate", broad)]}]
        self.scoped({"web/a.ts": "1"}, args=["--json"], project={**PROJECT, "review": {"scopes": scopes}})
        self.assertEqual(self.detail()["scopes"][0]["checks"][0]["command"], broad)

    def test_the_real_mapping_lists_no_broad_suite(self):
        scopes = real_review()["scopes"]
        commands = [c["command"] for scope in scopes for c in scope["checks"]]
        for broad in (["bash", ".claude/scripts/run-checks.sh"], ["dotnet", "test", "api/Api.sln"],
                      ["dotnet", "test", "shared/Shared.sln"], ["pnpm", "test:e2e"]):
            self.assertEqual([c for c in commands if c[:len(broad)] == broad], [], broad)


class ProjectMapping(ScopeCase):
    """Criterion 5: this project's mapping, from the real project.json."""

    def real_scopes(self):
        return {scope["id"]: scope for scope in real_review()["scopes"]}

    def test_scopes_globs_and_docs_flag(self):
        scopes = self.real_scopes()
        self.assertEqual(list(scopes), ["web", "csharp", "ddl", "tooling", "docs"])
        self.assertEqual(scopes["web"]["paths"], ["web/**"])
        self.assertEqual(scopes["csharp"]["paths"], ["api/**", "shared/**"])
        self.assertEqual(scopes["ddl"]["paths"], ["ddl/**"])
        self.assertEqual(scopes["tooling"]["paths"], [".claude/scripts/**", ".claude/hooks/**", ".process/scripts/**"])
        self.assertEqual(scopes["docs"]["paths"], DOCS_GLOBS)
        self.assertEqual([i for i in scopes if scopes[i].get("docsOnly")], ["docs"])

    def test_markdown_under_a_tooling_glob_matches_only_tooling(self):
        tooling = [".claude/scripts/x.md", ".claude/hooks/x.md", ".process/scripts/x.md"]
        docs = ["CLAUDE.md", "wiki/Home.md", ".process/roles/architect.md"]
        project = {"repository": PROJECT["repository"], "review": real_review()}
        self.scoped({path: "1" for path in tooling + docs}, project=project)
        by_id = {scope["id"]: scope["paths"] for scope in self.detail()["scopes"]}
        self.assertEqual(sorted(by_id["tooling"]), sorted(tooling))
        self.assertEqual(sorted(by_id["docs"]), sorted(docs))
        self.assertEqual(self.detail()["unmapped"], [])

    def test_every_check_has_an_id_command_and_note(self):
        for scope in self.real_scopes().values():
            for item in scope["checks"]:
                self.assertEqual(sorted(item), ["command", "id", "note"])
                self.assertTrue(item["command"] and item["note"])

    def test_real_mapping_routes_each_kind_of_path(self):
        project = {"repository": {"slug": SLUG, "defaultBranch": "main"}, "review": real_review()}
        self.scoped({"web/app/page.tsx": "1", "api/src/A.cs": "1", "shared/src/B.cs": "1", "ddl/Groups.1.0.0.sql": "1",
                     ".process/scripts/x.py": "1", ".claude/hooks/y.py": "1", "wiki/a.txt": "1",
                     ".process/scripts/README.md": "1", "stray.txt": "1"}, project=project)
        by_id = {scope["id"]: scope["paths"] for scope in self.detail()["scopes"]}
        self.assertEqual(sorted(by_id), ["csharp", "ddl", "docs", "tooling", "web"])
        self.assertEqual(by_id["docs"], ["wiki/a.txt"])
        self.assertEqual(sorted(by_id["tooling"]), [".claude/hooks/y.py", ".process/scripts/README.md",
                                                    ".process/scripts/x.py"])
        self.assertEqual(self.detail()["unmapped"], ["stray.txt"])


class Output(ScopeCase):
    """Criterion 6: one line per scope hit, then unmapped, then the summary; --json lists every path."""

    def test_line_shapes_and_order(self):
        result = self.scoped({"web/a.ts": "1", "web/b.ts": "1", "stray.txt": "1"})
        out = lines(result)
        self.assertEqual(len(out), 5)
        self.assertEqual([line[:6] for line in out[1:2]], ["rule: "])
        self.assertEqual(out[2:4], ["web 2 paths -> web-a,web-b", "unmapped: 1"])
        self.assertRegex("\n".join(out[4:]), r"^3 paths, 1 scopes hit, 1 unmapped; details %s/process/review-scope/"
                         % re.escape(self.tmp))

    def test_json_lists_every_path_under_each_scope(self):
        result = self.scoped({"web/a.ts": "1", "web/b.ts": "1", "stray.txt": "1"}, args=["--json"])
        self.assertEqual(result.code, 2)
        self.assertEqual(len(lines(result)), 1)
        document = json.loads(result.out)
        self.assertEqual(document["scopes"][0]["paths"], ["web/a.ts", "web/b.ts"])
        self.assertEqual(document["scopes"][0]["checks"][0], SCOPES[0]["checks"][0])
        self.assertEqual(document["unmapped"], ["stray.txt"])
        self.assertEqual(document["head"], self.fx.head)

    THREE_COUNTS = {"web/a.ts": "1", "ddl/x.sql": "1", "stray/file.txt": "1"}

    def test_summary_line_with_three_different_counts(self):
        result = self.scoped(self.THREE_COUNTS)
        self.assertRegex(lines(result)[-1], r"^3 paths, 2 scopes hit, 1 unmapped; details %s/process/review-scope/"
                         % re.escape(self.tmp))

    def test_json_counts_with_three_different_counts(self):
        result = self.scoped(self.THREE_COUNTS, args=["--json"])
        self.assertEqual(json.loads(result.out)["counts"], {"paths": 3, "scopesHit": 2, "unmapped": 1})


class OneDefinition(ScopeCase):
    """Criterion 7: the docstring is the only definition; the wrapper is the extensionless bash exec line."""

    def docstring(self):
        with open(os.path.join(SCRIPTS, "review-scope.py"), encoding="utf-8") as f:
            return ast.get_docstring(ast.parse(f.read()))

    def test_docstring_defines_every_output_line_and_exit_code(self):
        doc = self.docstring()
        for text in (DOCS_ONLY, HEADER, "rule: merge-base", "rule: since", "unmapped:", "scopes hit",
                     "at most 1 gh call", "Usage: review-scope <pr> [--since <sha>] [--json]", OFF):
            self.assertIn(text, doc)
        flat = " ".join(doc.split())
        for code in ("0", "1", "2", "3", "75", "130"):
            self.assertRegex(flat, r"(?:Exit codes:|;) %s [a-z]" % code, code)

    def test_docstring_names_every_check_of_the_project(self):
        scopes = real_review()["scopes"]
        doc = self.docstring()
        for scope in scopes:
            for item in scope["checks"]:
                self.assertIn(item["id"], doc)

    def test_wrapper_is_the_exec_line_and_executable(self):
        path = os.path.join(SCRIPTS, "review-scope")
        with open(path, encoding="utf-8") as f:
            text = f.read()
        self.assertTrue(text.startswith("#!/usr/bin/env bash\n"))
        self.assertIn('exec python3 -I -B "$(dirname "$0")/review-scope.py" "$@"\n', text)
        self.assertTrue(os.stat(path).st_mode & 0o111)
        tracked = subprocess.run(["git", "ls-files", "-s", "--", path], capture_output=True, text=True,
                                 cwd=REPO_ROOT).stdout.split()
        self.assertEqual(tracked[:1] or ["100755"], ["100755"])


class ProjectValues(ScopeCase):
    """Criterion 8: every project value comes from project.json, and the schema documents each new key."""

    def test_slug_and_default_branch_come_from_project_json(self):
        self.repository(default="trunk")
        self.fx.pull_request({"web/a.ts": "1"})
        project = {"repository": {"slug": "other-org/other-repo", "defaultBranch": "trunk"}, "review": PROJECT["review"]}
        result = self.run_script([PR], project=project)
        self.assertEqual(result.code, 0, result.err)
        args = result.calls[0]
        self.assertIn("owner=other-org", args)
        self.assertIn("name=other-repo", args)

    def test_missing_slug_or_default_branch_is_exit_1_naming_the_key(self):
        self.repository()
        self.fx.pull_request({"web/a.ts": "1"})
        for key in ("slug", "defaultBranch"):
            repository = dict(PROJECT["repository"])
            del repository[key]
            result = self.run_script([PR], project={"repository": repository, "review": PROJECT["review"]})
            self.assertEqual(result.code, 1)
            self.assertIn("repository." + key, result.out + result.err)
            self.assertEqual(result.calls, [])

    def test_a_malformed_scope_is_exit_1_naming_its_key(self):
        self.repository()
        for scope, key in (({"id": "x", "checks": []}, "review.scopes[0].paths"),
                           ({"id": "x", "paths": ["a"], "checks": [{"id": "c", "command": "pnpm", "note": "n"}]},
                            "review.scopes[0].checks[0].command"),
                           ({"id": "x", "paths": ["a"], "docsOnly": "yes", "checks": []}, "review.scopes[0].docsOnly")):
            result = self.run_script([PR], project={**MINIMAL, "review": {"scopes": [scope]}})
            self.assertEqual(result.code, 1, key)
            self.assertIn(key, result.out + result.err)

    def test_a_repeated_scope_id_is_exit_1_naming_it(self):
        result = self.run_script([PR], project={**MINIMAL, "review": {"scopes": [SCOPES[0], SCOPES[0]]}})
        self.assertEqual(result.code, 1)
        self.assertIn("review.scopes[1].id", result.err)

    def test_script_holds_no_project_id_or_board_call(self):
        with open(os.path.join(SCRIPTS, "review-scope.py"), encoding="utf-8") as f:
            source = f.read()
        self.assertNotRegex(source, r"PVT[A-Za-z]*_|PVTI_|PVTSSF_")

    def test_schema_documents_review_with_a_description_on_each_key(self):
        with open(os.path.join(REPO_ROOT, ".process", "project.schema.json"), encoding="utf-8") as f:
            schema = json.load(f)
        self.assertNotIn("review", schema["required"])
        self.assertIn("review", schema["properties"])
        review = schema["properties"]["review"]
        scope = review["properties"]["scopes"]["items"]
        self.assertTrue(review["description"] and review["properties"]["scopes"]["description"])
        for key in ("id", "paths", "docsOnly", "checks"):
            self.assertTrue(scope["properties"][key]["description"], key)
        check_keys = scope["properties"]["checks"]["items"]["properties"]
        for key in ("id", "command", "note"):
            self.assertTrue(check_keys[key]["description"], key)


class OptIn(ScopeCase):
    """Criterion 9: a project.json without review.scopes prints one line, exits 0 and calls nothing."""

    def test_minimal_project_prints_one_line_and_exits_0(self):
        self.repository()
        for project in (MINIMAL, {**MINIMAL, "review": {}}):
            result = self.run_script([PR], project=project)
            self.assertEqual((result.code, result.out, result.calls), (0, OFF + "\n", []))

    def test_scopes_present_but_wrong_type_is_not_opt_out(self):
        result = self.run_script([PR], project={**MINIMAL, "review": {"scopes": "web"}}, cwd=self.root)
        self.assertEqual(result.code, 1)
        self.assertIn("review.scopes", result.out + result.err)


class GitHubUse(ScopeCase):
    """Criterion 10: one aliased GraphQL read through set_status's gh; a rate limit is exit 75 and a rerun resumes."""

    def test_one_aliased_graphql_call_and_no_project_command(self):
        result = self.scoped({"web/a.ts": "1"})
        self.assertEqual(len(result.calls), 1)
        call = result.calls[0]
        self.assertEqual(call[:2], ["api", "graphql"])
        query = [part for part in call if part.startswith("query=")][0]
        self.assertIn("pr: repository(", query)
        self.assertNotIn("project", " ".join(call))

    def test_rate_limit_texts_and_the_gate_refusal_exit_75_with_state(self):
        self.repository()
        self.fx.pull_request({"web/a.ts": "1"})
        for mode in ("ratelimit", "secondary", "exit75"):
            result = self.run_script([PR], mode=mode)
            self.assertEqual(result.code, 75, mode)
            state = os.path.join(self.tmp, "process", "review-scope", PR + "-base", "state.json")
            self.assertIn(state, result.out)
            with open(state, encoding="utf-8") as f:
                self.assertEqual(json.load(f), {"step": "head"}, mode)

    def test_rerun_redoes_the_step_in_the_same_run_folder(self):
        self.repository()
        self.fx.pull_request({"web/a.ts": "1"})
        self.assertEqual(self.run_script([PR], mode="ratelimit").code, 75)
        again = self.run_script([PR])
        self.assertEqual(again.code, 0, again.err)
        self.assertEqual(again.err, "")
        self.assertEqual(len(again.calls), 1)
        self.assertEqual(self.detail()["scopes"][0]["paths"], ["web/a.ts"])

    def test_wrong_shapes_are_exit_3(self):
        self.repository()
        self.fx.pull_request({"web/a.ts": "1"})
        for mode, said in (("nopr", "no head commit SHA"), ("badhead", "no head commit SHA"), ("notjson", "JSON")):
            result = self.run_script([PR], mode=mode)
            self.assertEqual(result.code, 3, mode)
            self.assertEqual((result.out, len(result.err.splitlines())), ("", 1), mode)
            self.assertIn(said, result.err, mode)
            self.assertEqual(len(result.calls), 1, mode)


class ShortOutput(ScopeCase):
    """Criterion 11: at most 40 lines on stdout; detail goes to a file whose path is printed."""

    def test_forty_line_cap_with_45_scopes(self):
        scopes = [{"id": "s%02d" % n, "paths": ["d%02d/**" % n], "checks": [check("c%02d" % n)]} for n in range(45)]
        result = self.scoped({"d%02d/f.txt" % n: "1" for n in range(45)}, project={**MINIMAL, "review": {"scopes": scopes}})
        out = lines(result)
        self.assertEqual(len(out), 40)
        self.assertEqual(len(scope_lines(result)), 35)
        self.assertRegex(out[-3], r"^\.\.\. 10 more scopes in %s/" % re.escape(self.tmp))
        self.assertEqual(len(self.detail()["scopes"]), 45)

    def test_no_path_is_printed_in_text_mode(self):
        result = self.scoped({"web/secret-name.ts": "1"})
        self.assertNotIn("secret-name", result.out)
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "process", "review-scope", PR + "-base", "scope.json")))


class ExitCodes(ScopeCase):
    """Criterion 12: bad arguments 1, git failure 3, SIGINT 130 with no traceback and the run folder removed."""

    def test_bad_arguments_print_the_usage_and_exit_1(self):
        usage = "usage: review-scope <pr> [--since <sha>] [--json]"
        for args in ([], ["abc"], ["0"], ["-3"], [PR, "extra"], [PR, "--since"], [PR, "--since", "xyz"],
                     [PR, "--bogus"], [PR, "--json", "--json"], [PR, "--since", "abcdef1", "--since", "abcdef2"]):
            result = self.run_script(args, cwd=self.root)
            self.assertEqual(result.code, 1, args)
            self.assertIn(usage, result.out + result.err, args)
            self.assertEqual(result.calls, [], args)

    def test_unreadable_project_json_is_exit_1(self):
        for text in ("{", "[]", ""):
            self.assertEqual(self.run_script([PR], project=text, cwd=self.root).code, 1, text)

    def test_a_git_failure_is_exit_3_and_leaves_no_detail_file(self):
        self.repository()
        self.fx.pull_request({"web/a.ts": "1"})
        self.assertEqual(self.run_script([PR]).code, 0)
        git(self.fx.work, "remote", "set-url", "origin", os.path.join(self.root, "missing.git"))
        result = self.run_script([PR])
        self.assertEqual(result.code, 3)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "process", "review-scope", PR + "-base", "scope.json")))

    def test_sigint_exits_130_without_traceback_and_removes_the_run_folder(self):
        self.repository()
        self.fx.pull_request({"web/a.ts": "1"})
        self.write_project(PROJECT)
        proc = subprocess.Popen([os.path.join(self.scripts, "review-scope"), PR], cwd=self.fx.work, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env("sleep"))
        for _ in range(200):
            if os.path.exists(self.log) and os.path.getsize(self.log):
                break
            time.sleep(0.05)
        proc.send_signal(signal.SIGINT)
        out, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 130)
        self.assertNotIn("Traceback", err)
        self.assertEqual(len((out + err).strip().splitlines()), 1)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "process", "review-scope", PR + "-base")))

    def test_the_wrapper_works_through_a_symbolic_link(self):
        elsewhere = os.path.join(self.root, "elsewhere", ".process")
        os.makedirs(elsewhere)
        os.symlink(self.scripts, os.path.join(elsewhere, "scripts"))
        self.write_project(MINIMAL)
        result = self.run_script([PR], project=None, cwd=self.root, wrapper=os.path.join(elsewhere, "scripts", "review-scope"))
        self.assertEqual((result.code, result.out), (0, OFF + "\n"))


class Portability(unittest.TestCase):
    """Criterion 15: no portability term in the new .process/ files."""

    def test_no_term_appears_in_the_new_files(self):
        with open(REAL_PROJECT, encoding="utf-8") as f:
            terms = [term.lower() for term in json.load(f)["portability"]["terms"]]
        files = [os.path.join(SCRIPTS, "review-scope"), os.path.join(SCRIPTS, "review-scope.py"),
                 os.path.join(__file__)]
        for folder in (FAKE_GH,):
            files += [os.path.join(folder, name) for name in os.listdir(folder) if name != "__pycache__"]
        for path in files:
            with open(path, encoding="utf-8") as f:
                text = f.read().lower()
            self.assertEqual([term for term in terms if term in text], [], path)


if __name__ == "__main__":
    unittest.main(verbosity=1)
