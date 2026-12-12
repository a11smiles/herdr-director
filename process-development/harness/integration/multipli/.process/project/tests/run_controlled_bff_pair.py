"""The controlled worker matrix routes its fixed-host collection and paired HTTP case."""
import json
import contextlib
import io
import os
from pathlib import Path
import re
import runpy
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, call, patch
# G5: L1 -> ../controlled_bff_pair.py:L215-L241 L25-L47,L289-L334 ../../../.claude/scripts/tests/run_controlled_bff_pair.py:L5-L6
KIT = Path(__file__).resolve().parents[2]
ROOT = KIT.parent
ROW = "dotnet-test-payments-controlled-worker"
LEASE = "Api.Payments.Tests.WorkerHostLease.HoldFixedHostsForBffIntegration"
PAIR = ["bash", ".process/project/controlled-bff-pair.sh"]


class PartitionTests(unittest.TestCase):
    def setUp(self):
        self.project = json.loads((KIT / "project.json").read_text())
        self.split = runpy.run_path(str(KIT / "scripts/suite-split.py"))

    def test_all_fixed_host_classes_belong_to_the_same_partition(self):
        parser = runpy.run_path(str(KIT / "project/fixture_rows.py"))
        types = {}
        for path in (ROOT / "api/test/Api.Payments.Tests/ControlledWorkers").glob("*.cs"):
            parser["parse"](str(path), path.read_text(), types, set())
        fixed = {"Api.Payments.Tests." + k.name for k in types.values() if "Controlled worker" in k.collections}
        self.assertIn("Api.Payments.Tests.WorkerFinancialTests", fixed)
        self.assertIn("Api.Payments.Tests.WorkerCatalogWireTests", fixed)
        self.assertFalse(fixed.intersection(self.project["codex"]["splitRows"][ROW]["classes"]))

    def test_only_the_paired_step_runs_the_existing_bff_lease_test(self):
        _, workers = self.split["parts"](self.project, ROW, 2, ".row-manifests/check", str(ROOT))
        self.assertEqual(["pair"], [step["label"] for worker in workers for step in worker if step["argv"] == PAIR])
        ordinary = [step["argv"] for worker in workers for step in worker if step["argv"] != PAIR]
        self.assertTrue(all("FullyQualifiedName!=" + LEASE in args[args.index("--filter") + 1] for args in ordinary))
        self.assertEqual(PAIR, self.split["whole"](self.project, ROW, ".row-manifests/check", str(ROOT))[0])


class PairLifecycleTests(unittest.TestCase):
    def run_pair(self, client_code):
        pair = runpy.run_path(str(KIT / "project/controlled_bff_pair.py"))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ready, stop = root / "ready", root / "stop"
            script = ("from pathlib import Path; import time\nPath('ready').touch()\n"
                      "while not Path('stop').exists(): time.sleep(.01)\n")
            def start(code):
                return subprocess.Popen([sys.executable, "-I", "-c", code], cwd=folder)
            return pair["paired_processes"](lambda: start(script), lambda: start(client_code), ready.exists,
                                            stop.touch, time.monotonic() + 5)

    def test_the_real_companion_runs_after_the_host_and_ends_its_lease(self):
        result = self.run_pair("from pathlib import Path; assert Path('ready').exists(); Path('stop').touch()")
        self.assertEqual((0, 0), result)

    def test_a_failed_companion_closes_the_host_and_retains_both_exit_codes(self):
        self.assertEqual((0, 4), self.run_pair("raise SystemExit(4)"))

    def test_a_host_that_never_publishes_a_receipt_cannot_start_the_companion(self):
        pair = runpy.run_path(str(KIT / "project/controlled_bff_pair.py"))
        def host():
            return subprocess.Popen([sys.executable, "-I", "-c", "raise SystemExit(3)"])
        result = pair["paired_processes"](host, lambda: self.fail("companion started"), lambda: False,
                                          lambda: None, time.monotonic() + 5)
        self.assertEqual((3, None), result)


