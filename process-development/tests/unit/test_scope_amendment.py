import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from kit.runtime import dispatch, issue_team, scope_amendment, worker_receipts
from kit.runtime.dispatch import Refused

PLAN = "p" * 64
DEV = "d" * 64
TEXT = "# Plan\n## Criterion 1\nIt works. Build it.\n## Scope\n- `infra/main.tf`\n"
REASON = MARK = scope_amendment.MARK


def journal(reason=MARK + "infra/tests/a.hcl, infra/tests/b.hcl", **task):
    lead = dict(id="l" * 64, issue=432, stage="issue-team", status="acknowledged", epoch=11, terminal="t1")
    dev = dict(id=DEV, issue=432, stage="development", status="acknowledged", epoch=11, terminal="t2", plan=PLAN,
               receiptRefusal=dict(reason=reason, count=3))
    row = dict(dict(stage="development", active=DEV, approvedPlan=PLAN, criteria=["It works."],
                    resources=dict(files=["infra/main.tf"], sql=False, heavy=True)), **task)
    return dict(project="o/r", epoch=11, owner=dict(machine="m"), actions={lead["id"]: lead, DEV: dev},
                issueTeams={"432": lead["id"]}, tasks={"432": row}, stages={"432/development": [DEV]}, landedTasks={})


class Store:
    def __init__(self, state):
        self.state, self.writes = state, 0

    def read(self):
        return self.writes, json.loads(json.dumps(self.state))

    def append(self, tip, state):
        self.state, self.writes = state, self.writes + 1


def channel(store, decided=None):
    def decide(state, request):
        state["tasks"]["432"].update(stage="plan", scopeDecision="dec", resources=request["resources"])
        state["tasks"]["432"].pop("approvedPlan")
        (decided if decided is not None else []).append(request)
        return dict(issue=432, decision="dec"), True
    return SimpleNamespace(store=store, cfg=dict(project="o/r", checkoutRoot="/nonexistent"),
                           broker=SimpleNamespace(read_plan_text=lambda digest: TEXT, decide_successor=decide))


class DecisionTests(unittest.TestCase):
    def test_the_refused_handoff_and_its_files_are_read_from_the_recorded_refusal(self):
        state = journal()
        self.assertEqual(scope_amendment.refused_handoff(state, 432)["id"], DEV)
        self.assertEqual(scope_amendment.refused_files(state["actions"][DEV]), ["infra/tests/a.hcl", "infra/tests/b.hcl"])
        for other in (journal("qa evidence is missing"), journal()):
            other["actions"][DEV]["status"] = "settled" if other["actions"][DEV]["receiptRefusal"]["reason"].startswith(MARK) else "acknowledged"
            self.assertIsNone(scope_amendment.refused_handoff(other, 432))

    def test_a_decision_names_files_or_a_revert_and_always_a_reason(self):
        self.assertEqual(scope_amendment.checked(dict(add=["a"], reason="needed"))["add"], ["a"])
        self.assertTrue(scope_amendment.checked(dict(revert=True, reason="not needed"))["revert"])
        for bad in (dict(add=["a"]), dict(add=[], reason="r"), dict(add=["a", "a"], reason="r"), dict(revert=True, add=["a"], reason="r"),
                    dict(add=["a"], reason=" "), dict(add=["a"], reason="r" * 4001), []):
            with self.assertRaises(Refused):
                scope_amendment.checked(bad)

    def test_the_decision_file_is_read_only_when_it_matches_its_request(self):
        with tempfile.TemporaryDirectory() as root:
            area = Path(root)
            (area / "outbox").mkdir()
            raw = json.dumps(dict(add=["infra/tests/a.hcl"], reason="criterion 1 needs it")).encode()
            digest = hashlib.sha256(raw).hexdigest()
            (area / "outbox" / ("scope-" + digest)).write_bytes(raw)
            self.assertEqual(scope_amendment.read_decision(area, digest)["add"], ["infra/tests/a.hcl"])
            (area / "outbox" / ("scope-" + "0" * 64)).write_bytes(raw)
            with self.assertRaises(Refused):
                scope_amendment.read_decision(area, "0" * 64)


