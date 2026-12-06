import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import Mock,patch

from kit.runtime.dispatch import Refused
from kit.runtime.promotion_matrix import archive_evidence, measured_rows, snapshot_matrix


class PromotionEvidenceTests(unittest.TestCase):
    def test_an_uncommissioned_native_matrix_never_runs_in_the_linux_container(self):
        binding = dict(branch="main", matrixExecutor={"kind":"macos","image":"sha256:"+"a"*64})
        train = dict(pr=17, head="b"*40, base="c"*40)
        with patch("kit.runtime.promotion_matrix.run_container") as linux:
            with self.assertRaisesRegex(Refused, "commissioned isolated executor"):
                snapshot_matrix(binding, ".", train, binding["matrixExecutor"]["image"], ["gate"], None)
            linux.assert_not_called()

    def test_offline_train_and_probe_pass_fixture_options_to_native_supervisor(self):
        scripts = Path(__file__).resolve().parents[2]/"kit/scripts"
        with tempfile.TemporaryDirectory() as tmp:
            copied = Path(tmp)/"scripts"
            shutil.copytree(scripts,copied)
            (copied/"heavy-lock.py").write_text(
                'import json\ndef supervised(args,env,path):\n'
                '    print(json.dumps([args,json.loads(env["PROCESS_MATRIX_PROMOTION"]),'
                'json.loads(env["QA_MATRIX_ADAPTER_OPTIONS"])]))\n    return 0\n')
            base,head = "a"*40,"b"*40
            pairs = [["--pool","pool-1"],["--worker-metadata","/private/w.json"],
                     ["--repository-metadata","/private/r.json"]]
            for mode,selection in [("--offline-train",[]),("--offline-probe",["sql"])]:
                with self.subTest(mode=mode):
                    args = [mode,"main",base,head,"12",*selection,*[word for pair in pairs for word in pair]]
                    result = subprocess.run([copied/"qa-matrix.sh",*args],
                                            text=True,capture_output=True,timeout=10)
                    self.assertEqual(result.returncode,0,result.stderr)
                    self.assertEqual(json.loads(result.stdout),[["12"],["main",base,head,*selection],pairs])

    def test_hosted_matrix_receipt_requires_the_same_pr_head_before_and_after_reading_checks(self):
        from kit.runtime.promotion_matrix import scanning_receipt
        train=dict(pr=12,base="b"*40,head="a"*40)
        identity=dict(headRefOid=train["head"],baseRefOid=train["base"],headRepository=dict(nameWithOwner="example/repo"))
        output="Analyze (python)\tpass\t1m\n"
        observed=Mock(returncode=0,stdout=output)
        read=Mock(side_effect=[identity,identity])
        result=scanning_receipt("example/repo",train,read=read,run=Mock(return_value=observed))
        self.assertEqual((result["pr"],result["head"],result["base"],result["output"]),(12,train["head"],train["base"],output))
        with self.assertRaises(Refused):
            scanning_receipt("example/repo",train,read=Mock(side_effect=[identity,dict(identity,headRefOid="f"*40)]),
                             run=Mock(return_value=observed))

    def test_matrix_bounds_scratch_swap_and_the_disk_evidence_file(self):
        class Inspected(Exception):
            pass

        def create_bundle(argv, **kwargs):
            Path(argv[argv.index("create") + 1]).touch()

        def inspect(argv, image, command, *, wait_timeout=3600):
            self.assertEqual(wait_timeout,7200)
            self.assertIn("--tmpfs=/var/tmp:rw,exec,nosuid,nodev,mode=1777,size=3221225472", argv)
            self.assertIn("--ulimit=fsize=2147483648:2147483648", argv)
            self.assertIn("--memory-swap=5g", argv)
            self.assertNotIn("type=volume,destination=/var/tmp",argv)
            self.assertIn("--memory=3g", argv)
            self.assertIn("--pids-limit=256", argv)
            self.assertIn("--cpus=1", argv)
            self.assertIn("--network=none", argv)
            self.assertNotIn("--tmpfs=/work:rw,exec,nosuid,nodev,mode=1777", argv)
            raise Inspected

        train = dict(pr=17, head="a"*40, base="b"*40)
        policy = dict(prMetadata=dict(requiredChecks=[dict(name="browser-*",source="qa-row",kind="e2e")]))
        for row in ("gate","browser-chromium"):
            with self.subTest(row=row), patch("kit.runtime.promotion_matrix.subprocess.run", side_effect=create_bundle), \
                    patch("kit.runtime.promotion_matrix.git", return_value=json.dumps(policy)) as read, \
                    patch("kit.runtime.promotion_matrix.run_container", side_effect=inspect), self.assertRaises(Inspected):
                snapshot_matrix({"branch":"main"}, ".", train, "sha256:"+"f"*64, [row], None)
            read.assert_called_once_with(".", "show", train["base"]+":.process/project.json")

    def test_wrong_base_or_omitted_row_invalidates_evidence(self):
        train = dict(pr=17,head="a"*40,base="b"*40)
        text = f'# QA matrix evidence\n\nPR 17 at head {train["head"]}.\nMatrix from base {train["base"]}.\n\n## unit\n- Result: PASS\n'
        self.assertEqual(measured_rows(text,train,["unit"]),{"unit":"PASS"})
        for changed,rows in [(dict(train,base="c"*40),["unit"]),(train,["unit","sql"])]:
            with self.assertRaises(Refused):
                measured_rows(text,changed,rows)

    def test_archive_rejects_links_and_traversal_without_extracting(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)/"result.tar"
            for name,kind in [("../outside",tarfile.REGTYPE),("link",tarfile.SYMTYPE)]:
                with tarfile.open(target,"w") as file:
                    info = tarfile.TarInfo(name)
                    info.type = kind
                    file.addfile(info,io.BytesIO())
                with self.assertRaises(Refused):
                    archive_evidence(target,lambda data:hashlib.sha256(data).hexdigest())
