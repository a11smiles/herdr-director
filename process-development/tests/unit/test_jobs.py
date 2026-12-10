import unittest
from kit.runtime.jobs import collect_delivery_queue,start_slot,finish_slot,Refused
from unittest.mock import Mock
from test_effects import MemoryStore


class JobSlots(unittest.TestCase):
    def test_only_a_fully_empty_review_queue_completes_without_external_work(self):
        store = MemoryStore()
        store.state["owner"] = {"machine":"m","terminal":"t1"}
        def check(job, issues):
            slot = f"r/{job}/2026-12-03T06:00:00+00:00"
            read = Mock(return_value=dict(scanned=17,items=[dict(issue=i) for i in issues]))
            record = collect_delivery_queue(store,"m",1,job,slot,read)
            self.assertEqual(collect_delivery_queue(store,"m",1,job,slot,read),record)
            read.assert_called_once()
            self.assertEqual(record["issues"],issues)
            return record
        self.assertEqual(check("completed-work-review",[])["state"],"complete")
        self.assertEqual(check("train-build",[5,8])["state"],"reserved")
        with self.assertRaises(Refused):
            collect_delivery_queue(store,"other",1,"train-build","r/train-build/later",Mock())
    def test_once_per_slot_even_after_context_loss(self):
        db=MemoryStore();slot="r/build/2026-12-02T01:17:00Z"
        run=lambda: start_slot(db,1,"build",slot,{"build"})
        self.assertTrue(run()[0]);self.assertFalse(run()[0])
        finish_slot(db,1,slot,"verified");finish_slot(db,1,slot,"verified")
        self.assertFalse(run()[0])
        with self.assertRaises(Refused):finish_slot(db,1,slot,"other")
        with self.assertRaises(Refused):start_slot(db,1,"build","wrong",{"build"})
        with self.assertRaises(Refused):start_slot(db,1,"alien","r/alien/x",{"build"})

    def test_empty_ready_inventory_completes_build_without_opening_or_changing_a_train(self):
        store = MemoryStore()
        store.state["owner"] = {"machine":"m"}
        slot = "r/train-build/2026-12-03T06:17:00+00:00"
        load = Mock(return_value=dict(scanned=274,items=[]))
        result = collect_delivery_queue(store,"m",1,"train-build",slot,load)
        self.assertEqual((result["state"],result["result"]),("complete","empty-train"))
        self.assertEqual(collect_delivery_queue(store,"m",1,"train-build",slot,load),result)
        load.assert_called_once()
