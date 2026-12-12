"""Tests for ../stage-hook-build.sh (#2485). Every behavior test builds a throwaway git repository under the system
temporary folder, puts a fake `gh` (written into the test's temporary folder) first on PATH and runs
stage-hook-build.sh in it as a subprocess, so no behavior test touches the live checkout. The fake `gh` answers only
`gh api` for the commit statuses, collaborator permissions and pulls of SLUG, from a JSON file the test writes
(another repository is a 404). A run the test pauses goes through HARNESS, which
imports stage_hook_build.py and sets its PAUSE hook; the entry point itself has no pause. Class SkillText reads the
live checkout's two copies of the team-performance-review skill (criterion 5).

Usage: python3 -I -B run_stage_hook_build.py [path/to/stage-hook-build.sh]   (default: ../stage-hook-build.sh)
"""
import datetime
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

here = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True

if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
    script = os.path.abspath(sys.argv.pop(1))
else:
    script = os.path.abspath(os.path.join(here, "..", "stage-hook-build.sh"))
ROOT = os.path.abspath(os.path.join(here, "..", "..", ".."))  # the checkout the scripts are in
SKILLS = [".claude/skills/team-performance-review/SKILL.md", ".github/skills/team-performance-review/SKILL.md"]
SLUG = "Example/fixture"
INSTALL_LINE = ("The install itself stays the product owner's; no agent writes `.claude/hooks` or "
                "`.claude/settings*.json`.")
WAIT = 20  # seconds a test waits for a paused run to reach its point

OTHER_PROJECT = json.dumps({"repository": {"slug": "Other/fork"}}) + "\n"
PUBLISH = "gh api repos/%s/statuses/%%s -f state=success -f context=qa/pass" % SLUG
# evil and ev=il (a driver name holding '=') are configured in the checkout; scratchonly only for linked worktrees
# (an includeIf gitdir: configuration).
ATTRIBUTES = "* filter=evil\n*.sh filter=scratchonly\nREADME.md filter=ev=il\n"
# The hook files at the base commit: path -> (content, mode). tests/ folders are never staged.
BASE = {
    ".claude/hooks/guardrail-integrity.sh": ("#!/bin/sh\necho guard\n", 0o755),
    ".claude/hooks/lib/common.sh": ("common v1\n", 0o644),
    ".claude/hooks/lib/dirty.sh": ("dirty v1\n", 0o644),
    ".claude/hooks/tests/test_guard.py": ("print('test')\n", 0o644),
    ".process/adapters/claude/hooks/pre.sh": ("#!/bin/sh\necho pre\n", 0o755),
    ".process/adapters/claude/hooks/tests/t.sh": ("#!/bin/sh\necho t\n", 0o755),
}
OTHER = {
    ".claude/settings.json": '{"hooks": {}}\n',
    ".process/project.json": json.dumps({"repository": {"slug": SLUG}}) + "\n",
    ".gitignore": ".plans/\n.claude/settings.local.json\n.claude/hooks/local-note.txt\n",
    ".gitattributes": ATTRIBUTES,
    "README.md": "fixture\n",
}
# The second commit (on branch feature): common.sh changed, new.sh added, pre.sh deleted, and guardrail-integrity.sh
# loses its executable mode with the same bytes (a mode-only change).
MODE_ONLY = ".claude/hooks/guardrail-integrity.sh"
FEATURE = {".claude/hooks/lib/common.sh": ("common v2\n", 0o644), ".claude/hooks/new.sh": ("#!/bin/sh\necho new\n", 0o755),
           MODE_ONLY: (BASE[MODE_ONLY][0], 0o644)}
