import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.promotion_rebuild import drop_messages


class MatrixDropNoticeTests(unittest.TestCase):
    def test_rejected_member_gets_its_failing_command_and_output_from_the_verified_prefix(self):
        with TemporaryDirectory() as folder:
            storage = Path(folder)
            prefix = "a" * 40
            train = {"pr": 93, "base": "b" * 40, "head": "d" * 40}
            member = {"pr": 440, "issue": 413, "head": "c" * 40}
            record = {"included": [member], "train": "train/current"}
            output = save_bytes(storage, b"schema check failed\n")
            def measured(head):
                body = f"Matrix\n## schema\n- Head: {head}\n- Command: make schema\n- Output: schema.log\n"
                report = save_bytes(storage, body.encode())
                result = {"pr": 93, "base": train["base"], "head": prefix, "rows": {"schema": "FAIL"},
                          "files": {"evidence.md": report, "schema.log": output}}
                return save_bytes(storage, json.dumps(result).encode())
            drop = dict(member, test="test-schema", row="schema", failing=measured(prefix))
            candidate = {"next": "drop-matrix-failure", "matrixDrop": drop}
            notices = drop_messages(record, train, candidate, storage)
            self.assertEqual(set(notices), {"440"})
            notice = notices["440"]
            self.assertEqual((notice["issue"], notice["head"], notice["reason"]), (413, member["head"], "matrix"))
            for detail in (prefix, "test-schema", "make schema", "schema check failed"):
                self.assertIn(detail, notice["message"])
            drop["failing"] = measured(train["head"])
            with self.assertRaisesRegex(Refused, "different failing prefix"):
                drop_messages(record, train, candidate, storage)
