import hashlib
import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.promotion_matrix import matrix_storage, snapshot_matrix
from kit.runtime.build_checks import run_container
from kit.runtime.dispatch import Refused
from kit.runtime.worker import worker_argv
from kit.runtime.promotion_record import matrix_record
from kit.runtime.promotion_baseline import compare_baseline,isolate_matrix_failure
from kit.runtime.plans import save_bytes
from kit.runtime.train_source import train_source


class PromotionMatrixTests(unittest.TestCase):
    def test_matrix_worker_reaps_an_exited_orphan(self):
        image = subprocess.check_output(
            ["docker", "image", "inspect", "--format", "{{.Id}}", "process-vetting-native-director:disposable"],
            text=True,
        ).strip()
        # The shell exits before its child. PID 1 must collect that child.
        probe = """
import pathlib, subprocess, time
pid = subprocess.check_output(["sh", "-c", "sleep 0.2 >/dev/null 2>&1 & echo $!"], text=True).strip()
status = pathlib.Path("/proc") / pid / "stat"
deadline = time.monotonic() + 3
while status.exists() and time.monotonic() < deadline:
    time.sleep(0.05)
if status.exists():
    raise SystemExit(status.read_text())
"""
        command = ["python3", "-c", probe]
        code, output = run_container(worker_argv(image, command, matrix=True), image, command)
        self.assertEqual(code, 0, output.decode())

    def test_offline_worker_records_controller_scanning_output_for_its_exact_pr(self):
        image = subprocess.check_output(["docker","image","inspect","--format","{{.Id}}",
                                         "process-vetting-native-director:disposable"],text=True).strip()
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            def git(*args):
                return subprocess.check_output(["git","-C",root,*args],text=True).strip()
            git("init","-qb","main","--template=")
            config=root/".process/project.json"
            config.parent.mkdir()
            config.write_text(json.dumps(dict(repository=dict(slug="example/repo",defaultBranch="main"),
                              director=dict(settings=dict(memoryFloorGiB=0)),
                              matrix=[dict(id="codeql",command=["gh","pr","checks","<pr number>"])])))
            git("add",".")
            git("-c","user.name=fixture","-c","user.email=fixture@localhost","commit","-qm","Scanning policy")
            head=git("rev-parse","HEAD")
            for ref in ("refs/pull/7/head","refs/remotes/origin/main"):
                git("update-ref",ref,head)
            binding=dict(slug="example/repo",branch="main")
            train=dict(pr=7,base=head,head=head)
            output="Analyze (python)\tpass\t3s\n"
            with patch("kit.runtime.promotion_matrix.scanning_receipt",return_value=dict(train,exit=0,output=output)):
                result=snapshot_matrix(binding,root,train,image,["codeql"],lambda data:save_bytes(root/"evidence",data))
            self.assertEqual(result["rows"],{"codeql":"PASS"})
            self.assertEqual(result["files"]["codeql.log"],hashlib.sha256(output.encode()).hexdigest())
            for observed in ("Analyze (python)\tpending\t0\n","Analyze (python)\tfail\t2s\n"):
                with patch("kit.runtime.promotion_matrix.scanning_receipt",return_value=dict(train,exit=1,output=observed)), \
                        patch("kit.runtime.promotion_matrix.run_container") as launch,self.assertRaises(Refused):
                    snapshot_matrix(binding,root,train,image,["codeql"],None)
                launch.assert_not_called()

    def test_storage_limits_stop_worker_writes_before_the_container_exits(self):
        image = subprocess.check_output(["docker","image","inspect","--format","{{.Id}}",
                                         "process-vetting-native-director:disposable"],text=True).strip()
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)/"result.tar"
            output.touch(mode=0o666)
            output.chmod(0o666)
            script = """
set -eu
dd if=/dev/zero of=/var/tmp/first bs=1M count=6 2>/dev/null
if dd if=/dev/zero of=/var/tmp/second bs=1M count=6 2>/tmp/scratch-error; then exit 10; fi
grep -q 'No space left' /tmp/scratch-error
trap '' XFSZ
if dd if=/dev/zero of=/result.tar bs=1M count=12 2>/tmp/file-error; then exit 11; fi
grep -q 'File too large' /tmp/file-error
"""
            argv = worker_argv(image,["sh","-c",script],matrix=True)
            index = argv.index(image)
            with patch("kit.runtime.promotion_matrix.MATRIX_SCRATCH_BYTES",8*1024**2), \
                    patch("kit.runtime.promotion_matrix.MATRIX_FILE_BYTES",8*1024**2):
                argv[index:index] = matrix_storage(output)
            code, log = run_container(argv,image,["sh","-c",script],wait_timeout=60)
            self.assertEqual(code,0,log)
            self.assertEqual(output.stat().st_size,8*1024**2)

    def test_native_matrix_measures_base_policy_against_train_head(self):
        image = subprocess.check_output(["docker","image","inspect","--format","{{.Id}}",
                                         "process-vetting-native-director:disposable"],text=True).strip()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def git(*args):
                return subprocess.check_output(["git","-C",root,*args],text=True).strip()
            git("init","-qb","main","--template=")
            git("config","user.name","fixture")
            git("config","user.email","fixture@localhost")
            git("remote","add","origin",root.as_uri())
            config = root/".process/project.json"
            config.parent.mkdir()
            binding = dict(branch="main",root=str(root),slug="example/repo")
            registration = dict(repository=dict(slug=binding["slug"],defaultBranch="main"),
                                director=dict(settings=dict(memoryFloorGiB=0)),
                                baselineCompare=dict(qaMatrix="qa-matrix.sh",bugLabel="bug"),labels=dict(type=["bug"]))
            config.write_text(json.dumps(dict(registration,matrix=[dict(id="check",command=["bash","check.sh"],
                                   failures=dict(parser="unittest",path="check.log"))])))
            check_base = ('set -e\ngit rev-parse --verify refs/remotes/origin/main\n'
                          'git show refs/remotes/origin/main:.process/project.json | '
                          'cmp - /tmp/train-source/.process/project.json\n'
                          'test -z "${PROCESS_MATRIX_EXPECTED_HEAD+x}${PROCESS_MATRIX_PROMOTION+x}"\n')
            (root/"check.sh").write_text(check_base+"/run/process-kit/bin/process --help >/dev/null\necho measured-default-branch\n")
            git("add",".")
            git("commit","-qm","Base policy")
            base = git("rev-parse","HEAD")
            git("switch","-qc","train")
            (root/"check.sh").write_text(check_base+"echo measured-intermediate-prefix\n")
            git("commit","-qam","First candidate")
            prefix = git("rev-parse","HEAD")
            config.write_text(json.dumps(dict(registration,matrix=[dict(id="replacement",command=["false"])])))
            (root/"check.sh").write_text(check_base+"echo measured-train\necho 'FAIL: test_label (ui.Label)'\nexit 17\n")
            git("add",".")
            git("commit","-qm","Train changes")
            train = dict(pr=7,head=git("rev-parse","HEAD"),base=base)
            git("update-ref","refs/pull/7/head",train["head"])
            source = train_source(root/"cache",binding,train)
            logs = {}
            def archive(data):
                digest = hashlib.sha256(data).hexdigest()
                logs[digest] = data
                return digest
            result = snapshot_matrix(binding,source,train,image,["check"],archive)
            self.assertEqual(result["exit"],1)
            self.assertIn(b"measured-train",logs[result["files"]["check.log"]])
            self.assertIn(b"- Exit: 17",logs[result["files"]["evidence.md"]])
            comparison = snapshot_matrix(binding,source,train,image,["check"],archive,baseline=True)
            self.assertEqual((comparison["head"],comparison["rows"]),(base,{"check":"PASS"}))
            self.assertIn(b"measured-default-branch",logs[comparison["files"]["check.log"]])
            probe = snapshot_matrix(binding,source,train,image,["check"],archive,prefix=prefix)
            self.assertEqual((probe["head"],probe["rows"]),(prefix,{"check":"PASS"}))
            self.assertIn(b"measured-intermediate-prefix",logs[probe["files"]["check.log"]])
            for run in (result,comparison,probe):
                self.assertIn(base.encode(),logs[run["files"]["check.log"]].splitlines())
            self.assertEqual(subprocess.check_output(["git","-C",source,"rev-parse","refs/pull/7/head"],
                                                     text=True).strip(),train["head"])
            storage = root/"archived"
            for data in logs.values():
                save_bytes(storage,data)
            record = dict(evidence=save_bytes(storage,json.dumps(result).encode()))
            decision = compare_baseline(binding,source,train,image,record,storage)
            self.assertEqual(decision["verdict"],"blocked")
            self.assertEqual(decision["rows"][0]["verdict"],"TRAIN-ONLY")
            self.assertEqual(decision["rows"][0]["tests"],["ui.Label.test_label"])
            candidates = dict(base=base,head=train["head"],included=[
                dict(head=prefix,pr=2,issue=20),dict(head=train["head"],pr=3,issue=30)])
            prepared = dict(matrix=record,baseline=dict(evidence=save_bytes(storage,json.dumps(decision).encode())))
            announcements=io.StringIO()
            def measured(*args,**kwargs):
                self.assertRegex(announcements.getvalue(),r"^At most 1 row runs? for this bisection; estimated [0-9.]+ minutes\.\n$")
                return snapshot_matrix(*args,**kwargs)
            with contextlib.redirect_stderr(announcements):
                isolated = isolate_matrix_failure(binding,source,train,image,prepared,lambda *_:candidates,storage,measured)
            self.assertEqual(isolated["next"],"drop-matrix-failure")
            self.assertEqual((isolated["matrixDrop"]["pr"],isolated["matrixDrop"]["test"]),(3,"ui.Label.test_label"))
            (root/"check.sh").write_text("echo measured-again\n")
            git("commit","-qam","Fix the train check")
            head = git("rev-parse","HEAD")
            git("update-ref","refs/pull/7/head",head)
            cli = Path(__file__).resolve().parents[2]/"kit/bin/process-job"
            delivered = subprocess.run([cli,"verify-matrix","--project",root,"--pr","7","--base",base,
                                        "--head",head,"--image",image,"--evidence-dir",root/"reports"],
                                       capture_output=True,text=True)
            self.assertEqual(delivered.returncode,0,delivered.stderr)
            verified = json.loads(delivered.stdout)
            self.assertEqual(verified["rows"],{"check":"PASS"})
            self.assertEqual(verified["head"],head)
            archive = root/"reports"
            receipt = dict(evidence=save_bytes(archive,json.dumps(verified).encode()),rows=verified["rows"])
            prepared = dict(rows=["check"],matrix=receipt)
            record = dict(head=head,base=base,runs=[])
            measured = matrix_record(record,dict(train,head=head),prepared,archive)
            self.assertEqual(measured["matrix"][0]["result"],"PASS")
            self.assertGreaterEqual(measured["matrix"][0]["seconds"],0)
            self.assertEqual(measured["runs"][0]["commands"][0]["exit"],0)
            self.assertEqual(matrix_record(measured,dict(train,head=head),prepared,archive),measured)