class RequestTests(unittest.TestCase):
    def ask(self, state, add):
        lead = state["actions"]["l" * 64]
        return scope_amendment.successor_request(state, dict(project="o/r"), 432, state["actions"][DEV],
                                                 dict(add=add, reason=" criterion 1 needs it "), lead, lambda digest: TEXT, clock=lambda: 100)

    def test_the_successor_keeps_the_criteria_and_adds_the_named_files(self):
        request = self.ask(journal(), ["infra/tests/a.hcl"])
        self.assertEqual((request["approved"], request["criteria"], request["reason"], request["expires"]),
                         (PLAN, ["It works."], "criterion 1 needs it", 400))
        self.assertEqual(request["resources"], dict(files=["infra/main.tf", "infra/tests/a.hcl"], sql=False, heavy=True))
        self.assertIn("refused handoff of development worker dddddddddddd", request["source"])

    def test_a_file_the_refusal_does_not_name_or_a_third_amendment_is_refused(self):
        with self.assertRaises(Refused) as outside:
            self.ask(journal(), ["src/app.py"])
        self.assertIn("src/app.py is not among infra/tests/a.hcl, infra/tests/b.hcl", str(outside.exception))
        with self.assertRaises(Refused) as spent:
            self.ask(journal(scopeAmendments=[{}, {}]), ["infra/tests/a.hcl"])
        self.assertIn("already widened 2 times", str(spent.exception))
        with self.assertRaises(Refused):
            self.ask(journal(approvedPlan="q" * 64), ["infra/tests/a.hcl"])


class AmendTests(unittest.TestCase):
    def test_one_write_ends_the_refused_turn_uncounted_and_returns_the_task_to_plan(self):
        store, decided, closed = Store(journal()), [], Mock()
        lead = store.state["actions"]["l" * 64]
        result = scope_amendment.amend(channel(store, decided), store.state, lead,
                                       dict(add=["infra/tests/a.hcl"], reason="criterion 1 needs it"), clock=lambda: 50, close=closed)
        task, dev = store.state["tasks"]["432"], store.state["actions"][DEV]
        self.assertEqual((store.writes, task["stage"], task["active"], dev["status"], dev["disposition"]),
                         (1, "plan", None, "settled", "interrupted"))
        self.assertNotIn("receiptRefusal", dev)
        self.assertEqual(task["scopeAmendments"][0]["files"], ["infra/tests/a.hcl"])
        self.assertEqual((result["next"], result["files"]), ("draft-successor-plan", ["infra/main.tf", "infra/tests/a.hcl"]))
        self.assertEqual((dispatch.turns_used(store.state, "432/development"), dispatch.outage_turns(store.state, 432, "development")), (1, 1))
        closed.assert_called_once()

    def test_only_the_tasks_lead_with_a_waiting_refusal_may_decide(self):
        quiet = journal()
        quiet["actions"][DEV].pop("receiptRefusal")
        other = journal()
        other["issueTeams"]["432"] = "x" * 64
        for state in (quiet, other):
            store = Store(state)
            with self.assertRaises(Refused):
                scope_amendment.amend(channel(store), state, state["actions"]["l" * 64], dict(add=["infra/tests/a.hcl"], reason="r"))
            self.assertEqual(store.writes, 0)

    def test_the_lead_mailbox_routes_the_command_and_names_it_in_the_step(self):
        state = journal()
        step = issue_team.refused_receipt_step(state["actions"][DEV])
        self.assertIn("process-director amend-plan-scope 432 --add <path>", step)
        self.assertIn("process-director amend-plan-scope 432 --revert --reason", step)