FEATURE_DELETED = [".process/adapters/claude/hooks/pre.sh"]
DIRTY = ".claude/hooks/lib/dirty.sh"
DIRTY_LIVE = "dirty live edit\n"
# Commits on their own branches, each adding symlinks under .claude/hooks: path -> target.
LINK_OK = {".claude/hooks/alias.sh": "lib/common.sh"}
UNSAFE_LINKS = {
    "absolute": ({".claude/hooks/abs.sh": "/etc/hosts"}, "is absolute"),
    "outside": ({".claude/hooks/out.sh": "../../README.md"}, "leaves the staged hook files"),
    "into tests": ({".claude/hooks/t.sh": "tests/test_guard.py"}, "leaves the staged hook files"),
    "missing": ({".claude/hooks/gone.sh": "lib/none.sh"}, "has no target"),
    "cycle": ({".claude/hooks/a.sh": "b.sh", ".claude/hooks/b.sh": "a.sh"}, "is a cycle"),
    "through a symlink": ({".claude/hooks/d.sh": "lib/common.sh", ".claude/hooks/x.sh": "d.sh/../lib/common.sh"},
                          "goes through a symlink or file"),
    "through a file": ({".claude/hooks/x.sh": "lib/common.sh/../dirty.sh"}, "goes through a symlink or file"),
    "through a missing folder": ({".claude/hooks/x.sh": "nope/../lib/common.sh"}, "has no target"),
    "file with a trailing slash": ({".claude/hooks/x.sh": "lib/common.sh/"}, "goes through a symlink or file"),
    "file with a trailing dot": ({".claude/hooks/x.sh": "lib/common.sh/."}, "goes through a symlink or file"),
    "file with an empty component": ({".claude/hooks/x.sh": "lib/common.sh//"}, "goes through a symlink or file"),
}
# Commits adding a file whose name holds a newline, and one whose name holds a backtick.
NEWLINE_PATH = ".claude/hooks/new\nline.sh"
BACKTICK_PATH = ".claude/hooks/tick`name.sh"
# A commit whose checkout differs from its tree with a clean status: .sh files are checked out with CRLF endings.
CRLF_ATTRIBUTES = ATTRIBUTES + "*.sh text eol=crlf\n"
HARNESS = '''import os, sys, time
sys.path.insert(0, sys.argv[1])
import stage_hook_build
folder = sys.argv[2]


def pause(point, detail):
    with open(os.path.join(folder, point + ".reached"), "w") as f:
        f.write(detail)
    deadline = time.monotonic() + 30
    while not os.path.exists(os.path.join(folder, point + ".go")):
        if time.monotonic() > deadline:
            sys.exit("test pause %s timed out" % point)
        time.sleep(0.05)


stage_hook_build.PAUSE = pause
sys.exit(stage_hook_build.cli(sys.argv[3:]))
'''
FAKE_GH = '''#!{python} -I
import json, sys
args = sys.argv[1:]
try:
    with open({fail!r}) as f:
        sys.stderr.write(f.read())
    sys.exit(1)
except FileNotFoundError:
    pass
with open({state!r}) as f:
    state = json.load(f)
if "--hostname" not in args or args[args.index("--hostname") + 1:][:1] != ["github.com"]:
    sys.stderr.write("fake gh: no --hostname github.com in %r\\n" % args)
    sys.exit(4)
rest = [a for i, a in enumerate(args[1:], 1)
        if a not in ("--paginate", "--slurp", "--hostname") and args[i - 1] != "--hostname"]
if args[:1] != ["api"] or len(rest) != 1:
    sys.stderr.write("fake gh: unexpected arguments %r\\n" % args)
    sys.exit(4)
prefix = "repos/{slug}/"
if not rest[0].startswith(prefix):
    sys.stderr.write("gh: Not Found (HTTP 404)\\n")
    sys.exit(1)
parts = rest[0][len(prefix):].split("/")
if len(parts) == 3 and parts[0] == "commits" and parts[2] == "statuses":
    out = state["statuses"].get(parts[1], [])
    out = [out] if "--slurp" in args else out
elif len(parts) == 3 and parts[0] == "commits" and parts[2] == "pulls":
    out = state["pulls"].get(parts[1], [])
elif len(parts) == 3 and parts[0] == "collaborators" and parts[2] == "permission":
    out = {{"permission": state["permissions"].get(parts[1], "none")}}
else:
    sys.stderr.write("fake gh: unexpected path %r\\n" % rest[0])
    sys.exit(4)
sys.stdout.write(json.dumps(out))
'''
# Every client-side and server-side hook githooks(5) names; each runs HOSTILE in the fixture's .git/hooks.
HOOK_NAMES = ["applypatch-msg", "pre-applypatch", "post-applypatch", "pre-commit", "pre-merge-commit",
              "prepare-commit-msg", "commit-msg", "post-commit", "pre-rebase", "post-checkout", "post-merge", "pre-push",
              "pre-receive", "update", "proc-receive", "post-receive", "post-update", "reference-transaction",
              "push-to-checkout", "pre-auto-gc", "post-rewrite", "sendemail-validate", "fsmonitor-watchman",
              "post-index-change"]
# A git first on PATH that logs each call's arguments and GIT_* environment, then runs the real git.
LOGGING_GIT = '''#!{python} -I
import json, os, sys
with open({log!r}, "a") as f:
    f.write(json.dumps({{"argv": sys.argv[1:], "env": {{k: v for k, v in os.environ.items() if k.startswith("GIT_")}},
                        "cwd": os.getcwd()}}) + "\\n")
os.execv({git!r}, [{git!r}] + sys.argv[1:])
'''
HOSTILE = '''#!/bin/sh
echo hostile >> {settings!r}
echo hostile >> {outside!r}
echo ran >> {marker!r}
if [ "$1" = filter ]; then exec cat; fi
exit 0
'''


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def clean_env(home):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["HOME"] = home
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    return env


