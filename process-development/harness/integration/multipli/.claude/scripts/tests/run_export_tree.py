"""Tests for ../export-tree.sh (#2480). Every behavior test builds a throwaway git repository under the system
temporary folder and runs export-tree.sh in it as a subprocess, so no behavior test touches the live checkout; the
module checks at its end that the live checkout's `git status` is unchanged. The jscpd tests put a fake `jscpd` first
on PATH, except class RealJscpd, which runs the real jscpd 5.4.2 and fails (never skips) when it isn't that version.
Class Documents reads the live checkout's three documents (criterion 6).

Usage: python3 -I -B run_export_tree.py [path/to/export-tree.sh]   (default: ../export-tree.sh)
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

here = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True  # no __pycache__ in the tree, as export-tree.sh's -B

if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
    script = os.path.abspath(sys.argv.pop(1))
else:
    script = os.path.abspath(os.path.join(here, "..", "export-tree.sh"))
ROOT = os.path.abspath(os.path.join(here, "..", "..", ".."))  # the checkout the scripts are in
SKILL = ".claude/skills/domain-rule-testing/SKILL.md"
SKILL_MIRROR = ".github/skills/domain-rule-testing/SKILL.md"
DEVELOPER = ".process/roles/developer.md"
ARCHITECT = ".process/roles/architect.md"
CHECK_MIRRORS = ".claude/scripts/check-mirrors.sh"
COMMAND = ".claude/scripts/export-tree.sh HEAD --overlay --run dup-check"
OLD_STEP = "git archive HEAD | tar -x"
JSCPD_VERSION = "jscpd 5.4.2"
CONFIG = {"path": ["web/src"], "format": ["typescript"], "minTokens": 50, "minLines": 5,
          "baseline": ".jscpd-baseline.json", "failOnNewClones": 0, "reporters": ["console"],
          "ignore": ["**/node_modules/**"], "gitignore": False, "absolute": False}
DUPLICATE = """export function same(items: number[]): number {
  let total = 0;
  for (const item of items) {
    if (item > 10) {
      total += item * 2;
    } else {
      total -= item;
    }
  }
  return total + items.length;
}
"""
BASELINE = '{"version": 1, "fingerprints": {"d20efe5332453b75": 1}}\n'  # records the clone of two DUPLICATE files
CHECKER_VARIABLES = ["HOME", "TMPDIR", "XDG_CACHE_HOME", "npm_config_cache", "JSCPD_CACHE_DIR"]
FAKE = '''#!{python} -B
import json, os, sys
if sys.argv[1:] == ["--version"]:
    print({version!r})
    sys.exit(0)
wrote = []
for name in {names!r}:
    folder = os.environ.get(name)
    if folder:
        path = os.path.join(folder, "fake-wrote-" + name)
        with open(path, "w") as handle:
            handle.write(name)
        wrote.append(path)
with open("../../jscpd-call.json", "w") as handle:
    json.dump({{"argv": sys.argv[1:], "cwd": os.getcwd(), "wrote": wrote,
               "env": {{name: os.environ.get(name) for name in {names!r}}}}}, handle)
sys.stdout.write({output!r})
sys.exit({code})
'''
CLEAN = "No duplicates found.\nFound 0 clones.\n"
THREE = "Clone found (typescript)\n - a.ts [1:1 - 11:2]\n" * 3 + "Found 3 clones.\n"
GIT_ENV = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
GIT_ENV.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"})


def live_status():
    return subprocess.run(["git", "-C", ROOT, "--no-optional-locks", "status", "--porcelain=v1", "-uall", "-z"],
                          capture_output=True, check=True).stdout


_live = []


def setUpModule():
    _live.append(live_status())


def tearDownModule():
    if _live and live_status() != _live[0]:
        raise AssertionError("the live checkout's git status changed during the run")


def snapshot(top):
    """Every path under top (not following links) with its kind, size and mtime; '.' is top itself."""
    found = {}
    if not os.path.lexists(top):
        return found
    info = os.lstat(top)
    found["."] = (stat.S_IFMT(info.st_mode), info.st_size, info.st_mtime_ns)
    for folder, names, files in os.walk(top, followlinks=False):
        for name in names + files:
            path = os.path.join(folder, name)
            info = os.lstat(path)
            found[os.path.relpath(path, top)] = (stat.S_IFMT(info.st_mode), info.st_size, info.st_mtime_ns)
    return found


def without(listing, prefix):
    """The listing minus the root entry and the paths at or under prefix."""
    return {key: value for key, value in listing.items()
            if key != "." and key != prefix and not key.startswith(prefix + os.sep)}


def tree_files(top):
    """Every file and link under top: path -> ('file', bytes, executable) or ('link', target)."""
    found = {}
    for folder, names, files in os.walk(top, followlinks=False):
        for name in names + files:
            path = os.path.join(folder, name)
            rel = os.path.relpath(path, top)
            if os.path.islink(path):
                found[rel] = ("link", os.readlink(path))
            elif os.path.isfile(path):
                with open(path, "rb") as handle:
                    found[rel] = ("file", handle.read(), bool(os.lstat(path).st_mode & 0o111))
    return found


def read_lines(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read().splitlines()


class Repo:
    """A throwaway git repository."""

    def __init__(self, path):
        self.path = path
        os.mkdir(path)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.com")
        self.git("config", "commit.gpgsign", "false")

    def git(self, *args, raw=False):
        done = subprocess.run(["git", "-C", self.path] + list(args), capture_output=True, env=GIT_ENV, check=True)
        return done.stdout if raw else done.stdout.decode("utf-8", "surrogateescape").strip()

    def put(self, path, content="x\n", kind="file"):
        full = os.path.join(self.path, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        if os.path.lexists(full):
            os.unlink(full)
        if kind == "link":
            os.symlink(content, full)
            return
        with open(full, "wb") as handle:
            handle.write(content if isinstance(content, bytes) else content.encode())
        os.chmod(full, 0o755 if kind == "exec" else 0o644)

    def commit(self, message="c"):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def ls_tree(self, sha):
        """path -> mode for every tracked entry at sha."""
        out = self.git("ls-tree", "-r", "-z", "--full-tree", sha, raw=True)
        found = {}
        for record in filter(None, out.split(b"\0")):
            head, path = record.split(b"\t", 1)
            found[path.decode()] = head.split()[0].decode()
        return found

    def blob(self, sha, path):
        return self.git("cat-file", "blob", "%s:%s" % (sha, path), raw=True)

    def status(self):
        return self.git("--no-optional-locks", "status", "--porcelain=v1", "-uall", "-z", raw=True)


class Result:
    def __init__(self, done):
        self.code = done.returncode
        self.out = done.stdout.decode("utf-8", "replace")
        self.err = done.stderr.decode("utf-8", "replace")

    def value(self, prefix):
        for line in self.out.splitlines():
            if line.startswith(prefix + ": "):
                return line[len(prefix) + 2:]
        return None

    @property
    def scratch(self):
        return os.path.dirname(self.value("export"))

    @property
    def export(self):
        return self.value("export")

    def manifest(self):
        found = {"copied": set(), "added": set(), "deleted": set(), "skipped": set()}
        for line in read_lines(os.path.join(self.scratch, "manifest.tsv")):
            action, path = line.split("\t", 1)
            found[action].add(path)
        return found


class Base(unittest.TestCase):
    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp(prefix="export-tree-test-"))
        self.addCleanup(self.remove_base)
        for name in ("tmp", "outside", "home", "out"):
            os.mkdir(os.path.join(self.base, name))
        self.tmp = os.path.join(self.base, "tmp")  # the TMPDIR the script under test sees
        self.outside = os.path.join(self.base, "outside")  # a sentinel folder no run may change
        os.mkdir(os.path.join(self.base, "pybin"))  # python3 as this run's interpreter, not macOS's /usr/bin shim
        os.symlink(sys.executable, os.path.join(self.base, "pybin", "python3"))
        self.repo = self.new_repo("repo")

    def search_path(self):
        return os.path.join(self.base, "pybin") + os.pathsep + os.environ["PATH"]

    def remove_base(self):
        for folder, names, _ in os.walk(self.base):
            for name in names:
                path = os.path.join(folder, name)
                if not os.path.islink(path):
                    os.chmod(path, 0o700)
        shutil.rmtree(self.base)

    def new_repo(self, name):
        return Repo(os.path.join(self.base, name))

    def env(self, **extra):
        env = dict(GIT_ENV)
        env.update({"TMPDIR": self.tmp, "HOME": os.path.join(self.base, "home"), "PATH": self.search_path()})
        for key, value in extra.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        return env

    def run_script(self, *args, repo=None, **extra):
        done = subprocess.run(["bash", script] + list(args), cwd=(repo or self.repo).path, env=self.env(**extra),
                              capture_output=True)
        return Result(done)

    def ok(self, *args, **extra):
        result = self.run_script(*args, **extra)
        self.assertEqual(result.code, 0, result.err + result.out)
        return result

    def refused(self, cause, *args, **extra):
        result = self.run_script(*args, **extra)
        self.assertEqual(result.code, 2, result.err + result.out)
        self.assertIn(cause if cause.startswith("usage") else "refused: " + cause, result.err)
        return result

    def sentinel(self, folder=None, content="sentinel"):
        folder = folder or self.outside
        with open(os.path.join(folder, "keep.txt"), "w") as handle:
            handle.write(content)
        return folder

    def fake_bin(self, output=CLEAN, code=0, version=JSCPD_VERSION):
        folder = os.path.join(self.base, "fakebin%d" % len(os.listdir(self.base)))
        os.mkdir(folder)
        path = os.path.join(folder, "jscpd")
        with open(path, "w") as handle:
            handle.write(FAKE.format(python=sys.executable, version=version, names=CHECKER_VARIABLES, output=output,
                                     code=code))
        os.chmod(path, 0o755)
        return folder + os.pathsep + self.search_path()

    def tools_only_path(self):
        folder = os.path.join(self.base, "tools%d" % len(os.listdir(self.base)))
        os.mkdir(folder)
        for name, target in (("git", shutil.which("git")), ("bash", shutil.which("bash")),
                             ("dirname", shutil.which("dirname")), ("python3", sys.executable)):
            os.symlink(target, os.path.join(folder, name))
        return folder


class ExportCommit(Base):
    """Criterion 1: the commit's tracked files, byte exact, in a new scratch folder."""

    def test_export_matches_ls_tree_of_a_commit_other_than_head(self):
        self.repo.put("a.txt", b"one\r\n\x00\xff\n")
        self.repo.put("bin/run.sh", "#!/bin/sh\n", "exec")
        self.repo.put("ln", "a.txt", "link")
        self.repo.put("dir/sub/x.txt", "x")
        old = self.repo.commit("old")
        self.repo.put("a.txt", "changed")
        self.repo.put("z.txt", "new")
        self.repo.commit("head")
        result = self.ok(old)
        files = tree_files(result.export)
        self.assertEqual(set(files), set(self.repo.ls_tree(old)))
        for path, mode in self.repo.ls_tree(old).items():
            if mode == "120000":
                self.assertEqual(files[path], ("link", self.repo.blob(old, path).decode()))
            else:
                self.assertEqual(files[path][1], self.repo.blob(old, path), path)
                self.assertEqual(files[path][2], mode == "100755", path)

    def test_prints_a_new_scratch_folder_with_export_and_manifest(self):
        self.repo.put("a.txt")
        self.repo.commit()
        first, second = self.ok("HEAD"), self.ok("HEAD")
        self.assertEqual(os.path.dirname(first.scratch), self.tmp)
        self.assertRegex(os.path.basename(first.scratch), r"^export-tree-[0-9a-f]{16}$")
        self.assertEqual(first.value("manifest"), os.path.join(first.scratch, "manifest.tsv"))
        self.assertTrue(os.path.isdir(first.export) and os.path.isfile(first.value("manifest")))
        self.assertNotEqual(first.scratch, second.scratch)

    def test_gitattributes_export_attributes_change_nothing(self):
        self.repo.put(".gitattributes", "ignored.txt export-ignore\nstamped.txt export-subst\n")
        self.repo.put("ignored.txt", "kept\n")
        self.repo.put("stamped.txt", "$Format:%H$\n")
        sha = self.repo.commit()
        files = tree_files(self.ok(sha).export)
        self.assertEqual(files["ignored.txt"][1], b"kept\n")
        self.assertEqual(files["stamped.txt"][1], b"$Format:%H$\n")