class PairAdmissionTests(unittest.TestCase):
    def test_the_native_grant_returns_the_records_actual_whole_or_split_mode(self):
        pair = runpy.run_path(str(KIT / "project/controlled_bff_pair.py"))
        hook = runpy.run_path(str(KIT / "project/heavy_lane.py"))
        output = tempfile.TemporaryDirectory()
        self.addCleanup(output.cleanup)
        for label in (ROW, ROW + "-pair"):
            with self.subTest(label=label):
                record = str(Path(output.name) / "timing.jsonl")
                chain = [str(KIT / "project/test-environment"), "train", "--task", label,
                         str(KIT / "scripts/row-runner"), "on-fixture", "--",
                         str(KIT / "scripts/row-timing"), "run", "--record", record,
                         "--output", str(Path(output.name) / "row.log"), "--row", label, "--",
                         str(ROOT / ".claude/scripts/heavy-lane.sh"), *PAIR]
                streams = {"issued_command": lambda: chain, "heavy_lane": Mock(hook=hook.__getitem__)}
                self.assertEqual((label == ROW, Path(record)), pair["grant"](streams))
                plain = hook["without_fixture_step"](chain, str(ROOT))
                for candidate in (plain, chain[:-1] + ["synthetic-child"],
                                  ["synthetic-row" if item == label else item for item in chain]):
                    with self.subTest(candidate=candidate), self.assertRaisesRegex(ValueError, "native SQL pair admission"):
                        pair["grant"]({**streams, "issued_command": Mock(return_value=candidate)})

    def test_the_direct_entry_refuses_without_the_native_pair_admission(self):
        entry = KIT / "project/controlled-bff-pair.sh"
        done = subprocess.run(["bash", str(entry)], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(1, done.returncode)
        self.assertIn("controlled-bff-pair: failed", done.stderr)

    def test_the_project_pins_the_only_supported_driver_to_its_checkout(self):
        hook = runpy.run_path(str(KIT / "project/heavy_lane.py"))
        self.assertEqual(["bash", str(ROOT / PAIR[1])], hook["pinned"](PAIR))
        for caller, admitted in (({"CODEX_THREAD_ID": "test"}, True), ({"CI": "true"}, True),
                                 ({"CLAUDE_CODE_SESSION_ID": "test"}, False)):
            with self.subTest(caller=caller), patch.dict(os.environ, caller, clear=True):
                self.assertEqual(admitted, hook["heavy"](PAIR))
        other = PAIR + ["unexpected"]
        self.assertFalse(hook["heavy"](other))


class PairReceiptTests(unittest.TestCase):
    def setUp(self):
        self.pair = runpy.run_path(str(KIT / "project/controlled_bff_pair.py"))

    def test_the_stop_request_waits_for_a_complete_receipt_then_remains_idempotent(self):
        with tempfile.TemporaryDirectory() as folder:
            ready = Path(folder) / "ready"
            stop = ready.parent / ("bff-stop-" + "a" * 32 + ".signal")
            self.pair["stop_lease"](ready)
            self.assertFalse(stop.exists())
            ready.write_text("{")
            ready.chmod(0o600)
            self.pair["stop_lease"](ready)
            self.assertFalse(stop.exists())
            ready.write_text(json.dumps({"stopFile": str(stop)}))
            self.pair["stop_lease"](ready)
            self.assertEqual(0o600, stop.stat().st_mode & 0o777)
            stop.write_text("accepted")
            self.pair["stop_lease"](ready)
            self.assertEqual("accepted", stop.read_text())
            ready.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "private fixture input"):
                self.pair["stop_path"](ready)
            ready.chmod(0o600)
            with patch.object(os, "getuid", return_value=os.getuid() + 1), self.assertRaisesRegex(ValueError, "private fixture input"):
                self.pair["stop_path"](ready)
            ready.write_text(json.dumps({"stopFile": str(ready.parent / "other" / stop.name)}))
            with self.assertRaisesRegex(ValueError, "invalid stop receipt"):
                self.pair["stop_path"](ready)

    def test_the_round_paths_are_resolved_from_the_owned_worker_configuration(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            root = Path(folder).resolve()
            run = root / "round"
            workers_parent = root / "workers"
            workers = workers_parent / ("matrix-" + "b" * 32)
            logs = workers / "logs"
            logs.mkdir(parents=True)
            (run / "clone").mkdir(parents=True)
            (run / "fixture").mkdir()
            state = run / "fixture/round.json"
            state.write_text(json.dumps({"worker_output": str(workers)}))
            state.chmod(0o600)
            fixture_paths = self.pair["fixture_paths"]
            stack.enter_context(patch.dict(fixture_paths.__globals__, WORKER_OUTPUT_ROOT=workers_parent))
            stack.enter_context(patch.object(Path, "cwd", return_value=run / "clone"))
            stack.enter_context(patch.dict(os.environ, {"ROUND": str(run), "MULTIPLI_CONTROLLED_WORKER_CONFIG": str(workers / "config.private.json")}))
            self.assertEqual((logs, workers / "bootstrap/bootstrap.private.json"),
                             fixture_paths({"matrixFixture": {"runDirectoryVariable": "ROUND"}}))
            config = {"matrixFixture": {"runDirectoryVariable": "ROUND"}}
            with patch.dict(fixture_paths.__globals__, WORKER_OUTPUT_ROOT=root / "other"), \
                    self.assertRaisesRegex(ValueError, "private round worker output"):
                fixture_paths(config)
            for item, diagnostic in ((workers, "private round worker output"), (logs, "private worker output")):
                with self.subTest(item=item.name):
                    storage = item.with_name(item.name + "-storage")
                    item.rename(storage)
                    item.symlink_to(storage, target_is_directory=True)
                    try:
                        with self.assertRaisesRegex(ValueError, diagnostic):
                            fixture_paths(config)
                    finally:
                        item.unlink()
                        storage.rename(item)

    def test_both_manifest_modes_use_the_configured_worker_count_and_record_folder(self):
        options = self.pair["manifest_options"]
        with tempfile.TemporaryDirectory() as folder:
            checkout = Path(folder).resolve()
            split = {"artifact_folder": lambda record: ".row-manifests/synthetic",
                     "runner": lambda: {"heavy_cap": lambda matrix, environ: 2},
                     "parts": lambda *args: (None, [[], []])}
            with patch.dict(options.__globals__, ROOT=checkout), patch.object(runpy, "run_path", return_value=split):
                for whole, suffix in ((True, "whole"), (False, "w2")):
                    with self.subTest(whole=whole):
                        self.assertEqual(["--logger", "trx", "--results-directory",
                                          str(checkout / ".row-manifests/synthetic" / (ROW + "." + suffix))],
                                         options({}, checkout / "timing.jsonl", whole))


class OwnedChildTests(unittest.TestCase):
    def setUp(self):
        self.pair = runpy.run_path(str(KIT / "project/controlled_bff_pair.py"))

    def test_only_a_live_child_is_terminated_and_reaped(self):
        stop = self.pair["stop_child"]
        stop(None)
        done = Mock()
        done.poll.return_value = 0
        stop(done)
        self.assertEqual([call.poll()], done.mock_calls)
        child = Mock()
        child.poll.return_value = None
        stop(child)
        self.assertEqual([call.poll(), call.terminate(), call.wait(timeout=8)], child.mock_calls)

    def test_a_child_that_exceeds_its_grace_is_killed_and_reaped(self):
        child = Mock()
        child.poll.return_value = None
        child.wait.side_effect = [subprocess.TimeoutExpired("synthetic", 8), 0]
        self.pair["stop_child"](child)
        self.assertEqual([call.poll(), call.terminate(), call.wait(timeout=8), call.kill(), call.wait()], child.mock_calls)

    def test_completed_checks_running_work_and_returns_its_exit(self):
        child, checkpoint = Mock(returncode=3), Mock()
        child.poll.side_effect = [None, 3, 3]
        launch = Mock(return_value=child)
        with patch.object(time, "sleep") as sleep:
            self.assertEqual(3, self.pair["completed"](launch, ["task"], checkpoint))
        launch.assert_called_once_with(["task"])
        checkpoint.assert_called_once_with()
        sleep.assert_called_once_with(.1)

    def test_an_interrupted_workload_is_stopped_before_propagating_the_signal(self):
        child = Mock()
        child.poll.return_value = None
        with self.assertRaises(InterruptedError):
            self.pair["completed"](lambda _: child, [], Mock(side_effect=InterruptedError()))
        child.terminate.assert_called_once_with()
        child.wait.assert_called_once_with(timeout=8)


class PairClockTests(unittest.TestCase):
    def setUp(self):
        self.pair = runpy.run_path(str(KIT / "project/controlled_bff_pair.py"))

    def test_the_registered_cancellation_signals_interrupt_the_next_checkpoint(self):
        sig = self.pair["signal"]
        with patch.object(sig, "signal") as install:
            for number in (sig.SIGINT, sig.SIGTERM, sig.SIGHUP):
                with self.subTest(signal=number):
                    install.reset_mock()
                    checkpoint = self.pair["cancellation_check"]()
                    checkpoint()
                    callbacks = dict(c.args for c in install.call_args_list)
                    self.assertEqual({sig.SIGINT, sig.SIGTERM, sig.SIGHUP}, set(callbacks))
                    callbacks[number](number, None)
                    with self.assertRaises(InterruptedError):
                        checkpoint()

    def test_the_run_time_budget_includes_the_exact_boundary(self):
        with patch.object(self.pair["signal"], "signal"), patch.object(time, "monotonic", side_effect=[100, 1900, 1901]):
            checkpoint = self.pair["cancellation_check"]()
            checkpoint()
            with self.assertRaises(TimeoutError):
                checkpoint()
# G5: L265 -> L266
    def test_the_lease_deadline_stops_the_running_host_and_records_its_exit(self):
        host, ready, client, stop, on_exit = Mock(returncode=7), Mock(), Mock(), Mock(), Mock()
        # It is live until the stop is requested; poll sees termination during final cleanup.
        host.poll.side_effect = [None, None, 7]
        with patch.object(time, "monotonic", return_value=50), self.assertRaisesRegex(TimeoutError, "lease window"):
            self.pair["paired_processes"](lambda: host, client, ready, stop, 50, on_exit=on_exit)
        ready.assert_not_called()
        client.assert_not_called()
        stop.assert_called_once_with()
        host.wait.assert_called_once_with(timeout=10)
        on_exit.assert_called_once_with(7, None)

    def test_a_finished_companion_requests_a_host_stop_only_on_failure(self):
        for status in (0, 4):
            with self.subTest(status=status):
                host, client, stop = Mock(returncode=0), Mock(returncode=status), Mock()
                polls = iter([None])
                host.poll.side_effect = lambda: next(polls, 0)
                client.poll.return_value = status
                with patch.object(time, "sleep"), patch.object(time, "monotonic", return_value=0):
                    actual = self.pair["paired_processes"](lambda: host, lambda: client, lambda: True, stop, 10)
                self.assertEqual((0, status), actual)
                self.assertEqual(int(status != 0), stop.call_count)
                host.wait.assert_called_once_with(timeout=30)


class HttpResultTests(unittest.TestCase):
    def test_existing_host_receipt_prevents_new_http_work(self):
        pair = runpy.run_path(str(KIT / "project/controlled_bff_pair.py"))
        launch = Mock()
        with tempfile.TemporaryDirectory() as folder:
            receipt = Path(folder) / "ready"
            receipt.touch()
            with self.assertRaisesRegex(ValueError, "fresh worker receipt"):
                pair["exercise_http"](launch, lambda: None, [], receipt, Path(folder) / "unused", {})
        launch.assert_not_called()

    def test_http_phase_requires_successful_children_positive_assertions_and_released_ports(self):
        pair = runpy.run_path(str(KIT / "project/controlled_bff_pair.py"))
        exercise = pair["exercise_http"]
        good = {"assertions": 1, "webPortsFree": True, "exitCode": 0}
        cases = [(0, 0, good, 0), (3, 0, good, 1), (0, 4, good, 1),
                 (0, 0, dict(good, assertions=0), 1), (0, 0, dict(good, assertions=True), 1),
                 (0, 0, dict(good, webPortsFree=False), 1), (0, 0, dict(good, exitCode=7), 1)]
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder).resolve()
            bootstrap = work / "bootstrap.json"
            bootstrap.write_text(json.dumps(dict.fromkeys(
                ("SyntheticPhone", "ProviderUserId", "StudiesSubject", "PaymentsSubject"), "synthetic")))
            bootstrap.chmod(0o600)
            for host, client, receipt, expected in cases:
                with self.subTest(host=host, client=client, receipt=receipt):
                    def finished(start_host, start_client, ready, stop, deadline, checkpoint, on_exit):
                        host_receipt = work / "ready"
                        self.assertFalse(ready())
                        host_receipt.write_text(json.dumps({"stopFile": str(work / ("bff-stop-" + "a" * 32 + ".signal"))}))
                        host_receipt.chmod(0o600)
                        self.assertTrue(ready())
                        host_receipt.unlink()
                        config = json.loads(next(work.glob("paired-*/client.json")).read_text())
                        report = Path(config["outputDirectory"]) / "bff-synthetic"
                        report.mkdir()
                        (report / "completion.json").write_text(json.dumps(receipt))
                        on_exit(host, client)

                    status = {}
                    with patch.dict(exercise.__globals__, paired_processes=finished):
                        result = exercise(None, lambda: None, [], work / "ready", bootstrap, status)
                    public_evidence = {} if receipt["assertions"] is True else receipt
                    self.assertEqual((expected, public_evidence), (result, status["http"]))


