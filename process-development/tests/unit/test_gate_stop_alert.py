"""A Task with no route left at its delivery gate always ends in a Governor ruling or an open owner Alert, and the ruling on
a held gate has turns of its own."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import alerts, owner_stop, stop_rulings
from kit.runtime.alerts import advance_question
from kit.runtime.authority import canonical
from kit.runtime.dispatch import BudgetExhausted
from kit.runtime.plans import save_bytes
from test_effects import MemoryStore

HEAD = "a" * 40
HELD = "The delivery gate found again what a correction had answered, or a fourth finding after three corrections"


def parked_store(rows=(), head=HEAD):
    """Task #123, held at its delivery gate, parked for its owner by a release that left the Governor no turn."""
    store = MemoryStore()
    state = store.state
    state.update(project="r", owner=dict(machine="m", terminal="t0"))
    task = dict(stage="owner-decision", active=None, criteria=["AC-1"], governorRulings=list(rows),
                gateDecision=dict(gate="threads", head=head, digest="d" * 64, held=HELD, reason="stage limit"))
    state.setdefault("tasks", {})["123"] = task
    task["ownerDecision"] = stop_rulings.owner_end(
        state, 123, task, dict(stage="completion", resume="verify-task-completion"), "r" * 64, "g" * 64, "stopped", 5)
    return store


def spent_row(**more):
    return dict(stage="stop", case="stop/task/" + "g" * 64 + "/0", at=1, reason=stop_rulings.NO_TURNS, **more)


class GateRulingAllowanceTests(unittest.TestCase):
    def packet(self, head):
        return dict(issue=123, evidence=json.dumps(dict(heldGate=dict(head=head))))

    def decide(self, store, packet, spent=True):
        def case(*args, **kw):
            if spent and not store.state["tasks"]["123"].get("ownerTurns", {}).get("governor"):
                raise BudgetExhausted("stage limit reached")
            return dict(route="implement", choice=stop_rulings.RESUME_TURNS)
        cfg = dict(machine="m", governorEvidence="/e")
        with patch("kit.runtime.governor.decide_case", case), patch("builtins.print"):
            return stop_rulings.decide(cfg, store, store.state, None, None, None, packet)

    def test_the_ruling_on_a_held_gate_has_a_turn_for_each_head_and_three_at_most(self):
        store = parked_store()
        heads = ["1" * 40, "2" * 40, "3" * 40]
        for number, head in enumerate(heads, 1):
            store.state["tasks"]["123"]["ownerTurns"] = {"governor": 0}
            self.assertEqual(self.decide(store, self.packet(head))["route"], "implement")
            self.assertEqual(len(store.state["tasks"]["123"]["kindTurns"]), number)
        again = self.decide(store, self.packet("4" * 40))
        self.assertEqual((again["route"], again["reason"], again.get("allowance")), ("owner", stop_rulings.NO_TURNS, True))
        self.assertEqual(self.decide(store, self.packet(heads[0]))["route"], "implement", "its own head keeps its turn")

    def test_a_ruling_on_a_gate_leaves_the_budget_of_other_stops_whole_and_a_plain_stop_keeps_its_bound(self):
        store = parked_store()
        self.decide(store, self.packet(HEAD), spent=False)
        self.assertEqual(store.state["tasks"]["123"]["ownerTurns"], dict(governor=1))
        plain = dict(issue=123, evidence=json.dumps(dict(question="q")))
        self.assertIsNone(stop_rulings.gate_name(plain))
        with patch("kit.runtime.governor.decide_case", side_effect=BudgetExhausted("stage limit reached")):
            self.assertEqual(stop_rulings.decide(dict(machine="m", governorEvidence="/e"), store, store.state, None, None, None, plain),
                             dict(route="owner", reason=stop_rulings.NO_TURNS))


