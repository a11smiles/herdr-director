"""Bounded synthetic private-recovery tests. No real daemon or shared lease.

Usage: python3 -I -B run_sql_pair_state.py [unittest selectors]
"""
import ast
import copy
import fcntl
import importlib.util
import json
import os
import runpy
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock as mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parents[3] / "kit" / "scripts"  # the staged kit
PROJECT = runpy.run_path(str(HERE / "sql_pair_project.py"))["install"]()  # PROCESS_PROJECT_ROOT, before any module loads
SOURCE = SCRIPTS / "sql_pair_state.py"
spec = importlib.util.spec_from_file_location("sql_pair_state", SOURCE)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
SETTINGS = runpy.run_path(str(SCRIPTS / "sql_pair_config.py"))["settings"]()
module.configure(SETTINGS)
PLAN = {"pool": "pool-1", "task": "issue-2201", "image": "sha256:" + "a" * 64,
        "worker_port": 14551, "repository_port": 14552}
NONCE = "b" * 64
CID = "c" * 64
VOLUMES = ["/var/opt/mssql", "/var/opt/sql"]


def config(kind="worker", volumes=None):
    return {"name": "demo-pool-1-sql-" + kind, "pool": "pool-1", "nonce": NONCE,
            "image": "sha256:" + "a" * 64, "port": 14551 if kind == "worker" else 14552,
            "memory": 8589934592 if kind == "worker" else 6442450944,
            "volumes": VOLUMES[:] if volumes is None else volumes}


def intent(kinds=("worker",), volumes=None):
    return {"plan": copy.deepcopy(PLAN), "nonce": NONCE, "cleanup": "pending",
            "entries": [{"expected": config(kind, volumes), "id": None, "volumes": [],
                         "status": "pending-create"} for kind in kinds]}


def live_resource(expected=None, cid=CID):
    expected = expected or config()
    return {"id": cid, "name": "/" + expected["name"], "image": expected["image"],
            "labels": {"demo.sql-pool": expected["pool"], "demo.sql-owner": expected["nonce"]},
            "ports": {"1433/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(expected["port"])}]},
            "memory": expected["memory"], "privileged": False, "network": "bridge", "binds": None,
            "user_mounts": None, "auto_remove": False,
            "volumes": {v: {} for v in expected["volumes"]},
            "mounts": [{"Type": "volume", "Name": digit * 64, "Destination": destination, "RW": True}
                       for digit, destination in zip("def", expected["volumes"])]}


class PrivateFixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="sql-pair-state-")
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name).resolve()
        self.folder.chmod(0o700)
        self.path = self.folder / "state.json"

    def write(self, value, path=None):
        path = path or self.path
        path.write_text(json.dumps(value))
        path.chmod(0o600)
        return path


class FixedTransport:
    """Only cleanup operations, with a filesystem-backed surviving daemon."""
    def __init__(self, testcase, daemon, state_path, lease_path=None):
        self.testcase = testcase
        self.daemon = daemon
        self.state_path = state_path
        self.lease_path = lease_path
        self.calls = []

    def check_lease(self):
        if self.lease_path:
            with self.lease_path.open("rb") as probe:
                with self.testcase.assertRaises(BlockingIOError):
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def inspect_container(self, target, absolute_deadline):
        self.check_lease()
        self.testcase.assertGreater(absolute_deadline, time.monotonic())
        self.calls.append(("inspect", target))
        data = json.loads(self.daemon.read_text())
        return next((item for item in data if target in (item["id"], item["name"][1:])), None)

    def remove_container(self, verified_id, absolute_deadline):
        self.check_lease()
        self.testcase.assertGreater(absolute_deadline, time.monotonic())
        journal = json.loads(self.state_path.read_text())
        self.testcase.assertIn(verified_id, [item["id"] for item in journal["entries"]],
                               "only a durably verified exact ID can be removed")
        entry = next(item for item in journal["entries"] if item["id"] == verified_id)
        self.testcase.assertEqual(entry["status"], "pending-remove", "ID intent must be durable before remove")
        self.testcase.assertEqual(entry["volumes"], ["d" * 64, "e" * 64])
        self.calls.append(("remove", verified_id))
        data = json.loads(self.daemon.read_text())
        self.daemon.write_text(json.dumps([item for item in data if item["id"] != verified_id]))

    def start_container(self, *args):
        self.calls.append(("forbidden-start",))


OWNER = r'''
import fcntl, importlib.util, json, os, pathlib, sys, time
spec = importlib.util.spec_from_file_location('state', sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
import runpy
module.configure(runpy.run_path(os.path.join(os.path.dirname(sys.argv[1]), 'sql_pair_config.py'))['settings']())
folder = pathlib.Path(sys.argv[2])
with (folder / 'lease').open('a+b') as lease:
    fcntl.flock(lease, fcntl.LOCK_EX)
    state = json.loads((folder / 'input.json').read_text())
    module.save_state(folder / 'state.json', state)
    # Atomic create acceptance persists independently of this owner process.
    live = json.loads((folder / 'resource.json').read_text())
    with (folder / 'daemon.json').open('x') as daemon:
        json.dump([live], daemon)
        daemon.flush()
        os.fsync(daemon.fileno())
    (folder / 'accepted').touch()
    time.sleep(8)  # bounded even if the parent fixture fails
'''


