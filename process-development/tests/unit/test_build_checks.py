"""Train build policy, executor admission, container execution and build verification."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from subprocess import CompletedProcess
from unittest.mock import MagicMock, Mock, patch

from kit.runtime import build_checks as build
from kit.runtime.dispatch import Refused


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args], text=True).strip()


class BuildFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "project"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main", "--template=")
        self.binding = dict(root=str(self.repo), slug="example/repo", branch="main")
        self.first = self.commit("first")

    def commit(self, message, document=None):
        if document is not None:
            (self.repo / ".process").mkdir(exist_ok=True)
            (self.repo / ".process/project.json").write_text(json.dumps(document))
            git(self.repo, "add", ".process/project.json")
        git(self.repo, "-c", "user.email=t@localhost", "-c", "user.name=t", "commit", "-qm", message, "--allow-empty")
        return git(self.repo, "rev-parse", "HEAD")

    def policy(self, train=None, **more):
        return dict(train=dict(buildRows=["one", "two"], **(train or {})),
                    gate=[dict(id="one", command=["compile"]), dict(id="two", command=["check"])], **more)


class ConfiguredBuildTests(BuildFixture):
    def test_policy_refusals_name_the_defect_in_the_default_branch_configuration(self):
        base = self.commit("policy", self.policy())
        self.assertEqual(build.configured_build(self.repo, base, base), ([["compile"], ["check"]], {}, 3600))
        with self.assertRaisesRegex(Refused, "exact base and head"):
            build.configured_build(self.repo, "main", base)
        with self.assertRaisesRegex(Refused, "does not descend"):
            build.configured_build(self.repo, base, self.first)
        with self.assertRaisesRegex(Refused, "unavailable on the default branch"):
            build.configured_build(self.repo, self.first, self.first)
        (self.repo / ".process/project.json").write_text("{")
        git(self.repo, "add", ".process/project.json")
        unreadable = self.commit("unreadable")
        with self.assertRaisesRegex(Refused, "invalid default-branch train configuration"):
            build.configured_build(self.repo, unreadable, unreadable)
        admission = lambda value: self.commit("admission", self.policy(train=dict(loadAdmission=value)))
        for value, message in ((dict(limit=4), "requires a limit and named build rows"),
                               (dict(limit=0, rows=["one"]), "invalid train load threshold"),
                               (dict(limit=4, rows=["one", "one"]), "invalid train load threshold"),
                               (dict(limit=4, rows=["ghost"]), "invalid train load threshold")):
            with self.subTest(value):
                head = admission(value)
                with self.assertRaisesRegex(Refused, message):
                    build.configured_build(self.repo, head, head)
        head = self.commit("duplicate", dict(train=dict(buildRows=["one", "two"], loadAdmission=dict(limit=4, rows=["one"])),
                                            gate=[dict(id="one", command=["same"]), dict(id="two", command=["same"])]))
        with self.assertRaisesRegex(Refused, "ambiguous heavy build command"):
            build.configured_build(self.repo, head, head)
        head = admission(dict(limit=4, rows=["two"]))
        self.assertEqual(build.configured_build(self.repo, head, head)[1], {("check",): 4})


class ExecutorAdmissionTests(BuildFixture):
    def test_admission_waits_for_load_and_slot_and_the_guard_follows_the_owning_director(self):
        with build.train_admission("image", ["x"], None) as waits:
            self.assertIsNone(waits)
        with self.assertRaisesRegex(Refused, "owning Director's active train"), build.train_admission("image", ["x"], 4):
            pass
        home = self.root / "home"
        home.mkdir()
        occupied = []
        def sleeper(seconds):
            occupied.append(seconds)
            if len(occupied) == 2:
                wrapper["release"](holder)
        wrapper = __import__("runpy").run_path(str(Path(build.__file__).resolve().parents[1] / "scripts/heavy-lock.py"))
        with patch.object(Path, "home", return_value=home), patch.object(build, "sleep", side_effect=sleeper), \
                patch.object(build, "executor_load", side_effect=[9, 1, 1, 1]), \
                patch.dict(os.environ, {"HOME": str(home)}):
            folder = wrapper["open_folder"](str(home / ".process/state/train-admission"))
            holder, _ = wrapper["try_slot"](folder, 1, str(home / ".process/state/train-admission"), "train")
            self.assertIsNotNone(holder)
            def attempt():
                with build.train_admission("image", ["x"], 4, 60) as waits:
                    return waits
            waits = build.run_train_step(lambda: "owner", attempt)
        self.assertEqual([row["reason"] for row in waits], ["load", "train slot occupied"])
        self.assertEqual(occupied, [30, 30])
        os.close(folder)
        with patch.object(Path, "home", return_value=home), patch.object(build, "executor_load", return_value=0), \
                patch.dict(os.environ, {"HOME": str(home)}):
            (home / ".process/state/train-admission").parent.mkdir(parents=True, exist_ok=True)
            with patch("runpy.run_path", return_value=dict(load_settings=lambda _: dict(orphanReclaimSeconds=0),
                                                          whole=lambda *a: False)):
                with self.assertRaisesRegex(Refused, "positive whole number"):
                    build.run_train_step(lambda: "owner", lambda: build.train_admission("image", ["x"], 4).__enter__())

        self.assertIsNone(build.run_train_step(lambda: None, lambda: self.fail("must not run")))
        self.assertEqual(build.run_train_step(lambda: "owner", lambda: "ran"), "ran")
        build.confirm_train_running()
        wait = Mock(side_effect=[subprocess.TimeoutExpired("x", 1), "done"])
        self.assertEqual(build.run_train_step(lambda: "owner", lambda: build.wait_for_train(wait, 30)), "done")
        self.assertEqual(wait.call_count, 2)
        expiring = Mock(side_effect=subprocess.TimeoutExpired("x", 1))
        with self.assertRaises(subprocess.TimeoutExpired):
            build.run_train_step(lambda: "owner", lambda: build.wait_for_train(expiring, 0))
        wait = Mock(return_value="direct")
        self.assertEqual(build.wait_for_train(wait, 7), "direct")
        wait.assert_called_once_with(timeout=7)
        changed_director = Mock(side_effect=[dict(terminal="t1", sinceMs=1000)] * 2 + [dict(terminal="t2", sinceMs=2000)])
        in_flight = Mock(side_effect=subprocess.TimeoutExpired("build", 5))
        with self.subTest("a different Director starts mid-wait"), self.assertRaisesRegex(Refused, "Director stopped"):
            build.run_train_step(changed_director, lambda: build.wait_for_train(in_flight, 3600))
        in_flight.assert_called_once()


class ContainerTests(unittest.TestCase):
    image = "sha256:" + "b" * 64
    identity = "c" * 64

    def run_container(self, reservation=None, state=None, create=None, waiter_code=0, docker_env=None, **kwargs):
        commands = []
        state = state or dict(Status="exited", Error="", OOMKilled=False, ExitCode=0)
        def run(argv, **options):
            commands.append(argv)
            if "create" in argv:
                return CompletedProcess(argv, 0 if create is None else create, stdout=self.identity)
            return CompletedProcess(argv, 0, stdout=b"log" if "logs" in argv else "")
        def output(argv, **options):
            commands.append(argv)
            return b"engine-1\n" if "info" in argv else json.dumps(state).encode()
        waiter = MagicMock(returncode=waiter_code, args=["docker", "wait"])
        waiter.poll.return_value = None
        waiter.communicate.return_value = (str(state["ExitCode"]), "")
        process = MagicMock()
        process.__enter__.return_value = waiter
        from kit.runtime.worker import worker_argv
        command = ["verify"]
        with patch("kit.runtime.build_checks.subprocess.run", side_effect=run), \
                patch("kit.runtime.build_checks.subprocess.check_output", side_effect=output), \
                patch("kit.runtime.build_checks.subprocess.Popen", return_value=process), \
                patch.object(build, "pinned_docker", return_value=["docker", "--host", "unix:///pinned"]):
            try:
                result = build.run_container(worker_argv(self.image, command), self.image, command, reservation=reservation)
            except Exception as error:
                result = error
        return result, commands, waiter

    def test_container_creation_and_wait_failures_are_refused_and_cleaned(self):
        result, commands, _ = self.run_container(create=1)
        self.assertRegex(str(result), "failed to create the isolated build container")
        self.assertEqual([c[1] for c in commands], ["create"])
        result, commands, waiter = self.run_container(waiter_code=3)
        self.assertIsInstance(result, subprocess.CalledProcessError)
        waiter.kill.assert_called_once_with()
        self.assertEqual(commands[-1][1:3], ["rm", "--force"])

    def test_disposable_reservation_pins_the_engine_and_guards_the_container(self):
        wrapper = dict(guard_disposable=Mock(return_value="guard"), finish_disposable=Mock())
        result, commands, _ = self.run_container(reservation=(wrapper, ["slot"], 60))
        self.assertEqual(result, (0, b"log"))
        self.assertEqual(commands[0][:3], ["docker", "--host", "unix:///pinned"])
        wrapper["guard_disposable"].assert_called_once_with(self.identity, ["slot"], 60, b"engine-1", ["docker", "--host", "unix:///pinned"])
        wrapper["finish_disposable"].assert_called_once_with("guard", True)

    def test_pinned_docker_resolves_the_endpoint_once_with_its_tls_material(self):
        with patch.dict(os.environ, {"DOCKER_HOST": "tcp://engine:1"}, clear=False):
            os.environ.pop("DOCKER_CONTEXT", None)
            self.assertEqual(build.pinned_docker("docker"), ["docker", "--host", "tcp://engine:1"])
        info = dict(Endpoints=dict(docker=dict(Host="tcp://remote:2")), TLSMaterial=dict(docker=["ca.pem", "key.pem"]),
                    Storage=dict(TLSPath="/tls"))
        env = {k: v for k, v in os.environ.items() if k not in ("DOCKER_HOST", "DOCKER_CONTEXT")}
        with patch.dict(os.environ, env, clear=True), patch("subprocess.check_output", side_effect=lambda *a, **k: json.dumps(info).encode()):
            self.assertEqual(build.pinned_docker("docker"), ["docker", "--host", "tcp://remote:2", "--tlsverify",
                                                             "--tlscacert", "/tls/docker/ca.pem", "--tlskey", "/tls/docker/key.pem"])
            info["Endpoints"]["docker"].update(SkipTLSVerify=True)
            self.assertIn("--tls", build.pinned_docker("docker"))
            info["Endpoints"]["docker"]["Host"] = ""
            with self.assertRaisesRegex(Refused, "no Docker endpoint"):
                build.pinned_docker("docker")


class VerifyBuildTests(BuildFixture):
    def test_each_command_runs_in_its_own_checkout_and_the_first_failure_stops_the_run(self):
        base = self.commit("policy", self.policy())
        git(self.repo, "update-ref", "refs/remotes/origin/main", base)
        ran = []
        def run(image, command, tree):
            ran.append((command, Path(tree).is_dir()))
            return 1, b"failed"
        report = build.verify_build(self.binding, base, base, "image", run=run, archive=lambda log: "archived:" + log.decode())
        self.assertEqual(ran, [(["compile"], True)])
        self.assertFalse(report["passed"])
        self.assertEqual(report["checks"][0]["log"], "archived:failed")
        selected = build.verify_build(self.binding, base, base, "image", run=lambda *a: (0, b"ok"), selected=["check"])
        self.assertTrue(selected["passed"])
        self.assertEqual([c["command"] for c in selected["checks"]], [["check"]])
        with self.assertRaisesRegex(Refused, "absent from the default-branch build policy"):
            build.verify_build(self.binding, base, base, "image", run=run, selected=["other"])
        with self.assertRaisesRegex(Refused, "registered origin default branch"):
            build.verify_build(self.binding, self.first, self.first, "image", run=run)