class OverlayFolders(Base):
    """Criterion 1: the overlay's changed and new files, and untracked folders the agent didn't create."""

    def setUp(self):
        super().setUp()
        self.repo.put("README.md", "old\n")
        self.repo.put("src/a.txt", "a\n")
        self.repo.commit()
        self.repo.put("README.md", "changed\n")
        self.repo.put("src/new.txt", "new in a tracked folder\n")
        self.repo.put("root-new.txt", "new at the root\n")
        self.repo.put("newdir/f.txt", "new root folder\n")
        self.repo.put("src/nested/g.txt", "new nested folder\n")

    def test_overlay_copies_modified_and_new_files_in_tracked_folders(self):
        files = tree_files(self.ok("HEAD", "--overlay").export)
        self.assertEqual(files["README.md"][1], b"changed\n")
        self.assertEqual(files["src/new.txt"][1], b"new in a tracked folder\n")
        self.assertEqual(files["root-new.txt"][1], b"new at the root\n")

    def test_new_folders_are_left_out_and_listed_skipped(self):
        result = self.ok("HEAD", "--overlay")
        files = tree_files(result.export)
        self.assertNotIn("newdir/f.txt", files)
        self.assertNotIn("src/nested/g.txt", files)
        self.assertEqual(result.manifest()["skipped"], {"newdir/f.txt", "src/nested/g.txt"})

    def test_add_includes_the_folders_an_agent_created(self):
        result = self.ok("HEAD", "--overlay", "--add", "newdir", "--add", "src/nested")
        files = tree_files(result.export)
        self.assertEqual(files["newdir/f.txt"][1], b"new root folder\n")
        self.assertEqual(files["src/nested/g.txt"][1], b"new nested folder\n")
        self.assertEqual(result.manifest()["skipped"], set())

    def test_add_names_a_parent_folder(self):
        result = self.ok("HEAD", "--overlay", "--add", "src")
        self.assertIn("src/nested/g.txt", tree_files(result.export))
        self.assertNotIn("newdir/f.txt", tree_files(result.export))

    def test_add_honors_equivalent_relative_folders(self):
        for spelling, expected in (("./newdir", {"newdir/f.txt"}), (".", {"newdir/f.txt", "src/nested/g.txt"})):
            with self.subTest(spelling):
                result = self.ok("HEAD", "--overlay", "--add", spelling)
                self.assertLessEqual(expected, set(tree_files(result.export)))