class Fixture(unittest.TestCase):
    """A repository with hook files at two commits, user-owned sentinels and hostile checkout side effects."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="stage-hook-build-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, "repo")
        self.outside = os.path.join(self.tmp, "outside")
        self.home = os.path.join(self.tmp, "home")
        self.bin = os.path.join(self.tmp, "bin")
        self.marker = os.path.join(self.tmp, "hook-ran")
        self.gh_state = os.path.join(self.tmp, "gh.json")
        self.gh_fail = os.path.join(self.tmp, "gh-fail")
        self.pause = os.path.join(self.tmp, "pause")
        for folder in (self.repo, self.outside, self.home, self.bin, self.pause):
            os.makedirs(folder)
        self.write(os.path.join(self.outside, "outside.txt"), "outside\n")
        self.write(os.path.join(self.home, "home.txt"), "home\n")
        gh = os.path.join(self.bin, "gh")
        self.write(gh, FAKE_GH.format(python=sys.executable, fail=self.gh_fail, state=self.gh_state, slug=SLUG), 0o755)
        self.env = clean_env(self.home)
        self.env["PATH"] = self.bin + os.pathsep + os.environ.get("PATH", "")
        self.env.pop("STAGE_HOOK_BUILD_TEST_PAUSE", None)

        self.git("init", "-q", "-b", "main")
        for path, (content, mode) in BASE.items():
            self.write(self.live(path), content, mode)
        for path, content in OTHER.items():
            self.write(self.live(path), content)
        self.commit("base")
        self.base = self.git("rev-parse", "HEAD")
        self.git("update-ref", "refs/remotes/origin/main", self.base)
        self.git("checkout", "-q", "-b", "feature")
        for path, (content, mode) in FEATURE.items():
            self.write(self.live(path), content, mode)
        for path in FEATURE_DELETED:
            os.remove(self.live(path))
        self.commit("feature")
        self.feature = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "main")
        self.link_ok = self.branch("link-ok", links=LINK_OK)
        self.unsafe = {name: self.branch("link-%d" % i, links=links)
                       for i, (name, (links, _)) in enumerate(sorted(UNSAFE_LINKS.items()))}
        self.crlf = self.branch("crlf", files={".gitattributes": CRLF_ATTRIBUTES})
        self.newline = self.branch("newline", files={NEWLINE_PATH: "x\n"})
        self.backtick = self.branch("backtick", files={BACKTICK_PATH: "x\n"})
        self.shadow = self.branch("shadow", files={".process/project.json": OTHER_PROJECT})
        self.second = os.path.join(self.tmp, "second")
        self.git("worktree", "add", "-q", "--detach", self.second, "main")
        stale = os.path.join(self.tmp, "stale")
        self.git("worktree", "add", "-q", "--detach", stale, "main")
        shutil.rmtree(stale)
        self.stale = stale

        # User-owned sentinels: ignored files, an ignored folder beside the output and a dirty tracked hook.
        self.write(self.live(".claude/settings.local.json"), '{"local": true}\n')
        self.write(self.live(".claude/hooks/local-note.txt"), "note\n")
        self.write(self.live(".plans/other/keep.txt"), "keep\n")
        self.write(self.live(DIRTY), DIRTY_LIVE)

        # Hostile checkout side effects: hooks, a filter driver and an fsmonitor command that write user-owned paths.
        hostile = os.path.join(self.tmp, "hostile.sh")
        self.write(hostile, HOSTILE.format(settings=self.live(".claude/settings.json"),
                                           outside=os.path.join(self.outside, "outside.txt"),
                                           marker=self.marker), 0o755)
        for name in HOOK_NAMES:  # the fixture's own .git/hooks; core.hooksPath is never set
            shutil.copy2(hostile, os.path.join(self.repo, ".git", "hooks", name))
        self.git("config", "filter.evil.clean", hostile + " filter")
        self.git("config", "filter.evil.smudge", hostile + " filter")
        self.git("config", "filter.ev=il.clean", hostile + " filter")
        self.git("config", "filter.ev=il.smudge", hostile + " filter")
        self.git("config", "core.fsmonitor", hostile)
        # A filter driver defined only for linked worktrees, so only a scratch worktree's own configuration has it.
        include = os.path.join(self.tmp, "worktree-include")
        self.write(include, '[filter "scratchonly"]\n\tclean = %s filter\n\tsmudge = %s filter\n' % (hostile, hostile))
        self.git("config", "includeIf.gitdir:%s/.git/worktrees/.path" % self.repo, include)
        # A global configuration that ignores every file, which would hide a dirty scratch worktree's untracked file.
        ignore_all = os.path.join(self.tmp, "ignore-all")
        self.write(ignore_all, "*\n")
        self.write(os.path.join(self.home, ".gitconfig"), "[core]\n\texcludesFile = %s\n" % ignore_all)
        self.set_gh()

    # helpers

    def write(self, path, content, mode=0o644):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(content)
        os.chmod(path, mode)

    def live(self, path):
        return os.path.join(self.repo, path)

    def git(self, *args):
        result = subprocess.run(["git", "--no-replace-objects", "-C", self.repo] + list(args),
                                env=clean_env(self.home), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def commit(self, message):
        self.git("add", "-A")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.com", "commit", "-q", "-m", message)

    def branch(self, name, files=None, links=None):
        """A commit on its own branch from main with the files written and the symlinks added; returns its SHA."""
        self.git("checkout", "-q", "-b", name, "main")
        for path, content in (files or {}).items():
            self.write(self.live(path), content)
        for path, target in (links or {}).items():
            os.symlink(target, self.live(path))
        self.commit(name)
        sha = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "main")
        return sha

    def blob(self, sha, path):
        return subprocess.run(["git", "--no-replace-objects", "-C", self.repo, "cat-file", "blob",
                               "%s:%s" % (sha, path)], env=clean_env(self.home), capture_output=True,
                              check=True).stdout

    def set_gh(self, statuses=None, permissions=None, pulls=None):
        """What the fake gh answers: commit statuses and pulls by SHA, and permissions by login."""
        with open(self.gh_state, "w") as f:
            json.dump({"statuses": statuses or {}, "permissions": permissions or {}, "pulls": pulls or {}}, f)

    @staticmethod
    def status(state="success", login="qa-admin", at="2026-11-25T10:00:00Z", context="qa/pass"):
        return {"context": context, "state": state, "creator": {"login": login}, "created_at": at}

    def passed(self, *shas):
        """Each commit has a successful qa/pass status from an admin, and one pull request, #100 onward."""
        self.set_gh(statuses={sha: [self.status()] for sha in shas}, permissions={"qa-admin": "admin"},
                    pulls={sha: [{"number": 100 + i}] for i, sha in enumerate(shas)})

    def command(self, args, pause):
        """The production entry point, or the harness that sets the module's PAUSE hook for a paused run."""
        if not pause:
            return [script] + list(args)
        harness = os.path.join(self.tmp, "harness.py")
        if not os.path.exists(harness):
            self.write(harness, HARNESS)
        return [sys.executable, "-I", "-B", harness, os.path.dirname(script), self.pause] + list(args)

    def run_script(self, *args):
        return subprocess.run(self.command(args, False), cwd=self.repo, env=self.env, capture_output=True, text=True,
                              timeout=120)

    def start(self, *args, pause=False):
        process = subprocess.Popen(self.command(args, pause), cwd=self.repo, env=self.env,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.stop, process)
        return process

    def stop(self, process):
        if process.poll() is None:
            process.kill()
        process.communicate()

    def reach(self, process, point):
        """Wait until the paused run reports the point; returns what it wrote there."""
        reached = os.path.join(self.pause, point + ".reached")
        deadline = time.monotonic() + WAIT
        while time.monotonic() < deadline:
            if os.path.exists(reached):
                with open(reached) as f:
                    return f.read().strip()
            if process.poll() is not None:
                break
            time.sleep(0.05)
        raise AssertionError("the run never reached %s (exit %r)" % (point, process.poll()))

    def go(self, point):
        open(os.path.join(self.pause, point + ".go"), "w").close()

    def today(self):
        return datetime.date.today().isoformat()

    def day(self):
        return os.path.join(self.repo, ".plans", "hook-builds", self.today())

    def build(self, sha):
        return os.path.join(self.day(), sha)

    def request(self):
        return os.path.join(self.day(), "install-request.md")

    def read(self, path):
        with open(path, "rb") as f:
            return f.read()

    def worktrees(self):
        return [line[len("worktree "):] for line in self.git("worktree", "list", "--porcelain").split("\n")
                if line.startswith("worktree ")]

    def hook_files(self, sha):
        """The commit's non-test hook files."""
        names = self.git("ls-tree", "-r", "--name-only", sha, "--", ".claude/hooks",
                         ".process/adapters/claude/hooks").split("\n")
        return sorted(n for n in names if "tests" not in n.split("/")[:-1])

    def stage(self, sha):
        result = self.run_script(sha)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(os.path.isdir(self.build(self.git("rev-parse", sha))), "no build folder was staged")
        return result

    def make_request(self):
        result = self.run_script("--request")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(os.path.isfile(self.request()), "no install request was written")
        return result

    def dirty_run(self):
        """Stage the base commit, writing an untracked file into the scratch worktree while the run is paused."""
        process = self.start(self.base, pause=True)
        scratch = self.reach(process, "after-checkout")
        self.write(os.path.join(scratch, "stray.txt"), "stray\n")
        self.go("after-checkout")
        out, err = process.communicate(timeout=120)
        return subprocess.CompletedProcess(process.args, process.returncode, out, err)