class CrashRecoveryTests(PrivateFixture):
    def test_killed_owner_recovers_under_fresh_lease_without_lifecycle_effects(self):
        self.write(intent(), self.folder / "input.json")
        self.write(live_resource(), self.folder / "resource.json")
        owner = subprocess.Popen([sys.executable, "-I", "-B", "-c", OWNER, str(SOURCE), str(self.folder)],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            end = time.monotonic() + 4
            while not (self.folder / "accepted").exists() and owner.poll() is None and time.monotonic() < end:
                time.sleep(0.005)
            self.assertTrue((self.folder / "accepted").exists(), "owner must reach daemon acceptance")
            self.assertIsNone(json.loads(self.path.read_text())["entries"][0]["id"])
            lease_path = self.folder / "lease"
            with lease_path.open("rb") as probe:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            owner.kill()
            owner.communicate(timeout=2)
            self.assertEqual(owner.returncode, -signal.SIGKILL)
            self.assertEqual(len(json.loads((self.folder / "daemon.json").read_text())), 1)
            with lease_path.open("rb") as fresh:
                fcntl.flock(fresh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                state = module.read_recovery_state(PLAN, self.path, VOLUMES)
                transport = FixedTransport(self, self.folder / "daemon.json", self.path, lease_path)
                result = module.cleanup_owned(state, self.path, transport, time.monotonic() + 2)
                self.assertEqual(result["cleanup"], "complete")
                self.assertEqual(transport.calls, [("inspect", "demo-pool-1-sql-worker"), ("remove", CID)])
                self.assertEqual(json.loads((self.folder / "daemon.json").read_text()), [])
                self.assertEqual(json.loads(self.path.read_text())["entries"][0]["status"], "removed")
        finally:
            if owner.poll() is None:
                owner.kill()
            owner.communicate(timeout=2)


class RecoverySchemaTests(PrivateFixture):
    def test_persisted_numeric_identity_requires_integers(self):
        for location, fields in (("plan", ("worker_port", "repository_port")),
                                 ("expected", ("port", "memory"))):
            for field in fields:
                for kind in ("float", "bool", "string", "missing", "integer"):
                    with self.subTest(location=location, field=field, kind=kind):
                        state = intent()
                        target = state["plan"] if location == "plan" else state["entries"][0]["expected"]
                        original = target[field]
                        if kind == "missing":
                            del target[field]
                        else:
                            target[field] = {"float": float(original), "bool": True,
                                             "string": str(original), "integer": original}[kind]
                        self.write(state)
                        if kind == "integer":
                            self.assertEqual(module.read_recovery_state(PLAN, self.path, VOLUMES), state)
                        else:
                            with self.assertRaisesRegex(ValueError, "state.json"):
                                module.read_recovery_state(PLAN, self.path, VOLUMES)

    def test_rejects_malformed_journal_and_binding(self):
        cases = [("top-" + repr(value), value) for value in (None, [], "", 0, "bad")]
        for field in intent():
            value = intent()
            del value[field]
            cases.append(("missing-" + field, value))
            for bad in (None, [], 0, "bad"):
                if field == "entries" and bad == []:
                    continue  # Valid durable reservation before the first create intent.
                value = intent()
                value[field] = bad
                cases.append((field + "-" + repr(bad), value))
        for field in config():
            value = intent()
            value["entries"][0]["expected"][field] = "foreign"
            cases.append(("expected-" + field, value))
        for field, bad in (("id", "c" * 63), ("id", "c" * 64 + "\n"), ("id", []),
                           ("volumes", ["d" * 64]), ("volumes", ["d" * 64, "d" * 64]),
                           ("volumes", ["d" * 64, "e" * 63]), ("status", "removed"),
                           ("status", "ready"), ("status", "pending-remove"), ("status", "unknown")):
            value = intent()
            value["entries"][0][field] = bad
            cases.append((field + "-" + repr(bad), value))
        for bad_entries in ([None], [[], {}], [intent()["entries"][0]] * 3,
                            intent(("repository", "worker"))["entries"]):
            value = intent()
            value["entries"] = bad_entries
            cases.append(("entries-" + repr(bad_entries), value))
        value = intent()
        value["cleanup"] = "complete"
        cases.append(("false-complete", value))
        value = intent()
        value["plan"]["pool"] = "pool-2"
        cases.append(("valid-but-different-persisted-plan", value))
        value = intent()
        value["entries"][0]["expected"]["port"] = True
        cases.append(("boolean-port", value))
        for field in ("nonce",):
            for bad in ("b" * 63, "b" * 64 + "\n"):
                cases.append((field + "-anchor", dict(intent(), **{field: bad})))
        value = intent()
        value["nonce"] += "\n"
        value["entries"][0]["expected"]["nonce"] = value["nonce"]
        cases.append(("nonce-anchor-bound-config", value))
        cases.append(("third-entry-after-valid-pair", intent(("worker", "repository", "worker"))))
        cases.append(("extra-top-field", dict(intent(), extra=True)))
        value = intent()
        value["entries"][0]["extra"] = True
        cases.append(("extra-entry-field", value))
        for field in intent()["entries"][0]:
            value = intent()
            del value["entries"][0][field]
            cases.append(("missing-entry-" + field, value))
        value = intent()
        value["entries"][0].update(id=CID, volumes=["d" * 64, "d" * 64], status="pending-remove")
        cases.append(("duplicate-recorded-volumes", value))
        value = intent()
        value["entries"][0].update(id=CID, volumes=["d" * 64, "e" * 64 + "\n"], status="pending-remove")
        cases.append(("recorded-volume-anchor", value))
        value = intent()
        value["entries"][0].update(id=CID, volumes=["d" * 64], status="pending-create")
        cases.append(("partial-provenance", value))
        value = intent()
        value["entries"][0].update(id=None, volumes=["d" * 64, "e" * 64], status="pending-remove")
        cases.append(("known-volumes-unknown-id", value))
        for name, value in cases:
            with self.subTest(case=name):
                self.write(value)
                with self.assertRaisesRegex(ValueError, "state.json"):
                    module.read_recovery_state(PLAN, self.path, VOLUMES)

    def test_valid_partial_transitions_and_crlf(self):
        empty = intent(())
        self.write(empty)
        self.assertEqual(module.read_recovery_state(PLAN, self.path, VOLUMES), empty)
        for status in ("pending-create", "pending-remove", "ready", "removed"):
            with self.subTest(status=status):
                value = intent()
                value["entries"][0].update(id=CID, volumes=["d" * 64, "e" * 64], status=status)
                self.write(value)
                self.assertEqual(module.read_recovery_state(PLAN, self.path, VOLUMES), value)
        value = intent()
        self.write(value)
        self.path.write_text(json.dumps(value, indent=2).replace("\n", "\r\n"))
        self.assertEqual(module.read_recovery_state(PLAN, self.path, VOLUMES), value)


class CleanupFailureTests(PrivateFixture):
    def transport(self, state=None):
        state = state or intent()
        self.write(state)
        daemon = self.folder / "daemon.json"
        daemon.write_text(json.dumps([live_resource(entry["expected"], digit * 64)
                                     for entry, digit in zip(state["entries"], "cf")]))
        return state, FixedTransport(self, daemon, self.path)

    def test_expired_deadline_never_inspects_or_removes(self):
        state, transport = self.transport()
        transport.inspect_container = mock.Mock(return_value=live_resource())
        transport.remove_container = mock.Mock()
        result = module.cleanup_owned(state, self.path, transport, time.monotonic() - 1)
        self.assertEqual(result["cleanup"], "pending")
        transport.inspect_container.assert_not_called()
        transport.remove_container.assert_not_called()

    def test_failed_terminal_persistence_never_claims_complete(self):
        state, transport = self.transport()
        real = module.save_state
        def save(path, value):
            if value["entries"][0]["status"] == "removed":
                raise OSError("synthetic terminal persistence failure")
            return real(path, value)
        with mock.patch.object(module, "save_state", side_effect=save):
            try:
                result = module.cleanup_owned(state, self.path, transport, time.monotonic() + 2)
            except OSError:
                self.fail("cleanup must return honest pending disposition after persistence failure")
        self.assertEqual(result["cleanup"], "pending")
        self.assertEqual(result["entries"][0]["status"], "pending-remove")

    def test_rejects_changed_recorded_volume_provenance(self):
        state = intent()
        state["entries"][0].update(id=CID, volumes=["a" * 64, "b" * 64], status="pending-remove")
        state, transport = self.transport(state)
        result = module.cleanup_owned(state, self.path, transport, time.monotonic() + 2)
        self.assertEqual(result["cleanup"], "pending")
        self.assertEqual(transport.calls, [("inspect", CID)])
        self.assertEqual(result["entries"][0]["volumes"], ["a" * 64, "b" * 64])


class PrivateIdentityTests(PrivateFixture):
    def test_rejects_regular_private_file_substitution_at_open(self):
        self.write({"old": 1})
        other = self.write({"new": 2}, self.folder / "other.json")
        original = os.open
        def opened(path, flags, *args, **kwargs):
            if str(path) in (str(self.path), self.path.name):
                os.replace(other, self.path)
            return original(path, flags, *args, **kwargs)
        with mock.patch.object(module.os, "open", side_effect=opened):
            with self.assertRaisesRegex(ValueError, "state.json"):
                module.read_private(self.path)

    def test_rejects_mutating_immutable_intent(self):
        for field, value in (("nonce", "a" * 64), ("plan", dict(PLAN, pool="pool-2")),
                             ("entries", intent(("repository",))["entries"])):
            with self.subTest(field=field):
                self.write(intent())
                changed = intent()
                changed[field] = value
                before = self.path.read_bytes()
                with self.assertRaisesRegex(ValueError, "state.json"):
                    module.save_state(self.path, changed)
                self.assertEqual(self.path.read_bytes(), before)


class SaveSafetyTests(PrivateFixture):
    def test_save_rejects_malformed_state_before_creating_file(self):
        for value in (None, [], {}, dict(intent(), nonce="bad"), dict(intent(), cleanup="complete")):
            with self.subTest(value=value):
                if self.path.exists():
                    self.path.unlink()
                with self.assertRaisesRegex(ValueError, "state.json"):
                    module.save_state(self.path, value)
                self.assertFalse(self.path.exists())

    def test_directory_substitution_before_replace_never_writes_foreign_directory(self):
        self.write(intent())
        moved = self.folder / "moved"
        target = self.folder / "target"
        target.mkdir(mode=0o700)
        path = target / "state.json"
        self.write(intent(), path)
        real_replace = os.replace
        real_fsync = os.fsync
        def fsync(fd):
            real_fsync(fd)
            if not moved.exists():
                target.rename(moved)
                target.mkdir(mode=0o700)
        with mock.patch.object(module.os, "fsync", side_effect=fsync), mock.patch.object(
                module.os, "replace", wraps=real_replace) as replaced:
            with self.assertRaises((ValueError, OSError)):
                module.save_state(path, intent())
            self.assertFalse(replaced.called, "directory identity must be rechecked before replacement")
        self.assertFalse((target / "state.json").exists())
        self.assertEqual(list(moved.glob(".sql-pair-*")), [], "temporary intent stays owned and is cleaned")

    def test_read_rechecks_open_identity_after_json_read(self):
        self.write(intent())
        other = self.write(dict(intent(), nonce="a" * 64), self.folder / "other.json")
        real_load = json.load
        def load(handle, **kwargs):
            value = real_load(handle, **kwargs)
            os.replace(other, self.path)
            return value
        with mock.patch.object(module.json, "load", side_effect=load):
            with self.assertRaisesRegex(ValueError, "state.json"):
                module.read_private(self.path)


class VolumeBindingTests(PrivateFixture):
    def test_identity_returns_provenance_in_declared_destination_order(self):
        live = live_resource()
        live["mounts"].reverse()
        self.assertEqual(module.identity(live, config()), (CID, ["d" * 64, "e" * 64]))

    def test_destination_reassignment_cannot_reuse_recorded_provenance(self):
        state = intent()
        state["entries"][0].update(id=CID, volumes=["d" * 64, "e" * 64], status="pending-remove")
        self.write(state)
        daemon = self.folder / "daemon.json"
        live = live_resource()
        live["mounts"][0]["Destination"], live["mounts"][1]["Destination"] = VOLUMES[1], VOLUMES[0]
        daemon.write_text(json.dumps([live]))
        transport = FixedTransport(self, daemon, self.path)
        result = module.cleanup_owned(state, self.path, transport, time.monotonic() + 2)
        self.assertEqual(result["cleanup"], "pending")
        self.assertEqual(transport.calls, [("inspect", CID)])


class CleanupInputTests(PrivateFixture):
    def test_memory_journal_mismatch_is_refused_before_transport(self):
        self.write(intent())
        changed = intent()
        changed["nonce"] = "a" * 64
        transport = mock.Mock()
        with self.assertRaisesRegex(ValueError, "state.json"):
            module.cleanup_owned(changed, self.path, transport, time.monotonic() + 2)
        self.assertEqual(transport.mock_calls, [])

    def test_nonfinite_or_nonnumeric_deadlines_are_refused_before_transport(self):
        for deadline in (float("inf"), float("nan"), True, None, "99"):
            with self.subTest(deadline=deadline):
                self.write(intent())
                transport = mock.Mock()
                try:
                    module.cleanup_owned(intent(), self.path, transport, deadline)
                except (ValueError, TimeoutError):
                    # Both exceptions are accepted sanitized deadline refusals.
                    pass
                except Exception as error:
                    self.fail("deadline refusal must be sanitized: " + type(error).__name__)
                self.assertEqual(transport.mock_calls, [])


class PrivateFilesystemTests(PrivateFixture):
    def test_bad_paths_and_files_are_refused_without_changes(self):
        for kind in ("missing", "directory", "fifo", "link", "broken", "000", "644"):
            with self.subTest(kind=kind):
                path = self.folder / (kind + ".json")
                if kind == "directory":
                    path.mkdir(mode=0o700)
                elif kind == "fifo":
                    os.mkfifo(path, 0o600)
                elif kind in ("link", "broken"):
                    target = self.folder / "target.json"
                    if kind == "link":
                        self.write(intent(), target)
                    else:
                        target = self.folder / "missing-target.json"
                    path.symlink_to(target)
                elif kind in ("000", "644"):
                    self.write(intent(), path)
                    path.chmod(int(kind, 8))
                with self.assertRaisesRegex(ValueError, kind + ".json"):
                    module.read_private(path)
        for mode in (0o000, 0o755):
            directory = self.folder / ("mode" + str(mode))
            directory.mkdir(mode=0o700)
            path = self.write(intent(), directory / "state.json")
            directory.chmod(mode)
            try:
                with self.assertRaisesRegex(ValueError, "state.json"):
                    module.read_private(path)
            finally:
                directory.chmod(0o700)

    def test_duplicate_malformed_and_private_metadata_failures(self):
        for contents in ('{"nonce":1,"nonce":2}', '{"a":{"x":1,"x":2}}', '{', '\xff'):
            with self.subTest(contents=contents):
                self.write(intent())
                self.path.write_bytes(contents.encode("latin1"))
                before = self.path.read_bytes()
                with self.assertRaisesRegex(ValueError, "state.json"):
                    module.read_private(self.path)
                self.assertEqual(self.path.read_bytes(), before)
        self.write(intent())
        for call in ("getuid", "fstat"):
            with self.subTest(call=call):
                if call == "getuid":
                    patch = mock.patch.object(module.os, call, return_value=os.getuid() + 1)
                else:
                    found = self.path.stat()
                    bad = os.stat_result(found[:4] + (found.st_uid + 1,) + found[5:])
                    patch = mock.patch.object(module.os, call, return_value=bad)
                with patch, self.assertRaisesRegex(ValueError, "state.json"):
                    module.read_private(self.path)

    def test_noncanonical_parent_and_control_character_errors_are_one_line(self):
        self.write(intent())
        link = self.folder / "link"
        link.symlink_to(self.folder, target_is_directory=True)
        for path in (Path("state.json"), link / "state.json", self.folder / ".." / "state.json",
                     self.folder / "bad\nname.json"):
            with self.subTest(path=path):
                try:
                    module.read_private(path)
                except ValueError as error:
                    self.assertEqual(len(str(error).splitlines()), 1)
                else:
                    self.fail("noncanonical/missing private path accepted")


class PlanValidationTests(PrivateFixture):
    def test_fixed_plan_schema_types_and_boundaries(self):
        invalid = [("root", value) for value in (None, [], "", 0, "plan")]
        for field in PLAN:
            for bad in (None, [], {}, "", True):
                invalid.append((field, dict(PLAN, **{field: bad})))
            missing = dict(PLAN)
            del missing[field]
            invalid.append(("missing-" + field, missing))
        for field, values in (("pool", ("pool-0", "pool-6", "pool-1\n", "xpool-1")),
                              ("task", ("issue-0", "issue-01", "issue-1\n", "xissue-1")),
                              ("image", ("a" * 64, "sha256:" + "a" * 63, "sha256:" + "a" * 64 + "\n")),
                              ("worker_port", (1023, 65536, 14552, 1024.0)),
                              ("repository_port", (1023, 65536, 14551, 65535.0))):
            for bad in values:
                invalid.append((field, dict(PLAN, **{field: bad})))
        invalid.append(("extra", dict(PLAN, command="foreign")))
        for name, value in invalid:
            with self.subTest(field=name, value=value):
                self.write(value)
                with self.assertRaisesRegex(ValueError, "state.json"):
                    module.read_plan(self.path)
        for pool in ("pool-1", "pool-5"):
            for worker, repository in ((1024, 65535), (65535, 1024)):
                value = dict(PLAN, pool=pool, worker_port=worker, repository_port=repository)
                self.write(value)
                self.assertEqual(module.read_plan(self.path), value)


class ResourceIdentityTests(unittest.TestCase):
    def test_each_configuration_field_rejects_foreign_or_malformed_values(self):
        rows = {"id": (None, [], "c" * 63, "c" * 64 + "\n"),
                "name": (None, "/demo-pool-2-sql-worker", "demo-pool-1-sql-worker"),
                "image": (None, "sha256:" + "b" * 64), "labels": (None, [], {}),
                "ports": (None, {}, {"1433/tcp": [{"HostIp": "0.0.0.0", "HostPort": "14551"}]},
                          {"1433/tcp": [{"HostIp": "127.0.0.1", "HostPort": 14551}]},
                          {"1434/tcp": [{"HostIp": "127.0.0.1", "HostPort": "14551"}]},
                          {"1433/tcp": [{"HostIp": "127.0.0.1", "HostPort": "14552"}]}),
                "memory": (None, True, 8589934592.0, 8589934591, 8589934593),
                "privileged": (None, 0, True), "network": (None, "host"),
                "binds": ({}, ["host:/container"]), "user_mounts": ({}, [{"Type": "bind"}]),
                "auto_remove": (None, 0, True), "volumes": ({}, {"/foreign": {}}),
                "mounts": (None, [], {})}
        for field in live_resource():
            live = live_resource()
            del live[field]
            with self.subTest(missing=field), self.assertRaises(ValueError):
                module.identity(live, config())
        for field, values in rows.items():
            for bad in values:
                live = live_resource()
                live[field] = bad
                with self.subTest(field=field, bad=bad), self.assertRaises(ValueError):
                    module.identity(live, config())
        for label in ("demo.sql-pool", "demo.sql-owner"):
            live = live_resource()
            live["labels"][label] = "foreign"
            with self.subTest(label=label), self.assertRaises(ValueError):
                module.identity(live, config())

    def test_volume_uniqueness_and_destination_completeness_are_distinct(self):
        for field, bad in (("Name", "d" * 64), ("Destination", VOLUMES[0]),
                           ("Name", "e" * 63), ("Name", "e" * 64 + "\n"),
                           ("Type", "bind"), ("RW", 1), ("RW", False), ("Destination", "/foreign")):
            live = live_resource()
            live["mounts"][1][field] = bad
            with self.subTest(field=field, bad=bad), self.assertRaises(ValueError):
                module.identity(live, config())
        self.assertEqual(module.identity(live_resource(config(volumes=[])), config(volumes=[])), (CID, []))


class PendingOutcomeTests(PrivateFixture):
    def test_absence_unknown_and_foreign_identity_preserve_pending_intent(self):
        for observation in (None, ValueError("unknown"), TimeoutError("deadline"),
                            dict(live_resource(), id="a" * 64)):
            state = intent()
            state["entries"][0].update(id=CID, volumes=["d" * 64, "e" * 64], status="pending-remove")
            self.write(state)
            transport = mock.Mock()
            if isinstance(observation, Exception):
                transport.inspect_container.side_effect = observation
            else:
                transport.inspect_container.return_value = observation
            with self.subTest(observation=observation):
                result = module.cleanup_owned(state, self.path, transport, time.monotonic() + 2)
                self.assertEqual(result["cleanup"], "pending")
                self.assertEqual(result["entries"][0]["id"], CID)
                transport.remove_container.assert_not_called()
        self.write(intent())
        transport = mock.Mock()
        transport.inspect_container.return_value = None
        result = module.cleanup_owned(intent(), self.path, transport, time.monotonic() + 2)
        self.assertIsNone(result["entries"][0]["id"])
        self.assertEqual(result["entries"][0]["status"], "pending-create")
        transport.remove_container.assert_not_called()

    def test_partial_removal_keeps_other_entry_and_continues_after_first_failure(self):
        for failed_id in (CID, "f" * 64):
            with self.subTest(failed_id=failed_id):
                state = intent(("worker", "repository"))
                self.write(state)
                daemon = self.folder / "daemon.json"
                daemon.write_text(json.dumps([live_resource(config(), CID), live_resource(config("repository"), "f" * 64)]))
                transport = FixedTransport(self, daemon, self.path)
                original = transport.remove_container
                def remove(cid, deadline):
                    if cid == failed_id:
                        raise RuntimeError("synthetic removal failure")
                    original(cid, deadline)
                transport.remove_container = remove
                result = module.cleanup_owned(state, self.path, transport, time.monotonic() + 2)
                self.assertEqual(result["cleanup"], "pending")
                self.assertEqual([e["status"] for e in result["entries"]],
                                 ["pending-remove", "removed"] if failed_id == CID else ["removed", "pending-remove"])
                self.assertEqual([item["id"] for item in json.loads(daemon.read_text())], [failed_id])
                self.assertEqual(result["journal"]["inode"], self.path.stat().st_ino,
                                 "partial success must preserve usable durable pending evidence")

    def test_post_preflight_atomic_name_race_preserves_foreign_resource(self):
        daemon = self.folder / "daemon.json"
        self.assertFalse(daemon.exists())  # Synthetic preflight before competing acceptance.
        foreign = live_resource()
        foreign["labels"]["demo.sql-owner"] = "a" * 64
        daemon.write_text(json.dumps([foreign]))
        self.write(intent(), self.folder / "input.json")
        self.write(live_resource(), self.folder / "resource.json")
        result = subprocess.run([sys.executable, "-I", "-B", "-c", OWNER, str(SOURCE), str(self.folder)],
                                capture_output=True, timeout=4)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"FileExistsError", result.stderr)
        transport = FixedTransport(self, daemon, self.path)
        recovered = module.cleanup_owned(module.read_recovery_state(PLAN, self.path, VOLUMES), self.path,
                                         transport, time.monotonic() + 2)
        self.assertEqual(recovered["cleanup"], "pending")
        self.assertEqual(transport.calls, [("inspect", "demo-pool-1-sql-worker")])
        self.assertEqual(json.loads(daemon.read_text()), [foreign])


class PersistenceFailureTests(PrivateFixture):
    def test_each_write_flush_replace_fsync_failure_leaves_no_false_complete(self):
        for stage in ("dump", "file-fsync", "replace", "directory-fsync", "remove"):
            with self.subTest(stage=stage):
                state = intent()
                self.write(state)
                daemon = self.folder / "daemon.json"
                daemon.write_text(json.dumps([live_resource()]))
                transport = FixedTransport(self, daemon, self.path)
                real_fsync = os.fsync
                def fsync(fd):
                    is_dir = stat.S_ISDIR(os.fstat(fd).st_mode)
                    if (stage == "file-fsync" and not is_dir) or (stage == "directory-fsync" and is_dir):
                        raise OSError("synthetic fsync failure")
                    return real_fsync(fd)
                if stage == "dump":
                    def partial(value, handle):
                        handle.write('{"partial":')
                        raise OSError("synthetic partial write")
                    patch = mock.patch.object(module.json, "dump", side_effect=partial)
                elif stage == "replace":
                    patch = mock.patch.object(module.os, "replace", side_effect=OSError("synthetic replace failure"))
                elif stage == "remove":
                    patch = mock.patch.object(transport, "remove_container", side_effect=RuntimeError("synthetic remove failure"))
                else:
                    patch = mock.patch.object(module.os, "fsync", side_effect=fsync)
                with patch:
                    result = module.cleanup_owned(state, self.path, transport, time.monotonic() + 2)
                self.assertEqual(result["cleanup"], "pending")
                self.assertNotEqual(result["entries"][0]["status"], "removed")
                self.assertEqual(json.loads(daemon.read_text()), [live_resource()])
                self.assertEqual(list(self.folder.glob(".sql-pair-*")), [])
                if stage != "directory-fsync":
                    self.assertEqual(json.loads(self.path.read_text())["cleanup"], "pending")
                if stage in ("dump", "file-fsync", "replace"):
                    self.assertEqual(json.loads(self.path.read_text()), intent())
                    self.assertIsNone(result["entries"][0]["id"])

    def test_exclusive_temporary_collision_never_deletes_existing_file(self):
        collision = self.folder / (".sql-pair-" + "a" * 32)
        collision.write_text("foreign temporary bytes")
        with mock.patch.object(module.secrets, "token_hex", return_value="a" * 32):
            with self.assertRaises(OSError):
                module.save_state(self.path, intent())
        self.assertTrue(collision.exists(), "O_EXCL refusal must preserve the preexisting file")
        self.assertEqual(collision.read_text(), "foreign temporary bytes")

    def test_opened_temporary_and_directory_must_still_be_private(self):
        original = os.open
        for target in ("directory", "temporary"):
            with self.subTest(target=target):
                attempted = []
                def opened(path, flags, *args, **kwargs):
                    if str(path).startswith(".sql-pair-"):
                        attempted.append(path)
                    fd = original(path, flags, *args, **kwargs)
                    if ((target == "directory" and str(path) == str(self.folder))
                            or (target == "temporary" and str(path).startswith(".sql-pair-"))):
                        os.fchmod(fd, 0o755 if target == "directory" else 0o644)
                    return fd
                try:
                    with mock.patch.object(module.os, "open", side_effect=opened):
                        with self.assertRaisesRegex(ValueError, "state.json"):
                            module.save_state(self.path, intent())
                    self.assertFalse(self.path.exists())
                    if target == "directory":
                        self.assertEqual(attempted, [], "private directory must be rechecked before writing")
                finally:
                    self.folder.chmod(0o700)
                    if self.path.exists():
                        self.path.unlink()


class CleanupDeadlineTests(PrivateFixture):
    def test_expiry_between_inspect_persistence_and_remove_keeps_pending(self):
        for expired_at in (0, 1, 2, 3):
            with self.subTest(expired_at=expired_at):
                self.write(intent())
                transport = mock.Mock()
                transport.inspect_container.return_value = live_resource()
                transport.remove_container.return_value = None
                clock = iter([0.0] * expired_at + [1.0] * 10)
                with mock.patch.object(module.time, "monotonic", side_effect=lambda: next(clock)):
                    result = module.cleanup_owned(intent(), self.path, transport, 1.0)
                self.assertEqual(result["cleanup"], "pending")
                self.assertNotEqual(result["entries"][0]["status"], "removed")
                self.assertEqual(transport.inspect_container.call_count, int(expired_at > 0))
                self.assertEqual(transport.remove_container.call_count, int(expired_at > 2))

    def test_ambiguous_remove_reply_is_not_success(self):
        self.write(intent())
        transport = mock.Mock()
        transport.inspect_container.return_value = live_resource()
        transport.remove_container.return_value = False
        result = module.cleanup_owned(intent(), self.path, transport, time.monotonic() + 2)
        self.assertEqual(result["cleanup"], "pending")
        self.assertEqual(result["entries"][0]["status"], "pending-remove")


class StrictStateTests(PrivateFixture):
    def test_invalid_existing_journal_cannot_be_overwritten(self):
        for value in (None, [], {}, dict(intent(), entries=[{}])):
            with self.subTest(value=value):
                self.write(value)
                before = self.path.read_bytes()
                try:
                    module.save_state(self.path, intent())
                except ValueError as error:
                    self.assertIn("state.json", str(error))
                except Exception as error:
                    self.fail("private journal error must be sanitized: " + type(error).__name__)
                else:
                    self.fail("malformed existing journal overwritten")
                self.assertEqual(self.path.read_bytes(), before)

    def test_volume_declarations_have_exact_daemon_types(self):
        for value in ([], "", 0, VOLUMES[:]):
            with self.subTest(value=value):
                expected = config(volumes=[] if not value else VOLUMES[:])
                live = live_resource(expected)
                live["volumes"] = value
                with self.assertRaises(ValueError):
                    module.identity(live, expected)

    def test_removed_entries_are_skipped_but_not_later_pending_entries(self):
        state = intent(("worker", "repository"))
        state["entries"][1].update(id="f" * 64, volumes=["d" * 64, "e" * 64], status="removed")
        self.write(state)
        daemon = self.folder / "daemon.json"
        daemon.write_text(json.dumps([live_resource()]))
        transport = FixedTransport(self, daemon, self.path)
        result = module.cleanup_owned(state, self.path, transport, time.monotonic() + 2)
        self.assertEqual(result["cleanup"], "complete")
        self.assertEqual(transport.calls, [("inspect", "demo-pool-1-sql-worker"), ("remove", CID)])
        self.assertEqual(result["version"], 1)
        self.assertEqual(result["journal"], {"path": str(self.path), "device": self.path.stat().st_dev,
                                            "inode": self.path.stat().st_ino})
        result["entries"][0]["id"] = "a" * 64
        self.assertEqual(state["entries"][0]["id"], CID, "disposition must not alias the mutable state")


class DurabilityOrderTests(PrivateFixture):
    def test_file_fsync_precedes_replace_and_directory_fsync_follows(self):
        events = []
        real_fsync, real_replace = os.fsync, os.replace
        def fsync(fd):
            events.append("directory-fsync" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file-fsync")
            return real_fsync(fd)
        def replace(*args, **kwargs):
            events.append("replace")
            return real_replace(*args, **kwargs)
        with mock.patch.object(module.os, "fsync", side_effect=fsync), mock.patch.object(module.os, "replace", side_effect=replace):
            module.save_state(self.path, intent())
        self.assertEqual(events, ["file-fsync", "replace", "directory-fsync"])
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_fixed_transport_receives_unchanged_absolute_deadline(self):
        self.write(intent())
        transport = mock.Mock()
        transport.inspect_container.return_value = live_resource()
        transport.remove_container.return_value = None
        deadline = time.monotonic() + 1
        result = module.cleanup_owned(intent(), self.path, transport, deadline)
        self.assertEqual(result["cleanup"], "complete")
        self.assertEqual(transport.mock_calls, [mock.call.inspect_container("demo-pool-1-sql-worker", deadline),
                                               mock.call.remove_container(CID, deadline)])

    def test_recovery_module_has_no_execution_capacity_or_lifecycle_imports(self):
        tree = ast.parse(SOURCE.read_text())
        imports = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
        self.assertEqual(imports, {"contextlib", "copy", "json", "math", "os", "re", "secrets", "stat", "time"})
        forbidden = {"system", "popen", "execv", "spawn", "eval", "exec", "compile", "__import__"}
        calls = {node.func.id if isinstance(node.func, ast.Name) else node.func.attr
                 for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, (ast.Name, ast.Attribute))}
        self.assertFalse(calls & forbidden)
        self.assertNotIn("main", {node.name for node in tree.body if isinstance(node, ast.FunctionDef)})


class PrivatePathTests(PrivateFixture):
    def test_private_path_itself_rejects_nonprivate_existing_file(self):
        self.write(intent())
        self.path.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "state.json"):
            module.private_path(self.path)

    def test_private_path_rejects_foreign_file_owner_independently_of_parent(self):
        self.write(intent())
        original = Path.lstat
        def lstat(path):
            found = original(path)
            if path == self.path:
                return os.stat_result(found[:4] + (found.st_uid + 1,) + found[5:])
            return found
        with mock.patch.object(Path, "lstat", lstat), self.assertRaisesRegex(ValueError, "state.json"):
            module.private_path(self.path)

    def test_private_path_itself_rejects_linked_parent(self):
        self.write(intent())
        link = self.folder / "link"
        link.symlink_to(self.folder, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "state.json"):
            module.private_path(link / "state.json")


