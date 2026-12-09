import json
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from kit.runtime.qa_progress import reported_tests


class QaCommandReportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.outbox = self.root / "outbox"
        self.outbox.mkdir()
        self.receipt = "a" * 64

    def write(self, **changes):
        run = str(uuid4())
        row = dict(receipt=self.receipt, state="running", pid=413, run=run)
        row.update(changes)
        (self.outbox / f"test-{run}.json").write_text(json.dumps(row))
        return row

    def test_progress_belongs_to_both_the_original_qa_assignment_and_its_exact_command_run(self):
        valid = self.write()
        self.write(receipt="b" * 64)
        self.write(run=str(uuid4()))
        self.assertEqual(list(reported_tests(self.root, self.receipt)), [valid])

    def test_corrupt_or_partial_worker_output_does_not_hide_another_completed_command(self):
        (self.outbox / f"test-{uuid4()}.json").write_text('{"run":')
        complete = self.write(state="exited")
        self.assertEqual(list(reported_tests(self.root, self.receipt)), [complete])

    def test_an_invalid_process_id_or_unrecognized_state_cannot_count_as_running_qa(self):
        self.write(pid=True)
        self.write(pid=0)
        self.write(state="approved")
        self.assertEqual(list(reported_tests(self.root, self.receipt)), [])