class KeptRefusalTests(unittest.TestCase):
    def test_a_scope_refusal_is_kept_with_its_files_when_the_receipt_later_expires(self):
        turn = dict(stage="development")
        worker_receipts.record_refusal(turn, MARK + "a.hcl, b.hcl", 3, lambda: None)
        self.assertEqual(turn["scopeRefusal"]["files"], ["a.hcl", "b.hcl"])
        worker_receipts.record_refusal(turn, "expired request", 3, Mock(side_effect=AssertionError("not measured again")))
        self.assertEqual(turn["receiptRefusal"], dict(reason=MARK + "a.hcl, b.hcl", count=3, also="expired request"))
        state = journal()
        state["actions"][DEV].update(turn)
        self.assertEqual(scope_amendment.refused_files(scope_amendment.refused_handoff(state, 432)), ["a.hcl", "b.hcl"])
        self.assertIn("amend-plan-scope 432 --add", issue_team.refused_receipt_step(state["actions"][DEV]))

    def test_an_expired_receipt_with_no_recorded_scope_is_measured_from_the_handoff(self):
        turn = dict(stage="development")
        worker_receipts.record_refusal(turn, "expired request", 3, lambda: MARK + "a.hcl")
        self.assertEqual((turn["scopeRefusal"]["files"], turn["receiptRefusal"]["reason"], turn["receiptRefusal"]["also"]),
                         (["a.hcl"], MARK + "a.hcl", "expired request"))
        for other in (dict(stage="development"), dict(stage="qa")):
            worker_receipts.record_refusal(other, "expired request", 3, lambda: None)
            self.assertEqual(other, dict(stage=other["stage"], receiptRefusal=dict(reason="expired request", count=3)))

    def test_an_idle_lead_is_told_twice_then_every_half_hour_while_the_step_is_owed(self):
        self.assertTrue(issue_team.reminder_due(0, 0, 100))
        self.assertTrue(issue_team.reminder_due(1, 90, 100))
        self.assertFalse(issue_team.reminder_due(2, 100, 100 + 1799))
        self.assertTrue(issue_team.reminder_due(2, 100, 100 + 1800))
        self.assertTrue(issue_team.reminder_due(9, 100, 100 + 1800))


class RevertTests(unittest.TestCase):
    def test_the_developer_is_told_to_revert_and_the_refusal_is_counted_afresh(self):
        with tempfile.TemporaryDirectory() as root:
            store, sent = Store(journal()), []
            link = channel(store)
            link.cfg["checkoutRoot"] = root
            area = worker_receipts.action_area(link.cfg, DEV)
            area.mkdir()
            result = scope_amendment.revert(link, store.state, store.state["actions"]["l" * 64],
                                            dict(revert=True, reason="the fixture is not needed"), send=lambda *row: sent.append(row))
            dev = store.state["actions"][DEV]
            self.assertEqual((dev["status"], dev["scopeReverts"], "receiptRefusal" in dev, result["told"]), ("acknowledged", 1, False, True))
            self.assertEqual(sent[0][0], "t2")
            self.assertIn("Revert your changes to infra/tests/a.hcl, infra/tests/b.hcl", sent[0][1])
            self.assertTrue(worker_receipts.refusal_reset(link.cfg, DEV))
            self.assertFalse(worker_receipts.refusal_reset(link.cfg, DEV))

    def test_a_revert_of_an_expired_handoff_ends_the_turn_for_a_new_development_turn(self):
        state = journal()
        state["actions"][DEV]["receiptRefusal"]["also"] = "expired request"
        store, sent = Store(state), Mock()
        result = scope_amendment.revert(channel(store), state, state["actions"]["l" * 64], dict(revert=True, reason="r"), send=sent)
        dev, task = store.state["actions"][DEV], store.state["tasks"]["432"]
        self.assertEqual((result["next"], dev["status"], dev["disposition"], task["active"], task["stage"]),
                         ("dispatch-role", "settled", "interrupted", None, "development"))
        sent.assert_not_called()

    def test_a_third_revert_is_refused(self):
        state = journal()
        state["actions"][DEV]["scopeReverts"] = 2
        with self.assertRaises(Refused):
            scope_amendment.revert(channel(Store(state)), state, state["actions"]["l" * 64], dict(revert=True, reason="r"), send=Mock())


if __name__ == "__main__":
    unittest.main()