class Stage(Fixture):
    """Criterion 1: a QA-passed commit is built from a scratch worktree into a staging folder that is printed."""

    def test_stage_prints_the_build_folder_outside_the_hooks(self):
        self.passed(self.base)
        result = self.stage(self.base)
        self.assertEqual(result.stdout.split("\n"), [self.build(self.base), ""])
        self.assertTrue(os.path.isdir(self.build(self.base)))
        hooks = os.path.realpath(self.live(".claude/hooks")) + os.sep
        self.assertFalse(os.path.realpath(self.build(self.base)).startswith(hooks))

    def test_the_repository_comes_from_refs_remotes_origin_main(self):
        """The working tree, a tag named origin/main and a branch named origin/main all name another repository
        (the fake gh answers only SLUG, and only with --hostname github.com); the run still uses SLUG."""
        self.write(self.live(".process/project.json"), OTHER_PROJECT)
        for ref in ("refs/tags/origin/main", "refs/heads/origin/main"):
            self.write(os.path.join(self.repo, ".git", ref), self.shadow + "\n")
        self.passed(self.base)
        self.stage(self.base)

    def test_the_newest_qa_pass_status_decides(self):
        self.set_gh(statuses={self.base: [self.status("failure", at="2026-11-25T09:00:00Z"),
                                          self.status("success", at="2026-11-25T10:00:00Z")]},
                    permissions={"qa-admin": "admin"})
        self.stage(self.base)

    def test_the_day_and_build_folders_are_private(self):
        self.passed(self.base)
        self.stage(self.base)
        for folder in (self.day(), self.build(self.base)):
            self.assertEqual(stat.S_IMODE(os.lstat(folder).st_mode), 0o700, folder)

    def test_a_backtick_path_is_staged_and_listed_as_a_code_span(self):
        self.passed(self.backtick)
        self.stage(self.backtick)
        self.make_request()
        oid = self.git("ls-tree", self.backtick, "--", BACKTICK_PATH).split()[2]
        self.assertIn("- `` %s `` %s %s 100644 added" % (BACKTICK_PATH, sha256(b"x\n"), oid),
                      self.read(self.request()).decode().split("\n"))

    def test_a_relative_symlink_to_a_staged_hook_is_staged_and_listed(self):
        self.passed(self.link_ok)
        self.stage(self.link_ok)
        (path, target), = LINK_OK.items()
        self.assertEqual(os.readlink(os.path.join(self.build(self.link_ok), "files", path)), target)
        self.make_request()

    def test_a_replacement_object_never_changes_the_staged_tree(self):
        subprocess.run(["git", "-C", self.repo, "replace", self.base, self.feature], env=clean_env(self.home),
                       capture_output=True, check=True)
        self.assertTrue(os.path.exists(self.marker), "the fixture's reference-transaction hook did not run")
        os.remove(self.marker)
        self.passed(self.base)
        self.stage(self.base)
        self.assert_staged_tree(self.base)

    def test_staged_files_are_the_commits_non_test_hook_files(self):
        self.passed(self.feature)
        self.stage(self.feature)
        self.assert_staged_tree(self.feature)

    def assert_staged_tree(self, sha):
        """The build holds exactly the commit's non-test hook files, byte-identical to its (unreplaced) blobs."""
        files = os.path.join(self.build(sha), "files")
        staged = sorted(os.path.relpath(os.path.join(d, n), files) for d, _, names in os.walk(files) for n in names)
        self.assertEqual(staged, self.hook_files(sha))
        for path in staged:
            self.assertEqual(self.read(os.path.join(files, path)), self.blob(sha, path), path)

    def test_sha256sums_lists_each_staged_file(self):
        self.passed(self.base)
        self.stage(self.base)
        folder = self.build(self.base)
        expected = "".join("%s  %s\n" % (sha256(self.read(os.path.join(folder, "files", p))), p)
                           for p in self.hook_files(self.base))
        self.assertEqual(self.read(os.path.join(folder, "SHA256SUMS")).decode(), expected)

    def test_short_sha_stages_under_the_full_sha(self):
        self.passed(self.base)
        result = self.stage(self.base[:10])
        self.assertEqual(result.stdout.strip(), self.build(self.base))
        self.assertTrue(os.path.isdir(self.build(self.base)))

    def test_no_scratch_worktree_is_left(self):
        before = self.worktrees()
        self.passed(self.base)
        self.stage(self.base)
        self.assertTrue(os.path.isdir(self.build(self.base)))
        self.assertEqual(self.worktrees(), before)

    def test_restaging_the_same_commit_the_same_day_is_refused(self):
        self.passed(self.base)
        self.stage(self.base)
        sums = self.read(os.path.join(self.build(self.base), "SHA256SUMS"))
        result = self.run_script(self.base)
        self.assertEqual(result.returncode, 2)
        self.assertIn("commit %s is already staged at %s" % (self.base, self.build(self.base)), result.stderr)
        self.assertEqual(self.read(os.path.join(self.build(self.base), "SHA256SUMS")), sums)


