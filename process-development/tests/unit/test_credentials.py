from dataclasses import replace
import unittest
from kit.runtime.credentials import WorkerGrant,accept_inference_grant,Refused


class GrantTests(unittest.TestCase):
    def test_scope_binding_and_expiration(self):
        g=WorkerGrant("r","a","provider",frozenset({"inference"}),5)
        args=dict(project="r",action="a",destination="provider",now=4)
        accept_inference_grant(g,**args)
        for kw in [{"permissions":frozenset({"repo","inference"})},{"destination":"elsewhere"},{"expires":4},{"action":"b"}]:
            with self.assertRaises(Refused):accept_inference_grant(replace(g,**kw),**args)
