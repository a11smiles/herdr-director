import json
import unittest
from types import SimpleNamespace

from kit.runtime.director import occupied_issues
from kit.runtime.herdr import live_terminals


class InflightIssueCapacity(unittest.TestCase):
    def test_waiting_architect_releases_slot_for_its_split_child_and_a_worker_shares_its_slot_with_its_pending_launch(self):
        state={"epoch":1,"tasks":{"7":{"stage":"await-split-delivery","slotEpoch":1}},
               "actions":{"lead":{"issue":7,"stage":"issue-team","status":"acknowledged","epoch":1,"terminal":"t4"}}}
        self.assertEqual(occupied_issues(state,{"t4"}),set())
        state["tasks"]["7"]["stage"]="complete"
        self.assertEqual(occupied_issues(state,{"t4"}),{7})
        state["issueTeams"]={"7":"lead"}
        state["actions"]["lead"].update(status="settled",readyReceipt="hourly-verdict")
        state["actions"]["filing"]=dict(issue=7,stage="backlog-filing",status="acknowledged",epoch=1,terminal="t5")
        self.assertEqual(occupied_issues(state,{"t4","t5"}),set())

        # a visible worker and its pending launch share one issue slot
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
