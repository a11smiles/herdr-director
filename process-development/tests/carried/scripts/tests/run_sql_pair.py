"""Owned SQL pair contracts using fake Docker and real isolated temporary lease files only."""
import contextlib
import fcntl
import importlib.util
import io
import json
import os
import runpy
from pathlib import Path
import tempfile
import time
import unittest
import unittest.mock as mock

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parents[3] / "kit" / "scripts"  # the staged kit
PROJECT = runpy.run_path(str(HERE / "sql_pair_project.py"))["install"]()  # PROCESS_PROJECT_ROOT, before any module loads
spec = importlib.util.spec_from_file_location("sql_pair", SCRIPTS / "sql_pair.py")
pair = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pair)
IMAGE = "sha256:" + "a" * 64
ID = "b" * 64
NONCE = "c" * 64
PLAN = {"pool": "pool-1", "task": "issue-2196", "image": IMAGE, "worker_port": 54197, "repository_port": 54198}


class PairTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name).resolve()
        self.plan = self.folder / "plan.json"
        self.state = self.folder / "state.json"
        self.write(self.plan, PLAN)

    def write(self, path, value):
        path.write_text(json.dumps(value))
        path.chmod(0o600)

    def test_plan_retains_only_fixed_assignment_fields(self):
        self.assertEqual(PLAN, pair.read_plan(str(self.plan)))

    def test_invalid_plan_refuses_before_effects(self):
        rows = [None, [], "", 0, "nonempty", {}, dict(PLAN, command="docker ps"),
                dict(PLAN, pool="codex"), dict(PLAN, pool="pool-1\n"), dict(PLAN, task="x\n"),
                dict(PLAN, image="sha256:123"), dict(PLAN, image=IMAGE + "\n"),
                dict(PLAN, worker_port=True), dict(PLAN, worker_port=0), dict(PLAN, repository_port=65536),
                dict(PLAN, repository_port=54197)]
        for key in PLAN:
            rows += [{k: v for k, v in PLAN.items() if k != key}, dict(PLAN, **{key: None}), dict(PLAN, **{key: []})]
        for row in rows:
            with self.subTest(row=row):
                self.write(self.plan, row)
                with self.assertRaises(ValueError):
                    pair.read_plan(str(self.plan))

    def test_private_plan_rejects_links_permissions_duplicates_and_missing(self):
        for mode in (0, 0o644, 0o700):
            with self.subTest(mode=mode):
                self.plan.chmod(mode)
                with self.assertRaises(ValueError):
                    pair.read_plan(str(self.plan))
        self.plan.chmod(0o600)
        link = self.folder / "link.json"
        link.symlink_to(self.plan)
        with self.assertRaises(ValueError):
            pair.read_plan(str(link))
        with self.assertRaises(ValueError):
            pair.read_plan(str(self.folder / "missing.json"))
        self.plan.write_text('{"pool":"pool-1","pool":"pool-2"}')
        with self.assertRaises(ValueError):
            pair.read_plan(str(self.plan))

    def allocator_fixture(self):
        api = pair.allocator()
        pools = {"pools": ["pool-1", "pool-2", "codex"], "reviewerPool": "codex",
                 "poolCount": 2, "variable": "DEMO_SQL_POOL", "namePattern": "[a-z0-9-]+"}
        paths = [str(self.folder / "leases-a"), str(self.folder / "leases-b")]
        admission = str(self.folder / "admission")
        api["load"] = lambda env: (pools, {})
        api["current"] = lambda env: (["pool-1", "pool-2"], ["pool-1", "pool-2", "codex"])
        api["lease_paths"] = lambda *args: (paths, admission)
        return api, paths, admission

    def test_actual_files_exclude_contender_until_context_exit(self):
        api, paths, _ = self.allocator_fixture()
        with mock.patch.object(pair, "allocator", return_value=api), mock.patch.dict(os.environ, {}, clear=True):
            with pair.leased(PLAN, time.monotonic() + 1) as held:
                self.assertEqual(2, len(held))
                self.assertTrue(all(not f.closed for f in held))
                for path in paths:
                    with open(Path(path) / "pool-1") as contender:
                        with self.assertRaises(BlockingIOError):
                            fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertTrue(all(f.closed for f in held))
            with open(Path(paths[0]) / "pool-1") as contender:
                fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_pool_mismatches_refuse_without_yielding(self):
        api, paths, _ = self.allocator_fixture()
        for inherited, assignment in (("pool-2", "pool-1"), (None, "pool-2")):
            with self.subTest(inherited=inherited, assignment=assignment):
                env = {} if inherited is None else {"DEMO_SQL_POOL": inherited}
                with mock.patch.object(pair, "allocator", return_value=api), mock.patch.dict(os.environ, env, clear=True):
                    with self.assertRaises(ValueError):
                        with pair.leased(dict(PLAN, pool=assignment), time.monotonic() + 1):
                            pass

    def test_record_failure_releases_obtained_files(self):
        api, paths, _ = self.allocator_fixture()
        api["record"] = mock.Mock(side_effect=ValueError("synthetic record failure"))
        with mock.patch.object(pair, "allocator", return_value=api), mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "synthetic record"):
                with pair.leased(PLAN, time.monotonic() + 1):
                    pass
        with open(Path(paths[0]) / "pool-1") as contender:
            fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_release_error_still_closes_every_obtained_handle(self):
        api, paths, _ = self.allocator_fixture()
        obtained = []
        def interrupted_release(held, empty):
            obtained.extend(held)
            held[0].close()
            self.assertTrue(held[0].closed)
            self.assertTrue(all(not handle.closed for handle in held[1:]))
            raise OSError("synthetic record clearing failed")
        api["release_all"] = interrupted_release
        with mock.patch.object(pair, "allocator", return_value=api), mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(OSError, "record clearing"):
                with pair.leased(PLAN, time.monotonic() + 1):
                    pass
        self.addCleanup(lambda: [handle.close() for handle in obtained])
        self.assertEqual(2, len(obtained), "release helper did not capture both actual handles")
        self.assertTrue(all(handle.closed for handle in obtained), "release failure leaked an actual lease handle")

    def test_deadline_expired_during_record_never_yields_handles(self):
        api, paths, _ = self.allocator_fixture()
        record = api["record"]
        with mock.patch.object(pair.time, "monotonic", return_value=0) as clock:
            def delayed_record(held, task):
                record(held, task)
                self.assertTrue(all(task in os.pread(handle.fileno(), 4096, 0).decode() for handle in held),
                                "record helper omitted actual durable records")
                clock.return_value = 2
            api["record"] = delayed_record
            with mock.patch.object(pair, "allocator", return_value=api), mock.patch.dict(os.environ, {}, clear=True):
                with self.assertRaises(TimeoutError):
                    with pair.leased(PLAN, 1):
                        self.fail("expired admission yielded lease handles")
        for path in paths:
            with open(Path(path) / "pool-1") as contender:
                fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_admission_contention_ends_at_operator_deadline(self):
        api, paths, admission = self.allocator_fixture()
        with api["open_admission"](admission) as owner:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
            start = time.monotonic()
            with mock.patch.object(pair, "allocator", return_value=api), mock.patch.dict(os.environ, {}, clear=True):
                with self.assertRaises(TimeoutError):
                    with pair.leased(PLAN, start + 0.04):
                        self.fail("contended admission yielded")
            self.assertLess(time.monotonic() - start, 0.5)
        with api["open_admission"](admission) as contender:
            fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def expected(self):
        return {"name": "demo-pool-1-sql-worker", "pool": "pool-1", "nonce": NONCE,
                "image": IMAGE, "port": 54197, "memory": 8589934592}

    def live(self):
        return {"id": ID, "name": "/demo-pool-1-sql-worker", "image": IMAGE,
                "labels": {"demo.sql-pool": "pool-1", "demo.sql-owner": NONCE},
                "ports": {"1433/tcp": [{"HostIp": "127.0.0.1", "HostPort": "54197"}]},
                "memory": 8589934592, "privileged": False, "network": "bridge", "binds": None,
                "mounts": [], "volumes": {}, "user_mounts": [], "auto_remove": False}

    def test_exact_identity_returns_verified_id_and_volume_provenance(self):
        self.assertEqual((ID, []), pair.identity(self.live(), self.expected()))

    def test_identity_refuses_substitution_or_unsafe_configuration(self):
        rows = [{"id": "short"}, {"name": "/foreign"}, {"image": "sha256:" + "d" * 64},
                {"labels": {"demo.sql-pool": "pool-1", "demo.sql-owner": "d" * 64}},
                {"memory": 6442450944}, {"ports": {"1433/tcp": [{"HostIp": "0.0.0.0", "HostPort": "54197"}]}},
                {"privileged": True}, {"network": "host"}, {"binds": ["/x:/x"]},
                {"user_mounts": [{}]}, {"auto_remove": True}]
        for changes in rows:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                pair.identity(dict(self.live(), **changes), self.expected())

    def test_state_is_private_and_durable_before_return(self):
        with mock.patch.object(os, "fsync", wraps=os.fsync) as sync:
            pair.save_state(str(self.state), {"nonce": NONCE, "entries": []})
            self.assertTrue(self.state.exists())
            self.assertEqual(0o600, self.state.stat().st_mode & 0o777)
            self.assertEqual({"nonce": NONCE, "entries": []}, json.loads(self.state.read_text()))
            self.assertGreaterEqual(sync.call_count, 2)

    def test_lost_id_is_persisted_before_any_delete(self):
        entry = {"expected": self.expected(), "id": None, "volumes": [], "status": "pending-create"}
        state = {"nonce": NONCE, "entries": [entry]}
        calls = []

        def docker(args):
            calls.append(args)
            if args[0] == "inspect":
                return json.dumps(self.live())
            self.assertEqual(ID, json.loads(self.state.read_text())["entries"][0]["id"])
            self.assertEqual(["rm", "--force", "--volumes", ID], args)
            return ID

        pair.reconcile(entry, state, str(self.state), docker)
        self.assertEqual("removed", entry["status"])
        self.assertEqual(ID, entry["id"])
        self.assertEqual(2, len(calls))

    def test_mismatched_recovery_never_removes(self):
        entry = {"expected": self.expected(), "id": None, "volumes": [], "status": "pending-create"}
        state = {"nonce": NONCE, "entries": [entry]}
        docker = mock.Mock(return_value=json.dumps(dict(self.live(), image="foreign")))
        with self.assertRaises(ValueError):
            pair.reconcile(entry, state, str(self.state), docker)
        self.assertEqual(1, docker.call_count)
        self.assertIsNone(entry["id"])

    def test_cli_file_failures_name_inputs_on_one_line_without_raw_details(self):
        for action in ("lifecycle", "recover"):
            for input_path in (self.plan, self.state):
                with self.subTest(action=action, input_path=input_path):
                    output = io.StringIO()
                    with mock.patch.object(pair, "read_plan", side_effect=ValueError("synthetic-secret\nraw diagnostic")), \
                            contextlib.redirect_stderr(output):
                        result = pair.main([action, "--plan", str(self.plan), "--state", str(self.state)])
                    self.assertEqual(2, result)
                    self.assertEqual(1, len(output.getvalue().splitlines()))
                    self.assertIn(str(input_path), output.getvalue())
                    self.assertNotIn("synthetic-secret", output.getvalue())

    def test_cli_real_file_failures_preserve_inputs_and_name_the_path(self):
        for case in ("missing-plan", "unreadable-plan", "plan-directory", "duplicate-plan", "missing-state"):
            with self.subTest(case=case), tempfile.TemporaryDirectory(dir=self.folder) as raw:
                folder = Path(raw).resolve()
                plan, state = folder / "plan.json", folder / "state.json"
                contents = (json.dumps(PLAN) + "\r\n").encode()
                if case == "duplicate-plan":
                    contents = b'{"pool":"pool-1","pool":"pool-2"}\r\n'
                if case == "plan-directory":
                    plan.mkdir()
                elif case != "missing-plan":
                    plan.write_bytes(contents)
                    plan.chmod(0 if case == "unreadable-plan" else 0o600)
                if case == "missing-plan":
                    self.assertFalse(plan.exists())
                elif case == "plan-directory":
                    self.assertTrue(plan.is_dir())
                else:
                    self.assertTrue(plan.is_file())
                    self.assertEqual(0 if case == "unreadable-plan" else 0o600, plan.stat().st_mode & 0o777)
                    if case == "duplicate-plan":
                        self.assertEqual(2, contents.count(b'"pool"'))
                    if case == "missing-state":
                        self.assertEqual(PLAN, pair.read_plan(str(plan)))
                self.assertFalse(state.exists())
                output, stdout = io.StringIO(), io.StringIO()
                with contextlib.redirect_stderr(output), contextlib.redirect_stdout(stdout), \
                        mock.patch.object(pair, "allocator") as allocator, mock.patch.object(pair, "docker") as docker:
                    self.assertEqual(2, pair.main(["recover", "--plan", str(plan), "--state", str(state)]))
                    allocator.assert_not_called()
                    docker.assert_not_called()
                self.assertEqual("", stdout.getvalue())
                self.assertEqual(1, len(output.getvalue().splitlines()))
                self.assertIn(str(state if case == "missing-state" else plan), output.getvalue())
                if plan.is_file():
                    plan.chmod(0o600)
                    self.assertEqual(contents, plan.read_bytes())

    def test_anonymous_volume_destinations_and_names_are_one_to_one(self):
        expected = dict(self.expected(), volumes=["/data", "/log"])
        first = {"Type": "volume", "Name": "d" * 64, "Destination": "/data", "RW": True}
        second = {"Type": "volume", "Name": "e" * 64, "Destination": "/log", "RW": True}
        for changes in ({"Destination": "/data"}, {"Name": "d" * 64}):
            with self.subTest(changes=changes):
                live = dict(self.live(), volumes={"/data": {}, "/log": {}}, mounts=[first, dict(second, **changes)])
                with self.assertRaises(ValueError):
                    pair.identity(live, expected)


if __name__ == "__main__":
    unittest.main(verbosity=2)
