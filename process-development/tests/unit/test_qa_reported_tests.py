"""Only well-formed, regular, receipt-matching test reports count as observed QA commands."""
import json
import os
from pathlib import Path
import tempfile
import unittest

from kit.runtime.qa_progress import reported_tests

RECEIPT = "a" * 64
RUN = "12345678-1234-1234-1234-123456789abc"


class ReportedTestsTests(unittest.TestCase):
    def test_malformed_foreign_and_non_regular_reports_are_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            area = Path(tmp)
            outbox = area / "outbox"
            outbox.mkdir()

            def write(name, row):
                (outbox / name).write_text(row if isinstance(row, str) else json.dumps(row))
            good = dict(receipt=RECEIPT, run=RUN, pid=7, state="running")
            write(f"test-{RUN}.json", good)
            other = "87654321-4321-4321-4321-cba987654321"
            write("test-not-a-uuid.json", dict(good, run="not-a-uuid"))
            write(f"test-{other}.json", dict(good, run=RUN))
            for index, change in enumerate((dict(receipt="b" * 64), dict(pid=0), dict(pid="7"), dict(pid=True), dict(state="done"))):
                write(f"test-{index:08x}-0000-0000-0000-{index:012x}.json", dict(good, run=f"{index:08x}-0000-0000-0000-{index:012x}", **change))
            write("test-aaaaaaaa-0000-0000-0000-000000000000.json", "not json")
            write("test-bbbbbbbb-0000-0000-0000-000000000000.json", "[1, 2]")
            os.mkfifo(outbox / "test-cccccccc-0000-0000-0000-000000000000.json")
            (outbox / "test-dddddddd-0000-0000-0000-000000000000.json").symlink_to(outbox / f"test-{RUN}.json")
            self.assertEqual(list(reported_tests(area, RECEIPT)), [good])
            exited = dict(good, state="exited")
            write(f"test-{RUN}.json", exited)
            self.assertEqual(list(reported_tests(area, RECEIPT)), [exited])
            self.assertEqual(list(reported_tests(area / "missing", RECEIPT)), [])


if __name__ == "__main__":
    unittest.main()
