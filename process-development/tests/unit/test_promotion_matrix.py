import hashlib
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import Mock,patch

from kit.runtime.dispatch import Refused
from kit.runtime.promotion_matrix import archive_evidence, measured_rows, snapshot_matrix


class PromotionEvidenceTests(unittest.TestCase):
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

        def inspect(argv, image, command):
            self.assertIn("--tmpfs=/var/tmp:rw,exec,nosuid,nodev,mode=1777,size=2147483648", argv)
            self.assertIn("--ulimit=fsize=2147483648:2147483648", argv)
            self.assertIn("--memory-swap=4g" if browser else "--memory-swap=2g", argv)
            self.assertNotIn("type=volume,destination=/var/tmp",argv)
            self.assertIn("--memory=2g" if browser else "--memory=1g", argv)
            self.assertIn("--pids-limit=256" if browser else "--pids-limit=64", argv)
            self.assertIn("--cpus=1", argv)
            self.assertIn("--network=none", argv)
            self.assertNotIn("--tmpfs=/work:rw,exec,nosuid,nodev,mode=1777", argv)
            raise Inspected

        train = dict(pr=17, head="a"*40, base="b"*40)
        policy = dict(prMetadata=dict(requiredChecks=[dict(name="browser-*",source="qa-row",kind="e2e")]))
        for row, browser in [("unit",False),("browser-chromium",True)]:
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