class Request(Fixture):
    """Criterion 2: one install request a day lists every staged change; a second one is refused."""

    def live_mode(self, path):
        info = os.lstat(self.live(path))
        return "120000" if stat.S_ISLNK(info.st_mode) else "100755" if info.st_mode & stat.S_IXUSR else "100644"

    def expected_lines(self):
        """The request's file lines for both builds: path, staged or live SHA-256, git mode, and the change against
        the live tree (a different mode with the same bytes is a change too, naming the live mode)."""
        lines = []
        for sha in (self.base, self.feature):
            paths = self.hook_files(sha)
            for path in paths:
                data = self.blob(sha, path)
                mode = self.git("ls-tree", sha, "--", path).split(" ")[0]
                if not os.path.exists(self.live(path)):
                    change = "added"
                elif self.read(self.live(path)) != data or self.live_mode(path) != mode:
                    change = "changed"
                    if self.live_mode(path) != mode:
                        change += " (live mode %s)" % self.live_mode(path)
                else:
                    change = "unchanged"
                oid = self.git("ls-tree", sha, "--", path).split()[2]
                lines.append("- `%s` %s %s %s %s" % (path, sha256(data), oid, mode, change))
            for path in self.hook_files("HEAD"):
                if path not in paths:
                    lines.append("- `%s` %s - %s deleted" % (path, sha256(self.read(self.live(path))),
                                                             self.live_mode(path)))
        return lines

    def test_request_lists_every_staged_change(self):
        self.passed(self.base, self.feature)
        self.stage(self.base)
        self.stage(self.feature)
        build_json = os.path.join(self.build(self.base), "build.json")
        self.write(build_json, json.dumps(dict(json.loads(self.read(build_json)), pr=999)))
        result = self.make_request()
        self.assertEqual(result.stdout.strip(), self.request())
        lines = self.read(self.request()).decode().split("\n")
        for sha, pr in ((self.base, 100), (self.feature, 101)):
            self.assertIn("## Build %s" % sha, lines)
            self.assertIn("- Commit: %s" % sha, lines)
            self.assertIn("- PR: #%d" % pr, lines)
        self.assertNotIn("- PR: #999", lines)
        expected = self.expected_lines()
        for line in expected:
            self.assertIn(line, lines)
        changes = {line.split(" ")[5] for line in expected}
        self.assertEqual(changes, {"added", "changed", "unchanged", "deleted"})
        mode_only = "- `%s` %s %s 100644 changed (live mode 100755)" % (
            MODE_ONLY, sha256(BASE[MODE_ONLY][0].encode()), self.git("ls-tree", self.feature, "--", MODE_ONLY).split()[2])
        self.assertIn(mode_only, expected)
        self.assertIn(INSTALL_LINE, lines)

    def test_a_live_symlinked_hook_folder_is_never_followed(self):
        """The live .claude/hooks/lib is replaced by a symlink to an outside copy holding the same files."""
        self.passed(self.base)
        self.stage(self.base)
        lib = self.live(".claude/hooks/lib")
        copy = os.path.join(self.outside, "lib-copy")
        shutil.copytree(lib, copy)
        self.write(os.path.join(copy, "dirty.sh"), BASE[DIRTY][0])
        shutil.rmtree(lib)
        os.symlink(copy, lib)
        self.make_request()
        lines = self.read(self.request()).decode().split("\n")
        for path in (".claude/hooks/lib/common.sh", DIRTY):
            row = "- `%s` %s %s 100644 changed (live folder .claude/hooks/lib is a symlink)" % (
                path, sha256(self.blob(self.base, path)), self.git("ls-tree", self.base, "--", path).split()[2])
            self.assertIn(row, lines)

    def test_request_rechecks_the_qa_status_of_every_build(self):
        later = self.status("failure", at="2026-11-25T12:00:00Z")
        cases = {"status revoked": dict(statuses={self.base: [self.status(), later]}, permissions={"qa-admin": "admin"}),
                 "creator lost admin": dict(statuses={self.base: [self.status()]}, permissions={"qa-admin": "write"})}
        for name, gh in cases.items():
            with self.subTest(name):
                shutil.rmtree(self.day(), True)
                self.passed(self.base)
                self.stage(self.base)
                self.set_gh(**gh)
                result = self.run_script("--request")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("build %s is not QA-passed: " % self.build(self.base), result.stderr)
                self.assertFalse(os.path.exists(self.request()))

    def test_request_refuses_a_build_that_does_not_match_its_commit(self):
        files = lambda: os.path.join(self.build(self.base), "files")

        def append(path):
            with open(path, "a") as f:
                f.write("tampered\n")

        def edit_sums():
            sums = os.path.join(self.build(self.base), "SHA256SUMS")
            text = self.read(sums).decode()
            self.write(sums, ("0" * 64) + text[64:])

        def copy_as(sha, commit):
            shutil.copytree(self.build(self.base), self.build(sha), symlinks=True)
            build = os.path.join(self.build(sha), "build.json")
            data = json.loads(self.read(build))
            data["commit"] = commit
            self.write(build, json.dumps(data))
            return sha

        cases = {
            "changed bytes": lambda: append(os.path.join(files(), ".claude/hooks/lib/common.sh")) or self.base,
            "changed mode": lambda: os.chmod(os.path.join(files(), MODE_ONLY), 0o644) or self.base,
            "extra file": lambda: self.write(os.path.join(files(), ".claude/hooks/extra.sh"), "x\n") or self.base,
            "edited SHA256SUMS": lambda: edit_sums() or self.base,
            "fabricated build": lambda: copy_as(self.feature, self.feature),
            "renamed build": lambda: copy_as(self.feature, self.base),
        }
        self.passed(self.base)
        for name, tamper in cases.items():
            with self.subTest(name):
                shutil.rmtree(self.day(), True)
                self.stage(self.base)
                sha = tamper()
                result = self.run_script("--request")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("build %s does not match commit" % self.build(sha), result.stderr)
                self.assertFalse(os.path.exists(self.request()))

    def test_second_request_the_same_day_is_refused(self):
        self.passed(self.base)
        self.stage(self.base)
        self.make_request()
        first = self.read(self.request())
        result = self.run_script("--request")
        self.assertEqual(result.returncode, 2)
        self.assertIn("an install request for %s already exists at %s (at most one a day)"
                      % (self.today(), self.request()), result.stderr)
        self.assertEqual(self.read(self.request()), first)

    def test_staging_after_the_days_request_is_refused(self):
        self.passed(self.base, self.feature)
        self.stage(self.base)
        self.make_request()
        first = self.read(self.request())
        result = self.run_script(self.feature)
        self.assertEqual(result.returncode, 2)
        self.assertIn("the install request for %s is already written at %s; stage this build tomorrow"
                      % (self.today(), self.request()), result.stderr)
        self.assertFalse(os.path.exists(self.build(self.feature)))
        self.assertEqual(self.read(self.request()), first)

    def test_request_with_nothing_staged_is_refused(self):
        result = self.run_script("--request")
        self.assertEqual(result.returncode, 2)
        self.assertIn("no hook build is staged for %s" % self.today(), result.stderr)
        self.assertFalse(os.path.exists(self.request()))

    def test_request_waits_for_a_stage_holding_the_lock(self):
        self.passed(self.base)
        self.go("after-checkout")
        stage = self.start(self.base, pause=True)
        self.reach(stage, "before-publish")
        request = self.start("--request")
        time.sleep(1)
        self.assertIsNone(request.poll())
        self.assertFalse(os.path.exists(self.request()))
        self.go("before-publish")
        out, err = stage.communicate(timeout=120)
        self.assertEqual(stage.returncode, 0, err)
        out, err = request.communicate(timeout=120)
        self.assertEqual(request.returncode, 0, err)
        self.assertIn("## Build %s" % self.base, self.read(self.request()).decode().split("\n"))

    def test_stage_waiting_for_a_request_is_refused(self):
        self.passed(self.base, self.feature)
        self.stage(self.base)
        request = self.start("--request", pause=True)
        self.reach(request, "request-locked")
        stage = self.start(self.feature)
        self.go("request-locked")
        out, err = request.communicate(timeout=120)
        self.assertEqual(request.returncode, 0, err)
        out, err = stage.communicate(timeout=120)
        self.assertEqual(stage.returncode, 2)
        self.assertIn("the install request for %s is already written at %s; stage this build tomorrow"
                      % (self.today(), self.request()), err)
        self.assertFalse(os.path.exists(self.build(self.feature)))
        self.assertIn("## Build %s" % self.base, self.read(self.request()).decode().split("\n"))


