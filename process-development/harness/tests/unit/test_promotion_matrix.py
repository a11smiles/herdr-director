import hashlib
import io
from pathlib import Path
import tarfile
import tempfile
import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.promotion_matrix import archive_evidence, measured_rows


class PromotionEvidenceTests(unittest.TestCase):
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
