import json
import subprocess
import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.herdr import owned_session


class WorkerSessionIdentityTests(unittest.TestCase):
    def setUp(self):
        self.receipt="a"*64
        self.owner=dict(machine="local",terminal="t1")
        self.cfg=dict(project="example/glory",machine="local",worktree="/project")
        action=dict(epoch=2,issue=413,stage="qa",terminal="t2",status="acknowledged")
        self.state=dict(project=self.cfg["project"],owner=self.owner,epoch=2,actions={self.receipt:action})

    def observe(self,*results):
        read=Mock(side_effect=[subprocess.CompletedProcess([],0,json.dumps(data)) for data in results])
        return owned_session(self.cfg,self.state,self.owner,self.receipt,read)

    def test_a_closed_desktop_terminal_is_reported_absent_even_when_the_worker_was_acknowledged(self):
        result=self.observe(dict(terminals=[]))
        self.assertEqual((result["herdr"],result["terminal"],result["delivery"]),("absent",None,"acknowledged"))

    def test_a_new_terminal_cannot_impersonate_the_previously_acknowledged_worker(self):
        with self.assertRaisesRegex(Refused,"differs from its delivery receipt"):
            self.observe(dict(terminals=[dict(address="t3")]),
                         dict(address="t3",parent="t1",cwd="/project",state="live",labels={"process.action":self.receipt}))