class OwedGateRulingTests(unittest.TestCase):
    def test_a_gate_the_governor_was_closed_out_of_is_ruled_on_and_a_ruling_with_its_own_turns_spent_is_not_reopened(self):
        store = parked_store([spent_row()])
        task = store.state["tasks"]["123"]
        self.assertTrue(stop_rulings.gate_ruling_owed(task))
        self.assertTrue(stop_rulings.owe_gate_ruling(store.state, 123, task, 9))
        own = task["ownerDecision"]
        self.assertEqual((own["governor"], own["ask"], own.get("noticed")), (stop_rulings.STOP, False, None))
        self.assertFalse(stop_rulings.gate_ruling_owed(task))
        final = parked_store([spent_row(allowance=True)])
        self.assertFalse(stop_rulings.gate_ruling_owed(final.state["tasks"]["123"]))
        owner = final.state["tasks"]["123"]["ownerDecision"]
        self.assertTrue(owner["ask"] and not owner.get("governor"))

    def test_the_alert_that_asked_the_owner_about_a_gate_is_stale_once_the_governor_rules_on_it(self):
        store = parked_store([spent_row()])
        task = store.state["tasks"]["123"]
        details = dict(action="owner-stop/" + task["ownerDecision"]["receipt"])
        self.assertFalse(owner_stop.stale(store.state, dict(issue=123), details))
        stop_rulings.owe_gate_ruling(store.state, 123, task, 9)
        self.assertTrue(owner_stop.stale(store.state, dict(issue=123), details))


class ReaskTests(unittest.TestCase):
    def advance(self, store, ask):
        snapshot = store.read()[1]
        return owner_stop.advance(dict(), store, None, snapshot, lambda: True, post=Mock(), ask=ask, clock=lambda: 9)

    def test_a_stop_that_comes_back_with_the_receipt_of_an_answered_question_asks_its_owner_again_in_the_same_pass(self):
        store = parked_store([spent_row(allowance=True)])
        task = store.state["tasks"]["123"]
        task["ownerDecision"]["noticed"] = True
        first = task["ownerDecision"]["receipt"]
        store.state["questions"] = dict(old=dict(issue=123, action="owner-stop/" + first, state="answered", released=True, applied=True))
        asked = Mock(return_value="new")
        self.assertTrue(self.advance(store, asked))
        own = store.state["tasks"]["123"]["ownerDecision"]
        self.assertNotEqual(own["receipt"], first)
        self.assertEqual((own["question"], own["asks"], asked.call_count), ("new", 1, 1))
        self.assertEqual(asked.call_args[0][5]["receipt"], own["receipt"])

    def test_an_open_or_unasked_alert_is_not_duplicated_and_a_kept_hold_is_not_asked_again(self):
        store = parked_store([spent_row(allowance=True)])
        task = store.state["tasks"]["123"]
        task["ownerDecision"].update(noticed=True, question="live")
        receipt = task["ownerDecision"]["receipt"]
        store.state["questions"] = dict(live=dict(issue=123, action="owner-stop/" + receipt, state="open"))
        asked = Mock()
        self.assertFalse(self.advance(store, asked))
        asked.assert_not_called()
        store.state["questions"]["live"]["state"] = "answered"
        task["ownerDecision"]["held"] = True
        self.assertFalse(self.advance(store, asked))
        asked.assert_not_called()


class VanishedAlertTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cfg = dict(project="r", machine="m", witness=str(Path(temp.name) / "head"), worktree="/project", installedHerdr="/herdr")
        self.store = MemoryStore()
        self.store.state["owner"] = dict(machine="m", terminal="director")
        self.root = Path(self.cfg["witness"]).with_suffix(".alerts")
        details = dict(issue=123, action="implementation-choice", criteria=["c"], options=["a", "b"], evidence="e", reason="r")
        self.key = "b" * 64
        self.store.state["questions"] = {self.key: dict(
            issue=123, action="implementation-choice", state="open", terminal="t9", parent="director", machine="m",
            details=save_bytes(self.root, canonical(details)))}

    def test_an_open_alert_whose_terminal_is_gone_without_an_answer_is_asked_again(self):
        (self.root / (self.key + ".answer")).write_text("")
        with patch.object(alerts, "find_launch", return_value=None):
            row = advance_question(self.cfg, self.store, self.key, Mock())
        self.assertEqual((row["state"], row.get("terminal"), row["reopened"]), ("pending", None, 1))
        self.assertFalse((self.root / (self.key + ".answer")).exists())

    def test_an_alert_removed_after_its_answer_was_logged_is_answered_not_asked_again(self):
        (self.root / (self.key + ".answer")).write_text(f"17:34:20 EVENT ANSWER {self.key[:20]}: a\n")
        with patch.object(alerts, "find_launch", return_value=None), patch.object(alerts, "apply_answer") as applied:
            row = advance_question(self.cfg, self.store, self.key, Mock())
        self.assertEqual(row["state"], "answered")
        self.assertEqual(applied.call_args[0][4], "a")


if __name__ == "__main__":
    unittest.main()