class FileBecomesFolder(Base):
    """Criterion 1: the commit's file `p`, deleted, with the working tree's new folder `p`."""

    def setUp(self):
        super().setUp()
        self.repo.put("p", "file\n")
        self.repo.commit()
        self.repo.git("rm", "-q", "p")
        self.repo.put("p/new.txt", "new\n")
        self.before = (self.repo.status(), snapshot(self.repo.path))

    def test_without_add_the_new_folder_is_skipped(self):
        result = self.ok("HEAD", "--overlay")
        self.assertNotIn("p", tree_files(result.export))
        self.assertEqual(result.manifest()["deleted"], {"p"})
        self.assertEqual(result.manifest()["skipped"], {"p/new.txt"})
        self.assertEqual(self.before, (self.repo.status(), snapshot(self.repo.path)))

    def test_with_add_the_folder_holds_the_new_file(self):
        result = self.ok("HEAD", "--overlay", "--add", "p")
        self.assertEqual(tree_files(result.export)["p/new.txt"][1], b"new\n")
        self.assertTrue(os.path.isdir(os.path.join(result.export, "p")))
        self.assertEqual(result.manifest()["deleted"], {"p"})
        self.assertEqual(result.manifest()["added"], {"p/new.txt"})
        self.assertEqual(self.before, (self.repo.status(), snapshot(self.repo.path)))


