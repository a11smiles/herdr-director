import contextlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import registration
from kit.runtime.dispatch import Refused

IMAGE = "sha256:" + "1" * 64
OTHER_IMAGE = "sha256:" + "2" * 64
PRIVATE = "/srv/git/r.git"


class Machine:
    """A registered machine: owner-private profile, capability files, a checkout binding and fake journals."""

    def __init__(self, scratch, remote=PRIVATE, project=None):
        self.root = Path(scratch).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        capability = self.root / "capability"
        capability.write_text("x")
        self.profile = dict(machine="m1", allowedSigners=str(capability), signingKey=str(capability),
                            directorSigningKey=str(capability), governorSigningKey=str(capability),
                            installedHerdr=str(capability), workerImage=IMAGE,
                            director=dict(harness="claude", name="Director", brief="Start."),
                            harnesses={"claude": {}, "codex": {}, "copilot": {}})
        self.profile_path = self.root / "profile.json"
        self.checkout = self.root / "checkout"
        (self.checkout / ".process").mkdir(parents=True)
        self.binding = dict(slug="o/r", root=str(self.checkout), branch="main", project=project or {})
        self.remote = remote
        self.store = Mock()
        self.store.read.return_value = (None, None)
        self.store.append.return_value = 1
        self.journal_cls = Mock()
        self.checkout_binding = None

    def write_profile(self):
        self.profile_path.write_text(json.dumps(self.profile))
        self.profile_path.chmod(0o600)

    def config_path(self):
        files = list((self.home / "brokers").glob("*.json"))
        self.assertions.assertEqual(len(files), 1)
        return files[0]

    def register(self, **options):
        self.write_profile()
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(registration, "registered_remote", return_value=self.remote))
            stack.enter_context(patch.object(registration, "project_binding",
                                             side_effect=lambda cwd: self.checkout_binding or self.binding))
            stack.enter_context(patch.object(registration, "Journal", self.journal_cls))
            stack.enter_context(patch.object(registration, "SignedJournal", return_value=self.store))
            stack.enter_context(patch.object(registration, "Authority"))
            stack.enter_context(patch.object(registration, "ObservedHead"))
            stack.enter_context(patch("kit.runtime.instruction_sources.registered_rules", return_value={"rules": 1}))
            self.matrix = stack.enter_context(patch.object(registration, "matrix_image"))
            self.anchor = stack.enter_context(patch.object(registration, "install_journal_anchor"))
            return registration.register(self.binding, self.home, self.profile_path, **options)


