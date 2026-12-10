import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from kit.runtime.task_links import pending_changed,settle_pending
from test_effects import MemoryStore


class SettlePendingTests(unittest.TestCase):
    def setUp(self):
        self.store=MemoryStore()
        self.store.state["pendingTaskLinks"]={"30":10}
        self.members=[1,2]
        self.writes=[]

    def owned(self):
        return self.store.read()

    def measure(self,binding,parent,*,adding):
        return dict(tasks=list(self.members))

    def write(self,binding,parent,child):
        self.writes.append((parent,child))
        self.members.append(child)

    def settle(self,*,child=10,target=10,exists=False,refused=False,state=None,write=None,measure=None):
        state=state or self.store.read()[1]
        return settle_pending(self.owned,self.store,dict(slug="r"),30,child,state,target,exists,refused,
                              measure or self.measure,write or self.write)

    def test_pending_changed_detects_epoch_and_target_drift(self):
        state=dict(epoch=1,pendingTaskLinks={"30":10})
        for current,expected in ((dict(epoch=1,pendingTaskLinks={"30":10}),False),(dict(epoch=2,pendingTaskLinks={"30":10}),True),
                                 (dict(epoch=1,pendingTaskLinks={"30":11}),True),(dict(epoch=1),True)):
            with self.subTest(current=current):
                self.assertIs(pending_changed(current,state,"30",10),expected)

    def test_attaches_reads_back_clears_and_reports_the_requested_task(self):
        self.assertEqual(self.settle(),dict(requirement=30,task=10,linked=True))
        self.assertEqual(self.writes,[(30,10)])
        self.assertEqual(self.store.state["pendingTaskLinks"],{})
        self.store.state["pendingTaskLinks"]={"30":10}
        self.assertEqual(self.settle(exists=True),dict(requirement=30,task=10,linked=True))
        self.assertEqual(self.writes,[(30,10)])
        self.store.state["pendingTaskLinks"]={"30":10}
        self.assertIsNone(self.settle(child=11,exists=True))
        self.assertEqual(self.store.state["pendingTaskLinks"],{})

    def test_retries_when_state_moves_and_refuses_unconfirmed_or_roomless_links(self):
        stale=self.store.read()[1]
        self.store.state["pendingTaskLinks"]={"30":99}
        self.assertIsNone(self.settle(state=stale))
        self.assertEqual(self.writes,[])
        self.assertEqual(self.store.state["pendingTaskLinks"],{"30":99})
        self.store.state["pendingTaskLinks"]={"30":10}
        stale=self.store.read()[1]
        calls=[]
        def drift():
            calls.append(1)
            self.store.state["pendingTaskLinks"]={}
            return self.store.read()
        self.owned=drift
        self.assertIsNone(self.settle(exists=True,state=stale))
        self.owned=self.store.read
        self.store.state["pendingTaskLinks"]={"30":10}
        state=self.store.read()[1]
        original=self.store.append
        def conflict(base,new):
            raise Conflict()
        self.store.append=conflict
        self.assertIsNone(self.settle(exists=True,state=state))
        self.store.append=original
        with self.assertRaisesRegex(Refused,"hosted readback"):
            self.settle(write=lambda *_:None)
        with self.assertRaisesRegex(Refused,"no longer has room"):
            self.settle(refused=True)
