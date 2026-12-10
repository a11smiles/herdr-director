"""Worker checkouts accept only exact commits and plain trees, and protected paths mount read-only."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.workspace import Refused, checkout, mount_checkout

ACTION = "b" * 64


class WorkspaceProvisioningTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "project"
        subprocess.run(["git", "init", "-q", self.repo], check=True)

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.repo, *args], text=True).strip()

    def commit(self, files):
        for name, content in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, tuple):
                path.symlink_to(content[0])
            else:
                path.write_text(content)
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@e.x", "commit", "-qm", "c")
        return self.git("rev-parse", "HEAD")

    def provision(self, revision, root="actions", **kw):
        return checkout(self.root / root, self.repo, "p", ACTION, revision, writable=kw.pop("writable", False), **kw)

    def test_identities_the_private_root_and_unsupported_objects_are_refused_before_a_tree_is_exposed(self):
        revision = self.commit({"a.txt": "a"})
        for action, rev in (("short", revision), (ACTION, "abc"), (ACTION.upper(), revision)):
            with self.subTest(action=action, rev=rev), self.assertRaisesRegex(Refused, "exact action and commit"):
                checkout(self.root / "x", self.repo, "p", action, rev, writable=False)
        shared = self.root / "shared"
        shared.mkdir(mode=0o755)
        shared.chmod(0o755)
        with self.assertRaisesRegex(Refused, "owner-private"):
            self.provision(revision, "shared")
        tree = self.git("rev-parse", "HEAD^{tree}")
        with self.assertRaisesRegex(Refused, "not a commit"):
            self.provision(tree)
        escaped = self.commit({"link": ("../../outside",)})
        with self.assertRaisesRegex(Refused, "symlink escapes"):
            self.provision(escaped, "second")
        self.git("rm", "-q", "link")
        blob = subprocess.check_output(["git", "-C", self.repo, "hash-object", "-w", "--stdin"], input="x", text=True).strip()
        sub = subprocess.check_output(["git", "-C", self.repo, "mktree"], input=f"100644 blob {blob}\tx\n", text=True).strip()
        for label, listing in (("top-level .git", f"100644 blob {blob}\t.git\n"),
                               ("nested mixed-case .GIT", f"040000 tree {sub}\t.GIT\n"),
                               ("submodule", f"160000 commit {'1' * 40}\tmod\n")):
            tree = subprocess.run(["git", "-C", self.repo, "mktree"], input=listing, capture_output=True, text=True).stdout.strip()
            if not tree:
                continue
            commit = self.git("-c", "user.name=t", "-c", "user.email=t@e.x", "commit-tree", tree, "-m", "odd")
            with self.subTest(label=label), self.assertRaisesRegex(Refused, "unsupported object"):
                self.provision(commit, "odd-" + label[:3] + str(len(label)))

    def test_writable_checkouts_keep_modes_symlinks_and_project_hooks_and_can_carry_history(self):
        (self.repo / "bin").mkdir()
        (self.repo / "bin/run.sh").write_text("#!/bin/sh\n")
        (self.repo / "bin/run.sh").chmod(0o755)
        (self.repo / ".githooks").mkdir()
        (self.repo / ".githooks/pre-commit").write_text("#!/bin/sh\n")
        (self.repo / ".githooks/pre-commit").chmod(0o755)
        self.commit({"docs/read.md": "r", "docs/alias": ("read.md",), "big.bin": "x" * 3000000})
        second = self.commit({"docs/new.md": "n"})
        target = self.provision(second, writable=True, verified_history=True)
        self.assertTrue(os.access(target / "bin/run.sh", os.X_OK))
        self.assertEqual((target / "docs/alias").readlink(), Path("read.md"))
        self.assertEqual(len((target / "big.bin").read_bytes()), 3000000)
        self.assertEqual((target / "docs").stat().st_mode & 0o777, 0o777)
        self.assertEqual((target / "docs/read.md").stat().st_mode & 0o777, 0o666)
        self.assertEqual((target / "bin/run.sh").stat().st_mode & 0o777, 0o777)
        hooks = subprocess.check_output(["git", "-C", target, "config", "core.hooksPath"], text=True).strip()
        self.assertEqual(hooks, ".githooks")
        readonly = self.provision(second, "ro", writable=False)
        self.assertEqual((readonly / "docs/read.md").stat().st_mode & 0o777, 0o644)

    def test_writable_mounts_pin_protected_paths_readonly_inside_the_checkout(self):
        target = self.root / "work"
        (target / "locked").mkdir(parents=True)
        (target / "locked/f").write_text("x")
        argv = ["docker", "run", "image", "worker"]
        mounted = mount_checkout(argv, "image", target, writable=True, protected=["locked/*", "locked/*"])
        sources = [m for m in mounted if m.startswith("type=bind")]
        self.assertEqual(len(sources), 2)
        self.assertTrue(sources[0].endswith("target=/workspace"))
        self.assertTrue(sources[1].endswith("target=/workspace/locked/f,readonly"))
        self.assertLess(mounted.index("--mount"), mounted.index("image"))
        (target / "locked/link").symlink_to("f")
        with self.assertRaisesRegex(Refused, "protected path must be inside"):
            mount_checkout(argv, "image", target, writable=True, protected=["locked/link"])
        (target / "locked/comma,file").write_text("x")
        with self.assertRaisesRegex(Refused, "unsupported protected mount path"):
            mount_checkout(argv, "image", target, writable=True, protected=["locked/comma*"])
        odd = self.root / 'wo"rk'
        odd.mkdir()
        with self.assertRaisesRegex(Refused, "cannot be represented as a Docker mount"):
            mount_checkout(argv, "image", odd, writable=False)


if __name__ == "__main__":
    unittest.main()