class PairDriverTests(unittest.TestCase):
    def setUp(self):
        pair = runpy.run_path(str(KIT / "project/controlled_bff_pair.py"))
        self.main = pair["main"]
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.round = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        checkout = self.round / "clone"
        output = checkout / "web/.next"
        output.mkdir(parents=True)
        (output / "BUILD_ID").write_text("synthetic-build\n")
        fixture = self.round / "fixture"
        fixture.mkdir()
        self.build = fixture / "web-build.json"
        self.build_id = pair["WEB"]["build_id"](checkout)
        self.build.write_text(json.dumps({"buildId": self.build_id, "exit": 0}))
        self.build.chmod(0o600)
        self.record = self.round / "timing.jsonl"
        self.control = runpy.run_path(str(KIT / "project/pair_control.py"))
        with self.control["control"](self.record, create=True) as state:
            self.control["transition"](state, b"Q")
        self.control["register"](self.record)
        self.grant = Mock(return_value=(False, self.record))
        self.ordinary = Mock(return_value=0)
        self.http = Mock(return_value=0)
        self.finish = Mock()
        stack.enter_context(patch.dict(self.main.__globals__, grant=self.grant,
            fixture_paths=lambda m: (fixture, fixture / "bootstrap.json"),
            manifest_options=lambda *args: ["--logger", "trx"], cancellation_check=lambda: lambda: None,
            completed=self.ordinary, exercise_http=self.http, finish_round=self.finish))
        stack.enter_context(patch.object(runpy, "run_path", side_effect=lambda path:
            self.control if Path(path).name == "pair_control.py" else {"PROJECT": {}, "heavy_lane": Mock()}))
        stack.enter_context(patch.object(Path, "cwd", return_value=checkout))
        self.group = stack.enter_context(patch.object(os, "getpgrp", return_value=os.getpid()))
        stack.enter_context(patch.object(sys, "argv", ["controlled-bff-pair"]))

    def test_whole_and_split_phases_run_only_the_required_tests_and_preserve_failure(self):
        def http_phase(launch, checkpoint, *unused):
            checkpoint()
            return self.http.return_value
        self.http.side_effect = http_phase
        for whole, ordinary_exit, http_exit, expected in ((False, 0, 0, 0), (True, 0, 4, 4), (True, 3, 0, 1)):
            with self.subTest(whole=whole, ordinary=ordinary_exit, http=http_exit):
                self.ordinary.reset_mock()
                self.http.reset_mock()
                self.finish.reset_mock()
                self.grant.return_value = whole, self.record
                self.ordinary.return_value, self.http.return_value = ordinary_exit, http_exit
                self.assertEqual(expected, self.main())
                self.assertEqual(whole, self.ordinary.called)
                if whole:
                    self.assertIn("FullyQualifiedName!=" + LEASE, self.ordinary.call_args.args[1])
                self.assertEqual(ordinary_exit == 0, self.http.called)
                if self.http.called:
                    self.assertIn("FullyQualifiedName=" + LEASE, self.http.call_args.args[2])
                self.finish.assert_called_once()
        self.grant.return_value = False, self.record
        with self.control["control"](self.record) as state:
            self.control["transition"](state, b"C")
        with self.assertRaisesRegex(InterruptedError, "native coordinator"):
            self.main()

    def test_invalid_build_and_stale_ready_receipts_block_the_workload(self):
        for value in ({"buildId": "different", "exit": 0}, {"buildId": self.build_id, "exit": 1}):
            with self.subTest(receipt=value):
                self.build.write_text(json.dumps(value))
                with self.assertRaisesRegex(ValueError, "completed web build"):
                    self.main()
        (self.round / "fixture/bff-host-ready.private.json").touch()
        with self.assertRaisesRegex(ValueError, "fresh worker receipt"):
            self.main()
        self.http.assert_not_called()
        self.ordinary.assert_not_called()

    def test_the_driver_requires_its_native_group_and_takes_no_arguments(self):
        self.group.return_value = os.getpid() + 1
        with self.assertRaisesRegex(ValueError, "process group"):
            self.main()
        self.grant.reset_mock()
        with patch.object(sys, "argv", ["controlled-bff-pair", "unexpected"]), self.assertRaisesRegex(ValueError, "no arguments"):
            self.main()
        self.grant.assert_not_called()
        self.http.assert_not_called()


