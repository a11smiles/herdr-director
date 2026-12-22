"""Check which shipped adapter suites the public retained command invokes."""
from pathlib import Path
import json
import os
import runpy
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


class ProviderDiscoveryTests(unittest.TestCase):
    def test_provider_suite_loads_its_own_integration_helpers_on_a_developer_machine(self):
        source = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            other = Path(directory)/"tests"
            other.mkdir()
            (other/"__init__.py").write_text('"""An unrelated installed test package."""')
            command = ["import sys", "sys.path[:0]=sys.argv[1:3]",
                       "from tests.integration import provider_fixture",
                       "print(provider_fixture.__file__)"]
            actual = subprocess.run([sys.executable,"-IB","-c",";".join(command),str(source),directory],
                                    capture_output=True,text=True)
            self.assertEqual(actual.returncode,0,actual.stderr)
            self.assertEqual(Path(actual.stdout.strip()),source/"tests/integration/provider_fixture.py")


class RetainedCommandTests(unittest.TestCase):
    def test_four_retained_shards_partition_the_actual_inventory_and_balance_slow_groups(self):
        runner = Path(__file__).resolve().parents[1] / "run-tests.py"
        script = runpy.run_path(str(runner))
        def selected(*flags):
            with patch.object(sys, "argv", [str(runner), "--suite", "retained", *flags]), patch("subprocess.run") as launch:
                script["main"]()
            return [Path(next(str(arg) for arg in call.args[0] if str(arg).endswith(".py"))).stem
                    for call in launch.call_args_list]
        all_groups = selected()
        shards = [selected("--shard", f"{index}/4") for index in range(1, 5)]
        self.assertCountEqual(sum(shards, []), all_groups)
        slow = {"run_train_publish","run_train_promote","run_pr_metadata","run_train_assemble"}
        self.assertTrue(all(len(set(group) & slow) == 1 for group in shards))
        self.assertEqual(shards[1], selected("--shard", "2/4"))
        for suite, value in (("retained","0/4"),("retained","5/4"),("unit","1/4")):
            result=subprocess.run([sys.executable,runner,"--suite",suite,"--shard",value],capture_output=True,text=True)
            self.assertEqual(result.returncode,2)

    def test_long_adoption_module_runs_as_slices_that_partition_its_cases(self):
        runner = runpy.run_path(str(Path(__file__).resolve().parents[1]/"run-tests.py"))
        support = runpy.run_path(str(Path(__file__).resolve().parents[1]/"harness/tests/project_adoption/shard_support.py"))
        slices = runner["adoption_slices"]("test_matrix_tools")
        self.assertEqual(runner["adoption_slices"]("test_task_start"), [("", {})])
        self.assertGreater(len(slices), 1)
        class Cases(unittest.TestCase):
            def test_a(self): pass
            def test_b(self): pass
            def test_c(self): pass
            def test_d(self): pass
            def test_e(self): pass
        whole = unittest.defaultTestLoader.loadTestsFromTestCase(Cases)
        picked = [[case.id() for case in support["select"](whole, extra["PROCESS_TEST_SHARD"])] for _, extra in slices]
        self.assertCountEqual(sum(picked, []), [case.id() for case in whole])
        with self.assertRaises(ValueError):
            support["select"](whole, "5/4")

    def test_shared_deadline_reaps_a_nested_process_without_retry(self):
        import shutil
        with tempfile.TemporaryDirectory() as temporary:
            base=Path(temporary)
            dev=base/"process-development"
            directory=dev/"tests/carried/adapters/codex/scripts/tests"
            directory.mkdir(parents=True)
            (base/".process/policy").mkdir(parents=True)
            (base/".process/policy/executables.json").write_text("{}")
            (dev/"packaging").mkdir()
            for name in ("audit-executables.py","model-check.py"):
                (dev/name).touch()
            runner=dev/"run-tests.py"
            shutil.copy2(Path(__file__).resolve().parents[1]/runner.name, runner)
            marker=base/"attempt"
            finished=base/"child-finished"
            (directory/"run_loop_usage.py").write_text("import time\ntime.sleep(1)\n")
            (directory/"run_set_verdict.py").write_text("import subprocess,sys,time\nfrom pathlib import Path\n"
                + f"with Path({str(marker)!r}).open('a') as stream: stream.write('attempt\\n')\n"
                + f"subprocess.Popen([sys.executable,'-c',\"import time; from pathlib import Path; time.sleep(4); Path({str(finished)!r}).touch()\"],start_new_session=sys.platform!='win32')\n"
                + "time.sleep(30)\n")
            env = os.environ.copy()
            if sys.platform.startswith("linux"):
                # Minimal Linux workers may have procfs but no working ps utility.
                ps = base / "ps"
                ps.write_text("#!/bin/sh\nexit 1\n")
                ps.chmod(0o755)
                env["PATH"] = str(base) + os.pathsep + env["PATH"]
            start=time.monotonic()
            result=subprocess.run([sys.executable,runner,"--suite","retained","--timeout-seconds","3"],capture_output=True,text=True,timeout=9,env=env)
            self.assertEqual(result.returncode,124,result.stderr)
            self.assertLess(time.monotonic()-start,4.0)
            self.assertEqual(marker.read_text(),"attempt\n")
            time.sleep(2.5)
            self.assertFalse(finished.exists())

    def test_release_inventory_contains_every_shipped_runtime_file(self):
        development = Path(__file__).resolve().parents[1]
        kit = development.parent / ".process"
        allowlist = json.loads((development / "packaging/bundle-files.json").read_bytes())
        runtime_files = [path.relative_to(kit).as_posix() for path in kit.rglob("*")
                         if path.is_file() and "__pycache__" not in path.parts]
        self.assertCountEqual(allowlist, runtime_files)

    def test_focused_unit_case_runs_once_and_unknown_method_fails(self):
        runner = Path(__file__).resolve().parents[1] / "run-tests.py"
        cli = [sys.executable,"-B",runner,"--suite","unit","--case"]
        case = "test_dispatch.DispatchTests.test_five_per_stage"
        result = subprocess.run([*cli,case,"--case",case],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn("Ran 1 test ",result.stderr)
        missing = subprocess.run([*cli,"test_dispatch.DispatchTests.test_missing"],capture_output=True,text=True)
        self.assertNotEqual(missing.returncode,0)

    def test_full_commands_run_the_public_runner_suite_from_its_source(self):
        runner = Path(__file__).resolve().parents[1] / "run-tests.py"
        for suite in ("unit", "offline", "all", "retained"):
            with self.subTest(suite=suite), patch.object(sys, "argv", [str(runner), "--suite", suite]), \
                    patch("subprocess.check_output", return_value="[]"), patch("subprocess.run") as invoke:
                runpy.run_path(str(runner))["main"]()
                calls = [call for call in invoke.call_args_list if "test_public_runner.py" in call.args[0]]
                self.assertEqual(len(calls), int(suite != "retained"))
                if calls:
                    self.assertEqual(calls[0].kwargs["cwd"], runner.parent)

    def test_runs_both_shipped_codex_suites_once(self):
        runner = Path(__file__).resolve().parents[1] / "run-tests.py"
        observed = []

        def record(argv, **kwargs):
            if not any(str(arg).endswith(".py") for arg in argv):
                # The runner's own listing of what a suite left behind: nothing was started here.
                return subprocess.CompletedProcess(argv, 0, "", "")
            path = Path(next(str(arg) for arg in argv if str(arg).endswith(".py")))
            self.assertIn("-v",argv[argv.index(path)+1:])
            self.assertTrue(path.is_file(), path)
            if path.parent.parts[-4:] == ("adapters", "codex", "scripts", "tests"):
                observed.append(path.name)

        with patch.object(sys, "argv", [str(runner), "--suite", "retained"]):
            with patch("subprocess.run", side_effect=record):
                runpy.run_path(str(runner))["main"]()
        self.assertCountEqual(observed, ["run_loop_usage.py", "run_set_verdict.py"])


class NothingLeftTests(unittest.TestCase):
    """A suite that leaves a process or an entry behind fails its run, and what it left is named and ended."""
    def setUp(self):
        self.runner = runpy.run_path(str(Path(__file__).resolve().parents[1]/"run-tests.py"))
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def sleeper(self, **options):
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], **options)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process

    def test_a_process_is_found_by_its_environment_and_one_that_only_holds_a_file_open_is_never_counted_or_stopped(self):
        named = self.sleeper(env=dict(os.environ, HOME=str(self.root/"home")))
        with open(self.root/"held", "w") as held:
            # What a container runtime's virtual machine looks like to the run: a file open there, nothing else.
            holder = self.sleeper(stdout=held)
            other = self.sleeper()
            deadline = time.monotonic() + 10
            rows = {}
            while named.pid not in rows and time.monotonic() < deadline:
                rows = self.runner["left_processes"]([self.root])
            self.assertIn(named.pid, rows)
            self.assertNotIn(holder.pid, rows)
            self.assertNotIn(other.pid, rows)
            self.assertNotIn(os.getpid(), rows)
            with self.assertRaises(SystemExit) as failed:
                self.runner["require_nothing_left"]("unit", [], [self.root], settle=0)
            self.assertNotIn(f"process {holder.pid}", str(failed.exception))
            self.assertIsNone(holder.poll(), "a process the run did not start is left running")
        self.assertNotIn("lsof", (Path(__file__).resolve().parents[1]/"run-tests.py").read_text())

    def test_a_run_that_leaves_a_process_or_an_entry_fails_naming_it_and_ends_the_process(self):
        left = self.sleeper(env=dict(os.environ, TMPDIR=str(self.root)))
        (self.root/"tmpleft").mkdir()
        (self.root/"herdr-context").mkdir()
        with self.assertRaises(SystemExit) as failed:
            self.runner["require_nothing_left"]("unit", [self.root], [self.root], settle=0)
        text = str(failed.exception)
        self.assertIn("The unit tests left 1 processes and 1 temporary entries behind.", text)
        self.assertIn(f"process {left.pid}: ", text)
        self.assertIn("entry "+str(self.root/"tmpleft"), text)
        self.assertNotIn("herdr-context", text)
        self.assertIsNotNone(left.wait(timeout=10))

    def test_a_clean_run_passes_and_a_helper_still_ending_is_waited_for(self):
        seen = iter([{7: "helper"}, {}])
        self.runner["require_nothing_left"]("unit", [self.root], [self.root], settle=5, processes=lambda roots: next(seen),
                                            stop=lambda rows: self.fail("nothing was left to stop"))
        self.assertEqual(self.runner["short_folder"](Path("/tmp")), Path("/tmp"))
        short = self.runner["short_folder"](self.root/("long"*10))
        self.addCleanup(os.rmdir, short)
        self.assertLessEqual(len(str(short.resolve())), 40)


