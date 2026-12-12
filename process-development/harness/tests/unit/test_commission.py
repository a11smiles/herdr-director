import tempfile
import unittest
from unittest.mock import Mock
from kit.runtime.commission import challenge,enroll,Refused


class CommissionTests(unittest.TestCase):
    def test_new_machine_requires_fresh_exact_head_and_retired_owner(self):
        with tempfile.TemporaryDirectory() as tmp:
            req=challenge(tmp,"project","machine",clock=lambda:1)
            att={"challenge":req,"head":"known","previousOwnerFenced":True}
            store=Mock();store.read.return_value=("known",{"project":"project"})
            w=Mock();trust=Mock()
            def submit(a,now=2):return enroll(tmp,req,a,"sig",trust,store,w,clock=lambda:now)
            with self.assertRaises(Refused):submit(dict(att,head="stale"))
            with self.assertRaises(Refused):submit(dict(att,previousOwnerFenced=False))
            with self.assertRaises(Refused):submit(att,now=400)
            with self.assertRaises(Refused):submit(att)
            w.observe.assert_not_called()
            store.read.return_value=("known",{"project":"project","owner":None,"epoch":4,
                                              "retirement":{"epoch":3,"successor":"machine"}})
            submit(att);w.observe.assert_called_once()
            trust.verify.assert_called_with(att,"sig","process-handoff")
            with self.assertRaises(Refused):submit(att)