class WebIsolationTests(unittest.TestCase):
    def test_the_workload_receives_a_fixture_export_even_if_it_names_the_prebuild_selector(self):
        round_module = runpy.run_path(str(KIT / "project/test_environment.py"))
        run = round_module["provide_and_run"]
        selector = "PROCESS_PAIRED_WEB_PREBUILD"
        def provide(script, pool, found, directory, child, owed, checkpoint):
            child[selector] = "fixture-owned"
            return [selector]
        with patch.dict(run.__globals__, round_fixture=provide, run_command=lambda command, child, held: dict(child)):
            result = run("train", ["test"], None, None, [], None, {}, [], [], lambda: None)
        self.assertEqual("fixture-owned", result.get(selector))

    def test_the_build_id_is_read_from_the_finished_web_build(self):
        guard = runpy.run_path(str(KIT / "project/paired_web.py"))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            build = root / "web/.next/BUILD_ID"
            build.parent.mkdir(parents=True)
            build.write_text("synthetic-build\n")
            self.assertEqual("synthetic-build", guard["build_id"](root)["id"])

    def test_the_available_http_phase_forms_a_native_command_without_starting_it(self):
        guard = runpy.run_path(str(KIT / "project/paired_web.py"))
        with tempfile.TemporaryDirectory() as folder, patch.object(sys, "platform", "darwin"), \
                patch.object(Path, "is_file", return_value=True), patch.object(guard["shutil"], "which", return_value="/bin/echo"):
            root = Path(folder).resolve()
            result = guard["confined"](root, root, ["node", "synthetic.mjs"], receipt=root / "ready",
                                       tokens=root / "tokens", stop=root / "stop")
            self.assertEqual(["/usr/bin/sandbox-exec", "-p"], result[:2])
            self.assertEqual([str(Path("/bin/echo").resolve()), "synthetic.mjs"], result[3:])

    def test_web_children_receive_only_the_round_scratch_and_fixed_host_tools(self):
        guard = runpy.run_path(str(KIT / "project/paired_web.py"))
        with tempfile.TemporaryDirectory() as scratch:
            self.assertEqual({
                "HOME": scratch, "TMPDIR": scratch, "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin",
                "NEXT_TELEMETRY_DISABLED": "1", "CI": "1", "LC_ALL": "C"
            }, guard["environment"](Path(scratch)))

    def test_only_the_generated_pair_requires_a_prebuild_in_its_own_round(self):
        guard = runpy.run_path(str(KIT / "project/paired_web.py"))
        output = tempfile.TemporaryDirectory()
        self.addCleanup(output.cleanup)
        command = [str(KIT / "scripts/row-runner"), "on-fixture", "--", str(KIT / "scripts/row-timing"),
                   "run", "--record", str(Path(output.name) / "test.jsonl"), "--output", str(Path(output.name) / "result.log"),
                   "--row", ROW + "-pair", "--", str(ROOT / ".claude/scripts/heavy-lane.sh")] + PAIR
        self.assertTrue(guard["selected"](command))
        self.assertFalse(guard["selected"](command[:-2] + ["dotnet", "test"]))
        self.assertFalse(guard["selected"](command[:-2] + ["unused"] + command[-2:]))
        self.assertFalse(guard["selected"]([word if word != ROW + "-pair" else "synthetic-row" for word in command]))
        run = runpy.run_path(str(KIT / "project/test_environment.py"))["provide_and_run"]
        selector = guard["SELECTOR"]
        for mode, words, expected in (("train", command, "1"), ("daily-merge", command, None),
                                      ("train", command[:-2] + ["dotnet", "test"], None)):
            observed = []

            def provision(script, pool, found, directory, child, owed, checkpoint):
                observed.append(child.get(selector))
                return []

            with self.subTest(mode=mode, words=words[-2:]), contextlib.redirect_stdout(io.StringIO()), \
                    patch.dict(run.__globals__, round_fixture=provision,
                               run_command=lambda command, child, held: dict(child)):
                child = run(mode, words, "adapter", "pool", [], output.name, {selector: "caller"}, [], [], lambda: None)
                self.assertEqual([expected], observed)
                self.assertNotIn(selector, child)


