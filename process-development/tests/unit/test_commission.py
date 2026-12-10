from pathlib import Path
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

    def test_only_a_challenge_nonce_issued_in_the_directory_can_be_presented(self):
        with tempfile.TemporaryDirectory() as tmp:
            req=challenge(tmp,"project","machine",clock=lambda:1)
            for nonce in (None,"abc","g"*64,req["nonce"].upper(),7):
                with self.subTest(nonce=nonce),self.assertRaisesRegex(Refused,"invalid commissioning nonce"):
                    enroll(tmp,dict(req,nonce=nonce),{},"sig",Mock(),Mock(),Mock(),clock=lambda:2)
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()),[req["nonce"]])
