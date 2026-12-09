import json
import tempfile
import unittest
import uuid
from pathlib import Path

from kit.runtime.qa_progress import reported_tests


class QaTestReportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.area = Path(temp.name)
        self.outbox = self.area / "outbox"
        self.outbox.mkdir()
        self.receipt = "a" * 64

    def write(self, **fields):
        ident = str(uuid.uuid4())
        row = dict(run=ident, receipt=self.receipt, state="running", pid=52)
        row.update(fields)
        path = self.outbox / f"test-{ident}.json"
        path.write_text(json.dumps(row))
        return row

    def test_qa_observes_each_running_or_exited_test_for_its_own_assignment(self):
        running = self.write()
        finished = self.write(state="exited", exit=0)
        self.write(receipt="b" * 64)
        self.assertCountEqual(reported_tests(self.area,self.receipt), [running, finished])

    def test_a_report_must_identify_its_run_and_actual_process_before_it_counts(self):
        self.write(run=str(uuid.uuid4()))
        self.write(pid=True)
        self.write(pid=0)
        self.write(state="queued")
        self.assertEqual(list(reported_tests(self.area,self.receipt)), [])

    def test_a_partially_written_report_does_not_hide_another_completed_test(self):
        path = self.outbox / f"test-{uuid.uuid4()}.json"
        path.write_text('{"state":')
        finished = self.write(state="exited", exit=1)
        self.assertEqual(list(reported_tests(self.area,self.receipt)), [finished])