class BuildEvidenceTests(unittest.TestCase):
    def test_the_paired_web_receipt_binds_the_actual_production_output_bytes(self):
        guard = runpy.run_path(str(KIT / "project/paired_web.py"))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            build = root / "web/.next"
            build.mkdir(parents=True)
            (build / "BUILD_ID").write_text("identical-build-id")
            pages = build / "server/pages"
            pages.mkdir(parents=True)
            asset = pages / "page.js"
            asset.write_text("page one")
            first = guard["build_id"](root)
            marker = build / "BUILD_ID"
            storage = build / "stored-id"
            marker.rename(storage)
            marker.symlink_to(storage)
            try:
                with self.assertRaisesRegex(ValueError, "paired web build is unavailable"):
                    guard["build_id"](root)
            finally:
                marker.unlink()
                storage.rename(marker)
            asset.write_text("page two")
            self.assertNotEqual(first, guard["build_id"](root))


class PrivateOutputTests(unittest.TestCase):
    def test_the_native_child_output_is_captured_in_a_private_round_file(self):
        pair = runpy.run_path(str(KIT / "project/controlled_bff_pair.py"))
        with tempfile.TemporaryDirectory() as folder:
            child = pair["private_child"]([sys.executable, "-c", "print('synthetic diagnostic')"], {}, folder)
            self.assertEqual(0, child.wait())
            files = list(Path(folder).glob("child-*.log"))
            self.assertEqual(1, len(files))
            self.assertEqual((0o600, "synthetic diagnostic\n"), (files[0].stat().st_mode & 0o777, files[0].read_text()))

    def test_only_bounded_typed_completion_fields_can_leave_the_round(self):
        pair = runpy.run_path(str(KIT / "project/controlled_bff_pair.py"))
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "bff-synthetic"
            output.mkdir()
            path = output / "completion.json"
            ordinary = {"assertions": 37, "webPortsFree": True, "exitCode": 0}
            path.write_text(json.dumps(ordinary))
            with patch.object(os, "getuid", return_value=os.getuid() + 1):
                self.assertEqual({}, pair["client_evidence"](Path(folder).resolve()))
            reported = Mock(st_mode=path.stat().st_mode, st_uid=os.getuid(), st_size=4097)
            with patch.object(os, "fstat", return_value=reported):
                self.assertEqual({}, pair["client_evidence"](Path(folder).resolve()))
            for raw in (b"{", b"\xff"):
                with self.subTest(raw=raw):
                    path.write_bytes(raw)
                    self.assertEqual({}, pair["client_evidence"](Path(folder).resolve()))
            for changed in ({"assertions": 2**40}, {"assertions":"synthetic"}, {"webPortsFree":1}, {"exitCode":True}):
                with self.subTest(changed=changed):
                    path.write_text(json.dumps(dict(ordinary, **changed)))
                    self.assertEqual({}, pair["client_evidence"](Path(folder).resolve()))


