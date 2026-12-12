"""Real wrapper/operator processes with synthetic Docker and actual temporary allocator files."""
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock as mock

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parents[3] / "kit" / "scripts"  # the staged kit
PROJECT = runpy.run_path(str(HERE / "sql_pair_project.py"))["install"]()  # PROCESS_PROJECT_ROOT, before any module loads
KIT = HERE.parents[3] / "kit"  # the staged kit
spec = importlib.util.spec_from_file_location("adapter_pair", SCRIPTS / "sql_pair.py")
pair = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pair)
PLAN = {"pool": "pool-1", "task": "issue-2204", "image": "sha256:" + "a" * 64,
        "worker_port": 54197, "repository_port": 54198}
CHILD = r'''
import importlib.util, pathlib, signal, sys, tempfile, time
tempfile.tempdir = sys.argv[2]
spec = importlib.util.spec_from_file_location("synthetic_pair", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
case = module.LifecycleTests("test_lifecycle_keeps_lease_through_fixed_validation_and_cleanup")
case.setUp()
ready, done = pathlib.Path(sys.argv[2])/"ready", pathlib.Path(sys.argv[2])/"done"
try:
    with module.pair.owned_pair(module.PLAN, str(case.state)):
        ready.write_text(case.paths[0])
        time.sleep(10)
finally:
    if not case.live:
        done.write_text("removed while actual lease files were held")
    case.doCleanups()
'''
WRAPPER = r'''
import importlib.util, signal, sys
spec = importlib.util.spec_from_file_location("heavy", sys.argv[1])
heavy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(heavy)
heavy.HOOKS = {"graceful_cancellation": lambda command: True}
heavy.SCRIPT = "project/synthetic.py"
signal.signal(signal.SIGTERM, heavy.terminated)
heavy.run_group([sys.executable, "-I", "-B", "-c", sys.argv[2], sys.argv[3], sys.argv[4]], [], [])
'''


class AdapterTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name).resolve()
        self.state = self.folder / "state.json"
        self.authority = self.folder / "capacity"
        self.lease_path = self.folder / "lease"
        self.live, self.calls = {}, []
        self.image_volumes, self.live_volumes = [], set()
        api = pair.allocator()
        self.api = api
        api["load"] = lambda env: ({"pools": ["pool-1"], "variable": "DEMO_SQL_POOL"}, {})
        api["current"] = lambda env: (["pool-1"], ["pool-1"])
        api["lease_paths"] = lambda *args: ([str(self.lease_path)], str(self.folder / "admission"))
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(pair, "allocator", return_value=api).start()
        mock.patch.object(pair, "docker", side_effect=self.docker).start()
        mock.patch.object(pair, "credentials").start()
        mock.patch.object(pair.socket, "socket").start()
        mock.patch.dict(os.environ, {}, clear=True).start()
        capacity = (pair.capacity if hasattr(pair, "capacity") else
                    runpy.run_path(str(SCRIPTS / "sql_pair_capacity.py")))
        mock.patch.dict(capacity["reserve_pair"].__globals__,
                        _AUTHORITY=self.authority, _LEASE_DIRECTORY=self.lease_path).start()

    def docker(self, args, deadline, folder):
        self.calls.append(args)
        with open(self.lease_path / "pool-1") as contender:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args == ["exec", "--help"]:
            return "      --env-file list\n"
        if args[0] == "info":
            return str(64 * 1024 ** 3)
        if args[:2] == ["image", "inspect"]:
            return json.dumps({"id": PLAN["image"], "volumes": {v: {} for v in self.image_volumes}})
        if args[:2] == ["container", "ls"]:
            return "\n".join(json.dumps({"id": cid, "names": row["name"][1:]})
                             for cid, row in self.live.items())
        if args[:2] == ["volume", "ls"]:
            return "\n".join(json.dumps(v) for v in sorted(self.live_volumes))
        if args[0] == "create":
            self.assertTrue((self.authority / "ledger.json").exists(),
                            "create preceded durable capacity reservation")
            state = json.loads(self.state.read_text())
            config = state["entries"][-1]["expected"]
            cid = ("d" if len(self.live) == 0 else "e") * 64
            self.live[cid] = {"id": cid, "name": "/" + config["name"], "image": config["image"],
                              "labels": {"demo.sql-pool": config["pool"], "demo.sql-owner": config["nonce"]},
                              "ports": {"1433/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(config["port"])}]},
                              "memory": config["memory"], "privileged": False, "network": "bridge",
                              "binds": None, "user_mounts": [], "auto_remove": False, "mounts": [], "volumes": {}}
            for index, destination in enumerate(self.image_volumes):
                volume = ("1" if cid.startswith("d") else "2") * 63 + str(index)
                self.live_volumes.add(volume)
                self.live[cid]["mounts"].append({"Type": "volume", "Name": volume,
                                                 "Destination": destination, "RW": True})
                self.live[cid]["volumes"][destination] = {}
            return cid
        if args[0] == "inspect":
            for cid, row in self.live.items():
                if args[-1] in (cid, row["name"][1:]):
                    return json.dumps(row)
            raise RuntimeError("Synthetic missing container")
        if args[0] == "rm":
            self.live_volumes.difference_update(m["Name"] for m in self.live[args[-1]]["mounts"])
            del self.live[args[-1]]
            return args[-1]
        if args[0] == "start" or args[:2] == ["container", "exec"]:
            return ""
        if args[0] == "exec":
            return "1"
        raise self.failureException("Unexpected fixed transport command: %r" % args)

    def test_actual_lease_reserves_durable_capacity_before_create(self):
        with pair.owned_pair(PLAN, str(self.state)):
            ledger = json.loads((self.authority / "ledger.json").read_text())
            state = json.loads(self.state.read_text())
            self.assertEqual(dict(PLAN, nonce=state["nonce"], state_path=str(self.state)),
                             ledger[state["nonce"]]["binding"])
            self.assertFalse(ledger[state["nonce"]]["released"])

    def test_independent_identities_are_durable_before_first_removal(self):
        original = self.docker
        removals = []
        def checked(args, deadline, folder):
            if args[0] == "rm":
                removals.append(args[-1])
                records = json.loads((self.authority / "ledger.json").read_text())
                record = next(iter(records.values()))
                self.assertEqual({"worker", "repository"}, set(record["observed"]),
                                 "removal preceded independent durable identity observation")
                self.assertEqual({"d" * 64, "e" * 64},
                                 {entry["id"] for entry in record["observed"].values()})
            return original(args, deadline, folder)
        with mock.patch.object(pair, "docker", side_effect=checked):
            with pair.owned_pair(PLAN, str(self.state)):
                pass
        self.assertEqual({}, self.live)
        self.assertEqual(["e" * 64, "d" * 64], removals, "durable-observation helper was not exercised")

    def test_unacknowledged_removal_stays_pending(self):
        original = self.docker
        def unacknowledged(args, deadline, folder):
            if args[0] == "rm":
                return "unacknowledged"
            return original(args, deadline, folder)
        with mock.patch.object(pair, "docker", side_effect=unacknowledged):
            with self.assertRaises(RuntimeError, msg="unacknowledged removal was reported complete"):
                with pair.owned_pair(PLAN, str(self.state)):
                    pass
        self.assertEqual("pending", json.loads(self.state.read_text())["cleanup"])
        self.assertEqual(2, len(self.live))
        self.assertTrue(all(entry["status"] == "pending-remove"
                            for entry in json.loads(self.state.read_text())["entries"]),
                        "unacknowledged removal changed durable entry disposition")

    def test_exact_container_and_volume_absence_releases_charge(self):
        self.image_volumes = ["/var/opt/mssql"]
        with pair.owned_pair(PLAN, str(self.state)):
            pass
        record = next(iter(json.loads((self.authority / "ledger.json").read_text()).values()))
        self.assertTrue(record["released"], "independently absent pair still charged")
        self.assertEqual({"worker": {"id": "d" * 64, "volumes": ["1" * 63 + "0"]},
                          "repository": {"id": "e" * 64, "volumes": ["2" * 63 + "0"]}},
                         record["observed"])
        self.assertEqual(set(), self.live_volumes)

    def test_fresh_recovery_uses_new_actual_lease_and_releases_durable_charge(self):
        leases = []
        original_record = self.api["record"]
        def record(held, task):
            leases.append(tuple(held))
            return original_record(held, task)
        self.api["record"] = record
        original = self.docker
        def interrupted_remove(args, deadline, folder):
            if args[0] == "rm":
                raise TimeoutError("Synthetic bounded removal timeout")
            return original(args, deadline, folder)
        with mock.patch.object(pair, "docker", side_effect=interrupted_remove):
            with self.assertRaises(RuntimeError):
                with pair.owned_pair(PLAN, str(self.state)):
                    pass
        self.assertEqual(1, len(leases), "fresh-lease helper omitted the original handle capture")
        self.assertTrue(all(handle.closed for handle in leases[0]))
        self.calls.clear()
        pair.recover(PLAN, str(self.state))
        record = next(iter(json.loads((self.authority / "ledger.json").read_text()).values()))
        self.assertTrue(record["released"], "fresh recovery did not reconcile durable charge")
        self.assertEqual(2, len(leases))
        self.assertIsNot(leases[0][0], leases[1][0])
        self.assertTrue(all(handle.closed for handle in leases[1]))
        self.assertFalse(any(args[0] in ("create", "start", "exec") or args[:2] == ["container", "exec"]
                             for args in self.calls))

    def test_caller_plan_mutation_cannot_change_bound_intent(self):
        plan = dict(PLAN)
        try:
            with pair.owned_pair(plan, str(self.state)):
                plan["task"] = "issue-9999"
        except ValueError:
            self.fail("caller mutation changed the bound plan during cleanup")
        self.assertEqual(PLAN, json.loads(self.state.read_text())["plan"])
        self.assertEqual({}, self.live)

    def test_journal_nonce_substitution_is_not_overwritten_after_create(self):
        original = self.docker
        def substituted(args, deadline, folder):
            reply = original(args, deadline, folder)
            if args[0] == "create":
                state = json.loads(self.state.read_text())
                state["nonce"] = "f" * 64
                self.state.write_text(json.dumps(state))
            return reply
        with mock.patch.object(pair, "docker", side_effect=substituted):
            with self.assertRaises(ValueError, msg="substituted journal was overwritten"):
                with pair.owned_pair(PLAN, str(self.state)):
                    pass
        self.assertFalse(any(args[0] in ("start", "rm") for args in self.calls))
        record = next(iter(json.loads((self.authority / "ledger.json").read_text()).values()))
        self.assertFalse(record["released"])

    def test_mount_order_preserves_the_same_durable_volume_binding(self):
        self.image_volumes = ["/data", "/logs"]
        original = self.docker
        def reordered(args, deadline, folder):
            reply = original(args, deadline, folder)
            if args[0] == "create":
                self.live[reply]["mounts"].reverse()
                self.assertEqual(list(reversed(self.image_volumes)),
                                 [mount["Destination"] for mount in self.live[reply]["mounts"]],
                                 "mount-order helper did not reorder the observation")
            return reply
        try:
            with mock.patch.object(pair, "docker", side_effect=reordered):
                with pair.owned_pair(PLAN, str(self.state)):
                    pass
        except ValueError:
            self.fail("mount enumeration order changed durable volume identity")
        state = json.loads(self.state.read_text())
        self.assertEqual(["1" * 63 + "0", "1" * 63 + "1"], state["entries"][0]["volumes"])

    def test_absent_create_response_keeps_unknown_charge(self):
        original = self.docker
        def unknown(args, deadline, folder):
            if args[0] == "create":
                raise TimeoutError("Synthetic unknown daemon acceptance")
            return original(args, deadline, folder)
        with mock.patch.object(pair, "docker", side_effect=unknown):
            with self.assertRaises(TimeoutError):
                with pair.owned_pair(PLAN, str(self.state)):
                    pass
        record = next(iter(json.loads((self.authority / "ledger.json").read_text()).values()))
        self.assertFalse(record["released"])
        self.assertEqual({}, record["observed"])
        self.assertEqual("pending", json.loads(self.state.read_text())["cleanup"])
        self.assertFalse(any(args[0] == "rm" for args in self.calls))

    def test_lost_first_create_reply_persists_exact_id_before_partial_cleanup(self):
        original = self.docker
        def lost_reply(args, deadline, folder):
            reply = original(args, deadline, folder)
            if args[0] == "create":
                raise TimeoutError("Synthetic lost accepted create reply")
            return reply
        with mock.patch.object(pair, "docker", side_effect=lost_reply):
            with self.assertRaises(TimeoutError):
                with pair.owned_pair(PLAN, str(self.state)):
                    pass
        record = next(iter(json.loads((self.authority / "ledger.json").read_text()).values()))
        self.assertEqual({"worker": {"id": "d" * 64, "volumes": []}}, record["observed"])
        self.assertFalse(record["released"])
        self.assertEqual({}, self.live)
        self.assertEqual("pending", json.loads(self.state.read_text())["cleanup"])

    def test_remaining_volume_keeps_charge_despite_complete_disposition(self):
        self.image_volumes = ["/data"]
        original = self.docker
        def retained_volume(args, deadline, folder):
            volumes = set(self.live_volumes)
            reply = original(args, deadline, folder)
            if args[0] == "rm":
                self.live_volumes.update(volumes)
            return reply
        with mock.patch.object(pair, "docker", side_effect=retained_volume):
            with self.assertRaises(RuntimeError):
                with pair.owned_pair(PLAN, str(self.state)):
                    pass
        record = next(iter(json.loads((self.authority / "ledger.json").read_text()).values()))
        self.assertFalse(record["released"])
        self.assertEqual("pending", json.loads(self.state.read_text())["cleanup"])

    def test_inventory_error_is_not_absence_authority(self):
        original = self.docker
        def unavailable(args, deadline, folder):
            if args[:2] == ["volume", "ls"] and not self.live:
                raise RuntimeError("Synthetic unavailable volume inventory")
            return original(args, deadline, folder)
        with mock.patch.object(pair, "docker", side_effect=unavailable):
            with self.assertRaises(RuntimeError):
                with pair.owned_pair(PLAN, str(self.state)):
                    pass
        record = next(iter(json.loads((self.authority / "ledger.json").read_text()).values()))
        self.assertFalse(record["released"])
        self.assertEqual("pending", json.loads(self.state.read_text())["cleanup"],
                         "failed final observation left a complete disposition")

    def test_substituted_live_id_never_reaches_remove(self):
        with self.assertRaises(ValueError):
            with pair.owned_pair(PLAN, str(self.state)):
                self.live["d" * 64]["id"] = "f" * 64
        self.assertFalse(any(args[0] == "rm" for args in self.calls))
        record = next(iter(json.loads((self.authority / "ledger.json").read_text()).values()))
        self.assertFalse(record["released"])

    def test_supplied_other_open_description_cannot_borrow_lease(self):
        original_record = self.api["record"]
        def mismatch(held, task):
            original_record(held, task)
            owner = held.pop()
            self.addCleanup(owner.close)
            impostor = open(self.lease_path / "pool-1", "r+")
            self.addCleanup(impostor.close)
            held.append(impostor)
        self.api["record"] = mismatch
        with self.assertRaises(BlockingIOError):
            with pair.owned_pair(PLAN, str(self.state)):
                pass
        self.assertFalse(any(args[0] == "create" for args in self.calls))

    def test_signal_cleanup_holds_lease_until_final_capacity_disposition(self):
        before = {number: signal.getsignal(number) for number in pair.STOP}
        with self.assertRaises(InterruptedError):
            with pair.owned_pair(PLAN, str(self.state)):
                os.kill(os.getpid(), signal.SIGTERM)
                self.fail("real stop signal was not delivered")
        record = next(iter(json.loads((self.authority / "ledger.json").read_text()).values()))
        self.assertTrue(record["released"])
        self.assertEqual(before, {number: signal.getsignal(number) for number in pair.STOP})
        with open(self.lease_path / "pool-1") as contender:
            fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_fixed_targets_refuse_unapproved_inspection_and_removal(self):
        transport = pair.PairTransport(self.folder)
        for method, target in ((transport.inspect_container, "--context=foreign"),
                               (transport.remove_container, "demo-pool-1-sql-worker")):
            with self.subTest(target=target):
                with mock.patch.object(pair, "docker", side_effect=lambda args, *rest: args[-1] if args[0] == "rm" else "{}"):
                    with self.assertRaises(ValueError):
                        method(target, time.monotonic() + 2)
        self.assertEqual([], self.calls)

    def test_capacity_rejects_invalid_running_or_unlimited_memory(self):
        for usage in ({"running": 1, "memory": 1}, {"running": True, "memory": 0}):
            with self.subTest(usage=usage):
                def observation(args, deadline, folder):
                    if args[0] == "info":
                        return str(64 * 1024 ** 3)
                    if args[0] == "container":
                        return json.dumps({"id": "f" * 64, "names": "synthetic-foreign"})
                    return json.dumps(usage)
                with mock.patch.object(pair, "docker", side_effect=observation), self.assertRaises(ValueError):
                    pair.PairTransport(self.folder).capacity(time.monotonic() + 2)

    def test_capacity_refuses_non_exact_container_id(self):
        def observation(args, deadline, folder):
            if args[0] == "info":
                return str(64 * 1024 ** 3)
            if args[0] == "container":
                return json.dumps({"id": "short", "names": "synthetic-foreign"})
            return json.dumps({"running": True, "memory": 4096})
        with mock.patch.object(pair, "docker", side_effect=observation), self.assertRaises(ValueError):
            pair.PairTransport(self.folder).capacity(time.monotonic() + 2)

    def test_inventory_refuses_ambiguous_rows(self):
        valid = {"id": "f" * 64, "names": "synthetic-foreign"}
        for rows in ([dict(valid, id="short")], [dict(valid, names=None)], [valid, valid],
                     [valid, dict(valid, names="another")]):
            with self.subTest(rows=rows):
                raw = "\n".join(json.dumps(row) for row in rows)
                with mock.patch.object(pair, "docker", return_value=raw), self.assertRaises(ValueError):
                    pair.PairTransport(self.folder).containers(time.monotonic() + 2)

    def test_volume_inventory_refuses_non_names_and_duplicates(self):
        for names in ([None], [""], ["a" * 64, "a" * 64]):
            with self.subTest(names=names):
                raw = "\n".join(json.dumps(name) for name in names)
                with mock.patch.object(pair, "docker", return_value=raw), self.assertRaises(ValueError):
                    pair.PairTransport(self.folder).absent_volumes({}, time.monotonic() + 2)

    def test_valid_rebound_journal_nonce_refuses_before_inventory(self):
        with self.assertRaises(ValueError):
            with pair.owned_pair(PLAN, str(self.state)):
                state = json.loads(self.state.read_text())
                state["nonce"] = "f" * 64
                for entry in state["entries"]:
                    entry["expected"]["nonce"] = state["nonce"]
                self.state.write_text(json.dumps(state))
                self.calls.clear()
        self.assertFalse(any(args[:2] == ["container", "ls"] for args in self.calls))
        self.assertFalse(any(args[0] == "rm" for args in self.calls))

    def test_existing_id_under_changed_name_is_not_absent(self):
        original = self.docker
        def renamed(args, deadline, folder):
            if args[0] == "rm":
                self.live[args[-1]]["name"] = "/synthetic-renamed-" + args[-1]
                return args[-1]
            return original(args, deadline, folder)
        with mock.patch.object(pair, "docker", side_effect=renamed):
            with self.assertRaises(RuntimeError):
                with pair.owned_pair(PLAN, str(self.state)):
                    pass
        record = next(iter(json.loads((self.authority / "ledger.json").read_text()).values()))
        self.assertFalse(record["released"])

    def test_changed_anonymous_volume_refuses_before_removal(self):
        self.image_volumes = ["/data"]
        with self.assertRaises(ValueError):
            with pair.owned_pair(PLAN, str(self.state)):
                self.live["d" * 64]["mounts"][0]["Name"] = "f" * 64
        self.assertFalse(any(args[0] == "rm" for args in self.calls))

    def test_capacity_counts_running_fixed_limits_and_ignores_stopped(self):
        def observation(args, deadline, folder):
            if args[0] == "info":
                return str(64 * 1024 ** 3)
            if args[0] == "container":
                return "\n".join(json.dumps({"id": digit * 64, "names": digit}) for digit in ("a", "b"))
            return json.dumps({"running": args[-1] == "a" * 64, "memory": 4096})
        with mock.patch.object(pair, "docker", side_effect=observation):
            self.assertEqual({"total": 64 * 1024 ** 3, "allocated": 4096},
                             pair.PairTransport(self.folder).capacity(time.monotonic() + 2))

    def test_unknown_create_id_must_equal_independent_inventory_id(self):
        with pair.owned_pair(PLAN, str(self.state)):
            state = json.loads(self.state.read_text())
            entry = dict(state["entries"][0], id=None)
            config = entry["expected"]
            live = dict(self.live["d" * 64], id="f" * 64)
            transport = pair.PairTransport(self.folder)
            with mock.patch.object(transport, "inspect_container", return_value=live), self.assertRaises(ValueError):
                transport.observed_entry(config, entry, "d" * 64, time.monotonic() + 2)

    def test_observation_refuses_rebinding_recorded_volume(self):
        self.image_volumes = ["/data"]
        with pair.owned_pair(PLAN, str(self.state)):
            state = json.loads(self.state.read_text())
            live = json.loads(json.dumps(self.live["d" * 64]))
        live["mounts"][0]["Name"] = "f" * 64
        entry = state["entries"][0]
        transport = pair.PairTransport(self.folder)
        with mock.patch.object(transport, "inspect_container", return_value=live), self.assertRaises(ValueError):
            transport.observed_entry(entry["expected"], entry, "d" * 64, time.monotonic() + 2)

    def test_repeated_cleanup_signal_is_deferred_through_final_disposition(self):
        original = self.docker
        def signaled(args, deadline, folder):
            if args[0] == "rm":
                self.assertTrue(set(pair.STOP).issubset(signal.pthread_sigmask(signal.SIG_BLOCK, [])),
                                "cleanup stops are not blocked")
                os.kill(os.getpid(), signal.SIGTERM)
                self.assertIn(signal.SIGTERM, signal.sigpending())
            return original(args, deadline, folder)
        with mock.patch.object(pair, "docker", side_effect=signaled):
            with self.assertRaises(InterruptedError):
                with pair.owned_pair(PLAN, str(self.state)):
                    pass
        record = next(iter(json.loads((self.authority / "ledger.json").read_text()).values()))
        self.assertTrue(record["released"])

    def test_existing_lifecycle_fixture_isolates_capacity_and_reports_live_inventory(self):
        module = runpy.run_path(str(Path(__file__).with_name("run_sql_pair_lifecycle.py")))
        case = module["LifecycleTests"]("test_lifecycle_keeps_lease_through_fixed_validation_and_cleanup")
        case.setUp()
        self.addCleanup(case.doCleanups)
        driver = module["pair"]
        deadline = time.monotonic() + 2
        with driver.leased(PLAN, deadline) as held:
            driver.capacity["reserve_pair"](dict(PLAN, nonce="c" * 64), case.state, deadline,
                                             driver.PairTransport(case.folder), lease=held)
            self.assertTrue((case.folder / "capacity/ledger.json").is_file(),
                            "existing lifecycle fixture did not isolate its capacity ledger")
            case.live["d" * 64] = {"name": "/demo-pool-1-sql-worker"}
            rows = case.fake(["container", "ls"], deadline, case.folder)
            self.assertEqual({"id": "d" * 64, "names": "demo-pool-1-sql-worker"}, json.loads(rows),
                             "existing lifecycle fixture omitted its live container")
            self.assertEqual("", case.fake(["volume", "ls"], deadline, case.folder))


class CompositionTests(unittest.TestCase):
    def test_wrapper_term_cleans_operator_pair_before_actual_lease_release(self):
        with tempfile.TemporaryDirectory() as raw:
            folder = Path(raw).resolve()
            process = subprocess.Popen([sys.executable, "-I", "-B", "-c", WRAPPER,
                                        str(KIT / "scripts/heavy_lane.py"), CHILD,
                                        str(Path(__file__).with_name("run_sql_pair_lifecycle.py")), str(folder)],
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
            try:
                end = time.monotonic() + 5
                while not (folder / "ready").exists() and process.poll() is None and time.monotonic() < end:
                    time.sleep(0.01)
                self.assertTrue((folder / "ready").exists(), "synthetic operator did not reach held-pair state")
                lease = Path((folder / "ready").read_text()) / "pool-1"
                with open(lease) as contender:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    process.send_signal(signal.SIGTERM)
                    process.communicate(timeout=4)
                    fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.assertTrue((folder / "done").exists(), "wrapper terminated operator without owned cleanup")
            finally:
                if process.poll() is None:
                    process.send_signal(signal.SIGTERM)
                    try:
                        process.communicate(timeout=4)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.communicate(timeout=2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
