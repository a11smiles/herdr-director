import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from kit.runtime.dispatch import acknowledge, reserve, settle
from kit.runtime.implementation_choice import handle_choices, owner_readback
from kit.runtime.worker_receipts import action_area
from test_effects import MemoryStore


class RepairChoiceTests(unittest.TestCase):
    def answered_repair(self, direction):
        from kit.runtime.alerts import queue_question
        from kit.runtime.plans import save_bytes
        import hashlib
        store = MemoryStore()
        store.state["owner"] = dict(machine="m", terminal="t1")
        action = reserve(store.state, 7, "development", "repair-source", 1)
        action.update(repairPr=11, inputHead="a"*40, criteria=["Preserve both records."])
        receipt = action["id"]
        acknowledge(store.state, receipt, 1, "t2")
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(project="r", machine="m", witness=tmp+"/head", targets={"development":{"role":"developer"}})
            packet = dict(project="r", issue=7, action="implementation/"+receipt,
                          category="implementation", risk="high", criteria=action["criteria"],
                          options=["combine", "defer"], evidence="Recorded conflict.",
                          measurement=hashlib.sha256(b"Recorded conflict.").hexdigest())
            key = queue_question(cfg, store, 1, packet, dict(route="owner"))
            answer = save_bytes(Path(tmp)/"head.alerts", direction.encode())
            store.state["questions"][key].update(state="answered", answer=answer)
            reply = dict(question=key, issue=7, receipt=receipt, action=packet["action"])
            result = owner_readback(cfg, store.state, reply)
            settle(store.state,receipt,1,"approved")
            self.assertIsNone(owner_readback(cfg,store.state,reply))
            return result

    def test_freeform_owner_answer_returns_as_direction_for_the_original_criterion(self):
        direction = "Keep both records as separate entries."
        result = self.answered_repair(direction)
        self.assertEqual((result["route"], result["direction"], result["criteria"]),
                         ("owner-direction", direction, ["Preserve both records."]))
        self.assertNotIn("choice", result)

    def test_owner_answer_applies_only_to_the_active_repair_that_asked(self):
        self.assertEqual(self.answered_repair("combine")["choice"], "combine")

    def test_standalone_repair_receives_a_governor_ruling_on_its_written_criterion(self):
        store = MemoryStore()
        state = store.state
        state["owner"] = dict(machine="m",terminal="t1")
        action = reserve(state,7,"development","repair-source",1)
        criterion = "Preserve both records."
        action.update(repairPr=11, inputHead="a"*40, criteria=[criterion])
        receipt = action["id"]
        acknowledge(state,receipt,1,"t2")
        state["migrationInventory"] = {"7":{"registration":{"historyBaseline":{"remaining":{"development":2,"governor":1}}}}}
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(project="r", machine="m", checkoutRoot=tmp, witness=tmp+"/head",
                       governorEvidence=tmp+"/evidence",targets={"development":{"role":"developer"}})
            area = action_area(cfg,receipt)
            (area/"outbox").mkdir(parents=True)
            (area/"grant").mkdir()
            name = "choice-"+"b"*64+".json"
            (area/"outbox"/name).touch()
            request = dict(schema=1,operation="choice",project="r",epoch=1,issue=7,stage="development",
                           cause=receipt,target="b"*64,expires=int(time.time())+30)
            proposal = dict(criterion=criterion,options=["combine","drop"])
            def decide(packet):
                self.assertIn(action["inputHead"],packet["evidence"])
                return dict(ruling=dict(packet,choice="combine",criterion=criterion,nextActor="developer",
                    closure="Verify both records.",impact="low",impactEvidence=criterion,decidingEvidence=criterion,
                    actor="codex-governor",model="gpt-6.2-astra",indeterminate=False),signature="fixture")
            model = Mock(side_effect=decide)
            with patch("kit.runtime.implementation_choice.signed_report", return_value=(request,"b"*64,json.dumps(proposal))):
                handle_choices(cfg,store,Mock(),model)
                handle_choices(cfg,store,Mock(),model)
            reply = json.loads((area/"grant"/name).read_bytes())
            self.assertEqual((reply["receipt"],reply["route"],reply["choice"]),(receipt,"implement","combine"))
            self.assertNotIn("7",store.state.get("tasks",{}))
            settle(store.state,receipt,1,"revision-required")
            successor=reserve(store.state,7,"development","replacement",1,train_repair=True)
            successor.update(repairPr=11,inputHead="a"*40,criteria=[criterion])
            replacement=successor["id"]
            acknowledge(store.state,replacement,1,"t3")
            new_area=action_area(cfg,replacement)
            (new_area/"outbox").mkdir(parents=True)
            (new_area/"grant").mkdir()
            (new_area/"outbox"/name).touch()
            with patch("kit.runtime.implementation_choice.signed_report",return_value=(dict(request,cause=replacement),"b"*64,json.dumps(proposal))):
                handle_choices(cfg,store,Mock(),model)
            replay=json.loads((new_area/"grant"/name).read_bytes())
            self.assertEqual((replay["receipt"],replay["route"],replay.get("choice")),(replacement,"implement","combine"))
            model.assert_called_once()
