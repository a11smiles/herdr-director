import contextlib
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import registration
from kit.runtime.dispatch import Refused


def make_repo(scratch, origin="https://github.com/o/r.git"):
    root = Path(scratch).resolve() / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "remote", "add", "origin", origin], check=True)
    return root


class RegisteredRemoteTests(unittest.TestCase):
    def test_origin_must_be_the_registered_github_identity_or_an_approved_private_transport(self):
        with tempfile.TemporaryDirectory() as scratch:
            binding = dict(root=make_repo(scratch), slug="O/R")
            self.assertEqual(registration.registered_remote(binding, {}), "https://github.com/o/r.git")
            for origin in ("git@github.com:o/r.git", "ssh://git@github.com/o/r/", "https://github.com/o/r"):
                with self.subTest(origin=origin), patch.object(registration, "git", return_value=origin):
                    self.assertEqual(registration.registered_remote(binding, {}), origin)
            for origin in ("https://github.com/o/other.git", "https://example.com/o/r.git"):
                with self.subTest(refused=origin), patch.object(registration, "git", return_value=origin):
                    with self.assertRaisesRegex(Refused, "differs from the registered repository identity"):
                        registration.registered_remote(binding, {})
            private = "/srv/git/r.git"
            with patch.object(registration, "git", return_value=private):
                self.assertEqual(registration.registered_remote(binding, {"projectRemotes": {"O/R": private}}), private)
                with self.assertRaises(Refused):
                    registration.registered_remote(binding, {"projectRemotes": {"O/R": "/elsewhere"}})