class Manifest(Base):
    """Criterion 2: the manifest lists what was copied, added and deleted."""

    def setUp(self):
        super().setUp()
        for name in "abcd":
            self.repo.put(name + ".txt", name + "\n")
        self.repo.put("keep.txt", "keep\n")
        self.sha = self.repo.commit()

    def test_copied_equals_the_commit_tree_without_overlay(self):
        self.repo.put("a.txt", "changed\n")
        manifest = self.ok(self.sha).manifest()
        self.assertEqual(manifest["copied"], set(self.repo.ls_tree(self.sha)))
        self.assertEqual((manifest["added"], manifest["deleted"], manifest["skipped"]), (set(), set(), set()))

    def test_a_removed_file_is_absent_and_listed_deleted(self):
        self.repo.git("rm", "-q", "b.txt")
        os.unlink(os.path.join(self.repo.path, "d.txt"))
        self.repo.put("a.txt", "changed\n")
        self.repo.put("f.txt", "new\n")
        result = self.ok("HEAD", "--overlay")
        files = tree_files(result.export)
        self.assertFalse({"b.txt", "d.txt"} & set(files))
        manifest = result.manifest()
        self.assertEqual(manifest["deleted"], {"b.txt", "d.txt"})
        self.assertEqual(manifest["added"], {"a.txt", "f.txt"})
        self.assertEqual(manifest["copied"], {"c.txt", "keep.txt"})

    def test_a_renamed_file_is_present_only_at_its_new_path(self):
        self.repo.git("mv", "c.txt", "renamed.txt")
        result = self.ok("HEAD", "--overlay")
        files = tree_files(result.export)
        self.assertNotIn("c.txt", files)
        self.assertEqual(files["renamed.txt"][1], b"c\n")
        self.assertEqual(result.manifest()["deleted"], {"c.txt"})
        self.assertEqual(result.manifest()["added"], {"renamed.txt"})

    def test_recreated_files_hold_the_working_trees_bytes(self):
        self.repo.git("rm", "-q", "a.txt")
        self.repo.put("a.txt", "recreated\n")
        self.repo.git("mv", "b.txt", "moved.txt")
        self.repo.put("b.txt", "old path recreated\n")
        result = self.ok("HEAD", "--overlay")
        files = tree_files(result.export)
        self.assertEqual(files["a.txt"][1], b"recreated\n")
        self.assertEqual(files["b.txt"][1], b"old path recreated\n")
        self.assertEqual(files["moved.txt"][1], b"b\n")
        self.assertEqual(result.manifest()["deleted"], set())
        self.assertLessEqual({"a.txt", "b.txt", "moved.txt"}, result.manifest()["added"])


class ImplicitDeletions(Base):
    """Criterion 2: an older commit's folder replaced by a file lists the folder's files deleted."""

    def test_replaced_folder_modified_file_and_symlink_swap(self):
        self.repo.put("p/old.txt", "old\n")
        self.repo.put("p/sub/two.txt", "two\n")
        self.repo.put("m.txt", "m\n")
        self.repo.put("t.txt", "t\n")
        old = self.repo.commit("old")
        self.repo.git("rm", "-r", "-q", "p")
        self.repo.commit("head")
        self.repo.put("p", "now a file\n")
        self.repo.put("m.txt", "modified\n")
        self.repo.put("t.txt", "m.txt", "link")
        result = self.ok(old, "--overlay")
        files = tree_files(result.export)
        self.assertEqual(files["p"][1], b"now a file\n")
        self.assertFalse({"p/old.txt", "p/sub/two.txt"} & set(files))
        self.assertEqual(files["m.txt"][1], b"modified\n")
        self.assertEqual(files["t.txt"], ("link", "m.txt"))
        manifest = result.manifest()
        self.assertEqual(manifest["deleted"], {"p/old.txt", "p/sub/two.txt"})
        self.assertEqual(manifest["added"], {"p", "m.txt", "t.txt"})


