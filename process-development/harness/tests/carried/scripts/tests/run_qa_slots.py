"""Synthetic QA admission integration; real matrix/lock launchers, fake GitHub/git only."""
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from unittest import TestCase, main, mock

HERE = Path(__file__).resolve().parent
CONFIGURED_WRAPPER = Path(json.loads((HERE.parent.parent / "project.json").read_text())["heavyRuns"]["wrapper"])
CONFIGURED_SCRIPT = CONFIGURED_WRAPPER.stem.replace("-", "_") + ".py"
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("matrix_cases", HERE / "run_qa_matrix.py")
matrix_cases = importlib.util.module_from_spec(spec)
spec.loader.exec_module(matrix_cases)


class SlotCase(matrix_cases.KitCase):
    def setUp(self):
        super().setUp()
        self.lock_dir = Path(self.tmp) / "locks"
        self.settings = Path(self.tmp) / "settings"
        self.settings.mkdir()
        (self.settings / "heavy-lock.json").write_text(json.dumps({"slots": 3, "lockDir": str(self.lock_dir)}))
        # A full matrix measures the machine's free memory; these cases admit slots, not memory.
        (self.settings / "director.json").write_text(json.dumps({"memoryFloorGiB": 0}))
        for scripts in (Path(self.script).parent, Path(self.head) / ".process/scripts"):
            for name in ("heavy-lock", "heavy-lock.py", "qa-matrix.py", "qa-matrix.sh"):
                shutil.copy2(HERE.parent / name, scripts / name)
        self.wrapper = str(Path(self.script).with_name("qa-matrix.sh"))
        (Path(self.script).parents[1] / "project.json").write_text(json.dumps({"heavyRuns": {"slots": 3}}))
        self.processes = []
        self.addCleanup(self.stop_owned)

    def stop_owned(self):
        for process in self.processes:
            if process.poll() is None:
                process.terminate()
            process.communicate(timeout=10)

    def environment(self, **extra):
        return self.env(DIRECTOR_SETTINGS_DIR=str(self.settings), **extra)

    def lock_command(self, command, wait=0, **extra):
        script = str(Path(self.script).with_name("heavy-lock"))
        process = subprocess.Popen([script, "--wait", str(wait)] + command, env=self.environment(**extra),
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.processes.append(process)
        return process

    def capture_row(self):
        output = Path(self.tmp) / "proof.json"
        code = ("import json,os\npath=%r\n" % str(output) +
                "with open(path+'.tmp','w') as stream: json.dump(dict(os.environ),stream)\n" +
                "os.replace(path+'.tmp',path)\n")
        self.matrix([{"id": "proof", "command": [sys.executable, "-I", "-c", code], "heavy": True}],
                    heavyRuns={"slots": 3, "reviewerEnv": {"CALLER_ROLE": "qa"}})
        code, out, err = self.run_matrix(env=self.environment(), program=[self.wrapper])
        self.assertEqual(0, code, (out, err))
        return json.loads(output.read_text()), (Path(self.evidence) / "proof.log").read_text()

    def held_job(self, label, matrix=False):
        ready, release = Path(self.tmp) / (label + ".ready"), Path(self.tmp) / (label + ".release")
        code = ("import json,os,time\n" +
                "path=%r\n" % str(ready) +
                "with open(path+'.tmp','w') as stream: json.dump(dict(os.environ),stream)\n" +
                "os.replace(path+'.tmp',path)\n" +
                "end=time.monotonic()+120\n" +
                "while not os.path.exists(%r) and time.monotonic()<end: time.sleep(.01)\n" % str(release))
        command = [sys.executable, "-I", "-c", code]
        if matrix:
            self.matrix([{"id": label, "command": command, "heavy": True}], heavyRuns={"slots": 3, "waitSeconds": 12})
            number = "21" if label == "a" else "22"
            args = [self.wrapper, number]
            log = Path(self.tmpdir) / "qa-matrix" / ("pr-" + number + "-" + matrix_cases.SHA) / (label + ".log")
            process = subprocess.Popen(args, env=self.environment(), stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, text=True)
        else:
            args = [str(Path(self.script).with_name("heavy-lock")), "--wait", "12"] + command
            log = Path(self.tmp) / (label + ".log")
            with open(log, "w") as out:
                process = subprocess.Popen(args, env=self.environment(), stdout=out,
                                           stderr=subprocess.STDOUT, text=True)
        self.processes.append(process)
        self.addCleanup(release.touch)
        return process, ready, release, log

    def until(self, predicate):
        end = time.monotonic() + 60  # slack for a loaded machine; a barrier that is reached returns at once
        while not predicate():
            self.assertLess(time.monotonic(), end, "barrier was not reached")
            time.sleep(.01)

    def waiting(self, log):
        self.until(lambda: log.exists() and "waiting up to" in log.read_text())


class AdmissionTests(SlotCase):
    def test_actual_matrix_claims_reserved_slot(self):
        proof, _ = self.capture_row()
        self.assertTrue(proof["HEAVY_LOCK_HOLDER"].endswith("/reviewer-1"), proof["HEAVY_LOCK_HOLDER"])

    def test_environment_cannot_claim_reserved_slot(self):
        project = Path(self.script).parents[1] / "project.json"
        project.write_text(json.dumps({"heavyRuns": {"slots": 3, "reviewerEnv": {"CALLER_ROLE": "qa"}}}))
        process = self.lock_command([sys.executable, "-I", "-c", "import os;print(os.environ['HEAVY_LOCK_HOLDER'])"],
                                    CALLER_ROLE="qa")
        out, err = process.communicate(timeout=10)
        self.assertEqual(0, process.returncode, err)
        self.assertTrue(out.strip().endswith("/slot-1"), out)

    def test_total_capacity_reserves_one_slot_for_matrix_while_two_developers_hold(self):
        self.lock_dir.mkdir(mode=0o700)
        with open(self.lock_dir / "slot-1", "w+") as first, \
                open(self.lock_dir / "slot-2", "w+") as second:
            for slot in (first, second):
                fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
                slot.write(json.dumps({"pid": os.getpid(), "command": ["synthetic-holder"]}))
                slot.flush()
            process = self.lock_command([sys.executable, "-I", "-c", "pass"])
            _, err = process.communicate(timeout=10)
            self.assertEqual(3, process.returncode, err)
            proof, _ = self.capture_row()
            self.assertTrue(proof["HEAVY_LOCK_HOLDER"].endswith("/reviewer-1"))
            self.assertFalse((self.lock_dir / "slot-3").exists())


class PriorityTests(SlotCase):
    def test_overflow_qa_takes_freed_development_slot_before_waiting_developer(self):
        a = self.held_job("a", matrix=True)
        self.until(a[1].exists)
        d1, d2 = self.held_job("d1"), self.held_job("d2")
        self.until(lambda: d1[1].exists() and d2[1].exists())
        d3 = self.held_job("d3")
        self.waiting(d3[3])
        def qa_registered():
            with open(self.lock_dir / "qa-intent", "r+") as probe:
                try:
                    fcntl.flock(probe, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    return True
            return False

        with open(self.lock_dir / "qa-intent", "r+") as transient:
            fcntl.flock(transient, fcntl.LOCK_SH | fcntl.LOCK_NB)
            b = self.held_job("b", matrix=True)
            self.waiting(b[3])
            self.assertFalse(qa_registered(), "waiting text preceded exclusive QA registration")
        self.until(qa_registered)
        self.assertIsNone(d1[0].poll())
        self.assertIsNone(d2[0].poll())
        d1[2].touch()
        self.until(lambda: b[1].exists() or d3[1].exists())
        self.assertTrue(b[1].exists(), "QA B lost the freed slot to developer D3")
        self.assertFalse(d3[1].exists())
        freed = json.loads(d1[1].read_text())["HEAVY_LOCK_HOLDER"].split(":", 2)[2]
        self.assertEqual(freed, json.loads(b[1].read_text())["HEAVY_LOCK_HOLDER"].split(":", 2)[2])
        d2[2].touch()
        self.until(d3[1].exists)
        self.assertIsNone(a[0].poll())
        self.assertIsNone(b[0].poll())

    def test_uncontended_matrix_reports_measured_zero_wait(self):
        _, log = self.capture_row()
        self.assertIn("waited 0.0 s for a slot (waiting time, not working time)", log)


class LoadCase(SlotCase):
    def setUp(self):
        super().setUp()
        self.home = Path(self.tmp) / "policy-home"
        self.settings = self.home / ".config/director"
        self.settings.mkdir(parents=True)
        (self.settings / "heavy-lock.json").write_text(json.dumps({"slots": 3, "lockDir": str(self.lock_dir)}))
        # A full matrix measures the machine's free memory; these cases admit slots, not memory.
        (self.settings / "director.json").write_text(json.dumps({"memoryFloorGiB": 0}))
        self.project = {"name": "synthetic", "heavyRuns": {
            "wrapper": ".process/scripts/lane-driver", "slots": 3, "waitSeconds": 0,
            "commands": [["worker", "hold"]], "optInProperties": {}}}
        for scripts in (Path(self.script).parent, Path(self.head) / ".process/scripts"):
            source = (HERE.parent / "heavy-lock.py").read_text()
            (scripts / "heavy-lock.py").write_text(
                "_fixture_entry=__name__\n__name__='fixture_admission'\n" + source +
                "\naccount_home=lambda: %r\n__name__=_fixture_entry\n" % str(self.home) +
                "if __name__=='__main__': sys.exit(main(sys.argv[1:]))\n")
            shutil.copy2(HERE.parent / CONFIGURED_SCRIPT, scripts / CONFIGURED_SCRIPT)
            matrix_cases.executable(str(scripts / "lane-driver"),
                "import importlib.util,os,sys\n" +
                "path=os.path.join(os.path.dirname(__file__),%r)\n" % CONFIGURED_SCRIPT +
                "spec=importlib.util.spec_from_file_location('lane',path)\n" +
                "m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)\n" +
                "m.user_home=lambda: %r\n" % str(self.home) +
                "m.protection_refusal=lambda:None\nm.LOADERS=0\n" +
                "m.LOCK_DIR=%r\n" % str(Path(self.tmp) / "inner") +
                "sys.exit(m.main(sys.argv[1:],lock=True))\n")
            (scripts.parent / "project.json").write_text(json.dumps(self.project))
        matrix_cases.executable(str(Path(self.bin) / "worker"),
            "import json,os,time\n" +
            "label=os.environ['JOB']\nfolder=os.environ['JOB_FOLDER']\n" +
            "proof=dict(os.environ);proof['_PARENT']=os.getppid()\n" +
            "path=os.path.join(folder,label+'.ready')\n" +
            "with open(path+'.tmp','w') as stream: json.dump(proof,stream)\n" +
            "os.replace(path+'.tmp',path)\n" +
            "end=time.monotonic()+15\n" +
            "while not os.path.exists(os.path.join(folder,label+'.release')) and time.monotonic()<end: time.sleep(.01)\n")

    def load(self, **extra):
        ready, release = Path(self.tmp) / "load.ready", Path(self.tmp) / "load.release"
        self.addCleanup(release.touch)
        process = self.lock_command(["--wait", "0", "--load", "worker", "hold"],
                                    JOB="load", JOB_FOLDER=self.tmp, **extra)
        self.until(lambda: ready.exists() or process.poll() is not None)
        if not ready.exists():
            out, err = process.communicate(timeout=10)
            self.fail("load did not start: %s %s" % (out, err))
        return process, release

    def occupied(self):
        result = []
        for path in sorted(self.lock_dir.glob("slot-*")):
            with open(path, "r+") as slot:
                try:
                    fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    result.append(path.name)
        return result


class LoadTests(LoadCase):
    def test_configured_load_holds_both_development_slots(self):
        self.load()
        self.assertEqual(["slot-1", "slot-2"], self.occupied())

    def test_matrix_runs_immediately_through_configured_wrapper_during_developer_load(self):
        process, _ = self.load()
        (self.settings / "heavy-lock.json").write_text(json.dumps({"slots": 3, "lockDir": str(self.lock_dir),
            "loadCeilings": [{"from": "00:00", "to": "12:00", "ceiling": .000001},
                             {"from": "12:00", "to": "00:00", "ceiling": .000001}]}))
        project = dict(self.project, matrix=[{"id": "qa", "command": ["--wait", "0", "worker", "hold"], "heavy": True}])
        self.write_project(project)
        (Path(self.tmp) / "qa.release").touch()
        code, out, err = self.run_matrix(env=self.environment(JOB="qa", JOB_FOLDER=self.tmp), program=[self.wrapper])
        self.assertEqual(0, code, (out, err))
        self.assertIsNone(process.poll(), "developer load was preempted")
        proof = json.loads((Path(self.tmp) / "qa.ready").read_text())
        self.assertTrue(proof["HEAVY_LOCK_HOLDER"].endswith("/reviewer-1"))
        self.assertIn("waited 0.0 s", (Path(self.evidence) / "qa.log").read_text())

    def test_load_descendant_keeps_every_outer_slot_after_wrapper_is_killed(self):
        process, release = self.load()
        proof = json.loads((Path(self.tmp) / "load.ready").read_text())
        self.assertEqual(["slot-1", "slot-2"], self.occupied())
        os.kill(proof["_PARENT"], 9)
        self.until(lambda: process.poll() is not None)
        self.assertEqual(["slot-1", "slot-2"], self.occupied(), "descendant lost outer slot descriptors")
        release.touch()
        self.until(lambda: not self.occupied())


class PortableCapacityTests(LoadCase):
    def setUp(self):
        super().setUp()
        self.project["heavyRuns"]["slots"] = 4
        for root in (Path(self.script).parents[1], Path(self.head) / ".process"):
            (root / "project.json").write_text(json.dumps(self.project))
        (self.settings / "heavy-lock.json").write_text(json.dumps({"slots": 4, "lockDir": str(self.lock_dir)}))

    def test_four_total_slots_allow_three_developers_and_one_reserved_qa(self):
        for label in ("d1", "d2", "d3"):
            self.addCleanup((Path(self.tmp) / (label + ".release")).touch)
            self.lock_command(["worker", "hold"], JOB=label, JOB_FOLDER=self.tmp)
            self.until((Path(self.tmp) / (label + ".ready")).exists)
        self.assertEqual(["slot-1", "slot-2", "slot-3"], self.occupied())
        extra = self.lock_command(["worker", "hold"], JOB="extra", JOB_FOLDER=self.tmp)
        _, err = extra.communicate(timeout=10)
        self.assertEqual(3, extra.returncode, err)
        self.write_project(dict(self.project, matrix=[{"id": "qa", "command": ["worker", "hold"], "heavy": True}]))
        (Path(self.tmp) / "qa.release").touch()
        code, out, err = self.run_matrix(program=[self.wrapper], env=self.environment(JOB="qa", JOB_FOLDER=self.tmp))
        self.assertEqual(0, code, (out, err))
        proof = json.loads((Path(self.tmp) / "qa.ready").read_text())
        self.assertTrue(proof["HEAVY_LOCK_HOLDER"].endswith("/reviewer-1"))
        self.assertFalse((self.lock_dir / "slot-4").exists())

    def test_three_descriptor_load_survives_wrapper_death_under_pinned_four_slot_policy(self):
        self.project["heavyRuns"]["slots"] = 3
        for root in (Path(self.script).parents[1], Path(self.head) / ".process"):
            (root / "project.json").write_text(json.dumps(self.project))
        process, release = self.load()
        proof = json.loads((Path(self.tmp) / "load.ready").read_text())
        self.assertEqual(["slot-1", "slot-2", "slot-3"], self.occupied())
        os.kill(proof["_PARENT"], 9)
        self.until(lambda: process.poll() is not None)
        self.assertEqual(["slot-1", "slot-2", "slot-3"], self.occupied())
        release.touch()
        self.until(lambda: not self.occupied())


class NestedLoadTests(LoadCase):
    def setUp(self):
        super().setUp()
        worker = Path(self.bin) / "worker"
        original = worker.read_text()
        matrix_cases.executable(str(worker),
            "import json,os,subprocess\n" +
            "fd=int(os.environ['HEAVY_LOCK_HOLDER'].split(':',1)[0])\n" +
            "record=json.loads(os.pread(fd,os.fstat(fd).st_size,0))\n" +
            "proofs=record.get('holders',[os.environ['HEAVY_LOCK_HOLDER']])\n" +
            "descriptors=tuple(int(p.split(':',1)[0]) for p in proofs)\n" +
            "for descriptor in descriptors: os.fstat(descriptor)\n" +
            "os.environ['VERIFIED_NAMES']=json.dumps([os.path.basename(p.split(':',2)[2]) for p in proofs])\n" +
            "if os.environ.pop('TRY_NESTED_LOAD',None):\n" +
            "    env=dict(os.environ,JOB='nested')\n" +
            "    done=subprocess.run([os.environ['NESTED_WRAPPER'],'--wait','0','--load','worker','hold'],env=env,pass_fds=descriptors,capture_output=True,text=True,timeout=10)\n" +
            "    path=os.path.join(os.environ['JOB_FOLDER'],'nested.result')\n" +
            "    with open(path+'.tmp','w') as stream: json.dump([done.returncode,done.stderr],stream)\n" +
            "    os.replace(path+'.tmp',path)\n" +
            original.split("\n", 1)[1])
        self.addCleanup((Path(self.tmp) / "nested.release").touch)
        self.addCleanup((Path(self.tmp) / "outer.release").touch)

    def nested(self, load=False):
        command = (["--load"] if load else []) + ["worker", "hold"]
        return self.lock_command(command, JOB="outer", JOB_FOLDER=self.tmp, TRY_NESTED_LOAD="yes",
            NESTED_WRAPPER=str(Path(self.script).with_name("lane-driver")))

    def test_normal_grant_cannot_upgrade_to_nested_load(self):
        self.lock_dir.mkdir(mode=0o700)
        (Path(self.tmp) / "nested.release").touch()
        with open(self.lock_dir / "slot-2", "w+") as other:
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.nested()
            result_path = Path(self.tmp) / "nested.result"
            self.until(result_path.exists)
            result = json.loads(result_path.read_text())
            self.assertEqual(2, result[0], result)
            self.assertIn("load grant", result[1])
            self.assertFalse((Path(self.tmp) / "nested.ready").exists())
            self.assertEqual(["slot-1", "slot-2"], self.occupied())

    def test_genuine_load_grant_preserves_both_slots_in_nested_workload(self):
        self.nested(load=True)
        ready = Path(self.tmp) / "nested.ready"
        self.until(ready.exists)
        proof = json.loads(ready.read_text())
        self.assertEqual(["slot-1", "slot-2"], json.loads(proof["VERIFIED_NAMES"]))
        self.assertEqual(["slot-1", "slot-2"], self.occupied())
        (Path(self.tmp) / "nested.release").touch()
        result_path = Path(self.tmp) / "nested.result"
        self.until(result_path.exists)
        result = json.loads(result_path.read_text())
        self.assertEqual(0, result[0], result)
        self.assertEqual(["slot-1", "slot-2"], self.occupied())

    def test_matrix_nested_load_requires_load_grant_and_preserves_reserved_slot(self):
        for granted in (False, True):
            with self.subTest(load_granted=granted):
                for name in ("nested.ready", "nested.result", "outer.ready"):
                    (Path(self.tmp) / name).unlink(missing_ok=True)
                (Path(self.tmp) / "nested.release").touch()
                (Path(self.tmp) / "outer.release").touch()
                command = (["--load"] if granted else []) + ["worker", "hold"]
                self.write_project(dict(self.project, matrix=[{"id": "qa", "command": command, "heavy": True}]))
                code, out, err = self.run_matrix(program=[self.wrapper], env=self.environment(
                    JOB="outer", JOB_FOLDER=self.tmp, TRY_NESTED_LOAD="yes",
                    NESTED_WRAPPER=".process/scripts/lane-driver"))
                self.assertEqual(0, code, (out, err))
                result = json.loads((Path(self.tmp) / "nested.result").read_text())
                self.assertEqual(0 if granted else 2, result[0], result)
                if granted:
                    proof = json.loads((Path(self.tmp) / "nested.ready").read_text())
                    self.assertEqual(["reviewer-1"], json.loads(proof["VERIFIED_NAMES"]))
                else:
                    self.assertFalse((Path(self.tmp) / "nested.ready").exists())


class CollectionForgeryTests(LoadCase):
    def test_genuine_load_record_cannot_omit_one_authenticated_descriptor(self):
        worker = Path(self.bin) / "worker"
        original = worker.read_text()
        matrix_cases.executable(str(worker),
            "import json,os,subprocess,sys\n" +
            "mode=os.environ.pop('COLLECTION_MUTATION',None)\n" +
            "if mode:\n" +
            "    fd=int(os.environ['HEAVY_LOCK_HOLDER'].split(':',1)[0])\n" +
            "    record=json.loads(os.pread(fd,os.fstat(fd).st_size,0))\n" +
            "    descriptors=tuple(int(p.split(':',1)[0]) for p in record['holders'])\n" +
            "    if mode=='drop': record.pop('holders',None)\n" +
            "    else: record['holders']=record['holders'][:1]\n" +
            "    value=json.dumps(record).encode();os.pwrite(fd,value,0);os.ftruncate(fd,len(value))\n" +
            "    env=dict(os.environ,JOB='nested')\n" +
            "    done=subprocess.run([os.environ['NESTED_WRAPPER'],'worker','hold'],env=env,pass_fds=descriptors,capture_output=True,text=True,timeout=5)\n" +
            "    path=os.path.join(os.environ['JOB_FOLDER'],'nested.result')\n" +
            "    with open(path+'.tmp','w') as stream: json.dump([done.returncode,done.stderr],stream)\n" +
            "    os.replace(path+'.tmp',path)\n" +
            original.split("\n", 1)[1])
        (Path(self.tmp) / "nested.release").touch()
        for mode in ("drop", "truncate"):
            with self.subTest(mode=mode):
                for name in ("load.ready", "load.release", "nested.result"):
                    (Path(self.tmp) / name).unlink(missing_ok=True)
                process, release = self.load(COLLECTION_MUTATION=mode,
                    NESTED_WRAPPER=str(Path(self.script).with_name("lane-driver")))
                try:
                    result = json.loads((Path(self.tmp) / "nested.result").read_text())
                    self.assertEqual(2, result[0], result)
                    self.assertIn("complete", result[1])
                    self.assertEqual(["slot-1", "slot-2"], self.occupied())
                finally:
                    release.touch()
                    process.communicate(timeout=10)


class IssuerTests(SlotCase):
    def test_unavailable_native_adapter_has_one_diagnostic_without_traceback(self):
        path = Path(self.script).with_name("heavy-lock.py")
        path.write_text(path.read_text() + "\ndef native_prefix():\n    raise Failure('native adapter unavailable')\n")
        code, out, err = self.run_matrix(program=[self.wrapper], env=self.environment())
        self.assertEqual((2, [], ["qa-matrix: native adapter unavailable"]), (code, out, err))

    def test_unrelated_direct_native_entry_is_refused(self):
        self.matrix([matrix_cases.row("native-guard", "0", "1 passed")])
        normal = self.run_matrix(env=self.environment())
        self.assertEqual(0, normal[0], normal)
        code, out, err = self.run_matrix(args=("--native-matrix", "12"), env=self.environment())
        self.assertEqual(2, code)
        self.assertEqual([], out)
        self.assertEqual(1, len(err))
        self.assertIn("native issuer proof is unavailable", err[0])
        self.assertNotIn("Traceback", err[0])

    def test_real_issuer_with_different_head_implementation_is_explicitly_refused(self):
        path = Path(self.head) / ".process/scripts/qa-matrix.py"
        path.write_text(path.read_text() + "\n# different issuer revision\n")
        self.matrix([{"id": "proof", "command": [sys.executable, "-I", "-c", "print('must not run')"], "heavy": True}],
                    heavyRuns={"slots": 3})
        code, out, err = self.run_matrix(program=[self.wrapper], env=self.environment())
        self.assertEqual(1, code, (out, err))
        log = (Path(self.evidence) / "proof.log").read_text()
        self.assertIn("matrix issuer implementation", log)
        self.assertNotIn("must not run", log)


class MatrixArgumentVectorTests(SlotCase):
    """qa-matrix.sh --pool, --worker-metadata and --repository-metadata (#2301) leave the issuer's argument vector alone:
    a heavy row's admission reads the matrix process's complete vector, which must be eight words ending in the PR
    number (heavy-lock.py is_reviewer), so the options travel in the environment dictionary, never in that vector."""
    OPTIONS = ["--pool", "pool-1", "--worker-metadata", "/private/w.json", "--repository-metadata", "/private/r.json"]

    def run_with_options(self, options):
        output = Path(self.tmp) / "proof.json"
        code = ("import json,os\npath=%r\n" % str(output) +
                "with open(path+'.tmp','w') as stream: json.dump(dict(os.environ),stream)\n" +
                "os.replace(path+'.tmp',path)\n")
        self.matrix([{"id": "proof", "command": [sys.executable, "-I", "-c", code], "heavy": True}],
                    heavyRuns={"slots": 3, "reviewerEnv": {"CALLER_ROLE": "qa"}})
        result = self.run_matrix(args=options + ["12"], env=self.environment(), program=[self.wrapper])
        return result, (json.loads(output.read_text()) if output.exists() else None)

    def test_a_heavy_row_is_admitted_to_the_reserved_slot_with_the_options_given(self):
        (code, out, err), proof = self.run_with_options(self.OPTIONS)
        self.assertEqual(0, code, (out, err))
        self.assertTrue(proof["HEAVY_LOCK_HOLDER"].endswith("/reviewer-1"), proof["HEAVY_LOCK_HOLDER"])

    def test_the_options_alone_or_in_the_ref_form_are_still_the_pr_forms_admission(self):
        for options in (self.OPTIONS[:2], self.OPTIONS[2:4], self.OPTIONS[4:]):
            with self.subTest(options=options):
                (code, out, err), proof = self.run_with_options(options)
                self.assertEqual(0, code, (out, err))
                self.assertTrue(proof["HEAVY_LOCK_HOLDER"].endswith("/reviewer-1"), proof["HEAVY_LOCK_HOLDER"])
                (Path(self.tmp) / "proof.json").unlink()
                self.remove_tree(os.path.join(self.tmpdir, "qa-matrix"))


class GuardCase(TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("admission", HERE.parent / "heavy-lock.py")
        self.admission = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.admission)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = str(Path(self.tmp.name) / "lock")
        self.folder = self.admission.open_folder(self.path)
        self.addCleanup(os.close, self.folder)


class WaitTests(GuardCase):
    def test_conversion_failure_uses_existing_invalid_wait_result(self):
        with mock.patch.object(self.admission, "int", side_effect=ValueError("conversion limit"), create=True):
            self.assertEqual((None, []), self.admission.argument_wait(["--wait", "123", "command"]))

    def test_large_decimal_wait_preserves_runtime_integer_semantics(self):
        digits = "9" * 5000
        try:
            value = int(digits)
        except ValueError:
            self.assertEqual((None, []), self.admission.argument_wait(["--wait", digits, "command"]))
        else:
            self.assertEqual((value, ["command"]), self.admission.argument_wait(["--wait", digits, "command"]))


class GuardTests(GuardCase):
    def test_registered_qa_intent_blocks_developer_until_its_release(self):
        with self.admission.guard_file(self.folder, self.path, "qa-intent") as intent:
            fcntl.flock(intent, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(self.admission.Refused):
                self.admission.acquire_run(self.folder, {"slots": 3}, self.path, 0, lambda line: None)
        held, _, _ = self.admission.acquire_run(self.folder, {"slots": 3}, self.path, 0, lambda line: None)
        for slot in held:
            slot.close()

    def test_atomic_load_releases_partial_allocation(self):
        held, _ = self.admission.try_slot(self.folder, 2, self.path)
        self.addCleanup(held.close)
        with self.assertRaises(self.admission.Refused):
            self.admission.acquire_run(self.folder, {"slots": 3}, self.path, 0, lambda line: None, load=True)
        available, _ = self.admission.try_slot(self.folder, 1, self.path)
        self.assertIsNotNone(available, "waiting load retained a partial allocation")
        available.close()

    def test_cancel_or_timeout_waiting_qa_releases_intent_without_releasing_running_jobs(self):
        held = [self.admission.try_slot(self.folder, number, self.path, kind)[0]
                for kind, number in (("reviewer", 1), ("slot", 1), ("slot", 2))]
        for item in held:
            self.addCleanup(item.close)
        program = ("import importlib.util,os,signal,sys\n" +
            "s=importlib.util.spec_from_file_location('admission',sys.argv[1]);m=importlib.util.module_from_spec(s);s.loader.exec_module(m)\n" +
            "for n in m.STOPPING: signal.signal(n,m.terminated)\n" +
            "f=m.open_folder(sys.argv[2])\n" +
            "try: m.acquire_run(f,{'slots':3},sys.argv[2],int(sys.argv[3]),m.say,reviewer=True)\n" +
            "except m.Refused: sys.exit(3)\n")
        for stopped in (2, 15, 9, None):
            with self.subTest(signal=stopped):
                log = Path(self.tmp.name) / "wait.log"
                with open(log, "w") as output:
                    process = subprocess.Popen([sys.executable, "-I", "-B", "-c", program,
                        str(HERE.parent / "heavy-lock.py"), self.path, "1" if stopped is None else "10"],
                        stdout=output, stderr=output)
                    try:
                        deadline = time.monotonic() + 5
                        while "waiting up to" not in log.read_text():
                            self.assertLess(time.monotonic(), deadline)
                            time.sleep(.01)
                        with self.admission.guard_file(self.folder, self.path, "qa-intent") as intent:
                            with self.assertRaises(BlockingIOError):
                                fcntl.flock(intent, fcntl.LOCK_SH | fcntl.LOCK_NB)
                        if stopped is not None:
                            process.send_signal(stopped)
                        process.wait(timeout=5)
                    finally:
                        if process.poll() is None:
                            process.kill()
                        process.wait()
                with self.admission.guard_file(self.folder, self.path, "qa-intent") as intent:
                    fcntl.flock(intent, fcntl.LOCK_SH | fcntl.LOCK_NB)
                for kind, number in (("reviewer", 1), ("slot", 1), ("slot", 2)):
                    self.assertIsNone(self.admission.try_slot(self.folder, number, self.path, kind)[0])

    def test_guard_files_refuse_links_and_nonregular_files(self):
        target = Path(self.tmp.name) / "target"
        target.write_text("untouched")
        guard = Path(self.path) / "qa-intent"
        for kind in ("link", "fifo", "directory"):
            with self.subTest(kind=kind):
                if kind == "link":
                    guard.symlink_to(target)
                elif kind == "fifo":
                    os.mkfifo(guard)
                else:
                    guard.mkdir()
                try:
                    with self.assertRaises(self.admission.Failure):
                        self.admission.acquire_run(self.folder, {"slots": 3}, self.path, 0, lambda line: None)
                    self.assertEqual("untouched", target.read_text())
                finally:
                    guard.rmdir() if kind == "directory" else guard.unlink()


class DiscoveryTests(TestCase):
    def test_repeated_proofs_discover_interpreters_once_but_recheck_process_identity(self):
        spec = importlib.util.spec_from_file_location("wrapper", HERE.parent / CONFIGURED_SCRIPT)
        wrapper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(wrapper)
        image = "/verified/python"
        script = str(HERE.parent / "qa-matrix.py")
        args = [image, "-I", "-B", "-X", "pycache_prefix=/nonexistent/qa-matrix-no-bytecode", script,
                "--native-matrix", "12"]
        child = (image, args, 200, 10, None)
        prefix = ["/usr/bin/lockf", "-k", "-t", "0"]
        broker = (os.path.realpath(prefix[0]), prefix + ["/private/witness"] + args, 300, 20, None)
        reads = []

        def inspect(pid, descriptor=None):
            reads.append(pid)
            return child if pid == 100 else broker

        with mock.patch.object(sys, "platform", "darwin"), \
                mock.patch("os.path.isfile", return_value=True), \
                mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout=image + "\n")) as discover:
            for _ in range(3):
                admission = wrapper.lock_module()
                with mock.patch.object(admission, "native_process", side_effect=inspect):
                    self.assertIsNotNone(admission.native_launch(100, script, "--native-matrix", "qa-matrix"))
            self.assertEqual([100, 200, 200, 100] * 3, reads, "each proof must recheck both lifetimes")
            self.assertEqual(["/opt/homebrew/bin/python3"],
                             [call.args[0][0] for call in discover.call_args_list],
                             "resolve the needed installation once, without starting the unused runtime")

    def test_discovery_stops_after_the_requested_fixed_runtime_is_verified(self):
        spec = importlib.util.spec_from_file_location("admission", HERE.parent / "heavy-lock.py")
        admission = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(admission)
        images = {"/opt/homebrew/bin/python3": "/brew/python", "/usr/bin/python3": "/apple/python"}
        with mock.patch.object(sys, "platform", "darwin"), mock.patch("os.path.isfile", return_value=True), \
                mock.patch("subprocess.run", side_effect=lambda command, **kwargs:
                           mock.Mock(returncode=0, stdout=images[command[0]] + "\n")) as discover:
            for candidate, expected, paths in (
                    (None, {"/brew/python"}, ["/opt/homebrew/bin/python3"]),
                    ("/apple/python", {"/brew/python", "/apple/python"}, list(images)),
                    ("/brew", {"/brew/python", "/apple/python"}, list(images))):
                with self.subTest(candidate=candidate):
                    discover.reset_mock()
                    self.assertEqual(expected, admission.trusted_interpreters(candidate))
                    self.assertEqual(paths, [call.args[0][0] for call in discover.call_args_list])
            discover.reset_mock()
            for candidate in (None, "/apple/python", "/brew"):
                admission.trusted_interpreters(candidate)
            discover.assert_not_called()

    def test_discovery_retains_the_system_runtime_when_the_preferred_installation_is_absent(self):
        spec = importlib.util.spec_from_file_location("admission", HERE.parent / "heavy-lock.py")
        admission = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(admission)
        with mock.patch.object(sys, "platform", "darwin"), \
                mock.patch("os.path.isfile", side_effect=lambda path: path == "/usr/bin/python3"), \
                mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout="/apple/python\n")) as discover:
            self.assertEqual({"/apple/python"}, admission.trusted_interpreters())
            self.assertEqual(["/usr/bin/python3"], [call.args[0][0] for call in discover.call_args_list])


