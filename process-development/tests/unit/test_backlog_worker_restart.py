import unittest
from copy import deepcopy

from kit.runtime.director import claim, retire
from kit.runtime.dispatch import Refused


class BacklogWorkerRestartTests(unittest.TestCase):
    def setUp(self):
        self.state = dict(epoch=9, owner=dict(machine="local", terminal="old"),
                          directorLaunch=dict(machine="local", terminal="old", id="previous"),
                          actions={"receipt": dict(stage="backlog-filing", epoch=9,
                                                   status="launched", issue=413, terminal="worker")})

    def test_confirmed_local_successor_inherits_unfinished_filing_receipt(self):
        actions = deepcopy(self.state["actions"])
        self.state["directorBootstrap"] = dict(epoch=9, cycle=7, action={"next": "observe-capacity"},
                                              wakeAt=999, pendingIssue=413, dispatchOrigin="original")
        retire(self.state, "local", "old", "local", replace_local=True)
        self.state["directorLaunch"] = dict(machine="local", terminal="new", id="replacement", state="launched")
        self.assertEqual(claim(self.state, "local", "new"), 9)
        self.assertEqual(self.state["actions"], actions)
        self.assertEqual(self.state["workerLaunchParents"]["receipt"], "old")
        self.assertEqual(self.state["directorBootstrap"], dict(epoch=9, cycle=8, pendingIssue=413,
                                                              dispatchOrigin="original"))
        self.assertEqual(claim(self.state, "local", "new"), 9)
        self.assertEqual(self.state["directorBootstrap"]["cycle"], 8)

    def test_unfinished_filing_receipt_cannot_authorize_remote_takeover(self):
        with self.assertRaises(Refused):
            retire(self.state, "local", "old", "remote", replace_local=True)
