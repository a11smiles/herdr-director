"""Refusals and recovery paths of the signed runtime installer that the happy-path tests do not reach."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import update
from kit.runtime.update import export_worker_payload, install, recover_update, require_legacy_drain, verify_current, verify_payload


class Trust:
    def verify(self, event, sig, principal):
        if sig != event["digest"] or principal != "publisher":
            raise ValueError("bad signature")


def manifest_for(root, extra=None):
    files = {p.relative_to(root).as_posix(): dict(mode=p.stat().st_mode & 0o777,
                                                  sha256=hashlib.sha256(p.read_bytes()).hexdigest())
             for p in sorted(root.rglob("*")) if p.is_file() and p.name != "release-manifest.json"}
    raw = json.dumps(dict(format=1, files=files, **(extra or {}))).encode()
    (root / "release-manifest.json").write_bytes(raw)
    return raw


class InstallerFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.payload = self.root / "payload"
        self.payload.mkdir()
        (self.payload / "a").write_text("v1")
        (self.payload / "a").chmod(0o644)
        self.raw = manifest_for(self.payload)
        self.digest = hashlib.sha256(self.raw).hexdigest()
        self.user = self.root / "user"

    def apply(self):
        return install(self.payload, self.user, self.digest, Trust(), "publisher")


class VerifyPayloadTests(InstallerFixture):
    def test_payload_defects_are_each_refused_with_their_reason(self):
        def rewrite(change):
            manifest = json.loads(self.raw)
            change(manifest)
            raw = json.dumps(manifest).encode()
            (self.payload / "release-manifest.json").write_bytes(raw)
            return raw
        cases = []
        cases.append(("unsupported release format", lambda: rewrite(lambda m: m.update(format=2))))
        cases.append(("invalid release path", lambda: rewrite(lambda m: m["files"].update({"x/../a": m["files"]["a"]}))))
        cases.append(("invalid installed file: ghost", lambda: rewrite(lambda m: m["files"].update(ghost=m["files"]["a"]))))
        cases.append(("release identity mismatch: a", lambda: rewrite(lambda m: m["files"]["a"].update(sha256="0" * 64))))
        for message, prepare in cases:
            with self.subTest(message):
                raw = prepare()
                installed = message.startswith("invalid installed")
                with self.assertRaisesRegex(ValueError, message if not installed else "invalid"):
                    verify_payload(self.payload, raw, installed=installed or message.startswith("invalid release"))
                (self.payload / "release-manifest.json").write_bytes(self.raw)
        extra = self.payload / "extra"
        extra.write_text("x")
        with self.assertRaisesRegex(ValueError, "unexpected release files"):
            verify_payload(self.payload, self.raw)
        extra.unlink()
        os.mkfifo(self.payload / "pipe")
        with self.assertRaisesRegex(ValueError, "special file"):
            verify_payload(self.payload, self.raw)
        (self.payload / "pipe").unlink()
        (self.payload / "link").symlink_to("a")
        with self.assertRaisesRegex(ValueError, "symlink"):
            verify_payload(self.payload, self.raw)
        (self.payload / "link").unlink()
        with self.assertRaisesRegex(ValueError, "manifest changed during verification"):
            verify_payload(self.payload, self.raw + b" ", installed=True)

    def test_active_manifest_that_is_a_symlink_is_not_trusted(self):
        self.apply()
        real = self.user / "real-manifest"
        (self.user / "release-manifest.json").rename(real)
        (self.user / "release-manifest.json").symlink_to(real)
        with self.assertRaisesRegex(ValueError, "invalid active manifest"):
            verify_current(self.user, lambda path: Trust())


class WorkerExportTests(InstallerFixture):
    def test_export_refuses_an_installed_runtime_without_manifest_and_unlisted_paths(self):
        home = self.root / "home"
        installed = home / ".process"
        installed.mkdir(parents=True)
        with patch("pathlib.Path.home", return_value=home), self.assertRaisesRegex(ValueError, "lacks its release manifest"):
            export_worker_payload(installed, self.root / "out-installed")
        checkout = self.root / "checkout"
        kit = checkout / "kit"
        (kit / "runtime").mkdir(parents=True)
        (kit / "runtime/a.py").write_text("x")
        (kit / "secret").write_text("x")
        (checkout / "packaging").mkdir()
        (checkout / "packaging/bundle-files.json").write_text(json.dumps(["runtime/a.py"]))
        self.assertEqual((export_worker_payload(kit, self.root / "out-ok") / "runtime/a.py").read_text(), "x")
        (checkout / "packaging/bundle-files.json").write_text(json.dumps(["runtime/a.py", "secret"]))
        with self.assertRaisesRegex(ValueError, "unexpected worker payload path: secret"):
            export_worker_payload(kit, self.root / "out-bad")


class RecoverUpdateTests(InstallerFixture):
    def journal(self, changed, digest, mode=0o700):
        root = self.root / "tree"
        root.mkdir(exist_ok=True)
        journal = root / ".update-transaction"
        journal.mkdir(mode=mode, exist_ok=True)
        journal.chmod(mode)
        (journal / "transaction.json").write_text(json.dumps(dict(digest=digest, changed=changed)))
        scratch = self.root / "scratch"
        scratch.mkdir(exist_ok=True)
        return root, journal, scratch

    def test_unsafe_or_invalid_transactions_are_refused(self):
        root, journal, scratch = self.journal(["a"], "d", mode=0o755)
        with self.assertRaisesRegex(ValueError, "unsafe update transaction"):
            recover_update(root, scratch)
        journal.chmod(0o700)
        (journal / "transaction.json").write_text(json.dumps(dict(digest="d", changed=["../escape"])))
        with self.assertRaisesRegex(ValueError, "invalid transaction path"):
            recover_update(root, scratch)
        (journal / "transaction.json").write_text(json.dumps(dict(digest="d", changed=["bin/process"])))
        (journal / "backup/bin").mkdir(parents=True)
        (journal / "backup/bin/process").symlink_to("/elsewhere")
        with self.assertRaisesRegex(ValueError, "invalid legacy entry backup"):
            recover_update(root, scratch)
        self.assertEqual(recover_update(root / "missing", scratch), None)

    def test_interrupted_update_restores_backups_and_the_legacy_trees(self):
        root, journal, scratch = self.journal(["a", "bin/process", "new"], "unmatched")
        (root / "a").write_text("v2")
        (root / "new").write_text("added")
        (root / "bin").mkdir()
        (root / "bin/process").write_text("replacement")
        (journal / "backup").mkdir()
        (journal / "backup/a").write_text("v1")
        (journal / "backup/bin").mkdir()
        (journal / "backup/bin/process").symlink_to("../current/bin/process")
        (journal / "legacy-current").mkdir()
        recover_update(root, scratch)
        self.assertEqual((root / "a").read_text(), "v1")
        self.assertEqual(os.readlink(root / "bin/process"), "../current/bin/process")
        self.assertFalse((root / "new").exists())
        self.assertTrue((root / "current").is_dir())
        self.assertFalse(journal.exists())

    def test_manifest_still_linked_to_the_previous_one_is_not_a_committed_update(self):
        root, journal, scratch = self.journal(["a"], "ignored")
        (root / "release-manifest.json").write_bytes(self.raw)
        os.link(root / "release-manifest.json", journal / "previous-manifest")
        (journal / "transaction.json").write_text(json.dumps(dict(digest=self.digest, changed=["a"])))
        (root / "a").write_text("v2")
        (journal / "backup").mkdir()
        (journal / "backup/a").write_text("v1")
        recover_update(root, scratch)
        self.assertEqual((root / "a").read_text(), "v1")


class LegacyDrainTests(InstallerFixture):
    def run_with(self, releases, lsof=b"n/somewhere\0", ps="", docker="", inspected=None):
        def fake_run(command, **kwargs):
            out = lsof if command[0] == "lsof" else ps
            return subprocess.CompletedProcess(command, 0, out, None)
        def fake_output(command, **kwargs):
            return docker if command[1] == "ps" else json.dumps(inspected)
        with patch("kit.runtime.update.subprocess.run", side_effect=fake_run), \
                patch("kit.runtime.update.subprocess.check_output", side_effect=fake_output):
            require_legacy_drain(releases)

    def test_lsof_listing_and_process_table_decide_whether_the_legacy_tree_is_idle(self):
        releases = self.user / "releases"
        releases.mkdir(parents=True)
        # a /proc without self/cwd (as on macOS) sends the check to lsof, whatever platform runs the test
        nothing = self.root / "no-proc"
        nothing.mkdir()
        real = update.Path
        with patch.object(update, "Path", side_effect=lambda *a: real(nothing) if a == ("/proc",) else real(*a)):
            with self.assertRaisesRegex(ValueError, "cannot verify legacy working directories"):
                self.run_with(releases, lsof=b"")
            self.run_with(releases, ps="python3 /elsewhere/tool.py\n")
            with self.assertRaisesRegex(ValueError, "drain the host process"):
                self.run_with(releases, ps="/bin/sh " + str(self.user / "bin/process-broker") + " serve\n")

    def test_proc_filesystem_lists_working_directories_of_the_users_processes(self):
        releases = self.user / "releases"
        releases.mkdir(parents=True)
        fake = self.root / "proc"
        (fake / "self").mkdir(parents=True)
        (fake / "self/cwd").symlink_to(self.root)
        (fake / "vanished").mkdir()
        (fake / "7").mkdir()
        (fake / "7/cwd").symlink_to(str(self.root))
        (fake / "8").symlink_to(fake / "nothing")
        real = update.Path
        with patch.object(update, "Path", side_effect=lambda *a: real(fake) if a == ("/proc",) else real(*a)):
            with patch("kit.runtime.update.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", None)), \
                    patch("kit.runtime.update.subprocess.check_output", return_value=""):
                require_legacy_drain(releases)
            (fake / "7/cwd").unlink()
            (fake / "7/cwd").symlink_to(str(releases))
            with self.assertRaisesRegex(ValueError, "drain the host process"), \
                    patch("kit.runtime.update.subprocess.check_output", return_value=""):
                require_legacy_drain(releases)

    def test_container_mounts_of_the_legacy_tree_block_the_update(self):
        releases = self.user / "releases"
        releases.mkdir(parents=True)
        mount = lambda source: [{"Mounts": [{"Type": "bind", "Source": source}, {"Type": "volume", "Source": "v"}]}]
        with self.assertRaisesRegex(ValueError, "cannot verify legacy container drain"):
            self.run_with(releases, docker="a b", inspected=mount("/x"))
        self.run_with(releases, docker="a", inspected=mount(str(self.root / "unrelated")))
        with self.assertRaisesRegex(ValueError, "drain the container"):
            self.run_with(releases, docker="a", inspected=mount("/host_mnt" + str(releases)))


class LegacyInstallTests(InstallerFixture):
    def make_legacy(self, name=None):
        release = self.user / "releases" / (name or self.digest)
        shutil.copytree(self.payload, release)
        (self.user / "current").symlink_to(release)
        (self.user / "bin").mkdir(exist_ok=True)
        (self.user / "bin/process").symlink_to("../current/bin/process")
        return release

    def test_install_refuses_unmanaged_state_before_replacing_anything(self):
        (self.user / "a").parent.mkdir(parents=True)
        (self.user / "a").write_text("foreign")
        with self.assertRaisesRegex(ValueError, "unmanaged runtime path: a"):
            self.apply()
        (self.user / "a").unlink()
        (self.user / "publisher-receipts").symlink_to(self.root)
        with self.assertRaisesRegex(ValueError, "unsafe publisher receipt directory"):
            self.apply()
        (self.user / "publisher-receipts").unlink()
        (self.user / "release-manifest.json").symlink_to(self.root / "payload/a")
        with self.assertRaisesRegex(ValueError, "unsafe installed manifest"):
            self.apply()
        self.assertEqual((self.payload / "a").read_text(), "v1")

    def test_legacy_layout_defects_stop_the_migration(self):
        with patch("kit.runtime.update.require_legacy_drain"):
            release = self.make_legacy()
            (self.user / "current").unlink()
            (self.user / "current").symlink_to(self.user / "releases/missing")
            with self.assertRaisesRegex(ValueError, "invalid legacy installation"):
                self.apply()
            (self.user / "current").unlink()
            (self.user / "current").symlink_to(release)
            (self.user / "releases/stray").write_text("x")
            with self.assertRaisesRegex(ValueError, "unmanaged legacy path: stray"):
                self.apply()
            (self.user / "releases/stray").unlink()
            release.rename(self.user / "releases/renamed")
            (self.user / "current").unlink()
            (self.user / "current").symlink_to(self.user / "releases/renamed")
            with self.assertRaisesRegex(ValueError, "invalid legacy manifest: renamed"):
                self.apply()

    def test_legacy_migration_backs_up_its_entry_and_removed_files_leave_on_update(self):
        (self.payload / "bin").mkdir()
        (self.payload / "bin/process").write_text("entry")
        (self.payload / "bin/process").chmod(0o644)
        self.raw = manifest_for(self.payload)
        self.digest = hashlib.sha256(self.raw).hexdigest()
        self.make_legacy()
        with patch("kit.runtime.update.require_legacy_drain"):
            self.assertEqual(self.apply(), self.digest)
        self.assertEqual((self.user / "bin/process").read_text(), "entry")
        self.assertFalse((self.user / "releases").exists())
        self.assertFalse((self.user / ".update-transaction").exists())
        # A later release without the entry removes the files it no longer ships.
        (self.payload / "bin/process").unlink()
        self.raw = manifest_for(self.payload)
        self.digest = hashlib.sha256(self.raw).hexdigest()
        self.assertEqual(self.apply(), self.digest)
        self.assertFalse((self.user / "bin/process").exists())
