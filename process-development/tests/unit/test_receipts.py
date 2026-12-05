from pathlib import Path
import tempfile
import unittest
from kit.runtime.receipts import ObservedHead,Refused


class ReceiptTests(unittest.TestCase):
    def test_rewind_including_ref_deletion_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"e.json"
            witness=ObservedHead(p)
            ancestor=lambda old,new:(old,new)==("a","b")
            with self.assertRaises(Refused):witness.observe("r","a",ancestor)
            witness.observe("r","a",ancestor,commission=True)
            for oid in ["a","b"]:witness.observe("r",oid,ancestor)
            for oid in [None,"a","c"]:
                with self.assertRaises(Refused):ObservedHead(p).observe("r",oid,ancestor)
            with self.assertRaises(Refused):witness.observe("other","b",ancestor)