class OuterCancellationTests(unittest.TestCase):
    def cancelled_round(self, status, expected):
        module = str(KIT / "project/pair_control.py")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            record = str(root / "timing.jsonl")
            owner = ("from pathlib import Path; import runpy,sys,time\n"
                     "m=runpy.run_path(sys.argv[1]); r=sys.argv[2]; m['register'](r); Path('ready').touch()\n"
                     "end=time.monotonic()+2\n"
                     "while time.monotonic()<end and not m['cancelled'](r): time.sleep(.01)\n"
                     "if m['cancelled'](r): time.sleep(.15); Path('clean').touch()\n"
                     "raise SystemExit(%d)\n" % status)
            supervisor = ("import runpy,sys; raise SystemExit(runpy.run_path(sys.argv[1])"
                          "['supervise']([sys.executable,'-I','-c',sys.argv[3],sys.argv[1],sys.argv[2]],sys.argv[2]))")
            child = subprocess.Popen([sys.executable, "-I", "-c", supervisor, module, record, owner], cwd=root)
            try:
                until = time.monotonic() + 5
                while not (root / "ready").exists() and child.poll() is None and time.monotonic() < until:
                    time.sleep(.01)
                self.assertTrue((root / "ready").exists())
                child.terminate()
                self.assertEqual((expected, True), (child.wait(timeout=5), (root / "clean").exists()))
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait()

    def test_the_outer_entry_waits_for_the_registered_round_to_clean_up_after_term(self):
        self.cancelled_round(0, 143)

    def test_a_native_cleanup_failure_remains_visible_after_cancellation(self):
        self.cancelled_round(32, 32)


class CompanionSandboxTests(unittest.TestCase):
    def test_unsupported_hosts_refuse_the_companion_even_when_the_sandbox_tool_exists(self):
        guard = runpy.run_path(str(KIT / "project/paired_web.py"))
        with tempfile.TemporaryDirectory() as folder, patch.object(sys, "platform", "unsupported"), \
                patch.object(Path, "is_file", return_value=True):
            root = Path(folder)
            with self.assertRaisesRegex(RuntimeError, "isolation is unavailable"):
                guard["confined"](root, root, ["node"], receipt=root / "ready", tokens=root / "tokens", stop=root / "stop")

    @unittest.skipUnless(sys.platform == "darwin", "the native HTTP sandbox runs on Darwin")
    def test_next_can_stat_its_fixture_checkout_boundary(self):
        guard = runpy.run_path(str(KIT / "project/paired_web.py"))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            repo, scratch = root / "clone", root / "scratch"
            (repo / ".git").mkdir(parents=True)
            scratch.mkdir()
            command = ["node", "-e", "if (!require('node:fs').statSync('.git').isDirectory()) process.exit(1)"]
            args = guard["confined"](repo, scratch, command, receipt=scratch / "receipt",
                                     tokens=scratch / "tokens", stop=scratch / "stop")
            child = subprocess.run(args, cwd=repo, env=guard["environment"](scratch), capture_output=True)
            self.assertEqual(0, child.returncode, child.stderr.decode(errors="replace"))

    def test_the_tls_tool_can_read_its_public_openssl_configuration(self):
        guard = runpy.run_path(str(KIT / "project/paired_web.py"))
        with tempfile.TemporaryDirectory() as folder, patch.object(sys, "platform", "darwin"), \
                patch.object(Path, "is_file", return_value=True), patch.object(guard["shutil"], "which", return_value="/bin/echo"):
            root = Path(folder).resolve()
            profile = guard["confined"](root, root, ["node"], receipt=root / "ready",
                                        tokens=root / "tokens", stop=root / "stop")[2]
        public_patterns = re.findall(r'\(allow file-read\* \(regex #"([^"]+)"\)\)', profile)
        for prefix in ("/opt/homebrew", "/usr/local"):
            for package in ("openssl", "openssl@3", "openssl@4"):
                config = f"{prefix}/etc/{package}/openssl.cnf"
                with self.subTest(config=config):
                    self.assertTrue(f'(literal "{config}")' in profile or
                                    any(re.fullmatch(pattern, config) for pattern in public_patterns),
                                    f"missing public TLS configuration {config}")

    def test_the_native_profile_reads_only_the_selected_synthetic_receipt(self):
        guard = runpy.run_path(str(KIT / "project/paired_web.py"))
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            scratch = base / "scratch"
            scratch.mkdir()
            ready, other = base / "ready", base / "other"
            ready.write_text("ready")
            other.write_text("other")
            code = ("const fs=require('node:fs');"
                    "const ok=fs.readFileSync(process.argv[1],'utf8');"
                    "try { fs.readFileSync(process.argv[2]); process.exit(3) }"
                    "catch (e) { if (e.code !== 'EPERM' || ok !== 'ready') process.exit(4) }")
            args = [ROOT, scratch, ["node", "-e", code, str(ready), str(other)]]
            files = {"receipt": ready, "tokens": base / "tokens", "stop": base / "stop"}
            if sys.platform != "darwin":
                with self.assertRaisesRegex(RuntimeError, "isolation is unavailable"):
                    guard["confined"](*args, **files)
                return
            cmd = guard["confined"](*args, **files)
            result = subprocess.run(cmd, cwd=ROOT, env=guard["environment"](scratch), capture_output=True)
            self.assertEqual(0, result.returncode, result.stderr.decode(errors="replace"))


