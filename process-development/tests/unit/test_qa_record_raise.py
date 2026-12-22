"""When the completion check raises a stale QA record: before the Task's first completion on a head, or when a delivery
review answered Not Ready on a finished Task; never again on a head QA already answered, never on a finished Task that
a train, a flag or a moved base measures again."""
import tempfile
import unittest

from qa_record_support import CLEAN,STALE,completion,HEAD


class RaisedWhenTests(unittest.TestCase):
    def test_a_finished_task_measured_again_by_any_other_caller_is_not_sent_to_qa(self):
        for status in ("Complete","Ready"):
            with self.subTest(status), tempfile.TemporaryDirectory() as tmp:
                result,write,_ = completion(STALE,tmp,status=status)
                # The real QA gate check holds a record with a pending row, whoever measures it.
                self.assertEqual((result["next"],result["failed"]),("resolve-task-gates",["qa"]))
                write.assert_not_called()
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(completion(CLEAN,tmp,status="Complete")[0]["next"],"complete")

    def test_a_finished_task_whose_review_answered_not_ready_raises_the_record_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            result,_,_ = completion(STALE,tmp,status="Complete",qa_record=True)
            self.assertEqual((result["next"],result["rows"]),("refresh-qa-record",["typecheck","lint","G1"]))

    def test_a_head_whose_record_was_raised_once_is_never_raised_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            result,write,_ = completion(STALE,tmp,task=dict(qaRecordRaised=HEAD))
            self.assertEqual((result["next"],result["failed"]),("resolve-task-gates",["qa"]))
            write.assert_not_called()
        with tempfile.TemporaryDirectory() as tmp:
            result,_,_ = completion(STALE,tmp,status="Complete",qa_record=True,task=dict(qaRecordRaised="b"*40))
            self.assertEqual(result["next"],"refresh-qa-record")


class ReadyTests(unittest.TestCase):
    def test_a_task_the_tracker_shows_as_ready_on_this_head_is_never_pulled_back_for_its_record(self):
        for status in ("Ready","Complete"):
            with self.subTest(status), tempfile.TemporaryDirectory() as tmp:
                result,write,_ = completion(STALE,tmp,status=status,qa_record=True,task=dict(gateRechecked="rv"))
                self.assertEqual(result["next"],"resolve-task-gates" if status=="Ready" else "refresh-qa-record")
                write.assert_not_called()


class GateCheckTests(unittest.TestCase):
    def test_a_description_the_qa_gate_check_fails_only_for_its_pending_rows_goes_to_qa_not_to_the_gates(self):
        pending = STALE.replace("BLOCKED: hosted CI pending publication","PENDING-PUBLICATION")
        with tempfile.TemporaryDirectory() as tmp:
            result,write,_ = completion(pending,tmp)
            self.assertEqual((result["next"],result["rows"]),("refresh-qa-record",["typecheck","lint","G1"]))
            write.assert_not_called()
        with tempfile.TemporaryDirectory() as tmp:
            result,_,_ = completion(STALE,tmp,task=dict(qaRecordRaised=HEAD))
            self.assertEqual((result["next"],result["failed"]),("resolve-task-gates",["qa"]))