class ImmutableTransitionTests(PrivateFixture):
    def test_recorded_id_volumes_and_entries_cannot_change_or_disappear(self):
        old = intent()
        old["entries"][0].update(id=CID, volumes=["d" * 64, "e" * 64], status="pending-remove")
        for field, bad in (("id", "a" * 64), ("volumes", ["a" * 64, "b" * 64])):
            self.write(old)
            new = copy.deepcopy(old)
            new["entries"][0][field] = bad
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "state.json"):
                module.save_state(self.path, new)
            self.assertEqual(json.loads(self.path.read_text()), old)
        self.write(old)
        with self.assertRaisesRegex(ValueError, "state.json"):
            module.save_state(self.path, intent(()))
        self.assertEqual(json.loads(self.path.read_text()), old)
        old = intent(("worker", "repository"))
        self.write(old)
        with self.assertRaisesRegex(ValueError, "state.json"):
            module.save_state(self.path, intent())
        self.assertEqual(json.loads(self.path.read_text()), old)
        empty = intent(())
        self.write(empty)
        with self.assertRaisesRegex(ValueError, "state.json"):
            module.save_state(self.path, dict(empty, nonce="a" * 64))
        self.assertEqual(json.loads(self.path.read_text()), empty)

    def test_cleanup_final_persistence_failure_is_pending_even_after_all_removals(self):
        self.write(intent())
        daemon = self.folder / "daemon.json"
        daemon.write_text(json.dumps([live_resource()]))
        transport = FixedTransport(self, daemon, self.path)
        original = module.save_state
        def save(path, state):
            if state["cleanup"] == "complete":
                raise OSError("synthetic final write failure")
            return original(path, state)
        with mock.patch.object(module, "save_state", side_effect=save):
            result = module.cleanup_owned(intent(), self.path, transport, time.monotonic() + 2)
        self.assertEqual(result["cleanup"], "pending")
        self.assertIsNone(result["journal"]["inode"])
        self.assertEqual(result["entries"][0]["status"], "removed")

    def test_unsafe_image_volume_declarations_are_refused(self):
        for kinds in (("worker",), ()):
            state = intent(kinds=kinds)
            self.write(state)
            self.assertEqual(module.read_recovery_state(PLAN, self.path, VOLUMES), state)
            for volumes in (None, {}, "", [1], ["relative"], ["/a/../b"], ["/a\x00"], ["/a\n"], ["/a", "/a"]):
                with self.subTest(kinds=kinds, volumes=volumes):
                    self.write(state)
                    with self.assertRaisesRegex(ValueError, "state.json"):
                        module.read_recovery_state(PLAN, self.path, volumes)


