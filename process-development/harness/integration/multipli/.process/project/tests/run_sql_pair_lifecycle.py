"""Synthetic complete lifecycle, using genuine local temporary lockfiles and no Docker execution."""
import fcntl
import importlib.util
import json
import os
import runpy
import signal
import socket
import subprocess
import time
from pathlib import Path
import tempfile
import unittest
import unittest.mock as mock

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("pair_core_tests", Path(__file__).with_name("run_sql_pair.py"))
core = importlib.util.module_from_spec(spec)
spec.loader.exec_module(core)
pair, PLAN, IMAGE = core.pair, core.PLAN, core.IMAGE


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name).resolve()
        self.state = self.folder / "state.json"
        self.api = pair.allocator()
        self.paths = [str(self.folder / "lease")]
        pools = {"pools": ["pool-1", "pool-2"], "variable": "MULTIPLI_SQL_POOL"}
        self.api["load"] = lambda env: (pools, {})
        self.api["current"] = lambda env: (["pool-1", "pool-2"], ["pool-1", "pool-2"])
        self.api["lease_paths"] = lambda *args: (self.paths, str(self.folder / "admission"))
        self.calls, self.live, self.created = [], {}, 0
        self.failure = None
        self.addCleanup(mock.patch.stopall)
        self.sockets = mock.patch.object(pair, "socket").start()
        mock.patch.object(pair, "allocator", return_value=self.api).start()
        mock.patch.object(pair, "docker", side_effect=self.fake).start()
        mock.patch.dict(os.environ, {}, clear=True).start()
        mock.patch.dict(pair.capacity["reserve_pair"].__globals__,
                        _AUTHORITY=self.folder / "capacity", _LEASE_DIRECTORY=Path(self.paths[0])).start()

    def fake(self, args, deadline, folder):
        self.calls.append(args)
        with open(Path(self.paths[0]) / "pool-1") as contender:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args[:2] == ["exec", "--help"]:
            return "      --env-file list    Read in a file of environment variables\n"
        if args[0] == "info":
            return str(48 * 1024 ** 3)
        if args[:2] == ["image", "inspect"]:
            return json.dumps({"id": IMAGE, "volumes": {}})
        if args[:2] == ["container", "ls"]:
            return "\n".join(json.dumps({"id": cid, "names": row["name"][1:]})
                             for cid, row in self.live.items())
        if args[:2] == ["volume", "ls"]:
            return ""
        if args[:2] == ["container", "exec"]:
            self.assertEqual(["container", "exec", args[2], "/opt/mssql-tools18/bin/sqlcmd", "-?"], args)
            self.assertIn(args[2], self.live)
            if self.failure == "missing-tool":
                raise RuntimeError("synthetic missing executable; private diagnostic")
            return "synthetic sqlcmd syntax summary"
        if args[0] == "create":
            self.created += 1
            state = json.loads(self.state.read_text())
            entry = state["entries"][-1]
            self.assertIsNone(entry["id"])
            self.assertEqual("pending-create", entry["status"])
            expected = entry["expected"]
            self.assertEqual(state["nonce"], expected["nonce"])
            cid = ("d" if self.created == 1 else "e") * 64
            self.assertEqual(["create", "--pull=never", "--name", expected["name"],
                              "--label", "multipli.sql-pool=pool-1", "--label", "multipli.sql-owner=" + state["nonce"],
                              "--memory", str(expected["memory"]), "--publish", "127.0.0.1:%d:1433" % expected["port"],
                              "--env-file", str(self.folder / "create.env"), IMAGE], args)
            credentials = (self.folder / "create.env").read_text()
            password = credentials.split("MSSQL_SA_PASSWORD=", 1)[1].splitlines()[0]
            self.assertNotIn(password, " ".join(args))
            self.assertEqual(0o600, (self.folder / "create.env").stat().st_mode & 0o777)
            self.assertEqual("SQLCMDPASSWORD=" + password + "\n", (self.folder / "readiness.env").read_text())
            if self.failure == "second-create" and self.created == 2:
                raise RuntimeError("synthetic create refusal")
            live = {"id": cid, "name": "/" + expected["name"], "image": IMAGE,
                    "labels": {"multipli.sql-pool": "pool-1", "multipli.sql-owner": state["nonce"]},
                    "ports": {"1433/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(expected["port"])}]},
                    "memory": expected["memory"], "privileged": False, "network": "bridge", "binds": None,
                    "mounts": [], "volumes": {}, "user_mounts": [], "auto_remove": False}
            self.live[cid] = live
            if self.failure == "substitution":
                live["image"] = "sha256:" + "f" * 64
            if self.failure == "lost-id":
                self.failure = None
                raise TimeoutError("synthetic lost create response")
            return cid
        if args[0] == "inspect":
            target = args[-1]
            for cid, value in self.live.items():
                if target in (cid, value["name"][1:]):
                    return json.dumps(value)
            raise RuntimeError("synthetic unknown container")
        if args[0] == "start":
            return args[1]
        if args[0] == "exec":
            self.assertEqual(["exec", "--env-file", str(self.folder / "readiness.env"), args[3],
                              "/opt/mssql-tools18/bin/sqlcmd", "-S", "localhost", "-U", "sa", "-C", "-b",
                              "-h", "-1", "-W", "-Q", "SET NOCOUNT ON; SELECT 1;"], args)
            if self.failure == "readiness":
                raise TimeoutError("synthetic readiness timeout")
            if self.failure == "starting":
                self.failure = None
                raise RuntimeError("synthetic SQL still starting")
            return "1\n"
        if args[0] == "rm":
            self.assertEqual(["rm", "--force", "--volumes", args[-1]], args)
            saved = json.loads(self.state.read_text())
            self.assertIn(args[-1], [entry["id"] for entry in saved["entries"]])
            del self.live[args[-1]]
            return args[-1]
        return self.fail("unexpected synthetic Docker command: %r" % args)

    def test_fake_rejects_unrecognized_command(self):
        deadline = time.monotonic() + 1
        with pair.leased(PLAN, deadline):
            self.assertRaisesRegex(AssertionError, "unexpected synthetic Docker command",
                                   self.fake, ["unrecognized"], deadline, self.folder)

    def test_lifecycle_keeps_lease_through_fixed_validation_and_cleanup(self):
        with pair.owned_pair(PLAN, str(self.state)) as metadata:
            self.assertEqual({"worker": {"container": "multipli-pool-1-sql-worker", "port": 54197,
                                         "memory_bytes": 8589934592},
                              "repository": {"container": "multipli-pool-1-sql-repository", "port": 54198,
                                             "memory_bytes": 6442450944}}, metadata)
            self.assertEqual(2, len(self.live))
            self.assertCountEqual(self.sockets.socket.return_value.__enter__.return_value.bind.call_args_list,
                                  [mock.call(("127.0.0.1", port)) for port in (54197, 54198)])
        self.assertEqual({}, self.live)
        self.assertEqual("complete", json.loads(self.state.read_text())["cleanup"])
        with open(Path(self.paths[0]) / "pool-1") as contender:
            fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_lost_create_response_reconciles_nonce_and_removes_by_id(self):
        self.failure = "lost-id"
        with self.assertRaises(TimeoutError):
            with pair.owned_pair(PLAN, str(self.state)):
                pass
        self.assertEqual({}, self.live)
        self.assertTrue(any(call[0] == "rm" for call in self.calls))

    def test_second_create_failure_preserves_unknown_id_and_cleans_first(self):
        self.failure = "second-create"
        with self.assertRaises(RuntimeError):
            with pair.owned_pair(PLAN, str(self.state)):
                pass
        self.assertEqual({}, self.live)
        state = json.loads(self.state.read_text())
        self.assertEqual("pending", state["cleanup"])
        self.assertEqual("removed", state["entries"][0]["status"])
        self.assertIsNone(state["entries"][1]["id"])

    def test_readiness_failure_cleans_created_container(self):
        self.failure = "readiness"
        with self.assertRaises(TimeoutError):
            with pair.owned_pair(PLAN, str(self.state)):
                pass
        self.assertEqual({}, self.live)
        self.assertTrue(any(call[0] == "rm" for call in self.calls))

    def test_existing_state_is_never_reused_for_creation(self):
        self.state.write_text("{}")
        self.state.chmod(0o600)
        with self.assertRaises(ValueError):
            with pair.owned_pair(PLAN, str(self.state)):
                pass
        self.assertEqual([], self.calls)

    def test_recovery_rejects_foreign_state_before_docker(self):
        self.state.write_text(json.dumps({"pool": "pool-2", "nonce": "f" * 64, "entries": []}))
        self.state.chmod(0o600)
        with self.assertRaises(ValueError):
            pair.recover(PLAN, str(self.state))
        self.assertEqual([], self.calls)

    def test_preflight_refusals_create_nothing(self):
        for refusal in ("capacity", "image", "capability", "name"):
            with self.subTest(refusal=refusal):
                def refused(args, deadline, folder):
                    if args[0] == "info" and refusal == "capacity":
                        return "1024"
                    if args[:2] == ["image", "inspect"] and refusal == "image":
                        return json.dumps({"id": "sha256:" + "f" * 64, "volumes": {}})
                    if args[:2] == ["exec", "--help"] and refusal == "capability":
                        return "unsupported"
                    if args[:2] == ["container", "ls"] and refusal == "name":
                        return json.dumps({"id": "f" * 64, "names": "multipli-pool-1-sql-worker"}) + "\n"
                    return self.fake(args, deadline, folder)
                with mock.patch.object(pair, "docker", side_effect=refused), self.assertRaises(ValueError):
                    with pair.owned_pair(PLAN, str(self.state)):
                        pass
                self.assertEqual(0, self.created)
                self.assertFalse(self.state.exists())

    def test_occupied_loopback_port_refuses_before_create(self):
        with mock.patch.object(pair, "socket", socket), socket.socket() as owner:
            owner.bind(("127.0.0.1", 0))
            owner.listen()
            plan = dict(PLAN, worker_port=owner.getsockname()[1])
            with self.assertRaises(ValueError):
                with pair.owned_pair(plan, str(self.state)):
                    pass
        self.assertEqual(0, self.created)

    def test_readiness_retries_startup_failure_within_work_deadline(self):
        self.failure = "starting"
        try:
            with pair.owned_pair(PLAN, str(self.state)) as metadata:
                self.assertEqual(2, len(metadata))
        except RuntimeError as error:
            self.fail("transient startup error escaped: %s" % error)
        self.assertEqual(3, sum(call[0] == "exec" and call[1] != "--help" for call in self.calls))

    def test_returned_id_is_verified_before_start_or_sql(self):
        self.failure = "substitution"
        with self.assertRaises(ValueError):
            with pair.owned_pair(PLAN, str(self.state)):
                pass
        self.assertFalse(any(call[0] in ("start", "rm") or call[0] == "exec" and call[1] != "--help"
                             for call in self.calls))

    def test_fixed_readiness_capability_is_checked_before_each_query(self):
        with pair.owned_pair(PLAN, str(self.state)):
            probes = [call for call in self.calls if call[:2] == ["container", "exec"]]
            self.assertEqual([["container", "exec", "d" * 64, "/opt/mssql-tools18/bin/sqlcmd", "-?"],
                              ["container", "exec", "e" * 64, "/opt/mssql-tools18/bin/sqlcmd", "-?"]], probes)
            for probe in probes:
                query = next(call for call in self.calls if call[:2] == ["exec", "--env-file"] and call[3] == probe[2])
                self.assertLess(self.calls.index(probe), self.calls.index(query))
                self.assertLess(self.calls.index(["start", probe[2]]), self.calls.index(probe))

    def test_capability_timeout_preserves_cleanup_without_query_or_retry(self):
        probes = []
        def timed_out(args, deadline, folder):
            if args[:2] == ["container", "exec"]:
                probes.append((args, deadline))
                raise TimeoutError("synthetic capability deadline")
            return self.fake(args, deadline, folder)
        with mock.patch.object(pair, "docker", side_effect=timed_out), mock.patch.object(time, "sleep") as sleep:
            try:
                with self.assertRaisesRegex(TimeoutError, "capability deadline"):
                    with pair.owned_pair(PLAN, str(self.state)):
                        self.fail("capability timeout yielded")
            except ValueError:
                self.fail("capability timeout was misclassified as an absent executable")
            sleep.assert_not_called()
        self.assertEqual(1, len(probes))
        self.assertFalse(any(call[:2] == ["exec", "--env-file"] for call in self.calls))
        self.assertEqual({}, self.live)

    def test_cleanup_transport_failure_keeps_pending_state_and_releases_lease(self):
        before = {number: signal.getsignal(number) for number in pair.STOP}
        removals = []
        def refused(args, deadline, folder):
            if args[0] == "rm":
                removals.append(args[-1])
                raise RuntimeError("synthetic removal failure")
            return self.fake(args, deadline, folder)
        with mock.patch.object(pair, "docker", side_effect=refused):
            with self.assertRaisesRegex(RuntimeError, "cleanup pending"):
                with pair.owned_pair(PLAN, str(self.state)):
                    pass
        self.assertEqual(2, len(removals))
        self.assertEqual(2, len(self.live))
        self.assertEqual("pending", json.loads(self.state.read_text())["cleanup"])
        self.assertEqual(before, {number: signal.getsignal(number) for number in before})
        with open(Path(self.paths[0]) / "pool-1") as contender:
            fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_credential_failure_before_create_releases_lease_and_restores_handlers(self):
        before = {number: signal.getsignal(number) for number in pair.STOP}
        with mock.patch.object(pair, "credentials", side_effect=OSError("synthetic private write failure")):
            with self.assertRaisesRegex(OSError, "private write failure"):
                with pair.owned_pair(PLAN, str(self.state)):
                    self.fail("credential failure yielded")
        self.assertEqual(0, self.created)
        self.assertFalse(self.state.exists())
        self.assertEqual(before, {number: signal.getsignal(number) for number in before})
        with open(Path(self.paths[0]) / "pool-1") as contender:
            fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_stop_signals_and_body_error_cleanup_and_restore(self):
        before = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGHUP)}
        for stop in (signal.SIGINT, signal.SIGHUP, None):
            with self.subTest(stop=stop):
                self.created = 0
                def stopped_body():
                    with pair.owned_pair(PLAN, str(self.state)):
                        if stop:
                            os.kill(os.getpid(), stop)
                            self.fail("real stop signal did not interrupt")
                        raise LookupError("synthetic body failure")
                self.assertRaises(InterruptedError if stop else LookupError, stopped_body)
                self.assertEqual({}, self.live)
                self.assertTrue(self.state.is_file(), "owned lifecycle helper did not persist its journal")
                self.assertEqual("complete", json.loads(self.state.read_text())["cleanup"])
                self.assertEqual(before, {number: signal.getsignal(number) for number in before})
                with open(Path(self.paths[0]) / "pool-1") as contender:
                    fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.state.unlink()
                (self.folder / "create.env").unlink()
                (self.folder / "readiness.env").unlink()

    def test_missing_tool_refuses_without_query_or_startup_retry(self):
        self.failure = "missing-tool"
        with mock.patch.object(time, "sleep") as sleep:
            with self.assertRaisesRegex(ValueError, "readiness executable is unavailable"):
                with pair.owned_pair(PLAN, str(self.state)):
                    pass
            sleep.assert_not_called()
        self.assertFalse(any(call[:2] == ["exec", "--env-file"] for call in self.calls))
        self.assertEqual({}, self.live)

    def test_metadata_satisfies_existing_fixture_validator(self):
        fixture = runpy.run_path(str(ROOT / "shared/tools/sql_fixture.py"))
        with pair.owned_pair(PLAN, str(self.state)) as metadata:
            for kind, value in metadata.items():
                live = next(item for item in self.live.values() if item["name"] == "/" + value["container"])
                observation = {key: live[key] for key in ("name", "labels", "ports", "memory")}
                self.assertEqual({"name", "labels", "ports", "memory"}, set(observation))
                with mock.patch.dict(os.environ, {"MULTIPLI_SQL_POOL": "pool-1"}), \
                        mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, json.dumps(observation), "")):
                    try:
                        validated = fixture["validate_server"](value, kind)
                    except ValueError:
                        self.fail("generated metadata violates the existing fixture validator contract")
                    self.assertEqual(value, validated)

    def test_cleanup_retains_reserved_deadline_after_work_timeout(self):
        events = []
        def observed(args, deadline, folder):
            events.append((args[0], deadline))
            return self.fake(args, deadline, folder)
        self.failure = "readiness"
        with mock.patch.object(pair.time, "monotonic", return_value=100), mock.patch.object(pair, "docker", side_effect=observed):
            with self.assertRaises(TimeoutError):
                with pair.owned_pair(PLAN, str(self.state)):
                    pass
        self.assertTrue(any(command == "rm" for command, deadline in events))
        self.assertTrue(all(deadline == 700 for command, deadline in events if command == "rm"))
        self.assertTrue(all(deadline == 460 for command, deadline in events if command in ("create", "start", "exec")))
        self.assertEqual({}, self.live)

    def test_repeated_stop_during_cleanup_preserves_handles_and_restores_handlers(self):
        before = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, [])
        def interrupted(args, deadline, folder):
            if args[0] == "rm":
                self.assertTrue(set((signal.SIGINT, signal.SIGTERM, signal.SIGHUP)).issubset(
                    signal.pthread_sigmask(signal.SIG_BLOCK, [])))
                os.kill(os.getpid(), signal.SIGTERM)
                os.kill(os.getpid(), signal.SIGTERM)
                self.assertIn(signal.SIGTERM, signal.sigpending(), "stop injection did not queue a real signal")
            return self.fake(args, deadline, folder)
        def stopped_body():
            with pair.owned_pair(PLAN, str(self.state)):
                raise InterruptedError("synthetic first stop")
        with mock.patch.object(pair, "docker", side_effect=interrupted):
            self.assertRaises(InterruptedError, stopped_body)
        self.assertEqual({}, self.live)
        self.assertTrue(self.state.is_file(), "owned lifecycle helper did not persist its journal")
        self.assertEqual("complete", json.loads(self.state.read_text())["cleanup"])
        self.assertEqual(mask, signal.pthread_sigmask(signal.SIG_BLOCK, []))
        self.assertEqual(before, {number: signal.getsignal(number) for number in before})
        with open(Path(self.paths[0]) / "pool-1") as contender:
            fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)