class NativeProofTests(GuardCase):
    def test_native_launch_rejects_forged_execution_and_lifetime_changes(self):
        prefix = self.admission.native_prefix()
        image = "/verified/python"
        script = str(HERE.parent / "qa-matrix.py")
        args = [image, "-I", "-B", "-X", "pycache_prefix=/nonexistent/qa-matrix-no-bytecode", script,
                "--native-matrix", "12"]
        child = (image, args, 200, 10, None)
        broker = (os.path.realpath(prefix[0]), prefix + ["/private/witness"] + args, 300, 20, None)
        variants = {
            "child image": (("/untrusted/python", args, 200, 10, None), broker),
            "broker image": (child, ("/fake/broker", broker[1], 300, 20, None)),
            "python command": ((image, [image, "-c", "pass"], 200, 10, None), broker),
            "argv suffix": ((image, args + ["extra"], 200, 10, None), broker),
            "broker prefix": (child, (broker[0], ["fake"] + broker[1][1:], 300, 20, None)),
            "script": (child, (broker[0], broker[1][:10] + ["/other/qa-matrix.py"] + broker[1][11:], 300, 20, None)),
            "missing isolation": (child, (broker[0], broker[1][:6] + broker[1][7:], 300, 20, None)),
        }
        with mock.patch.object(self.admission, "trusted_interpreters",
                               side_effect=lambda candidate=None: {image} if candidate == image else set()):
            for name, values in variants.items():
                with self.subTest(case=name), mock.patch.object(self.admission, "native_process",
                        side_effect=lambda pid, descriptor=None: values[0] if pid == 100 else values[1]):
                    self.assertIsNone(self.admission.native_launch(100, script, "--native-matrix", "qa-matrix"))
            with mock.patch.object(self.admission, "native_process", side_effect=[child, broker, broker,
                    (image, args, 200, 11, None)]):
                self.assertIsNone(self.admission.native_launch(100, script, "--native-matrix", "qa-matrix"))
            with mock.patch.object(self.admission, "native_process", side_effect=[child, broker,
                    (broker[0], broker[1], 300, 21, None)]):
                self.assertIsNone(self.admission.native_launch(100, script, "--native-matrix", "qa-matrix"))
            with mock.patch.object(self.admission, "native_process",
                    side_effect=lambda pid, descriptor=None: child if pid == 100 else broker):
                self.assertIsNotNone(self.admission.native_launch(100, script, "--native-matrix", "qa-matrix"))

    def test_inherited_collection_rejects_missing_duplicate_or_foreign_slots(self):
        spec = importlib.util.spec_from_file_location("wrapper", HERE.parent / CONFIGURED_SCRIPT)
        wrapper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(wrapper)
        with tempfile.TemporaryFile(mode="w+") as first_file, tempfile.TemporaryFile(mode="w+") as second_file:
            first = "%d:123:/slot-1" % first_file.fileno()
            second = "%d:123:/slot-2" % second_file.fileno()
            variants = ([], "text", [first, first], [first, second, second], [second],
                        [first, "%d:456:/slot-2" % second_file.fileno()], [first, 1])
            with mock.patch.dict(os.environ, {"HEAVY_LOCK_HOLDER": first}), \
                    mock.patch.object(wrapper, "holds_proof", return_value=True), \
                    mock.patch.object(wrapper, "lock_module", return_value=mock.Mock(Failure=RuntimeError,
                        expected_slots=mock.Mock(return_value={"slot-1", "slot-2"}))):
                for proofs in variants:
                    with self.subTest(proofs=proofs):
                        first_file.seek(0)
                        first_file.truncate()
                        json.dump({"holders": proofs}, first_file)
                        first_file.flush()
                        with self.assertRaises(wrapper.Failure), wrapper.inherited_slots():
                            self.fail("invalid descriptor collection was accepted")
                first_file.seek(0)
                first_file.truncate()
                json.dump({"holders": [first, second]}, first_file)
                first_file.flush()
                with wrapper.inherited_slots() as held:
                    self.assertEqual([first_file.fileno(), second_file.fileno()], [f.fileno() for f in held])
            with mock.patch.dict(os.environ, {"HEAVY_LOCK_HOLDER": first}), \
                    mock.patch.object(wrapper, "holds_proof", return_value=False), \
                    self.assertRaises(wrapper.Failure), wrapper.inherited_slots():
                self.fail("unauthenticated descriptor collection was accepted")


if __name__ == "__main__":
    main()