class DirectoryOpenTests(PrivateFixture):
    def test_initial_directory_substitution_is_refused_before_write(self):
        target = self.folder / "target"
        moved = self.folder / "moved"
        target.mkdir(mode=0o700)
        path = target / "state.json"
        original = os.open
        def opened(value, flags, *args, **kwargs):
            if Path(value) == target:
                target.rename(moved)
                target.mkdir(mode=0o700)
            return original(value, flags, *args, **kwargs)
        with mock.patch.object(module.os, "open", side_effect=opened):
            with self.assertRaisesRegex(ValueError, "state.json"):
                module.save_state(path, intent())
        self.assertEqual(list(target.iterdir()), [])


class KnownIDRecoveryTests(PrivateFixture):
    def test_known_id_is_inspected_and_removed_without_name_lookup(self):
        state = intent()
        state["entries"][0].update(id=CID, volumes=["d" * 64, "e" * 64], status="ready")
        self.write(state)
        daemon = self.folder / "daemon.json"
        daemon.write_text(json.dumps([live_resource()]))
        transport = FixedTransport(self, daemon, self.path)
        result = module.cleanup_owned(state, self.path, transport, time.monotonic() + 2)
        self.assertEqual(result["cleanup"], "complete")
        self.assertEqual(transport.calls, [("inspect", CID), ("remove", CID)])