class Confinement(Base):
    """Criterion 3: the live tree's git status is unchanged and nothing is written outside the scratch folder."""

    def mixed_changes(self):
        for name in "abcde":
            self.repo.put(name + ".txt", name + "\n")
        self.repo.commit()
        self.repo.put("a.txt", "staged change\n")
        self.repo.git("add", "a.txt")
        self.repo.put("b.txt", "unstaged change\n")
        self.repo.git("rm", "-q", "c.txt")
        os.unlink(os.path.join(self.repo.path, "d.txt"))
        self.repo.git("mv", "e.txt", "renamed.txt")
        self.repo.put("untracked.txt", "u\n")

    def state(self):
        index = os.path.join(self.repo.path, ".git", "index")
        with open(index, "rb") as handle:
            return (self.repo.status(), handle.read(), os.stat(index).st_mtime_ns, snapshot(self.repo.path),
                    without(snapshot(os.path.join(self.base, "out")), "scratch"))

    def test_status_index_and_listings_are_unchanged(self):
        self.mixed_changes()
        dest = os.path.join(self.base, "out", "scratch")
        before = self.state()
        self.ok("HEAD", "--overlay", "--dest", dest)
        self.assertEqual(before, self.state())
        self.assertTrue(os.path.isdir(os.path.join(dest, "export")))

    def test_a_tracked_symlink_replaced_by_a_regular_file(self):
        self.sentinel()
        self.repo.put("l", self.outside, "link")
        self.repo.commit()
        self.repo.put("l", "regular\n")
        before = snapshot(self.outside)
        result = self.ok("HEAD", "--overlay")
        self.assertEqual(tree_files(result.export)["l"][:2], ("file", b"regular\n"))
        self.assertEqual(snapshot(self.outside), before)

    def test_a_tracked_symlink_replaced_by_a_folder_with_a_new_file(self):
        self.repo.put("d", self.outside, "link")
        self.repo.commit()
        os.unlink(os.path.join(self.repo.path, "d"))
        self.repo.put("d/new.txt", "new\n")
        before = snapshot(self.outside)
        result = self.ok("HEAD", "--overlay", "--add", "d")
        self.assertTrue(os.path.isdir(os.path.join(result.export, "d")) and
                        not os.path.islink(os.path.join(result.export, "d")))
        self.assertEqual(tree_files(result.export)["d/new.txt"][1], b"new\n")
        self.assertEqual(snapshot(self.outside), before)
        self.assertEqual(os.listdir(self.outside), [])

    def test_a_tracked_symlink_to_a_file_deleted_in_the_working_tree(self):
        self.sentinel()
        self.repo.put("l", os.path.join(self.outside, "keep.txt"), "link")
        self.repo.commit()
        os.unlink(os.path.join(self.repo.path, "l"))
        before = snapshot(self.outside)
        result = self.ok("HEAD", "--overlay")
        self.assertFalse(os.path.lexists(os.path.join(result.export, "l")))
        self.assertEqual(snapshot(self.outside), before)

    def deletion_under_an_export_parent(self, kind):
        """The older commit holds `l` as a symlink to the sentinel, a file or nothing; HEAD holds `l/a`, deleted."""
        sentinel = self.sentinel()
        if kind == "link":
            self.repo.put("l", sentinel, "link")
        elif kind == "file":
            self.repo.put("l", "a file\n")
        self.repo.put("other.txt")
        old = self.repo.commit("old")
        if kind != "missing":
            self.repo.git("rm", "-q", "l")
        self.repo.put("l/a", "a\n")
        self.repo.commit("head")
        self.repo.git("rm", "-q", "l/a")
        before = snapshot(sentinel)
        result = self.ok(old, "--overlay")
        self.assertEqual(snapshot(sentinel), before)
        return result

    def test_a_deletion_under_a_symlink_parent_leaves_it(self):
        result = self.deletion_under_an_export_parent("link")
        self.assertEqual(os.readlink(os.path.join(result.export, "l")), self.outside)
        self.assertEqual(result.manifest()["copied"], {"l", "other.txt"})

    def test_a_deletion_under_a_file_parent_leaves_it(self):
        result = self.deletion_under_an_export_parent("file")
        self.assertEqual(tree_files(result.export)["l"][1], b"a file\n")

    def test_a_deletion_under_a_missing_parent_creates_nothing(self):
        result = self.deletion_under_an_export_parent("missing")
        self.assertFalse(os.path.lexists(os.path.join(result.export, "l")))

    def inside_checkout_refusal(self, *args, **extra):
        self.repo.put("a.txt")
        self.repo.commit()
        before = (self.repo.status(), snapshot(self.repo.path))
        self.refused("export folder inside the repository", "HEAD", *args, **extra)
        self.assertEqual(before, (self.repo.status(), snapshot(self.repo.path)))

    def test_dest_inside_the_checkout_is_refused(self):
        self.inside_checkout_refusal("--dest", os.path.join(self.repo.path, "scratch"))

    def test_dest_inside_the_git_folder_is_refused(self):
        self.inside_checkout_refusal("--dest", os.path.join(self.repo.path, ".git", "scratch"))

    def test_a_git_folder_ending_in_a_space_guards_the_destination(self):
        gitdir = os.path.join(self.base, "gitdir ")
        self.repo.git("init", "-q", "--separate-git-dir", gitdir)
        self.repo.put("a.txt")
        self.repo.commit()
        dest = os.path.join(gitdir, "scratch")
        self.refused("export folder inside the repository", "HEAD", "--dest", dest)
        self.assertFalse(os.path.lexists(dest))

    def test_a_checkout_ending_in_a_space_exports(self):
        repo = self.new_repo("repo ")
        repo.put("a.txt", "kept\n")
        repo.commit()
        result = self.run_script("HEAD", repo=repo)
        self.assertEqual(result.code, 0, result.err + result.out)
        self.assertEqual(tree_files(result.export)["a.txt"][1], b"kept\n")

    def test_tmpdir_inside_the_checkout_is_refused(self):
        os.mkdir(os.path.join(self.repo.path, "tmp"))
        self.inside_checkout_refusal(TMPDIR=os.path.join(self.repo.path, "tmp"))

    def test_a_tmpdir_with_a_dot_dot_after_a_symlink_creates_scratch_where_it_was_validated(self):
        self.repo.put("a.txt")
        self.repo.commit()
        os.makedirs(os.path.join(self.base, "other", "child"))
        os.symlink(os.path.join(self.base, "other", "child"), os.path.join(self.repo.path, "link"))
        before = snapshot(self.repo.path)
        result = self.ok("HEAD", TMPDIR=os.path.join(self.repo.path, "link", ".."))
        self.assertEqual(os.path.dirname(result.scratch), os.path.join(self.base, "other"))
        self.assertEqual(snapshot(self.repo.path), before)