class DockerTests(unittest.TestCase):
    def test_credential_directory_swap_refuses_before_any_write(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw).resolve()
            folder, moved, substitute = (root / name for name in ("owned", "moved", "substitute"))
            folder.mkdir(mode=0o700)
            substitute.mkdir(mode=0o700)
            pair.private_path(str(folder / "state.json"), missing=True)
            folder.rename(moved)
            folder.symlink_to(substitute, target_is_directory=True)
            with self.assertRaises(OSError):
                pair.credentials(folder)
            self.assertEqual([], list(moved.iterdir()))
            self.assertEqual([], list(substitute.iterdir()))

    def test_credentials_write_through_open_directory_after_path_swap(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw).resolve()
            folder, moved, substitute = (root / name for name in ("owned", "moved", "substitute"))
            folder.mkdir(mode=0o700)
            substitute.mkdir(mode=0o700)
            original = os.fstat
            def swapped(fd):
                found = original(fd)
                folder.rename(moved)
                folder.symlink_to(substitute, target_is_directory=True)
                self.assertTrue(folder.is_symlink(), "replacement symlink was not installed")
                self.assertEqual(substitute, folder.resolve())
                return found
            with mock.patch.object(pair.os, "fstat", side_effect=swapped):
                pair.credentials(folder)
            self.assertEqual([], list(substitute.iterdir()))
            self.assertEqual({"create.env", "readiness.env"}, {path.name for path in moved.iterdir()})
            self.assertTrue(all(path.stat().st_mode & 0o777 == 0o600 for path in moved.iterdir()))
            create = (moved / "create.env").read_text()
            self.assertEqual("SQLCMDPASSWORD=" + create.split("MSSQL_SA_PASSWORD=", 1)[1],
                             (moved / "readiness.env").read_text())

    def test_credentials_close_descriptors_on_validation_open_write_and_sync_failures(self):
        for stage in ("validation", "open", "write", "sync"):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as raw:
                folder = Path(raw).resolve()
                opened, handles = [], []
                original_open, original_fdopen = os.open, os.fdopen
                def tracked_open(path, flags, mode=0o777, **kwargs):
                    if stage == "open" and path == "create.env":
                        raise OSError("synthetic private open failure")
                    fd = original_open(path, flags, mode, **kwargs)
                    opened.append(fd)
                    return fd
                def tracked_fdopen(fd, mode):
                    handle = original_fdopen(fd, mode)
                    handles.append(handle)
                    if stage == "write":
                        handle.write = mock.Mock(side_effect=OSError("synthetic private write failure"))
                    return handle
                with mock.patch.object(pair.os, "open", side_effect=tracked_open), \
                        mock.patch.object(pair.os, "fdopen", side_effect=tracked_fdopen):
                    if stage == "validation":
                        with mock.patch.object(pair.os, "fstat", side_effect=OSError("synthetic validation failure")), self.assertRaises(OSError):
                            pair.credentials(folder)
                    elif stage == "sync":
                        with mock.patch.object(pair.os, "fsync", side_effect=OSError("synthetic sync failure")), self.assertRaises(OSError):
                            pair.credentials(folder)
                    else:
                        with self.assertRaises(OSError):
                            pair.credentials(folder)
                self.assertTrue(opened)
                self.assertTrue(all(handle.closed for handle in handles))
                for fd in opened:
                    with self.assertRaises(OSError):
                        os.fstat(fd)
                self.assertFalse((folder / "readiness.env").exists())

    def test_transport_pins_local_authority_and_bounds_each_wait(self):
        for deadline, timeout in ((130, 7), (200, 30)):
            with self.subTest(deadline=deadline), mock.patch.object(pair, "check_docker"), \
                    mock.patch.object(pair.time, "monotonic", return_value=123), \
                    mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, " safe ", "")) as run:
                self.assertEqual("safe", pair.docker(["info"], deadline, "/private/synthetic-owned"))
                run.assert_called_once_with(
                    ["/Applications/Docker.app/Contents/Resources/bin/docker", "--host", "unix:///var/run/docker.sock",
                     "--config", "/private/synthetic-owned", "info"], env={"PATH": "/usr/bin:/bin"},
                    stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout, check=False)
        with mock.patch.object(pair, "check_docker"), mock.patch.object(pair.time, "monotonic", return_value=123), \
                mock.patch.object(subprocess, "run") as run:
            try:
                with self.assertRaises(TimeoutError):
                    pair.docker(["info"], 123, "/private/synthetic-owned")
            except RuntimeError:
                self.fail("expired operator deadline was converted to a retryable Docker failure")
            run.assert_not_called()

    def test_transport_exception_diagnostics_are_never_forwarded(self):
        for error, kind in ((OSError("synthetic-private-diagnostic"), RuntimeError),
                            (subprocess.TimeoutExpired(["synthetic-private-diagnostic"], 1,
                                                       output="synthetic-private-diagnostic"), TimeoutError)):
            with self.subTest(kind=kind), mock.patch.object(pair, "check_docker"), \
                    mock.patch.object(subprocess, "run", side_effect=error):
                with self.assertRaises(kind) as caught:
                    pair.docker(["info"], time.monotonic() + 1, "/private/synthetic-owned")
                self.assertNotIn("synthetic-private-diagnostic", str(caught.exception))

    def test_credentials_refuse_nonprivate_storage_before_writes(self):
        for refusal in ("mode", "owner"):
            with self.subTest(refusal=refusal), tempfile.TemporaryDirectory() as raw:
                folder = Path(raw).resolve()
                folder.chmod(0o755 if refusal == "mode" else 0o700)
                found = pair.types.SimpleNamespace(st_mode=folder.stat().st_mode,
                                                  st_uid=os.getuid() + (1 if refusal == "owner" else 0))
                self.assertEqual(refusal == "owner", found.st_uid != os.getuid())
                self.assertEqual(0o755 if refusal == "mode" else 0o700, found.st_mode & 0o777)
                with mock.patch.object(pair.os, "fstat", return_value=found), self.assertRaises(ValueError):
                    pair.credentials(folder)
                self.assertEqual([], list(folder.iterdir()))

    def test_credentials_never_follow_or_overwrite_existing_env_files(self):
        for symlink in (False, True):
            with self.subTest(symlink=symlink), tempfile.TemporaryDirectory() as raw:
                folder = Path(raw).resolve()
                target = folder / "preserve.env"
                target.write_text("synthetic original bytes")
                create = folder / "create.env"
                if symlink:
                    create.symlink_to(target)
                else:
                    create.write_text("synthetic original bytes")
                with self.assertRaises(OSError):
                    pair.credentials(folder)
                self.assertEqual("synthetic original bytes", target.read_text())
                self.assertEqual("synthetic original bytes", create.read_text())
                self.assertFalse((folder / "readiness.env").exists())

    def test_diagnostics_are_suppressed_on_failure(self):
        secret = "synthetic-never-public-password"
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(os, "stat"), \
                mock.patch.object(pair, "check_docker", create=True), \
                mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1, secret, secret)):
            with self.assertRaisesRegex(RuntimeError, "Docker operation failed") as caught:
                pair.docker(["info"], time.monotonic() + 1, folder)
            self.assertNotIn(secret, str(caught.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)
