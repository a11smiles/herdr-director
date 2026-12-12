"""Synthetic capacity tests; never invoke Docker, SQL or shared leases."""
import fcntl
import importlib.util
import json
import multiprocessing
import os
import runpy
from pathlib import Path
import ast
import signal
import copy
import collections
import tempfile
import time
import unittest
import unittest.mock as mock

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parents[3] / "kit" / "scripts"  # the staged kit
PROJECT = runpy.run_path(str(HERE / "sql_pair_project.py"))["install"]()  # PROCESS_PROJECT_ROOT, before any module loads
SPEC = importlib.util.spec_from_file_location("sql_pair_capacity", SCRIPTS / "sql_pair_capacity.py")
capacity = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(capacity)
capacity.configure(runpy.run_path(str(SCRIPTS / "sql_pair_config.py"))["settings"]())
CTX = multiprocessing.get_context("fork")


def plan(pool):
    return {"pool": pool, "task": "issue-2200", "nonce": "a" * 63 + pool[-1],
            "image": "sha256:" + "b" * 64, "worker_port": 15000, "repository_port": 15001}


class Transport:
    """Fixed read interface over a synthetic daemon owned by the parent fixture."""
    def __init__(self, root, total=16 * 1024 ** 3):
        self.root, self.total = Path(root), total

    def capacity(self, deadline):
        return {"total": self.total, "allocated": 0}

    def inspect_pair(self, binding, deadline):
        rows = json.loads((self.root / "daemon.json").read_text())
        row = next((row for row in rows if row["pool"] == binding["binding"]["pool"]), None)
        entries = row["entries"] if row else {"worker": None, "repository": None}
        live = [entry for item in rows for entry in item["entries"].values()]
        return {"entries": entries,
                "absent_ids": [entry["id"] for entry in binding["observed"].values()
                               if all(other["id"] != entry["id"] for other in live)],
                "absent_volumes": [volume for entry in binding["observed"].values() for volume in entry["volumes"]
                                   if all(volume not in other["volumes"] for other in live)]}


def owned_entries(pool):
    value = plan(pool)
    return {kind: {"id": letter * 64, "name": "demo-" + pool + "-sql-" + kind,
                   "nonce": value["nonce"], "pool": pool, "image": value["image"],
                   "port": value[kind + "_port"], "memory": memory, "volumes": [letter * 64]}
            for kind, memory, letter in (("worker", 8 * 1024 ** 3, "c"), ("repository", 6 * 1024 ** 3, "d"))}


def child(root, pool, barrier, results, accepted=None):
    root = Path(root)
    capacity._AUTHORITY = root / "authority"
    capacity._LEASE_DIRECTORY = root / "leases"
    with (root / "leases" / pool).open("r+") as lease:
        fcntl.flock(lease, fcntl.LOCK_EX)
        barrier.wait(5)
        try:
            capacity.reserve_pair(plan(pool), root / (pool + ".json"),
                                  time.monotonic() + 4, Transport(root), lease=(lease,))
        except ValueError:
            results.put("refused")
            return
        # Independent synthetic daemon persists accepted creation before the owner can report an ID.
        with (root / "daemon.lock").open("r+") as daemon_lock:
            fcntl.flock(daemon_lock, fcntl.LOCK_EX)
            state = json.loads((root / "daemon.json").read_text())
            state.append({"pool": pool, "entries": owned_entries(pool)})
            with (root / "daemon.json").open("w") as output:
                json.dump(state, output)
                output.flush()
                os.fsync(output.fileno())
        results.put("accepted")
        if accepted is not None:
            accepted.set()
            time.sleep(8)  # Parent kills this saved process; bounded even if its assertion fails.


class CapacityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        (self.root / "leases").mkdir(mode=0o700)
        for pool in ("pool-1", "pool-2", "pool-3", "pool-4", "pool-5"):
            (self.root / "leases" / pool).touch(mode=0o600)
        (self.root / "daemon.lock").touch(mode=0o600)
        (self.root / "daemon.json").write_text("[]")
        capacity._AUTHORITY = self.root / "authority"
        capacity._LEASE_DIRECTORY = self.root / "leases"

    def held(self, pool="pool-1"):
        handle = (self.root / "leases" / pool).open("r+")
        fcntl.flock(handle, fcntl.LOCK_EX)
        self.addCleanup(handle.close)
        return (handle,)

    def reserve(self, lease=None, transport=None, value=None, deadline=None):
        return capacity.reserve_pair(value or plan("pool-1"), self.root / "state.json",
                                     deadline if deadline is not None else time.monotonic() + 2,
                                     transport or Transport(self.root), lease=lease or self.held())

    def test_no_effect_handle_without_actual_assigned_lock(self):
        unlocked = (self.root / "leases/pool-1").open("r+")
        self.addCleanup(unlocked.close)
        for lease in (True, (), (unlocked,), self.held("pool-2")):
            with self.subTest(lease=repr(lease)):
                with self.assertRaises((ValueError, TypeError)):
                    self.reserve(lease=lease if lease else (False,))

    def test_other_open_description_cannot_borrow_a_real_lock(self):
        self.held()
        transport = Transport(self.root)
        transport.capacity = mock.Mock(wraps=transport.capacity)
        with (self.root / "leases/pool-1").open("r+") as unowned:
            with self.assertRaises(BlockingIOError):
                self.reserve(lease=(unowned,), transport=transport)
        transport.capacity.assert_not_called()

    def test_each_assigned_pool_uses_its_own_actual_lock(self):
        for pool in ("pool-1", "pool-2", "pool-3", "pool-4", "pool-5"):
            with self.subTest(pool=pool):
                try:
                    handle = self.reserve(lease=self.held(pool), value=plan(pool),
                                          transport=Transport(self.root, 128 * 1024 ** 3))
                except ValueError as error:
                    self.fail("Valid assigned pool was refused: " + str(error))
                self.assertEqual(json.loads(handle)["pool"], pool)

    def test_each_persistence_fsync_and_partial_write_failure_keeps_charge(self):
        lease = self.held()
        handle = self.reserve(lease=lease)
        transport = Transport(self.root)
        transport.inspect_pair = lambda binding, deadline: self.observation()
        real_sync, real_write = os.fsync, os.write
        for failed_call in (2, 3):
            counter = [0]
            def sync(fd):
                counter[0] += 1
                if counter[0] == failed_call:
                    raise OSError("synthetic file/directory fsync failure")
                return real_sync(fd)
            with self.subTest(fsync=failed_call), mock.patch.object(capacity.os, "fsync", side_effect=sync):
                with self.assertRaises(OSError):
                    capacity.reconcile_reservation(handle, {}, time.monotonic() + 2, transport, lease=lease)
            record = json.loads((self.root / "authority/ledger.json").read_text())[plan("pool-1")["nonce"]]
            self.assertFalse(record["released"])
        counter = [0]
        def partial(fd, data):
            counter[0] += 1
            if counter[0] == 1:
                return real_write(fd, data[:13])
            raise OSError("synthetic partial write failure")
        before = (self.root / "authority/ledger.json").read_bytes()
        with mock.patch.object(capacity.os, "write", side_effect=partial):
            with self.assertRaises(OSError):
                capacity.reconcile_reservation(handle, {}, time.monotonic() + 2, transport, lease=lease)
        self.assertEqual((self.root / "authority/ledger.json").read_bytes(), before)
        self.assertEqual(list((self.root / "authority").glob("pending-*")), [])

    def test_ledger_identity_fields_and_observed_schema_are_validated(self):
        lease = self.held()
        self.reserve(lease=lease)
        path = self.root / "authority/ledger.json"
        original = json.loads(path.read_text())
        nonce = plan("pool-1")["nonce"]
        wrongs = [("released", None), ("released", 0), ("released", True),
                  ("observed", []), ("observed", {"foreign": {}}), ("observed", {"worker": {}}),
                  ("observed", {"foreign": {"id": "c" * 64, "volumes": []}}),
                  ("observed", {"worker": {"id": "c" * 64, "volumes": ["d" * 64, "d" * 64]}})]
        descriptor = os.open(self.root / "authority", os.O_RDONLY)
        try:
            for field, value in wrongs:
                changed = copy.deepcopy(original)
                changed[nonce][field] = value
                path.write_text(json.dumps(changed))
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    capacity._load(descriptor)
            changed = copy.deepcopy(original)
            changed[nonce]["binding"]["nonce"] = "f" * 64
            path.write_text(json.dumps(changed))
            with self.assertRaises(ValueError):
                capacity._load(descriptor)
        finally:
            os.close(descriptor)
        path.write_text(json.dumps(original))

    def test_duplicate_valid_fields_crlf_and_exact_size_boundary(self):
        lease = self.held()
        self.reserve(lease=lease)
        path = self.root / "authority/ledger.json"
        original = json.loads(path.read_text())
        nonce = plan("pool-1")["nonce"]
        member = json.dumps(nonce) + ":" + json.dumps(original[nonce])
        descriptor = os.open(self.root / "authority", os.O_RDONLY)
        try:
            path.write_text("{" + member + "," + member + "}")
            with self.assertRaises(ValueError):
                capacity._load(descriptor)
            path.write_bytes(json.dumps(original, indent=2).encode() + b"\r\n")
            self.assertEqual(capacity._load(descriptor), original)
            path.write_bytes(b"{" + b" " * (1048576 - 2) + b"}")
            self.assertEqual(capacity._load(descriptor), {})
            path.write_bytes(b"{" + b" " * (1048576 - 1) + b"}")
            with self.assertRaises(ValueError):
                capacity._load(descriptor)
        finally:
            os.close(descriptor)

    def test_each_identifier_rejects_trailing_data_and_nonce_lengths(self):
        lease = self.held()
        for field in ("pool", "task", "nonce", "image"):
            for suffix in ("\n", "/", "|"):
                value = plan("pool-1")
                value[field] += suffix
                with self.subTest(field=field, suffix=suffix), self.assertRaises(ValueError):
                    self.reserve(lease=lease, value=value)
        for field, value in (("nonce", "a" * 63), ("nonce", "A" * 64),
                             ("image", "sha256:" + "b" * 63), ("image", "sha256:" + "B" * 64)):
            changed = plan("pool-1")
            changed[field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                self.reserve(lease=lease, value=changed)
        for field in ("id", "volumes"):
            for value in ("c" * 64 + "\n", "c" * 63, "C" * 64):
                identity = {"id": "c" * 64, "volumes": ["d" * 64]}
                identity[field] = [value] if field == "volumes" else value
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    capacity._observed(identity)

    def test_deadline_equality_and_private_owner_are_rejected(self):
        with mock.patch.object(capacity.time, "monotonic", return_value=10):
            with self.assertRaises(TimeoutError):
                capacity._remaining(10)
        info = (self.root / "leases/pool-1").stat()
        foreign = os.stat_result((info.st_mode, info.st_ino, info.st_dev, info.st_nlink,
                                  info.st_uid + 1, info.st_gid, info.st_size,
                                  info.st_atime, info.st_mtime, info.st_ctime))
        with self.assertRaises(ValueError):
            capacity._private(foreign, 0o600)

    def test_each_obtained_descriptor_closes_on_open_and_validation_failures(self):
        lease = self.held()
        self.reserve(lease=lease)
        real_open, real_close, real_stat = os.open, os.close, os.fstat
        for fault in ("open", "fstat"):
            for fail_at in range(1, 7):
                opened, closed, calls = [], [], [0]
                def opening(*args, **kwargs):
                    if fault == "open":
                        calls[0] += 1
                        if calls[0] == fail_at:
                            raise OSError("synthetic open failure")
                    fd = real_open(*args, **kwargs)
                    opened.append(fd)
                    return fd
                def closing(fd):
                    closed.append(fd)
                    return real_close(fd)
                def stating(fd):
                    if fault == "fstat":
                        calls[0] += 1
                        if calls[0] == fail_at:
                            raise OSError("synthetic validation failure")
                    return real_stat(fd)
                with self.subTest(fault=fault, fail_at=fail_at):
                    failure_seen = False
                    with mock.patch.object(capacity.os, "open", side_effect=opening), \
                            mock.patch.object(capacity.os, "close", side_effect=closing), \
                            mock.patch.object(capacity.os, "fstat", side_effect=stating):
                        try:
                            capacity.reconcile_reservation(json.dumps(dict(plan("pool-1"), state_path=str(self.root / "state.json"))),
                                                           {}, time.monotonic() + 2, Transport(self.root), lease=lease)
                        except OSError:
                            failure_seen = True
                    self.assertTrue(failure_seen, "The requested fault must actually reach the caller")
                    self.assertEqual(collections.Counter(opened), collections.Counter(closed))
                    self.assertFalse(lease[0].closed, "capacity must not close B's borrowed handle")

    def test_private_directory_links_hardlinks_and_state_paths_are_refused(self):
        lease = self.held()
        for state_path in ("relative.json", str(self.root / ".." / "state.json")):
            with self.subTest(state_path=state_path), self.assertRaises(ValueError):
                capacity._binding(dict(plan("pool-1"), state_path=state_path))
        self.reserve(lease=lease)
        authority = self.root / "authority"
        for mode in (0o755, 0):
            authority.chmod(mode)
            with self.subTest(mode=mode), self.assertRaises((ValueError, OSError)):
                self.reserve(lease=lease)
            authority.chmod(0o700)
        os.link(authority / "ledger.json", self.root / "linked.json")
        descriptor = os.open(authority, os.O_RDONLY)
        try:
            with self.assertRaises(ValueError):
                capacity._load(descriptor)
        finally:
            os.close(descriptor)
        (self.root / "linked.json").unlink()
        authority.rename(self.root / "real-authority")
        authority.symlink_to(self.root / "real-authority", target_is_directory=True)
        with self.assertRaises(ValueError):
            self.reserve(lease=lease)

    def test_capacity_boundaries_and_observation_types(self):
        lease = self.held()
        for total, allocated in ((16 * 1024 ** 3 - 1, 0), (16 * 1024 ** 3, 1),
                                 (True, 0), (16 * 1024 ** 3, -1), (16 * 1024 ** 3, False)):
            with self.subTest(total=total, allocated=allocated):
                transport = Transport(self.root)
                transport.capacity = lambda deadline: {"total": total, "allocated": allocated}
                with self.assertRaises(ValueError):
                    self.reserve(lease=lease, transport=transport)

    def test_deadline_refuses_before_observation(self):
        transport = Transport(self.root)
        transport.capacity = mock.Mock(return_value={"total": 16 * 1024 ** 3, "allocated": 0})
        with self.assertRaises(TimeoutError):
            self.reserve(transport=transport, deadline=time.monotonic() - 1)
        transport.capacity.assert_not_called()

    def test_plan_fields_are_bound_and_strict(self):
        lease = self.held()
        for field, wrong in (("pool", "pool-6"), ("task", "issue-0"), ("nonce", "a" * 64 + "\n"),
                             ("image", "sha256:" + "b" * 64 + "\n"), ("worker_port", True),
                             ("repository_port", 15000)):
            with self.subTest(field=field):
                value = plan("pool-1")
                value[field] = wrong
                with self.assertRaises(ValueError):
                    self.reserve(lease=lease, value=value)

    def test_each_plan_field_type_range_and_binding_is_preserved(self):
        lease = self.held()
        original = plan("pool-1")
        for field in original:
            for wrong in (None, [], "", False):
                with self.subTest(field=field, wrong=wrong):
                    value = dict(original)
                    value[field] = wrong
                    with self.assertRaises(ValueError):
                        capacity._plan(value)
        for field in ("worker_port", "repository_port"):
            for wrong in (1023, 65536, 1024.0):
                value = dict(original)
                value[field] = wrong
                with self.subTest(field=field, wrong=wrong), self.assertRaises(ValueError):
                    capacity._plan(value)
        original.update(worker_port=1024, repository_port=65535)
        try:
            handle = self.reserve(lease=lease, value=original)
        except ValueError as error:
            self.fail("Valid port boundary was refused: " + str(error))
        self.assertEqual(json.loads(handle), dict(original, state_path=str(self.root / "state.json")))
        for field, wrong in (("task", "issue-2201"), ("nonce", "f" * 64), ("image", "sha256:" + "e" * 64),
                             ("worker_port", 1025), ("repository_port", 65534),
                             ("state_path", str(self.root / "different.json"))):
            changed = json.loads(handle)
            changed[field] = wrong
            with self.subTest(binding_field=field), self.assertRaises(ValueError):
                capacity.reconcile_reservation(json.dumps(changed), {}, time.monotonic() + 2,
                                               Transport(self.root), lease=lease)

    def test_unheld_recovery_and_changed_verified_ids_are_refused(self):
        lease = self.held()
        handle = self.reserve(lease=lease)
        transport = Transport(self.root)
        transport.inspect_pair = lambda binding, deadline: self.observation()
        capacity.reconcile_reservation(handle, {}, time.monotonic() + 2, transport, lease=lease)
        for kind in ("worker", "repository"):
            for field, value in (("id", "f" * 64), ("volumes", ["f" * 64])):
                snapshot = self.observation()
                snapshot["entries"][kind][field] = value
                transport.inspect_pair = lambda binding, deadline: snapshot
                with self.subTest(kind=kind, field=field), self.assertRaises(ValueError):
                    capacity.reconcile_reservation(handle, {}, time.monotonic() + 2, transport, lease=lease)
        lease[0].close()
        with (self.root / "leases/pool-1").open("r+") as unlocked:
            with self.assertRaises(ValueError):
                capacity.reconcile_reservation(handle, {}, time.monotonic() + 2, transport, lease=(unlocked,))

    def test_vm_observation_is_under_authority_and_reservation_is_durable_before_return(self):
        lease = self.held()
        transport = Transport(self.root)
        def observe(deadline):
            descriptor = os.open(self.root / "authority", os.O_RDONLY)
            try:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(descriptor)
            return {"total": 16 * 1024 ** 3, "allocated": 0}
        transport.capacity = observe
        calls = []
        real_sync, real_replace = os.fsync, os.replace
        def sync(fd):
            calls.append("file-sync" if os.path.isfile("/dev/fd/%d" % fd) else "dir-sync")
            return real_sync(fd)
        def replace(*args, **kwargs):
            calls.append("replace")
            return real_replace(*args, **kwargs)
        with mock.patch.object(capacity.os, "fsync", side_effect=sync), mock.patch.object(capacity.os, "replace", side_effect=replace):
            handle = self.reserve(lease=lease, transport=transport)
        self.assertEqual(calls[-3:], ["file-sync", "replace", "dir-sync"])
        record = json.loads((self.root / "authority/ledger.json").read_text())[plan("pool-1")["nonce"]]
        self.assertEqual(record["binding"], json.loads(handle))
        self.assertFalse(record["released"])

    def test_fixed_transport_receives_original_deadline_with_actual_lease_held(self):
        lease = self.held()
        deadline = time.monotonic() + 2
        transport = Transport(self.root)
        seen = []
        def verify(actual):
            self.assertEqual(actual, deadline)
            with (self.root / "leases/pool-1").open("r+") as probe:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        def observe(actual):
            verify(actual)
            seen.append("capacity")
            return {"total": 16 * 1024 ** 3, "allocated": 0}
        def inspect(record, actual):
            verify(actual)
            seen.append("inspect")
            self.assertEqual(record["binding"], json.loads(handle))
            return self.observation()
        transport.capacity, transport.inspect_pair = observe, inspect
        handle = self.reserve(lease=lease, transport=transport, deadline=deadline)
        self.assertEqual(capacity.reconcile_reservation(handle, {}, deadline, transport, lease=lease), "pending")
        self.assertEqual(seen, ["capacity", "inspect"])
        self.assertFalse(lease[0].closed)

    def test_invalid_deadlines_and_reused_nonce_are_refused(self):
        lease = self.held()
        for deadline in (True, None, float("nan"), float("inf"), "soon"):
            with self.subTest(deadline=deadline), self.assertRaises(ValueError):
                capacity.reserve_pair(plan("pool-1"), self.root / "state.json", deadline,
                                      Transport(self.root), lease=lease)
        self.reserve(lease=lease)
        with self.assertRaises(ValueError):
            self.reserve(lease=lease, transport=Transport(self.root, total=128 * 1024 ** 3))

    def test_persistence_failure_never_returns_effect_handle(self):
        lease = self.held()
        with mock.patch.object(capacity.os, "fsync", side_effect=OSError("synthetic fsync failure")):
            with self.assertRaises(OSError):
                self.reserve(lease=lease)

    def test_caller_success_and_unknown_absence_cannot_release(self):
        lease = self.held()
        handle = self.reserve(lease=lease)
        transport = Transport(self.root)
        transport.inspect_pair = lambda binding, deadline: {
            "entries": {"worker": None, "repository": None}, "absent_ids": [], "absent_volumes": []}
        self.assertEqual(capacity.reconcile_reservation(handle, {"complete": True}, time.monotonic() + 2,
                                                       transport, lease=lease), "pending")

    def test_present_owned_pair_remains_charged(self):
        lease = self.held()
        handle = self.reserve(lease=lease)
        transport = Transport(self.root)
        transport.inspect_pair = lambda binding, deadline: self.observation()
        self.assertEqual(capacity.reconcile_reservation(handle, {}, time.monotonic() + 2,
                                                       transport, lease=lease), "pending")

    def test_verified_absence_releases_only_after_both_owned_ids_were_persisted(self):
        lease = self.held()
        handle = self.reserve(lease=lease)
        transport = Transport(self.root)
        transport.inspect_pair = lambda binding, deadline: self.observation()
        self.assertEqual(capacity.reconcile_reservation(handle, {}, time.monotonic() + 2,
                                                       transport, lease=lease), "pending")
        lease[0].close()
        fresh = self.held()
        absent = {"entries": {"worker": None, "repository": None},
                  "absent_ids": ["c" * 64, "d" * 64], "absent_volumes": ["c" * 64, "d" * 64]}
        transport.inspect_pair = lambda binding, deadline: absent
        self.assertEqual(capacity.reconcile_reservation(handle, {"complete": False}, time.monotonic() + 2,
                                                       transport, lease=fresh), "released")
        transport.inspect_pair = mock.Mock(side_effect=OSError("released state needs no daemon inspection"))
        self.assertEqual(capacity.reconcile_reservation(handle, {}, time.monotonic() + 2,
                                                       transport, lease=fresh), "released")
        transport.inspect_pair.assert_not_called()
        self.assertIsInstance(self.reserve(lease=self.held("pool-2"), value=plan("pool-2")), str)

    def test_foreign_or_changed_observation_never_drops_charge(self):
        lease = self.held()
        handle = self.reserve(lease=lease)
        transport = Transport(self.root)
        wrongs = (("nonce", "f" * 64), ("pool", "pool-2"), ("name", "demo-pool-2-sql-worker"),
                  ("image", "sha256:" + "e" * 64), ("port", 15002), ("memory", 1),
                  ("id", "?" * 64), ("volumes", ["not-a-volume"]))
        for kind in ("worker", "repository"):
            for field, wrong in wrongs:
                with self.subTest(kind=kind, field=field):
                    snapshot = self.observation()
                    snapshot["entries"][kind][field] = wrong
                    transport.inspect_pair = lambda binding, deadline: snapshot
                    with self.assertRaises(ValueError):
                        capacity.reconcile_reservation(handle, {"complete": True}, time.monotonic() + 2,
                                                       transport, lease=lease)
                    ledger = json.loads((self.root / "authority/ledger.json").read_text())
                    self.assertFalse(ledger[plan("pool-1")["nonce"]]["released"])

    def test_each_missing_absence_and_partial_cleanup_stays_pending(self):
        lease = self.held()
        handle = self.reserve(lease=lease)
        transport = Transport(self.root)
        transport.inspect_pair = lambda binding, deadline: self.observation()
        capacity.reconcile_reservation(handle, {}, time.monotonic() + 2, transport, lease=lease)
        absent = {"entries": {"worker": None, "repository": None},
                  "absent_ids": ["c" * 64, "d" * 64], "absent_volumes": ["c" * 64, "d" * 64]}
        for field in ("absent_ids", "absent_volumes"):
            for index in (0, 1):
                with self.subTest(field=field, index=index):
                    snapshot = copy.deepcopy(absent)
                    snapshot[field].pop(index)
                    transport.inspect_pair = lambda binding, deadline: snapshot
                    self.assertEqual(capacity.reconcile_reservation(handle, {}, time.monotonic() + 2,
                                                                   transport, lease=lease), "pending")
        for kind in ("worker", "repository"):
            snapshot = copy.deepcopy(absent)
            snapshot["entries"][kind] = self.observation()["entries"][kind]
            transport.inspect_pair = lambda binding, deadline: snapshot
            self.assertEqual(capacity.reconcile_reservation(handle, {}, time.monotonic() + 2,
                                                           transport, lease=lease), "pending")

    def test_absent_first_entry_does_not_skip_second_identity(self):
        lease = self.held()
        handle = self.reserve(lease=lease)
        snapshot = self.observation()
        snapshot["entries"]["worker"] = None
        transport = Transport(self.root)
        transport.inspect_pair = lambda binding, deadline: snapshot
        capacity.reconcile_reservation(handle, {}, time.monotonic() + 2, transport, lease=lease)
        record = json.loads((self.root / "authority/ledger.json").read_text())[plan("pool-1")["nonce"]]
        self.assertEqual(record["observed"], {"repository": {"id": "d" * 64, "volumes": ["d" * 64]}})
        snapshot["entries"]["repository"]["nonce"] = "f" * 64
        with self.assertRaises(ValueError):
            capacity.reconcile_reservation(handle, {}, time.monotonic() + 2, transport, lease=lease)

    def test_snapshot_shapes_fail_with_controlled_refusal_and_keep_charge(self):
        lease = self.held()
        handle = self.reserve(lease=lease)
        transport = Transport(self.root)
        before = (self.root / "authority/ledger.json").read_bytes()
        for snapshot in (None, [], "", 0, True, {"entries": []},
                         {"entries": {"worker": None, "repository": None}, "absent_ids": None, "absent_volumes": []}):
            with self.subTest(snapshot=snapshot):
                transport.inspect_pair = lambda binding, deadline: snapshot
                failures = []
                try:
                    capacity.reconcile_reservation(handle, {}, time.monotonic() + 2, transport, lease=lease)
                except Exception as error:
                    failures.append(type(error))
                self.assertEqual(failures, [ValueError])
                self.assertEqual((self.root / "authority/ledger.json").read_bytes(), before)

    def test_missing_existing_ledger_never_forgets_uncertain_reservation(self):
        self.reserve()
        (self.root / "authority/ledger.json").unlink()
        with self.assertRaises(ValueError):
            self.reserve(lease=self.held("pool-2"), value=plan("pool-2"))

    def test_reconciliation_failure_or_interrupt_keeps_ledger_and_closes_authority(self):
        lease = self.held()
        handle = self.reserve(lease=lease)
        before = (self.root / "authority/ledger.json").read_bytes()
        for failure in (OSError("inspect error"), TimeoutError("inspect timeout"), KeyboardInterrupt()):
            transport = Transport(self.root)
            transport.inspect_pair = mock.Mock(side_effect=failure)
            with self.subTest(failure=type(failure).__name__):
                with self.assertRaises(type(failure)):
                    capacity.reconcile_reservation(handle, {}, time.monotonic() + 2, transport, lease=lease)
                self.assertEqual((self.root / "authority/ledger.json").read_bytes(), before)
                descriptor = os.open(self.root / "authority", os.O_RDONLY)
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                finally:
                    os.close(descriptor)

    def test_private_storage_and_ledger_schema_fail_closed(self):
        lease = self.held()
        self.reserve(lease=lease)
        ledger_path = self.root / "authority/ledger.json"
        original = ledger_path.read_bytes()
        wrong = (b"null", b"[]", b'""', b"0", b'{"x":{}}',
                 b'{"x":{},"x":{}}', b"{" + b" " * 1048576)
        for payload in wrong:
            with self.subTest(payload=payload[:30]):
                ledger_path.write_bytes(payload)
                with self.assertRaises(ValueError):
                    self.reserve(lease=lease)
                self.assertEqual(ledger_path.read_bytes(), payload)
        ledger_path.write_bytes(original)
        for mode in (0, 0o644, 0o666):
            with self.subTest(mode=mode):
                ledger_path.chmod(mode)
                descriptor = os.open(self.root / "authority", os.O_RDONLY)
                try:
                    with self.assertRaises((ValueError, OSError)):
                        capacity._load(descriptor)
                finally:
                    os.close(descriptor)
        ledger_path.chmod(0o600)
        ledger_path.rename(self.root / "saved.json")
        ledger_path.symlink_to(self.root / "saved.json")
        with self.assertRaises((ValueError, OSError)):
            self.reserve(lease=lease)
        ledger_path.unlink()
        ledger_path.mkdir()
        with self.assertRaises(ValueError):
            self.reserve(lease=lease)

    def test_short_writes_and_each_failed_commit_stage_keep_honest_charge(self):
        lease = self.held()
        handle = self.reserve(lease=lease)
        transport = Transport(self.root)
        transport.inspect_pair = lambda binding, deadline: self.observation()
        real_write = os.write
        with mock.patch.object(capacity.os, "write", side_effect=lambda fd, data: real_write(fd, data[:7])):
            self.assertEqual(capacity.reconcile_reservation(handle, {}, time.monotonic() + 2,
                                                           transport, lease=lease), "pending")
        try:
            persisted = json.loads((self.root / "authority/ledger.json").read_text())
        except ValueError:
            self.fail("Short writes must persist the entire valid ledger")
        self.assertEqual(set(persisted[plan("pool-1")["nonce"]]["observed"]), {"worker", "repository"})
        writes = [0]
        def no_progress_once(fd, data):
            writes[0] += 1
            return 0 if writes[0] == 1 else real_write(fd, data)
        with mock.patch.object(capacity.os, "write", side_effect=no_progress_once):
            with self.assertRaises(OSError):
                capacity.reconcile_reservation(handle, {}, time.monotonic() + 2, transport, lease=lease)
        for function in ("write", "fsync", "replace"):
            for exception in (OSError("synthetic persistence failure"), KeyboardInterrupt()):
                with self.subTest(function=function, exception=type(exception).__name__):
                    before = (self.root / "authority/ledger.json").read_bytes()
                    with mock.patch.object(capacity.os, function, side_effect=exception):
                        with self.assertRaises(type(exception)):
                            capacity.reconcile_reservation(handle, {}, time.monotonic() + 2,
                                                           transport, lease=lease)
                    self.assertEqual((self.root / "authority/ledger.json").read_bytes(), before)
                    self.assertEqual(list((self.root / "authority").glob("pending-*")), [])

    def test_authority_wait_and_late_observation_respect_absolute_deadline(self):
        lease = self.held()
        self.reserve(lease=lease)
        folder = os.open(self.root / "authority", os.O_RDONLY)
        try:
            fcntl.flock(folder, fcntl.LOCK_EX)
            started = time.monotonic()
            with self.assertRaises(TimeoutError):
                self.reserve(lease=self.held("pool-2"), value=plan("pool-2"), deadline=started + 0.03,
                             transport=Transport(self.root, 32 * 1024 ** 3))
            self.assertLess(time.monotonic() - started, 0.5)
        finally:
            os.close(folder)
        transport = Transport(self.root)
        def delayed(deadline):
            time.sleep(0.03)
            return {"total": 16 * 1024 ** 3, "allocated": 0}
        transport.capacity = delayed
        observed_errors = []
        with self.assertRaises(TimeoutError):
            try:
                self.reserve(lease=self.held("pool-3"), value=plan("pool-3"), transport=transport,
                             deadline=time.monotonic() + 0.01)
            except Exception as error:
                observed_errors.append(type(error))
                self.assertIsInstance(error, TimeoutError)
                raise
        self.assertEqual(observed_errors, [TimeoutError])

    def test_repeated_signals_are_delivered_after_authority_handles_close(self):
        lease = self.held()
        self.reserve(lease=lease)
        received, previous = [], {}
        def handler(number, frame):
            fd = os.open(self.root / "authority", os.O_RDONLY)
            try:
                blocked = False
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    blocked = True
                self.assertFalse(blocked, "authority must close before restoring signal delivery")
                received.append(number)
            finally:
                os.close(fd)
        transport = Transport(self.root)
        def observe(deadline):
            for _ in range(2):
                for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                    os.kill(os.getpid(), number)
            self.assertEqual(received, [])
            return {"total": 32 * 1024 ** 3, "allocated": 0}
        transport.capacity = observe
        try:
            for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                previous[number] = signal.signal(number, handler)
            self.reserve(lease=self.held("pool-2"), value=plan("pool-2"), transport=transport)
            self.assertEqual(set(received), {signal.SIGINT, signal.SIGTERM, signal.SIGHUP})
        finally:
            for number, old in previous.items():
                signal.signal(number, old)

    def test_opened_file_and_authority_inode_rechecks_are_enforced(self):
        self.reserve()
        other = self.root / "other"
        other.mkdir(mode=0o700)
        other_file = other / "ledger.json"
        other_file.touch(mode=0o600)
        real_stat = os.stat
        descriptor = os.open(self.root / "authority", os.O_RDONLY)
        try:
            def changed_file(path, *args, **kwargs):
                return real_stat(other_file) if path == "ledger.json" else real_stat(path, *args, **kwargs)
            with mock.patch.object(capacity.os, "stat", side_effect=changed_file):
                with self.assertRaises(ValueError):
                    with capacity._file(descriptor, "ledger.json", os.O_RDONLY):
                        pass
        finally:
            os.close(descriptor)
        def changed_directory(path, *args, **kwargs):
            if path == self.root / "authority" and kwargs.get("follow_symlinks") is False:
                return real_stat(other)
            return real_stat(path, *args, **kwargs)
        with mock.patch.object(capacity.os, "stat", side_effect=changed_directory):
            with self.assertRaises(ValueError):
                with capacity._authority(time.monotonic() + 2):
                    pass

    def test_module_has_only_fixed_internal_resource_free_interface(self):
        tree = ast.parse((SCRIPTS / "sql_pair_capacity.py").read_text())
        public = {node.name for node in tree.body if isinstance(node, ast.FunctionDef) and not node.name.startswith("_")}
        self.assertEqual(public, {"configure", "reserve_pair", "reconcile_reservation"})
        forbidden = {"system", "popen", "spawn", "exec", "eval", "getenv", "environ"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                self.assertNotIn(node.attr, forbidden)
            if isinstance(node, ast.Import):
                self.assertFalse({alias.name for alias in node.names} & {"subprocess", "runpy", "importlib"})

    def observation(self):
        return {"entries": owned_entries("pool-1"), "absent_ids": [], "absent_volumes": []}

    def test_forced_death_after_daemon_acceptance_keeps_charge(self):
        accepted, results = CTX.Event(), CTX.Queue()
        owner = CTX.Process(target=child, args=(str(self.root), "pool-1", CTX.Barrier(1), results, accepted))
        try:
            owner.start()
            self.assertTrue(accepted.wait(5), "daemon did not accept before kill")
            os.kill(owner.pid, signal.SIGKILL)
            owner.join(2)
            self.assertEqual(owner.exitcode, -signal.SIGKILL)
            self.assertEqual(len(json.loads((self.root / "daemon.json").read_text())), 1)
            # A genuinely fresh lock acquisition cannot reclaim the dead owner's capacity.
            with self.assertRaises(ValueError):
                self.reserve(lease=self.held("pool-2"), value=plan("pool-2"))
            ledger = json.loads((self.root / "authority/ledger.json").read_text())
            record = ledger[plan("pool-1")["nonce"]]
            self.assertEqual(record["observed"], {}, "kill must precede ID persistence")
            handle = json.dumps(record["binding"], sort_keys=True)
            fresh = self.held("pool-1")
            original = (self.root / "daemon.json").read_text()
            foreign = json.loads(original)
            foreign[0]["entries"]["worker"]["nonce"] = "f" * 64
            (self.root / "daemon.json").write_text(json.dumps(foreign))
            with self.assertRaises(ValueError):
                capacity.reconcile_reservation(handle, {"complete": True}, time.monotonic() + 2,
                                               Transport(self.root), lease=fresh)
            (self.root / "daemon.json").write_text(original)
            self.assertEqual(capacity.reconcile_reservation(handle, {}, time.monotonic() + 2,
                                                           Transport(self.root), lease=fresh), "pending")
            # Synthetic state-owner cleanup; capacity performs no daemon mutation itself.
            (self.root / "daemon.json").write_text("[]")
            self.assertEqual(capacity.reconcile_reservation(handle, {}, time.monotonic() + 2,
                                                           Transport(self.root), lease=fresh), "released")
        finally:
            if owner.is_alive():
                owner.kill()
            owner.join(2)
            results.close()
            results.join_thread()

    def test_competing_actual_pool_locks_cannot_overcommit_one_vm(self):
        barrier, results = CTX.Barrier(2), CTX.Queue()
        processes = [CTX.Process(target=child, args=(str(self.root), pool, barrier, results))
                     for pool in ("pool-1", "pool-2")]
        try:
            for process in processes:
                process.start()
            outcomes = [results.get(timeout=6) for _ in processes]
            for process in processes:
                process.join(2)
                self.assertEqual(process.exitcode, 0)
            self.assertEqual(sorted(outcomes), ["accepted", "refused"])
            self.assertEqual(len(json.loads((self.root / "daemon.json").read_text())), 1)
        finally:
            for process in processes:
                if process.is_alive():
                    process.kill()
                process.join(2)
            results.close()
            results.join_thread()

    def test_coordinated_state_nonce_is_exactly_64_lowercase_hex(self):
        with self.subTest(nonce="D64"):
            try:
                capacity._plan(plan("pool-1"))
            except ValueError:
                self.fail("The coordinated D64 nonce must be accepted")
        for value in ("a" * 32, "a" * 63, "a" * 65, "A" * 64):
            with self.subTest(nonce=value), self.assertRaises(ValueError):
                capacity._plan(dict(plan("pool-1"), nonce=value))

    def test_fixture_helpers_preserve_pool_exclusion_and_daemon_identity(self):
        self.assertEqual(len(plan("pool-1")["nonce"]), 64)
        self.assertNotEqual(plan("pool-1")["nonce"], plan("pool-2")["nonce"])
        self.assertEqual((self.root / "leases").stat().st_mode & 0o777, 0o700)
        self.assertEqual(owned_entries("pool-1")["worker"]["memory"], 8589934592)
        self.assertEqual(owned_entries("pool-1")["repository"]["memory"], 6442450944)
        self.assertEqual(self.observation()["entries"]["worker"]["pool"], "pool-1")
        transport = Transport(self.root)
        self.assertEqual(transport.capacity(time.monotonic() + 1), {"total": 17179869184, "allocated": 0})
        self.held()
        with (self.root / "leases/pool-1").open("r+") as probe:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        (self.root / "daemon.json").write_text(json.dumps([{"pool": "pool-1", "entries": owned_entries("pool-1")}]))
        snapshot = transport.inspect_pair({"binding": plan("pool-1"), "observed": {
            "worker": {"id": "c" * 64, "volumes": ["c" * 64]}}}, time.monotonic() + 1)
        self.assertEqual(snapshot["entries"]["worker"]["id"], "c" * 64)
        self.assertEqual(snapshot["absent_ids"], [])
        self.assertEqual(snapshot["absent_volumes"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