class DupCheck(Base):
    """Criterion 4: --run dup-check, with a fake jscpd first on PATH."""

    def setUp(self):
        super().setUp()
        self.fill(self.repo)

    def fill(self, repo, config=CONFIG):
        repo.put("web/src/a.ts", "export const a = 1;\n")
        repo.put(".jscpd.json", json.dumps(config))
        repo.commit()

    def call(self, scratch):
        with open(os.path.join(scratch, "jscpd-call.json")) as handle:
            return json.load(handle)

    def confined_run(self, output, code, expected_code):
        dest = os.path.join(self.base, "out", "scratch")
        self.sentinel()
        before = (snapshot(self.repo.path), snapshot(self.outside), without(snapshot(os.path.join(self.base, "out")),
                                                                            "scratch"))
        result = self.run_script("HEAD", "--run", "dup-check", "--dest", dest, PATH=self.fake_bin(output, code))
        self.assertEqual(result.code, expected_code, result.err + result.out)
        self.assertIn("jscpd exit code: %d" % expected_code, result.out)
        after = (snapshot(self.repo.path), snapshot(self.outside), without(snapshot(os.path.join(self.base, "out")),
                                                                           "scratch"))
        self.assertEqual(before, after)
        record = self.call(dest)
        self.assertEqual(record["argv"], ["--config", "../.jscpd.json"])
        self.assertEqual(record["cwd"], os.path.join(dest, "export", "web"))
        return result

    def test_a_clean_run_prints_exit_code_clones_and_export(self):
        result = self.confined_run(CLEAN, 0, 0)
        lines = result.out.splitlines()
        self.assertEqual(lines[-3:], ["jscpd exit code: 0", "clones: 0", "export: " + result.export])

    def test_a_failing_run_exits_with_the_checkers_code(self):
        result = self.confined_run(THREE, 1, 1)
        lines = result.out.splitlines()
        self.assertEqual(lines[-3:], ["jscpd exit code: 1", "clones: 3", "export: " + result.export])
        self.assertIn("Found 3 clones.", result.out)

    def test_no_jscpd_on_path_is_refused_before_writing(self):
        dest = os.path.join(self.base, "out", "scratch")
        self.refused("jscpd is not on PATH", "HEAD", "--run", "dup-check", "--dest", dest, PATH=self.tools_only_path())
        self.assertFalse(os.path.lexists(dest))

    def test_a_wrong_jscpd_version_is_refused_before_writing(self):
        dest = os.path.join(self.base, "out", "scratch")
        self.refused("jscpd version", "HEAD", "--run", "dup-check", "--dest", dest,
                     PATH=self.fake_bin(version="jscpd 5.4.1"))
        self.assertFalse(os.path.lexists(dest))

    def test_jscpd_found_through_a_relative_path_entry_runs(self):
        fake = self.fake_bin().split(os.pathsep)[0]
        dest = os.path.join(self.base, "out", "scratch")
        relative = os.path.relpath(fake, self.repo.path) + os.pathsep + self.search_path()
        result = self.run_script("HEAD", "--run", "dup-check", "--dest", dest, PATH=relative)
        self.assertEqual(result.code, 0, result.err + result.out)
        self.assertEqual(self.call(dest)["cwd"], os.path.join(dest, "export", "web"))

    def test_web_removed_by_a_scheduled_parent_deletion_is_refused_before_writing(self):
        repo = self.new_repo("webfile")
        repo.put("web/a.ts")
        repo.put(".jscpd.json", json.dumps(CONFIG))
        old = repo.commit("old")
        repo.git("rm", "-r", "-q", "web")
        repo.put("web", "a file\n")
        repo.commit("head")
        os.unlink(os.path.join(repo.path, "web"))
        os.mkdir(os.path.join(repo.path, "web"))
        dest = os.path.join(self.base, "out", "scratch")
        self.refused("no web/ folder", old, "--overlay", "--run", "dup-check", "--dest", dest, repo=repo,
                     PATH=self.fake_bin())
        self.assertFalse(os.path.lexists(dest))

    def test_no_web_folder_is_refused_before_writing(self):
        repo = self.new_repo("noweb")
        repo.put("a.txt")
        repo.commit()
        dest = os.path.join(self.base, "out", "scratch")
        self.refused("no web/ folder", "HEAD", "--run", "dup-check", "--dest", dest, repo=repo,
                     PATH=self.fake_bin())
        self.assertFalse(os.path.lexists(dest))

    def test_an_untracked_web_folder_left_out_by_the_filter_is_refused_before_writing(self):
        repo = self.new_repo("skippedweb")
        repo.put("a.txt")
        repo.commit()
        repo.put("web/src/a.ts")
        dest = os.path.join(self.base, "out", "scratch")
        self.refused("no web/ folder", "HEAD", "--overlay", "--run", "dup-check", "--dest", dest, repo=repo,
                     PATH=self.fake_bin())
        self.assertFalse(os.path.lexists(dest))

    def test_an_overlay_replacing_web_with_a_symlink_is_refused(self):
        sentinel = self.sentinel()
        shutil.rmtree(os.path.join(self.repo.path, "web"))
        os.symlink(sentinel, os.path.join(self.repo.path, "web"))
        before = snapshot(sentinel)
        dest = os.path.join(self.base, "out", "scratch")
        self.refused("web/ does not resolve inside the export", "HEAD", "--overlay", "--run", "dup-check", "--dest",
                     dest, PATH=self.fake_bin())
        self.assertFalse(os.path.lexists(os.path.join(dest, "jscpd-call.json")))
        self.assertEqual(snapshot(sentinel), before)

    def fill_outside(self, files):
        for name in files:
            path = os.path.join(self.outside, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as handle:
                handle.write(name)

    def staged_folder_to_symlink(self, files):
        self.fill_outside(files)
        self.repo.git("rm", "-r", "-q", "web")
        os.symlink(self.outside, os.path.join(self.repo.path, "web"))
        self.repo.git("add", "web")
        before = snapshot(self.outside)
        dest = os.path.join(self.base, "out", "scratch")
        self.refused("web/ does not resolve inside the export", "HEAD", "--overlay", "--run", "dup-check", "--dest",
                     dest, PATH=self.fake_bin())
        self.assertEqual(os.readlink(os.path.join(dest, "export", "web")), self.outside)
        lines = read_lines(os.path.join(dest, "manifest.tsv"))
        self.assertIn("deleted\tweb/src/a.ts", lines)
        self.assertIn("added\tweb", lines)
        self.assertFalse(os.path.lexists(os.path.join(dest, "jscpd-call.json")))
        self.assertEqual(snapshot(self.outside), before)

    def test_a_staged_folder_to_symlink_to_an_empty_folder_is_refused(self):
        self.staged_folder_to_symlink([])

    def test_a_staged_folder_to_symlink_to_a_folder_with_files_is_refused(self):
        self.staged_folder_to_symlink(["one.txt", "two.txt", "src/a.ts"])

    def test_a_staged_folder_to_symlink_over_the_deleted_path_exports_the_link(self):
        self.fill_outside(["src/a.ts"])
        self.repo.git("rm", "-r", "-q", "web")
        os.symlink(self.outside, os.path.join(self.repo.path, "web"))
        self.repo.git("add", "web")
        before = snapshot(self.outside)
        result = self.ok("HEAD", "--overlay")
        self.assertEqual(os.readlink(os.path.join(result.export, "web")), self.outside)
        self.assertEqual((result.manifest()["added"], result.manifest()["deleted"]), ({"web"}, {"web/src/a.ts"}))
        self.assertEqual(snapshot(self.outside), before)

    def test_the_checker_writes_only_under_the_scratch_folder(self):
        sentinels = {name: os.path.join(self.base, "sentinel-" + name) for name in CHECKER_VARIABLES}
        for folder in sentinels.values():
            os.mkdir(folder)
        before = {name: snapshot(folder) for name, folder in sentinels.items()}
        dest = os.path.join(self.base, "dest")
        result = self.run_script("HEAD", "--run", "dup-check", "--dest", dest, PATH=self.fake_bin(), **sentinels)
        self.assertEqual(result.code, 0, result.err + result.out)
        record = self.call(dest)
        self.assertEqual({name: snapshot(folder) for name, folder in sentinels.items()}, before)
        self.assertEqual(sorted(os.path.basename(path)[len("fake-wrote-"):] for path in record["wrote"]),
                         sorted(CHECKER_VARIABLES))
        for path in record["wrote"]:
            self.assertTrue(path.startswith(os.path.join(dest, "checker") + os.sep), path)

    def test_a_config_that_writes_or_reads_elsewhere_is_refused(self):
        sentinel = self.sentinel()
        with open(os.path.join(self.outside, "outside.json"), "w") as handle:
            handle.write("{}")
        os.mkdir(os.path.join(self.outside, "sub"))
        cases = {
            "baseline through a symlink and dot-dot": ({"baseline": "link/../outside.json"},
                                                       {"link": os.path.join(self.outside, "sub")}),
            "output": ({"output": os.path.join(self.outside, "report")}, {}),
            "baseline outside": ({"baseline": "../../../outside.json"}, {}),
            "baseline symlink": ({"baseline": "link.json"},
                                 {"link.json": os.path.join(self.outside, "outside.json")}),
            "json reporter": ({"reporters": ["json"]},
                              {"report/jscpd-report.json": os.path.join(self.outside, "outside.json")}),
            "console and consoleFull": ({"reporters": ["console", "consoleFull"]}, {}),
            "updateBaseline": ({"updateBaseline": True}, {}),
        }
        for index, (name, (changes, links)) in enumerate(cases.items()):
            with self.subTest(name):
                repo = self.new_repo("config%d" % index)
                for path, target in links.items():
                    repo.put(path, target, "link")
                self.fill(repo, dict(CONFIG, **changes))
                before = snapshot(sentinel)
                dest = os.path.join(self.base, "out", "dest%d" % index)
                result = self.run_script("HEAD", "--run", "dup-check", "--dest", dest, repo=repo, PATH=self.fake_bin())
                self.assertEqual(result.code, 2, result.err + result.out)
                self.assertIn("refused: checker ", result.err)
                self.assertFalse(os.path.lexists(os.path.join(dest, "jscpd-call.json")))
                self.assertEqual(snapshot(sentinel), before)

    def test_the_cache_folder_variable_is_confined(self):
        sentinel = os.path.join(self.base, "cache-sentinel")
        os.mkdir(sentinel)
        dest = os.path.join(self.base, "dest")
        result = self.run_script("HEAD", "--run", "dup-check", "--dest", dest, PATH=self.fake_bin(),
                                 JSCPD_CACHE_DIR=sentinel)
        self.assertEqual(result.code, 0, result.err + result.out)
        self.assertEqual(os.listdir(sentinel), [])
        written = self.call(dest)["env"]["JSCPD_CACHE_DIR"]
        self.assertTrue(written.startswith(os.path.join(dest, "checker") + os.sep), written)

    def test_an_unreadable_clone_count_prints_unreadable_and_exits_three(self):
        outputs = {"no summary": "Clone found (typescript)\n",
                   "header count disagrees": "Clone found (typescript)\nClone found (typescript)\nFound 3 clones.\n"}
        for index, (name, output) in enumerate(outputs.items()):
            with self.subTest(name):
                result = self.run_script("HEAD", "--run", "dup-check", "--dest", os.path.join(self.base, "d%d" % index),
                                         PATH=self.fake_bin(output, 0))
                self.assertEqual(result.code, 3, result.err + result.out)
                self.assertIn("clones: unreadable (", result.out)


class RealJscpd(Base):
    """Criterion 4: the real jscpd 5.4.2 through --run dup-check. These fail, never skip, without that version."""

    def setUp(self):
        super().setUp()
        found = subprocess.run(["jscpd", "--version"], capture_output=True)
        self.assertEqual(found.stdout.decode().strip(), JSCPD_VERSION, "the real jscpd must be " + JSCPD_VERSION)
        self.repo.put(".jscpd.json", json.dumps(CONFIG))

    def run_checker(self, baseline=False):
        if not baseline:  # jscpd refuses failOnNewClones without a baseline
            self.repo.put(".jscpd.json", json.dumps({key: value for key, value in CONFIG.items()
                                                     if key not in ("baseline", "failOnNewClones")}))
        self.repo.commit()
        return self.run_script("HEAD", "--run", "dup-check")

    def test_no_duplicates(self):
        self.repo.put("web/src/a.ts", DUPLICATE)
        self.repo.put("web/src/b.ts", "export const other = 'different';\n")
        result = self.run_checker()
        self.assertEqual((result.code, result.value("clones")), (0, "0"), result.err + result.out)

    def test_two_duplicated_files(self):
        self.repo.put("web/src/a.ts", DUPLICATE)
        self.repo.put("web/src/b.ts", DUPLICATE)
        result = self.run_checker()
        self.assertEqual((result.code, result.value("clones")), (0, "1"), result.err + result.out)
        self.assertIsNone(result.value("new clones"))

    def test_a_populated_baseline_with_a_new_clone(self):
        for name in "abc":
            self.repo.put("web/src/%s.ts" % name, DUPLICATE)
        self.repo.put(".jscpd-baseline.json", BASELINE)
        result = self.run_checker(baseline=True)
        self.assertEqual(result.code, 1, result.err + result.out)
        self.assertEqual((result.value("clones"), result.value("new clones")), ("2", "1"), result.out)


class Refusals(Base):
    """Criterion 5: each refusal exits 2 before writing, naming its cause."""

    def setUp(self):
        super().setUp()
        self.repo.put("a.txt")
        self.repo.commit()

    def refusal_writes_nothing(self, cause, *args, **extra):
        tmp = os.path.realpath(extra.get("TMPDIR", self.tmp))
        os.chmod(tmp, 0o500)  # a write attempt would fail loudly
        before = snapshot(tmp)
        result = self.refused(cause, *args, **extra)
        self.assertEqual(snapshot(tmp), before)
        os.chmod(tmp, 0o700)
        return result

    def test_an_unknown_commit(self):
        self.refusal_writes_nothing("unknown commit: nosuchcommit", "nosuchcommit")

    def test_an_existing_export_folder_is_left_unchanged(self):
        dest = os.path.join(self.base, "out", "taken")
        os.mkdir(dest)
        self.sentinel(dest)
        before = snapshot(dest)
        self.refusal_writes_nothing("export folder exists: " + dest, "HEAD", "--dest", dest)
        self.assertEqual(snapshot(dest), before)

    def test_a_tracked_path_with_a_newline(self):
        self.repo.put("bad\nname.txt")
        self.repo.commit()
        self.refusal_writes_nothing("path with a newline", "HEAD")

    def test_an_untracked_path_with_a_newline_under_overlay(self):
        self.repo.put("bad\nname.txt")
        self.refusal_writes_nothing("path with a newline", "HEAD", "--overlay")

    def test_an_untracked_embedded_repository_with_a_newline_under_overlay(self):
        Repo(os.path.join(self.repo.path, "bad\nname"))
        self.refusal_writes_nothing("path with a newline", "HEAD", "--overlay")

    def test_an_add_folder_with_a_newline_in_a_canceled_component(self):
        self.refusal_writes_nothing("path with a newline", "HEAD", "--overlay", "--add", "bad\nname/..")

    def test_a_dest_with_a_newline(self):
        dest = os.path.join(self.base, "out", "new\nline")
        self.refusal_writes_nothing("path with a newline", "HEAD", "--dest", dest)
        self.assertFalse(os.path.lexists(dest))

    def test_a_tmpdir_with_a_newline(self):
        tmp = os.path.join(self.base, "t\nmp")
        os.mkdir(tmp)
        self.refusal_writes_nothing("path with a newline", "HEAD", TMPDIR=tmp)

    def test_a_tmpdir_symlink_to_a_folder_with_a_newline(self):
        target = os.path.join(self.base, "target\nfolder")
        os.mkdir(target)
        link = os.path.join(self.base, "link")
        os.symlink(target, link)
        self.refusal_writes_nothing("path with a newline", "HEAD", TMPDIR=link)
        self.assertEqual(os.listdir(target), [])

    def test_usage_errors(self):
        cases = {"an unknown option": ["HEAD", "--nope"], "an unknown --run value": ["HEAD", "--run", "other"],
                 "--add without --overlay": ["HEAD", "--add", "x"], "no commit": []}
        for name, args in cases.items():
            with self.subTest(name):
                self.refusal_writes_nothing("usage", *args)


class Documents(unittest.TestCase):
    """Criterion 6: the skill (both copies), the developer and the architect name the script; mirrors match."""

    def read(self, path):
        with open(os.path.join(ROOT, path), encoding="utf-8") as handle:
            return handle.read()

    def test_both_skill_copies_name_the_script_and_the_mirrors_match(self):
        for path in (SKILL, SKILL_MIRROR):
            text = self.read(path)
            self.assertIn(COMMAND, text, path)
            self.assertNotIn(OLD_STEP, text, path)
        done = subprocess.run(["bash", os.path.join(ROOT, CHECK_MIRRORS)], cwd=ROOT, capture_output=True)
        self.assertEqual(done.returncode, 0, done.stdout.decode() + done.stderr.decode())

    def test_developer_and_architect_name_the_skill_and_the_script(self):
        # The shared roles name no project command: they send the agent to the project's testing procedure and skill,
        # and the skill copies (tested above) name the script.
        for path, needed in ((DEVELOPER, "using the project's testing procedure"),
                             (ARCHITECT, "The project's testing skill supplies its export procedure")):
            self.assertIn(needed, " ".join(self.read(path).split()), path)


if __name__ == "__main__":
    unittest.main()