class CoordinatorStateTests(unittest.TestCase):
    def setUp(self):
        self.control = runpy.run_path(str(KIT / "project/pair_control.py"))
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.record = Path(folder.name) / "timing.jsonl"

    def test_the_owner_and_state_are_separate_private_files_and_only_creation_may_make_them(self):
        opener = self.control["control"]
        with self.assertRaises(FileNotFoundError), opener(self.record):
            pass
        with opener(self.record, create=True, owner=True) as owner, opener(self.record, create=True) as state:
            self.assertNotEqual(os.fstat(owner).st_ino, os.fstat(state).st_ino)
            self.assertEqual(0o600, os.fstat(state).st_mode & 0o777)
            os.fchmod(state, 0o644)
        with self.assertRaisesRegex(ValueError, "private paired control"), opener(self.record):
            pass

    def test_registration_requires_a_queued_round_and_cancellation_prevents_reentry(self):
        with self.control["control"](self.record, create=True) as fd:
            transition = self.control["transition"]
            self.assertEqual(b"", transition(fd, b"Q"))
            self.control["register"](self.record)
            self.assertFalse(self.control["cancelled"](self.record))
            self.assertEqual(b"R", transition(fd, b"C"))
            self.assertTrue(self.control["cancelled"](self.record))
            with self.assertRaisesRegex(InterruptedError, "cancelled"):
                self.control["register"](self.record)


class SupervisorExitTests(unittest.TestCase):
    def test_a_queued_child_receives_term_once_a_registered_child_retains_its_lease(self):
        control = runpy.run_path(str(KIT / "project/pair_control.py"))
        for registered, requested, code, expected in ((False, False, 7, 7), (False, False, -2, 130),
                                                      (False, True, -15, 143),
                                                      (True, True, 16, 143), (True, True, 7, 7)):
            with self.subTest(registered=registered, requested=requested), tempfile.TemporaryDirectory() as folder:
                record = Path(folder) / "timing.jsonl"
                process = Mock(returncode=code)
                process.poll.side_effect = [None, None, code]
                process.wait.side_effect = [subprocess.TimeoutExpired("synthetic", 0.1), code]
                handlers = {}
                def handler(number, action):
                    prior = handlers.get(number, signal.SIG_DFL)
                    handlers[number] = action
                    return prior
                def start(*args, **kwargs):
                    self.assertEqual((5, 8), kwargs["pass_fds"])
                    self.assertTrue(kwargs["close_fds"])
                    if registered:
                        control["register"](record)
                    if requested:
                        handlers[signal.SIGTERM](signal.SIGTERM, None)
                    return process
                with patch.object(signal, "signal", side_effect=handler), patch.object(subprocess, "Popen", side_effect=start):
                    self.assertEqual(expected, control["supervise"](["synthetic"], record, (5, 8)))
                self.assertEqual(int(requested and not registered), process.terminate.call_count)
                self.assertEqual(2, process.wait.call_count)
                self.assertTrue(all(action == signal.SIG_DFL for action in handlers.values()))


class CoordinatorCommandTests(unittest.TestCase):
    def test_the_coordinator_launches_only_the_matching_native_train_task_and_row(self):
        control = runpy.run_path(str(KIT / "project/pair_control.py"))
        with tempfile.TemporaryDirectory() as folder:
            name = ROW + "-pair"
            record = str(Path(folder) / "timing.jsonl")
            command = [str(KIT / "project/test-environment"), "train", "--task", name,
                       str(KIT / "scripts/row-runner"), "on-fixture", "--", str(KIT / "scripts/row-timing"),
                       "run", "--record", record, "--output", str(Path(folder) / "row.log"), "--row", name,
                       "--", str(ROOT / ".claude/scripts/heavy-lane.sh"), *PAIR]
            supervise = Mock(return_value=9)
            main = control["main"]
            original_load = runpy.run_path
            def load(path):
                if Path(path) == KIT / "scripts/row-timing.py":
                    return {"slot_descriptors": lambda: (5, 8)}
                return original_load(path)
            with patch.dict(main.__globals__, supervise=supervise), patch.object(runpy, "run_path", side_effect=load):
                self.assertEqual(9, main(command))
                args, passed_record, descriptors = supervise.call_args.args
                self.assertEqual((5, 8), descriptors)
                self.assertEqual((str(KIT / "scripts/test-slot"), command, record), (args[0], args[-19:], passed_record))
                with self.assertRaisesRegex(ValueError, "exact protected"):
                    main(command[:-1])
                with self.assertRaisesRegex(ValueError, "train, task and row"):
                    main([*command[:3], ROW, *command[4:]])
                self.assertEqual(1, supervise.call_count)