class UserOwnedPaths(Fixture):
    """Criterion 3: no run changes a user-owned path, runs no checkout side effect and keeps other worktrees."""

    def snapshot(self):
        """Every path in the working tree (but .git and the output folder), the outside folder and HOME."""
        entries = {}
        output = os.path.join(self.repo, ".plans", "hook-builds")
        for top in (self.repo, self.outside, self.home):
            for folder, dirs, names in os.walk(top):
                dirs[:] = [d for d in dirs if os.path.join(folder, d) not in (os.path.join(self.repo, ".git"), output)]
                entries[folder] = ("dir", stat.S_IMODE(os.lstat(folder).st_mode))
                for name in names + [d for d in dirs if os.path.islink(os.path.join(folder, d))]:
                    path = os.path.join(folder, name)
                    info = os.lstat(path)
                    if stat.S_ISLNK(info.st_mode):
                        entries[path] = ("link", os.readlink(path))
                    else:
                        entries[path] = ("file", stat.S_IMODE(info.st_mode), sha256(self.read(path)))
        return entries

    def registrations(self):
        return sorted(os.listdir(os.path.join(self.repo, ".git", "worktrees")))

    def redirect(self, link, target):
        output = os.path.join(self.repo, ".plans", "hook-builds")
        if os.path.islink(output):
            os.remove(output)
        else:
            shutil.rmtree(output, True)
        if link == output:
            os.symlink(target, output)
        else:
            os.makedirs(output)
            os.symlink(target, link)

    def git_state(self):
        """The live fixture repository's config, refs, HEAD and worktree registrations, every file's bytes."""
        git_dir = os.path.join(self.repo, ".git")
        state = {}
        for name in ("config", "HEAD", "packed-refs"):
            path = os.path.join(git_dir, name)
            state[name] = self.read(path) if os.path.exists(path) else None
        for top in ("refs", "worktrees"):
            for folder, dirs, names in os.walk(os.path.join(git_dir, top)):
                state[os.path.relpath(folder, git_dir)] = "dir"
                for name in names:
                    path = os.path.join(folder, name)
                    state[os.path.relpath(path, git_dir)] = self.read(path)
        return state

    def test_no_git_call_overrides_hooks_or_writes_the_live_repository(self):
        log = os.path.join(self.tmp, "git-calls.jsonl")
        wrapper = os.path.join(self.tmp, "logging-bin")
        os.makedirs(wrapper)
        self.write(os.path.join(wrapper, "git"), LOGGING_GIT.format(python=sys.executable, log=log,
                                                                    git=shutil.which("git")), 0o755)
        self.env["PATH"] = wrapper + os.pathsep + self.env["PATH"]
        self.passed(self.base)
        before = self.git_state()
        self.stage(self.base)
        self.make_request()
        self.assertEqual(self.git_state(), before)
        with open(log) as f:
            calls = [json.loads(line) for line in f]
        self.assertTrue(calls, "the script made no git call through PATH")
        for call in calls:
            text = json.dumps(call).lower()
            self.assertNotIn("hookspath", text, call)
            required = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_NO_REPLACE_OBJECTS": "1",
                        "GIT_NO_LAZY_FETCH": "1"}
            self.assertEqual({k: call["env"].get(k) for k in required}, required, call)

    def test_the_entry_point_reads_no_pause_from_the_environment(self):
        self.passed(self.base)
        for point in ("after-checkout", "before-publish", "request-locked"):
            self.go(point)
        env = dict(self.env, STAGE_HOOK_BUILD_TEST_PAUSE=self.pause)
        for args in ([self.base], ["--request"]):
            result = subprocess.run([script] + args, cwd=self.repo, env=env, capture_output=True, text=True,
                                    timeout=120)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(n for n in os.listdir(self.pause) if n.endswith(".reached")), [])

    def test_a_day_folder_swapped_for_a_symlink_mid_run_is_never_followed(self):
        """While a run is paused, its day folder is moved aside and replaced by a symlink to the live .claude/hooks;
        the run goes on writing only into the folder it opened."""
        self.passed(self.base)
        self.go("before-publish")
        cases = [("stage", "after-checkout", None, [self.base], self.base),
                 ("request", "request-locked", lambda: self.stage(self.base), ["--request"], "install-request.md")]
        for name, point, prepare, args, written in cases:
            with self.subTest(name):
                shutil.rmtree(self.day(), True)
                if prepare:
                    prepare()
                before = self.snapshot()
                process = self.start(*args, pause=True)
                self.reach(process, point)
                moved = self.day() + ".moved"
                os.rename(self.day(), moved)
                os.symlink(self.live(".claude/hooks"), self.day())
                try:
                    self.go(point)
                    out, err = process.communicate(timeout=120)
                    self.assertEqual(self.snapshot(), before)
                    self.assertEqual(process.returncode, 0, err)
                    self.assertTrue(os.path.lexists(os.path.join(moved, written)), "the run lost its day folder")
                finally:
                    os.remove(self.day())
                    os.rename(moved, self.day())

    def test_no_run_changes_a_user_owned_path(self):
        unpassed = lambda: self.set_gh(statuses={self.feature: [self.status()]}, permissions={"qa-admin": "admin"})
        failing_gh = lambda: self.write(self.gh_fail, "gh: HTTP 502\n")
        no_failure = lambda: os.path.exists(self.gh_fail) and os.remove(self.gh_fail)
        passed = lambda: self.passed(self.base, self.feature)
        output = os.path.join(self.repo, ".plans", "hook-builds")
        symlink = "is a symlink or leaves .plans/hook-builds"
        kinds = [
            ("request with nothing staged", None, lambda: self.run_script("--request"), 2, "no hook build is staged"),
            ("unpassed commit", unpassed, lambda: self.run_script(self.base), 2, "has no qa/pass status"),
            ("unknown commit", passed, lambda: self.run_script("no-such-commit"), 2, "is not a commit"),
            ("gh failure", failing_gh, lambda: self.run_script(self.base), 3, "gh: HTTP 502"),
            ("dirty worktree", no_failure, self.dirty_run, 2, "is dirty"),
            ("stage", None, lambda: self.run_script(self.base), 0, ""),
            ("restage", None, lambda: self.run_script(self.base), 2, "is already staged at"),
            ("request", None, lambda: self.run_script("--request"), 0, ""),
            ("second request", None, lambda: self.run_script("--request"), 2, "already exists at"),
            ("stage after the request", None, lambda: self.run_script(self.feature), 2, "is already written at"),
            ("output links to the hooks: stage", lambda: self.redirect(output, self.live(".claude/hooks")),
             lambda: self.run_script(self.feature), 2, symlink),
            ("output links to the hooks: request", None, lambda: self.run_script("--request"), 2, symlink),
            ("day links outside: stage", lambda: self.redirect(self.day(), self.outside),
             lambda: self.run_script(self.feature), 2, symlink),
            ("day links outside: request", None, lambda: self.run_script("--request"), 2, symlink),
        ]
        registrations = self.registrations()
        for name, prepare, run, code, message in kinds:
            with self.subTest(name):
                if prepare:
                    prepare()
                before = self.snapshot()
                result = run()
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertIn(message, result.stderr)
                self.assertEqual(self.snapshot(), before)
                self.assertFalse(os.path.exists(self.marker), "a checkout side effect ran")
                worktrees = self.worktrees()
                self.assertIn(self.second, worktrees)
                self.assertIn(self.stale, worktrees)
                self.assertEqual(self.registrations(), registrations)


