import json
import unittest
from types import SimpleNamespace

from kit.runtime.director import occupied_issues
from kit.runtime.herdr import live_terminals


class InflightIssueCapacity(unittest.TestCase):
    def test_visible_worker_and_its_pending_launch_share_one_issue_slot(self):
        receipt = "a" * 64
        state = {"epoch": 1, "actions": {receipt: {
            "issue": 745, "status": "reserved", "transport": "send-claimed", "epoch": 1,
        }}}

        def observe(argv, **kwargs):
            addresses = {
                "process.project=org/project": ["t1", "t2"],
                "process.action=" + receipt: ["t1"],
            }[argv[-1]]
            rows = [{"address": terminal} for terminal in addresses]
            return SimpleNamespace(stdout=json.dumps({"terminals": rows}))

        terminals = live_terminals("org/project", observe, state=state)
        self.assertEqual(occupied_issues(state, terminals), {745, "t2"})