class RegisterTests(unittest.TestCase):
    def test_a_first_registration_creates_a_paused_private_broker_and_an_initial_signed_journal(self):
        with tempfile.TemporaryDirectory() as scratch:
            machine = Machine(scratch)
            machine.assertions = self
            machine.profile["handoffPeers"] = {"peer": 1}
            machine.profile["harnesses"]["claude"] = {"model": "claude-x", "localInference": {"local": 1}}
            result = machine.register()
            path = machine.config_path()
            cfg = json.loads(path.read_text())
            self.assertEqual(result, dict(project="o/r", config=str(path), revision=1, machine="m1"))
            self.assertEqual((cfg["project"], cfg["remote"], cfg["worktree"], cfg["workerImage"]),
                             ("o/r", PRIVATE, str(machine.checkout), IMAGE))
            self.assertEqual([cfg[key] for key in registration.DELIVERY_SWITCHES], [None, None, None])
            self.assertEqual((cfg["taskSources"], cfg["automaticSources"], cfg["sessionCap"]), ({}, True, 3))
            self.assertEqual(cfg["instructionSources"], {"rules": 1})
            self.assertNotIn("acknowledgmentDeadlineSeconds", cfg)
            self.assertEqual(set(cfg["targets"]), set(registration.STAGE_TARGETS) | {"train-provenance", "promotion-provenance"})
            self.assertEqual(cfg["handoffPeers"], {"peer": 1})
            self.assertEqual((cfg["director"]["localInference"], cfg["director"]["model"]), ({"local": 1}, "claude-x"))
            self.assertNotIn("hostedWorker", cfg["director"])
            self.assertEqual(path.stat().st_mode & 0o077, 0)
            for folder in ("channels",):
                self.assertEqual((machine.home / folder).stat().st_mode & 0o077, 0)
            self.assertTrue(cfg["agentSocket"].startswith(str(machine.home / "channels")))
            machine.store.append.assert_called_once_with(None, machine.store.append.call_args.args[1])
            machine.anchor.assert_called_once_with(machine.checkout, machine.profile["allowedSigners"])
            machine.matrix.assert_not_called()
            # registering again from the recorded configuration changes nothing and does not append
            stamp = path.stat().st_mtime_ns
            machine.store.read.return_value = (4, {"project": "o/r"})
            machine.store.append.reset_mock()
            self.assertEqual(machine.register()["revision"], 4)
            self.assertEqual((path.stat().st_mtime_ns, machine.store.append.called), (stamp, False))

    def test_unsafe_profiles_options_or_existing_registrations_are_refused_before_a_broker_is_written(self):
        with tempfile.TemporaryDirectory() as scratch:
            machine = Machine(scratch)
            machine.assertions = self
            def refuses(message, edit=None, **options):
                edit and edit(machine)
                with self.assertRaisesRegex(Refused, message):
                    machine.register(**options)
                self.assertFalse(list((machine.home / "brokers").glob("*.json")))
            refuses("immutable sha256 image ID", worker_image="mutable:latest")
            refuses("immutable worker image", lambda m: m.profile.update(workerImage="mutable"))
            machine.profile["workerImage"] = IMAGE
            refuses("capability unavailable: signingKey", lambda m: m.profile.update(signingKey="relative"))
            refuses("capability unavailable: installedHerdr", lambda m: m.profile.update(
                signingKey=m.profile["allowedSigners"], installedHerdr=str(m.root / "gone")))
            machine.profile["installedHerdr"] = machine.profile["allowedSigners"]
            refuses("Director harness must be registered", lambda m: m.profile["director"].update(harness="missing"))
            machine.profile["director"]["harness"] = "claude"
            for cap in (0, True, "2"):
                refuses("session cap must be a positive integer",
                        lambda m, cap=cap: m.binding.update(project={"director": {"settings": {"sessionCap": cap}}}))
            for deadline in (0, "5", True):
                refuses("acknowledgment deadline must be positive",
                        lambda m, deadline=deadline: m.binding.update(
                            project={"director": {"settings": {"acknowledgmentDeadlineSeconds": deadline}}}))
            machine.binding["project"] = {}
            refuses("matrix executors must be keyed by repository", lambda m: m.profile.update(projectMatrixExecutors=[]))
            del machine.profile["projectMatrixExecutors"]
            refuses("missing registered harness", lambda m: m.profile["harnesses"].pop("copilot") or m.profile.update(
                stageTargets={"development": {"harness": "copilot"}}))
            machine.profile["harnesses"]["copilot"] = {}
            machine.profile.pop("stageTargets")
            machine.register()
            path = machine.config_path()
            before = path.read_bytes()
            for name, edit in (("project", lambda cfg: cfg.update(project="o/other")),
                               ("machine", lambda cfg: cfg.update(machine="m2")),
                               ("remote", lambda cfg: cfg.update(remote="/elsewhere"))):
                with self.subTest(name):
                    cfg = json.loads(before)
                    edit(cfg)
                    path.write_text(json.dumps(cfg))
                    with self.assertRaisesRegex(Refused, "belongs to another project or machine"):
                        machine.register()
            path.write_bytes(before)
            machine.checkout_binding = dict(machine.binding, slug="o/renamed")
            with self.assertRaisesRegex(Refused, "registered checkout identity changed"):
                machine.register()

    def test_changed_machine_settings_are_recertified_in_place_and_github_remotes_publish_journal_protection(self):
        with tempfile.TemporaryDirectory() as scratch:
            machine = Machine(scratch, project={"director": {"settings": {"sessionCap": 5,
                                                                          "acknowledgmentDeadlineSeconds": 90}}})
            machine.assertions = self
            machine.register()
            path = machine.config_path()
            cfg = json.loads(path.read_text())
            self.assertEqual((cfg["sessionCap"], cfg["acknowledgmentDeadlineSeconds"]), (5, 90))
            # paused installations migrate to start-time activation only when asked, and rotate the image on request
            paused = dict(cfg, dispatchEnabled=False, trainEnabled=False, sessionTimersEnabled=False)
            path.write_text(json.dumps(paused))
            machine.register()
            self.assertEqual([json.loads(path.read_text())[k] for k in registration.DELIVERY_SWITCHES], [False] * 3)
            machine.register(enable_on_start=True)
            migrated = json.loads(path.read_text())
            self.assertEqual([migrated[k] for k in registration.DELIVERY_SWITCHES], [None] * 3)
            machine.register(worker_image=OTHER_IMAGE)
            self.assertEqual(json.loads(path.read_text())["workerImage"], OTHER_IMAGE)
            # a project that drops its deadline loses the recorded one; a native matrix executor is validated and pinned
            machine.binding["project"] = {}
            machine.profile["projectMatrixExecutors"] = {"o/r": dict(kind="macos", image=OTHER_IMAGE)}
            machine.register()
            updated = json.loads(path.read_text())
            self.assertNotIn("acknowledgmentDeadlineSeconds", updated)
            self.assertEqual(updated["matrixExecutor"], dict(kind="macos", image=OTHER_IMAGE))
            machine.matrix.assert_called_with({"matrixExecutor": dict(kind="macos", image=OTHER_IMAGE)})
            machine.profile["projectMatrixExecutors"] = {}
            machine.register()
            self.assertNotIn("matrixExecutor", json.loads(path.read_text()))
            machine.profile["matrixExecutor"] = dict(kind="macos", image=IMAGE)
            machine.register()
            self.assertEqual(json.loads(path.read_text())["matrixExecutor"]["image"], IMAGE)
            # a GitHub-hosted journal is protected, its writer enrolled, and the proof appended only when it changed
            hosted = Path(scratch) / "hosted"
            hosted.mkdir()
            machine = Machine(hosted, remote="https://github.com/o/r.git")
            machine.assertions = self
            machine.store.read.return_value = (7, {"project": "o/r"})
            proofs = dict(ruleset=3, updatedAt="t")
            with patch.object(registration, "protect_journal", return_value=proofs) as journal, \
                    patch.object(registration, "install_journal_writer", return_value=["k1"]) as writer, \
                    patch.object(registration, "protect_writer", return_value={"ruleset": 4}):
                self.assertEqual(machine.register()["revision"], 1)
                journal.assert_called_once_with("o/r", previous=None)
                self.assertEqual(writer.call_args.args[1:], ("o/r", []))
                appended = machine.store.append.call_args.args
                expected = dict(ruleset=3, updatedAt="t", writer={"ruleset": 4}, writerKeys=["k1"])
                self.assertEqual((appended[0], appended[1]["journalProtection"]), (7, expected))
                machine.store.append.reset_mock()
                machine.store.read.return_value = (8, {"project": "o/r", "journalProtection": expected})
                self.assertEqual(machine.register()["revision"], 8)
                machine.store.append.assert_not_called()
                self.assertEqual(journal.call_args.kwargs, dict(previous=expected))
                self.assertEqual(writer.call_args.args[2], ["k1"])


if __name__ == "__main__":
    unittest.main()