class ValidatorFileTests(unittest.TestCase):
    def test_a_known_previous_validator_is_recognised_only_by_path_and_exact_digest(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            path = root / ".github/process-validator/agent_logs.py"
            path.parent.mkdir(parents=True)
            path.write_text("anything")
            self.assertFalse(registration.previous_validator(root, path))
            known = "41e1a7ff009b97eae0da151d028a952c7d3e393e5b86128bbf499e60b00901dd"
            with patch.object(registration.hashlib, "sha256") as digest:
                digest.return_value.hexdigest.return_value = known
                self.assertTrue(registration.previous_validator(root, path))
                self.assertFalse(registration.previous_validator(root, root / "README.md"))
                self.assertFalse(registration.previous_validator(root, root / ".github/process-validator/agent_logs.py.x"))
                link = root / ".github/process-validator/pr-metadata.py"
                link.symlink_to(path)
                digest.return_value.hexdigest.return_value = "0" * 64
                self.assertFalse(registration.previous_validator(root, link))
            self.assertFalse(registration.previous_validator(root, root / ".github/process-validator/agent_logs.py.missing"))

    def test_bundled_validators_are_pinned_to_the_release_and_never_overwrite_a_differing_file(self):
        kit = Path(registration.__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch).resolve()
            assets = registration.project_validator_files(root)
            names = sorted(path.relative_to(root).as_posix() for path in assets)
            self.assertEqual(names, [".github/process-validator/agent_logs.py", ".github/process-validator/pr-metadata.py",
                                     ".github/process-validator/train_project.py", ".github/workflows/trusted-train.yml"])
            helper = assets[root / ".github/process-validator/train_project.py"].decode()
            config = json.loads((kit / "config.json").read_bytes())
            self.assertIn("\nHOSTED_REPOSITORY = " + repr(config["repository"]) + "\n", helper)
            self.assertIn("\nHOSTED_TRAIN_PREFIX = " + repr(config["train"]["branchPrefix"]) + "\n", helper)
            self.assertNotIn("\nHOSTED_PR_POLICY = None\n", helper)
            # identical files are accepted; any differing or unsafe path is refused
            for path, content in assets.items():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            self.assertEqual(registration.project_validator_files(root), assets)
            target = root / ".github/process-validator/agent_logs.py"
            target.write_text("local edit")
            with self.assertRaisesRegex(Refused, "differs from the bundled file: .github/process-validator/agent_logs.py"):
                registration.project_validator_files(root)
            target.unlink()
            target.mkdir()
            with self.assertRaisesRegex(Refused, "differs from the bundled file"):
                registration.project_validator_files(root)
            target.rmdir()
            (root / ".github/workflows/trusted-train.yml").unlink()
            (root / ".github/workflows").rmdir()
            (root / ".github/workflows").write_text("file where a folder belongs")
            with self.assertRaisesRegex(Refused, "invalid project validator path"):
                registration.project_validator_files(root)
            (root / ".github/workflows").unlink()
            real = Path.read_bytes
            with patch.object(Path, "read_bytes", lambda self: b"no marker" if self.name == "train_project.py" else real(self)):
                with self.assertRaisesRegex(Refused, "unexpected hosted configuration adapter"):
                    registration.project_validator_files(root)
            # the template for a metadata workflow is installed only over the unmodified managed copy
            ordinary = (kit / "templates/ordinary-pr-metadata.yml").read_bytes()
            workflow = root / ".github/workflows/pr-metadata.yml"
            workflow.parent.mkdir(exist_ok=True)
            workflow.write_text("name: custom\n")
            self.assertNotIn(workflow, registration.project_validator_files(root))
            workflow.write_bytes(ordinary)
            upgraded = registration.project_validator_files(root)
            self.assertEqual(upgraded[workflow], ordinary)
            self.assertIn(root / ".github/process-validator/config.json", upgraded)
            self.assertIn(root / ".github/process-validator/commands/set_status.py", upgraded)
            tag, sha = "process-kit-" + "a" * 8, "b" * 64
            managed = ordinary.replace(b'KIT_TAG: ""', b'KIT_TAG: "' + tag.encode() + b'"').replace(
                b'KIT_SHA256: ""', b'KIT_SHA256: "' + sha.encode() + b'"')
            workflow.write_bytes(managed)
            pinned = registration.project_validator_files(root)
            self.assertEqual(pinned[workflow], managed)
            self.assertNotIn(root / ".github/process-validator/config.json", pinned)


class ToolProtectionTests(unittest.TestCase):
    def protections(self, root, project, home):
        with patch.object(Path, "home", return_value=Path(home)):
            return registration.install_tool_protections(root, project)

    def test_project_selected_heavy_run_files_are_denied_to_local_claude_edits_idempotently(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch).resolve() / "project"
            (root / "tools").mkdir(parents=True)
            (root / "tools/run.sh").write_text("#")
            (root / "ci").mkdir()
            (root / "ci/guard.sh").write_text("#")
            home = Path(scratch).resolve() / "home"
            home.mkdir()
            self.assertFalse(self.protections(root, {}, home))
            self.assertFalse((root / ".claude").exists())
            project = {"heavyRuns": {"projectScript": "tools/run.sh", "commands": [["./tools/run.sh", 3, "other"]]},
                       "sandbox": {"writeProtected": ["./ci/guard.sh", "./missing.sh", "plain.txt"]}}
            self.assertTrue(self.protections(root, project, home))
            settings = json.loads((root / ".claude/settings.local.json").read_text())
            installed = str(home / ".process")
            self.assertEqual(settings["sandbox"]["filesystem"]["denyWrite"], ["./ci/guard.sh", "./tools/run.sh", installed])
            self.assertEqual(settings["permissions"]["deny"],
                             ["Edit(/ci/guard.sh)", "Edit(/tools/run.sh)", "Edit(/" + installed + "/**)"])
            before = (root / ".claude/settings.local.json").read_bytes()
            self.assertFalse(self.protections(root, project, home))
            self.assertEqual((root / ".claude/settings.local.json").read_bytes(), before)
            # unrelated settings are preserved when new protections are merged
            (root / ".claude/settings.local.json").write_text(json.dumps({"keep": 1, "permissions": {"deny": ["x"]}}))
            self.assertTrue(self.protections(root, project, home))
            merged = json.loads((root / ".claude/settings.local.json").read_text())
            self.assertEqual((merged["keep"], merged["permissions"]["deny"][0]), (1, "x"))

    def test_unsafe_project_files_or_settings_are_refused_before_anything_is_written(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch).resolve() / "project"
            (root / "tools").mkdir(parents=True)
            home = Path(scratch).resolve() / "home"
            home.mkdir()
            (root / "tools/a b.sh").write_text("#")
            (root / "tools/ok.sh").write_text("#")
            (root / "tools/link.sh").symlink_to(root / "tools/ok.sh")
            for name, project in (("charset", {"heavyRuns": {"projectScript": "tools/a b.sh"}}),
                                  ("dotdot", {"heavyRuns": {"projectScript": "tools/../tools/ok.sh"}}),
                                  ("missing", {"heavyRuns": {"projectScript": "tools/none.sh"}}),
                                  ("symlink", {"heavyRuns": {"projectScript": "tools/link.sh"}})):
                with self.subTest(name), self.assertRaisesRegex(Refused, "invalid heavy-run project file"):
                    self.protections(root, project, home)
            self.assertFalse((root / ".claude").exists())
            good = {"heavyRuns": {"projectScript": "tools/ok.sh"}}
            (root / ".claude").mkdir()
            settings = root / ".claude/settings.local.json"
            settings.mkdir()
            with self.assertRaisesRegex(Refused, "unsafe local Claude settings path"):
                self.protections(root, good, home)
            settings.rmdir()
            settings.write_text(json.dumps({"permissions": {"deny": "oops"}}))
            with self.assertRaisesRegex(Refused, "invalid local Claude file protections"):
                self.protections(root, good, home)
            settings.write_text(json.dumps({"sandbox": {"filesystem": {"denyWrite": {}}}}))
            with self.assertRaisesRegex(Refused, "invalid local Claude file protections"):
                self.protections(root, good, home)
            # an edit by another writer between read and replace is detected
            settings.write_text("{}")
            original = Path.read_bytes
            reads = []
            def racing(self):
                data = original(self)
                if self == settings:
                    reads.append(1)
                    if len(reads) == 1:
                        return data
                    return b'{"other": 1}'
                return data
            with patch.object(Path, "read_bytes", racing), self.assertRaisesRegex(Refused, "changed during installation"):
                self.protections(root, good, home)
            self.assertEqual(sorted(p.name for p in settings.parent.iterdir()), ["settings.local.json"])


class InitializeProjectTests(unittest.TestCase):
    def initialize(self, root, slug, *, remote_heads="ref: refs/heads/main\tHEAD\nabc\tHEAD", home=None, profile=None):
        real = registration.git
        def git(repository, *args):
            if args[:1] == ("ls-remote",):
                return remote_heads
            return real(repository, *args)
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(registration, "git", git))
            stack.enter_context(patch.object(Path, "home", return_value=Path(home)))
            stack.enter_context(patch.object(registration, "broker_profile",
                                             return_value=profile or {"allowedSigners": str(Path(home) / "signers")}))
            return registration.initialize_project(root, slug)

    def commit_old_copy(self, root, text="an older kit copy"):
        target = root / ".github/process-validator/agent_logs.py"
        target.parent.mkdir(parents=True)
        target.write_text(text)
        git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-qm", "old"], check=True)
        return target

    def test_an_older_copy_the_project_has_committed_unedited_is_replaced_and_named(self):
        with tempfile.TemporaryDirectory() as scratch:
            home = Path(scratch).resolve() / "home"
            home.mkdir()
            (home / "signers").write_text("process-journal ssh-ed25519 AAAA\n")
            root = make_repo(scratch)
            target = self.commit_old_copy(root)
            self.assertTrue(registration.replaceable_validator(root, target))
            result = self.initialize(root, "o/r", home=home)
            self.assertIn(".github/process-validator/agent_logs.py", result["installed"])
            self.assertNotEqual(target.read_text(), "an older kit copy")
            self.assertEqual(subprocess.run(["git", "-C", str(root), "show", "HEAD:.github/process-validator/agent_logs.py"],
                                            capture_output=True, text=True).stdout, "an older kit copy")

    def test_an_uncommitted_edit_an_untracked_file_and_a_link_are_refused_with_what_to_do(self):
        with tempfile.TemporaryDirectory() as scratch:
            home = Path(scratch).resolve() / "home"
            home.mkdir()
            (home / "signers").write_text("process-journal ssh-ed25519 AAAA\n")
            root = make_repo(scratch)
            target = self.commit_old_copy(root)
            target.write_text("local edit")
            with self.assertRaisesRegex(Refused, r"agent_logs.py \(it has changes that are not committed.*git checkout"):
                self.initialize(root, "o/r", home=home)
            self.assertEqual(target.read_text(), "local edit")
            subprocess.run(["git", "-C", str(root), "rm", "-q", "--cached", str(target)], check=True)
            subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"], check=True)
            target.write_text("an older kit copy")
            self.assertFalse(registration.replaceable_validator(root, target))
            target.unlink()
            (root / "elsewhere").write_text("x")
            target.symlink_to(root / "elsewhere")
            with self.assertRaisesRegex(Refused, "invalid project validator path.*is a link"):
                self.initialize(root, "o/r", home=home)

    def test_a_known_digest_is_still_replaced_without_any_commit(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = make_repo(scratch)
            target = root / ".github/process-validator/agent_logs.py"
            target.parent.mkdir(parents=True)
            target.write_text("untracked")
            self.assertFalse(registration.replaceable_validator(root, target))
            with patch.object(registration, "previous_validator", return_value=True):
                self.assertTrue(registration.replaceable_validator(root, target))

    def test_a_fresh_checkout_receives_project_configuration_signer_anchor_and_validators(self):
        with tempfile.TemporaryDirectory() as scratch:
            home = Path(scratch).resolve() / "home"
            home.mkdir()
            (home / "signers").write_text("process-journal ssh-ed25519 AAAA\nother ssh-ed25519 BBBB\n")
            root = make_repo(scratch)
            result = self.initialize(root, "o/r", remote_heads="ref: refs/heads/trunk\tHEAD\nabc\tHEAD", home=home)
            self.assertEqual(result["created"], True)
            self.assertEqual(json.loads((root / ".process/project.json").read_text()),
                             {"repository": {"slug": "o/r", "defaultBranch": "trunk"}})
            self.assertEqual((root / ".process/journal.allowed-signers").read_text(), "process-journal ssh-ed25519 AAAA\n")
            self.assertEqual(result["installed"][0], ".process/journal.allowed-signers")
            self.assertIn(".github/workflows/trusted-train.yml", result["installed"])
            self.assertEqual((root / ".github/workflows/trusted-train.yml").stat().st_mode & 0o777, 0o644)
            again = self.initialize(root, "o/r", home=home)
            self.assertEqual((again["created"], again["installed"]), (False, []))
            # a repository whose default branch matches the shared default records no override
            (Path(scratch) / "plain-parent").mkdir()
            plain = make_repo(scratch + "/plain-parent")
            with patch.object(registration, "install_tool_protections", return_value=True):
                created = self.initialize(plain, "o/r", home=home)
            self.assertEqual(json.loads((plain / ".process/project.json").read_text()), {"repository": {"slug": "o/r"}})
            self.assertIn(".claude/settings.local.json", created["installed"])

    def test_initialization_refuses_unsafe_roots_symlinks_missing_defaults_and_foreign_configuration(self):
        with tempfile.TemporaryDirectory() as scratch:
            home = Path(scratch).resolve() / "home"
            home.mkdir()
            root = make_repo(scratch)
            (root / "sub").mkdir()
            with self.assertRaisesRegex(Refused, "select the root of the repository checkout"):
                self.initialize(root / "sub", "o/r", home=home)
            with self.assertRaisesRegex(Refused, "no default branch yet"):
                self.initialize(root, "o/r", remote_heads="", home=home)
            with self.assertRaisesRegex(Refused, "differs from the registered repository identity"):
                self.initialize(root, "o/other", home=home)
            (root / ".process").mkdir()
            (root / ".process/project.json").write_text(json.dumps({"repository": {"slug": "x/y", "defaultBranch": "main"}}))
            with self.assertRaisesRegex(Refused, "belongs to another repository"):
                self.initialize(root, "o/r", home=home)
            (root / ".process/project.json").write_text(json.dumps({"repository": {"slug": "o/r", "defaultBranch": "main"}}))
            (root / ".process/journal.allowed-signers").mkdir()
            with self.assertRaisesRegex(Refused, "invalid project journal signer path"):
                self.initialize(root, "o/r", home=home)
            (root / ".process/journal.allowed-signers").rmdir()
            (home / "signers").write_text("only-other ssh-ed25519 AAAA\n")
            with self.assertRaisesRegex(Refused, "no explicit process-journal entry"):
                self.initialize(root, "o/r", home=home)
            (home / "signers").write_text("process-journal ssh-ed25519 AAAA\n")
            self.initialize(root, "o/r", home=home)
            # an edited bundled validator blocks the install without replacing it
            edited = root / ".github/process-validator/agent_logs.py"
            edited.write_text("edited")
            with self.assertRaisesRegex(Refused, "differs from the bundled file"):
                self.initialize(root, "o/r", home=home)
            self.assertEqual(edited.read_text(), "edited")
            # a file recognised as a previous release's validator is upgraded in place
            with patch.object(registration, "previous_validator", return_value=True):
                upgraded = self.initialize(root, "o/r", home=home)
            self.assertIn(".github/process-validator/agent_logs.py", upgraded["installed"])
            self.assertNotEqual(edited.read_text(), "edited")
            self.assertEqual(edited.stat().st_mode & 0o777, 0o644)
            edited.write_text("edited again")
            (root / ".process").rename(root / "moved")
            (root / ".process").symlink_to(root / "moved")
            with self.assertRaisesRegex(Refused, "inside the selected checkout"):
                self.initialize(root, "o/r", home=home)


class RegistrationFileTests(unittest.TestCase):
    def test_journal_signer_anchor_copies_only_process_journal_entries_and_never_follows_links(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch).resolve()
            signers = root / "allowed"
            signers.write_text("# comment\nprocess-journal,other ssh-ed25519 AAAA\nprocess-journal-x ssh-ed25519 BBBB\n"
                               "process-journal\n")
            (root / ".process").mkdir()
            registration.install_journal_anchor(root, signers)
            anchor = root / ".process/journal.allowed-signers"
            self.assertEqual(anchor.read_text(), "process-journal ssh-ed25519 AAAA\n")
            self.assertEqual(anchor.stat().st_mode & 0o777, 0o644)
            signers.write_text("nothing")
            registration.install_journal_anchor(root, signers)
            self.assertEqual(anchor.read_text(), "process-journal ssh-ed25519 AAAA\n")
            anchor.unlink()
            anchor.symlink_to(signers)
            with self.assertRaisesRegex(Refused, "invalid project journal signer path"):
                registration.install_journal_anchor(root, signers)

    def test_a_legacy_machine_profile_is_promoted_once_and_an_explicit_profile_is_read_directly(self):
        with tempfile.TemporaryDirectory() as scratch:
            home = Path(scratch)
            fields = dict.fromkeys((*registration.BROKER_FIELDS, "harnesses"), "x")
            legacy = home / "machine.json"
            legacy.write_text(json.dumps(fields))
            legacy.chmod(0o600)
            with tempfile.TemporaryDirectory() as empty, self.assertRaisesRegex(Refused, "missing owner-private broker profile"):
                registration.broker_profile(Path(empty), None)
            self.assertEqual(registration.broker_profile(home, None), fields)
            canonical = home / "broker-profile.json"
            self.assertEqual(json.loads(canonical.read_text()), fields)
            canonical.chmod(0o600)
            legacy.write_text("{}")
            self.assertEqual(registration.broker_profile(home, None), fields)
            explicit = home / "explicit.json"
            explicit.write_text('{"e": 1}')
            explicit.chmod(0o600)
            self.assertEqual(registration.broker_profile(home, explicit), {"e": 1})
            canonical.unlink()
            legacy.write_text(json.dumps({"harnesses": {}}))
            with self.assertRaisesRegex(Refused, "missing owner-private broker profile"):
                registration.broker_profile(home, None)
            self.assertFalse(canonical.exists())
            legacy.write_text("[]")
            with self.assertRaisesRegex(Refused, "missing owner-private broker profile"):
                registration.broker_profile(home, None)

    def test_registration_is_written_atomically_and_start_defaults_activate_only_for_the_live_owner(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            path = root / "broker.json"
            cfg = dict(project="o/r", machine="m", worktree="/w", cache=str(root / "cache"),
                       dispatchEnabled=None, trainEnabled=False, sessionTimersEnabled=None)
            registration.write_registration(path, cfg)
            self.assertEqual(json.loads(path.read_text()), cfg)
            self.assertEqual(sorted(p.name for p in root.iterdir()), ["broker.json"])
            path.chmod(0o600)
            with patch("kit.runtime.director.automation_window", return_value=None) as window:
                registration.activate_start_defaults(path, cfg, {"state": 1})
                self.assertEqual(json.loads(path.read_text()), cfg)
                window.assert_called_once_with(cfg, {"state": 1})
            with patch("kit.runtime.director.automation_window", return_value={"terminal": "t"}):
                registration.activate_start_defaults(path, cfg, {"state": 1})
            enabled = json.loads(path.read_text())
            self.assertEqual((enabled["dispatchEnabled"], enabled["trainEnabled"], enabled["sessionTimersEnabled"]),
                             (True, False, True))
            self.assertEqual(path.stat().st_mode & 0o077, 0)
            with patch("kit.runtime.director.automation_window") as window:
                registration.activate_start_defaults(path, cfg, {"state": 1})
                window.assert_not_called()
            self.assertTrue((root / "registration-lock").exists())


if __name__ == "__main__":
    unittest.main()