class RoundCoordinatorIntegrationTests(unittest.TestCase):
    def test_the_train_requires_registration_before_leasing_and_observes_the_rounds_cancellation(self):
        entry = runpy.run_path(str(KIT / "project/test_environment.py"))
        control = runpy.run_path(str(KIT / "project/pair_control.py"))
        with tempfile.TemporaryDirectory() as folder:
            record = str(Path(folder) / "timing.jsonl")
            label = ROW + "-pair"
            command = ["train", "--task", label, str(KIT / "scripts/row-runner"), "on-fixture", "--",
                       str(KIT / "scripts/row-timing"), "run", "--record", record, "--output",
                       str(Path(folder) / "row.log"), "--row", label, "--", str(ROOT / ".claude/scripts/heavy-lane.sh"), *PAIR]
            lease, finish = Mock(return_value=("pool", None, False)), Mock()
            def lead(armed, checkpoint, *unused):
                checkpoint()
                with control["control"](record) as fd:
                    self.assertEqual(b"R", control["transition"](fd, b"C"))
                checkpoint()
                self.fail("the round's cancellation did not interrupt provisioning")
            main = entry["main"]
            def configure(environ, mode):
                self.assertEqual(mode, "train")
                return {}, {}, None

            with patch.dict(main.__globals__, configure=configure, fixture_script=lambda: None,
                            lease=lease, finish=finish, lead_up=lead), contextlib.redirect_stderr(io.StringIO()) as seen:
                self.assertEqual(17, main(command, {}))
                self.assertIn("no native coordinator", seen.getvalue())
                lease.assert_not_called()
                seen.seek(0)
                seen.truncate()
                with control["control"](record, create=True) as fd:
                    control["transition"](fd, b"Q")
                self.assertEqual(17, main(command, {}))
                self.assertIn("the paired round was cancelled", seen.getvalue())
                with control["control"](record) as fd:
                    self.assertEqual(b"C", os.pread(fd, 1, 0))
                lease.assert_called_once()
                finish.assert_called_once()


class PhaseEvidenceTests(unittest.TestCase):
    def test_the_final_receipt_records_cleanup_and_refuses_missing_success_evidence(self):
        pair = runpy.run_path(str(KIT / "project/controlled_bff_pair.py"))
        finish = pair["finish_round"]
        for free, stopped, client, refuses in ((True, True, 0, False), (False, True, 0, True),
                                                 (True, False, 0, True), (True, False, 4, False)):
            with self.subTest(free=free, stopped=stopped, client=client), tempfile.TemporaryDirectory() as folder:
                record = Path(folder) / "timing.jsonl"
                phase = {"listenersFree": free, "stopReceived": stopped, "hostReady": True}
                with patch.object(runpy, "run_path", return_value={"finish_installer_group": lambda: None}), \
                        patch.dict(finish.__globals__, phase_evidence=lambda ready, ports: phase), patch("builtins.print"):
                    if refuses:
                        with self.assertRaisesRegex(RuntimeError, "did not release"):
                            finish(record, record.parent / "ready", {"clientExit": client})
                    else:
                        finish(record, record.parent / "ready", {"clientExit": client})
                receipt = json.loads((record.parent / (ROW + ".pair.json")).read_text())
                self.assertEqual(dict(phase, clientExit=client), receipt)

    def test_the_matrix_runs_the_registered_web_entries_as_direct_children(self):
        pair = runpy.run_path(str(KIT / "project/controlled_bff_pair.py"))
        scripts = json.loads((ROOT / "web/package.json").read_text())["scripts"]
        output = tempfile.TemporaryDirectory()
        self.addCleanup(output.cleanup)
        config = Path(output.name) / "client.json"
        build, client = list(pair["WEB"]["WEB_BUILD"]), pair["web_client"](config)
        self.assertEqual(["node", "web/node_modules/next/dist/bin/next", "build", "web"], build)
        self.assertEqual(scripts["build"], Path(build[1]).name + " " + build[2])
        self.assertEqual(["node", "web/tests/helpers/controlled-bff/main.mjs", str(config)], client)
        self.assertEqual(scripts["test:controlled-bff"], client[0] + " " + str(Path(client[1]).relative_to("web")))

    def test_a_closed_listener_and_completed_private_lease_are_recorded_without_paths(self):
        pair = runpy.run_path(str(KIT / "project/controlled_bff_pair.py"))
        with tempfile.TemporaryDirectory() as folder:
            ready = Path(folder) / "ready"
            stop = Path(folder) / ("bff-stop-" + "1" * 32 + ".signal")
            ready.write_text(json.dumps({"stopFile": str(stop)}))
            ready.chmod(0o600)
            stop.touch(mode=0o600)
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                listener.listen()
                port = listener.getsockname()[1]
                self.assertEqual(False, pair["phase_evidence"](ready, [port]).get("listenersFree"))
            self.assertEqual({"hostReady": True, "stopReceived": True, "listenersFree": True},
                             pair["phase_evidence"](ready, [port]))

    def test_the_standard_preflight_and_gate_discover_the_project_runner(self):
        preflight = runpy.run_path(str(ROOT / ".claude/scripts/preflight.py"))
        self.assertIn("run_controlled_bff_pair.py", preflight["runner_names"](str(ROOT)))


if __name__ == "__main__":
    unittest.main()