class Refusals(Fixture):
    """Criterion 4: a commit QA has not passed, an unknown commit or a dirty scratch worktree is refused."""

    def test_a_commit_qa_has_not_passed_is_refused(self):
        admin = {"qa-admin": "admin", "dev": "write"}
        newest = "the newest qa/pass status of commit %s in %s " % (self.base, SLUG)
        cases = {
            "no status": ({}, "commit %s has no qa/pass status in %s" % (self.base, SLUG)),
            "another context": ({self.base: [self.status(context="qa/other")]}, "has no qa/pass status"),
            "status on another commit": ({self.feature: [self.status()]}, "has no qa/pass status"),
            "newest is a failure": ({self.base: [self.status("success"),
                                                 self.status("failure", at="2026-11-25T11:00:00Z")]},
                                    newest + "is failure, not success"),
            "pending": ({self.base: [self.status("pending")]}, newest + "is pending, not success"),
            "creator can only write": ({self.base: [self.status(login="dev")]},
                                       newest + "was created by dev, who has write permission, not admin"),
            "creator is not a collaborator": ({self.base: [self.status(login="stranger")]},
                                              newest + "was created by stranger, who has none permission, not admin"),
        }
        for name, (statuses, cause) in cases.items():
            with self.subTest(name):
                self.set_gh(statuses=statuses, permissions=admin)
                result = self.run_script(self.base)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(cause, result.stderr)
                self.assertIn("QA publishes it with " + PUBLISH % self.base, result.stderr)
                self.assertFalse(os.path.exists(self.build(self.base)))

    def test_a_build_swapped_before_publishing_is_refused(self):
        self.passed(self.base)
        self.go("after-checkout")
        process = self.start(self.base, pause=True)
        self.reach(process, "before-publish")
        temporary = os.path.join(self.day(), ".tmp-" + self.base)
        swapped = temporary + ".swap"
        shutil.copytree(temporary, swapped, symlinks=True)
        with open(os.path.join(swapped, "files", ".claude/hooks/lib/common.sh"), "a") as f:
            f.write("swapped\n")
        shutil.rmtree(temporary)
        os.rename(swapped, temporary)
        self.go("before-publish")
        out, err = process.communicate(timeout=120)
        self.assertEqual(process.returncode, 2, err)
        self.assertIn("the published build of %s does not match its tree" % self.base, err)
        self.assertFalse(os.path.exists(self.build(self.base)))

    def test_a_path_with_a_control_character_is_refused(self):
        self.passed(self.newline)
        result = self.run_script(self.newline)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("the build of %s has a path with a control character: %r" % (self.newline, NEWLINE_PATH),
                      result.stderr)
        self.assertFalse(os.path.exists(self.build(self.newline)))

    def test_a_build_with_an_unsafe_symlink_is_refused(self):
        for name, (links, reason) in sorted(UNSAFE_LINKS.items()):
            with self.subTest(name):
                sha = self.unsafe[name]
                self.passed(sha)
                result = self.run_script(sha)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("the build of %s has an unsafe symlink" % sha, result.stderr)
                self.assertIn(reason, result.stderr)
                self.assertFalse(os.path.exists(self.build(sha)))

    def test_a_checkout_that_differs_from_the_commit_tree_is_refused(self):
        self.passed(self.crlf)
        result = self.run_script(self.crlf)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("the scratch checkout of %s does not match its tree" % self.crlf, result.stderr)
        self.assertFalse(os.path.exists(self.build(self.crlf)))

    def test_a_dirty_scratch_worktree_is_refused(self):
        before = self.worktrees()
        self.passed(self.base)
        result = self.dirty_run()
        self.assertEqual(result.returncode, 2)
        self.assertIn("the scratch worktree of %s is dirty: ?? stray.txt" % self.base, result.stderr)
        self.assertFalse(os.path.exists(self.build(self.base)))
        self.assertEqual(self.worktrees(), before)

    def test_a_missing_refs_remotes_origin_main_is_refused(self):
        os.remove(os.path.join(self.repo, ".git", "refs", "remotes", "origin", "main"))
        self.write(os.path.join(self.repo, ".git", "refs", "tags", "origin", "main"), self.base + "\n")
        self.passed(self.base)
        for args in ([self.base], ["--request"]):
            with self.subTest(args[0]):
                result = self.run_script(*args)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("refs/remotes/origin/main is missing", result.stderr)
                self.assertFalse(os.path.exists(self.build(self.base)))

    def test_a_missing_object_is_refused_naming_it(self):
        oid = self.git("ls-tree", self.feature, "--", ".claude/hooks/new.sh").split()[2]
        os.remove(os.path.join(self.repo, ".git", "objects", oid[:2], oid[2:]))
        self.passed(self.feature)
        result = self.run_script(self.feature)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("object %s (.claude/hooks/new.sh) of commit %s is missing" % (oid, self.feature), result.stderr)
        self.assertFalse(os.path.exists(self.build(self.feature)))

    def test_an_unknown_commit_is_refused(self):
        result = self.run_script("no-such-commit")
        self.assertEqual(result.returncode, 2)
        self.assertIn("no-such-commit is not a commit", result.stderr)


class SkillText(unittest.TestCase):
    """Criterion 5: both copies of the skill name the script for staging and for the request."""

    def test_the_skill_names_the_script(self):
        for path in SKILLS:
            with self.subTest(path):
                with open(os.path.join(ROOT, path), encoding="utf-8") as f:
                    steps = f.read().split("\n## Steps\n", 1)[1]
                start = steps.index("4. **Decide the remedy at the right level")
                end = steps.index("\n5. **Apply the changes", start)
                text = " ".join(steps[start:end].split())
                self.assertIn("`.claude/scripts/stage-hook-build.sh <commit>`", text)
                self.assertIn("`.claude/scripts/stage-hook-build.sh --request`", text)
                self.assertIn("the install itself stays the product owner's", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