@unittest.skipIf(os.name == "nt", "the worker's SIGTERM handler is POSIX only")
class WorkerStopTests(unittest.TestCase):
    def test_a_stopped_worker_leaves_with_124_while_a_daemon_thread_is_printing(self):
        runner = Path(__file__).resolve().parents[1] / "run-tests.py"
        class Captured(Exception):
            pass
        def capture(command, **kwargs):
            raise Captured(command)
        with patch.object(sys, "argv", [str(runner)]), patch("subprocess.Popen", capture):
            with self.assertRaises(Captured) as caught:
                runpy.run_path(str(runner))["supervise"]()
        entry = caught.exception.args[0][3]
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory)/"worker.py"
            script.write_text("import threading, time\n"
                              "def spin():\n"
                              "    while True:\n"
                              "        print('x' * 200, flush=True)\n"
                              "def main():\n"
                              "    threading.Thread(target=spin, daemon=True).start()\n"
                              "    time.sleep(60)\n")
            worker = subprocess.Popen([sys.executable, "-B", "-c", entry, str(script)],
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                worker.stdout.readline()
                time.sleep(.3)
                worker.terminate()
                status = worker.wait(timeout=20)
            finally:
                if worker.poll() is None:
                    worker.kill()
                    worker.wait()
            stderr = worker.stderr.read()
        self.assertNotIn("Fatal Python error", stderr)
        self.assertEqual(status, 124, stderr)