class FinalDeadlineTests(PrivateFixture):
    def test_expired_empty_or_removed_journal_cannot_report_complete(self):
        for state in (intent(()), intent()):
            if state["entries"]:
                state["entries"][0].update(id=CID, volumes=["d" * 64, "e" * 64], status="removed")
            self.write(state)
            transport = mock.Mock()
            result = module.cleanup_owned(state, self.path, transport, time.monotonic() - 1)
            self.assertEqual(result["cleanup"], "pending")
            self.assertEqual(transport.mock_calls, [])
            self.assertEqual(json.loads(self.path.read_text())["cleanup"], "pending")

    def test_deadline_expiring_during_final_persistence_cannot_report_complete(self):
        self.write(intent(()))
        now = [0.0]
        original = module.save_state
        def save(path, value):
            original(path, value)
            now[0] = 1.0
        with mock.patch.object(module.time, "monotonic", side_effect=lambda: now[0]), mock.patch.object(
                module, "save_state", side_effect=save):
            result = module.cleanup_owned(intent(()), self.path, mock.Mock(), 1.0)
        self.assertEqual(result["cleanup"], "pending")
        self.assertIsNone(result["journal"]["inode"])


class HelperContractTests(PrivateFixture):
    def test_fixture_storage_and_forbidden_effect_recording_are_explicit(self):
        self.write(intent())
        self.assertEqual(stat.S_IMODE(self.folder.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        transport = FixedTransport(self, self.folder / "daemon.json", self.path)
        self.assertEqual(transport.calls, [])
        transport.start_container()
        self.assertEqual(transport.calls, [("forbidden-start",)])

    def test_transport_lease_oracle_rejects_an_unheld_actual_file(self):
        lease = self.folder / "lease"
        lease.touch()
        transport = FixedTransport(self, self.folder / "daemon.json", self.path, lease)
        with self.assertRaises(AssertionError):
            transport.check_lease()

    def test_transport_selects_exact_target_and_preserves_foreign_resource(self):
        state = intent()
        state["entries"][0].update(id=CID, volumes=["d" * 64, "e" * 64], status="pending-remove")
        self.write(state)
        daemon = self.folder / "daemon.json"
        foreign = live_resource(config("repository"), "f" * 64)
        daemon.write_text(json.dumps([live_resource(), foreign]))
        transport = FixedTransport(self, daemon, self.path)
        self.assertIsNone(transport.inspect_container("absent", time.monotonic() + 2))
        transport.remove_container(CID, time.monotonic() + 2)
        self.assertEqual(json.loads(daemon.read_text()), [foreign])


class FixtureCompositionTests(PrivateFixture):
    def test_cleanup_fixture_contains_recoverable_resource(self):
        state, transport = CleanupFailureTests.transport(self)
        result = module.cleanup_owned(state, self.path, transport, time.monotonic() + 2)
        self.assertEqual(result["cleanup"], "complete")


class ExpectedConfigurationTests(unittest.TestCase):
    def test_both_roles_use_literal_fixed_configuration(self):
        for kind in ("worker", "repository"):
            with self.subTest(kind=kind):
                self.assertEqual(module.expected(PLAN, NONCE, kind, VOLUMES[:]), config(kind))


if __name__ == "__main__":
    unittest.main(verbosity=2)
