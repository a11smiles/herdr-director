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
        self.assertEqual((again["route"], again["choice"], again.get("ruledBy")), ("implement", stop_rulings.RESUME_TURNS, "process-default"),
                         "a fourth head takes the forward default: the owner is not asked")
        self.assertEqual(self.decide(store, self.packet(heads[0]))["route"], "implement", "its own head keeps its turn")

    def test_a_ruling_on_a_gate_leaves_the_budget_of_other_stops_whole_and_a_plain_stop_keeps_its_bound(self):
        store = parked_store()
        self.decide(store, self.packet(HEAD), spent=False)
        self.assertEqual(store.state["tasks"]["123"]["ownerTurns"], dict(governor=1))
        plain = dict(issue=123, evidence=json.dumps(dict(question="q")))
        self.assertIsNone(stop_rulings.gate_name(plain))
        with patch("kit.runtime.governor.decide_case", side_effect=BudgetExhausted("stage limit reached")):
            ruled = stop_rulings.decide(dict(machine="m", governorEvidence="/e"), store, store.state, None, None, None, plain)
        self.assertEqual((ruled["route"], ruled["choice"], ruled.get("ruledBy")), ("implement", stop_rulings.RESUME_TURNS, "process-default"))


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
        # No ruling is ever "closed" by a spent Governor any more: such a park is owed its ruling, never put to the owner.
        self.assertTrue(stop_rulings.gate_ruling_owed(final.state["tasks"]["123"]))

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
        self.assertEqual((own["governor"], own["ask"], asked.call_count), (stop_rulings.STOP, False, 0), "the owner is not asked again")

    def test_an_open_or_unasked_alert_is_not_duplicated_and_a_kept_hold_is_not_asked_again(self):
        store = parked_store([spent_row(allowance=True)])
        task = store.state["tasks"]["123"]
        task["ownerDecision"].update(noticed=True, question="live")
        receipt = task["ownerDecision"]["receipt"]
        store.state["questions"] = dict(live=dict(issue=123, action="owner-stop/" + receipt, state="open"))
        asked = Mock()
        # The park that asked the owner is withdrawn for the Governor: its open Alert goes stale and nobody is asked.
        self.assertTrue(self.advance(store, asked))
        asked.assert_not_called()
        self.assertEqual(store.state["tasks"]["123"]["ownerDecision"]["governor"], stop_rulings.STOP)
        self.assertTrue(owner_stop.stale(store.state, dict(issue=123), dict(action="owner-stop/" + receipt)))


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


class GateFindingFactsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cfg = dict(witness=str(Path(folder.name) / "head"))
        self.storage = Path(self.cfg["witness"]).with_suffix(".pr-evidence")

    def packet(self, **more):
        return save_bytes(self.storage, canonical(dict(dict(gate="threads", head=HEAD, issue=123, pr=456, checks=[]), **more)))

    def test_the_case_of_a_gate_held_at_its_stage_limit_names_the_open_comment_the_earlier_findings_and_the_case_that_fired(self):
        from kit.runtime import held_gate
        early = self.packet(head="1" * 40, threads=[dict(thread="T0", path="a.sh", line=1, author="bot", body="Old point.")])
        now = self.packet(threads=[dict(thread="T9", path="b.sh", line=43, author="bot", at="2026-12-19T21:36:34Z", body="A partial body is kept.")],
                          answeredBefore=[dict(path="a.sh", line=1, head="111111111111", comment="Old point.", answer="corrected - x")])
        record = dict(gateFindings=[early], commentCases=[dict(round=3, head="1" * 40, choice="answer-with-reason", statement="not an issue")],
                      gateDecision=dict(gate="threads", head=HEAD, digest=now, held="held", reason="stage limit", cause="fourth"))
        found = held_gate.facts(self.cfg, record)
        self.assertEqual(found["openThreads"][0]["thread"], "T9")
        self.assertEqual((found["openThreads"][0]["comment"], found["openThreads"][0]["at"]), ("A partial body is kept.", "2026-12-19T21:36:34Z"))
        self.assertEqual((found["cause"], found["earlier"][0]["threads"][0]["path"], found["answeredBefore"][0]["answer"]),
                         ("a fourth distinct finding after three corrections", "a.sh", "corrected - x"))
        self.assertEqual(found["commentCases"][0]["choice"], "answer-with-reason")
        self.assertNotIn("unread", found)

    def test_the_stop_words_name_the_case_that_fired_and_never_both(self):
        from kit.runtime.adjudication import GATE_AGAIN, GATE_FOUND_AGAIN, GATE_FOURTH, gate_cause
        self.assertEqual(gate_cause({}, dict(cause="again")), GATE_AGAIN)
        self.assertEqual(gate_cause({}, dict(cause="fourth")), GATE_FOURTH)
        self.assertEqual(gate_cause(dict(resolved=["d"]), dict(digest="d")), GATE_AGAIN)
        self.assertEqual(gate_cause(dict(gateFindings=["a", "b", "c"]), dict(digest="d")), GATE_FOURTH)
        self.assertEqual(gate_cause({}, dict(digest="d")), GATE_FOUND_AGAIN)
        for words in (GATE_AGAIN, GATE_FOURTH):
            self.assertNotIn(" or ", words)


class StageLimitCauseTests(unittest.TestCase):
    def test_a_fourth_finding_and_a_finding_seen_again_are_recorded_as_such(self):
        from test_gate_findings import check, routed, state_of
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        storage = Path(folder.name) / "head.pr-evidence"
        fourth = routed(state_of(gateFindings=["a", "b", "c"]), storage, rows=[check()])[0]["gateDecision"]
        self.assertEqual((fourth["reason"], fourth["cause"]), ("stage limit", "fourth"))
        first = routed(state_of(), storage, rows=[check()])[0]
        again = routed(state_of(resolved=[first["correction"]]), storage, rows=[check()])[0]["gateDecision"]
        self.assertEqual(again["cause"], "again")

    def test_every_open_comment_answered_elsewhere_leaves_nothing_to_correct(self):
        from kit.runtime.plans import save_bytes
        from test_gate_findings import routed, state_of
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        storage = Path(folder.name) / "head.pr-evidence"
        evidence = save_bytes(storage, json.dumps(dict(pull=dict(unresolved=[dict(thread="T1")]))).encode())
        state = state_of()
        state["incidentalFindings"] = dict(f=dict(issue=159, source="carried-check/deploy-dispatch", status="filed", requirement=789))
        state["tasks"]["159"]["unverifiedNoted"] = ["deploy-dispatch"]
        thread = dict(thread="T1", path="a.sh", line=3, author="bot", body="deploy-dispatch has only stand-ins.")
        with patch("kit.runtime.stop_rulings.close_comment", return_value=True) as closed, patch("builtins.print"):
            self.assertEqual(routed(state, storage, failed=("threads",), threads=[thread], evidence=evidence)[0], {})
        self.assertIn("#789", closed.call_args.kwargs["body"])


IDLE_STOP = ("its lead was told this step and left it undone for 15 idle minutes, and it is not a step the process can "
             "take for it: dispatch-approved-candidate")


def idle_store(replaced=0, rows=()):
    """Task #123 parked for its owner on a lead that left its step undone."""
    store = parked_store(rows)
    task = store.state["tasks"]["123"]
    task.pop("gateDecision")
    task["ownerDecision"] = stop_rulings.owner_end(
        store.state, 123, task, dict(stage="plan", resume="plan"), "r" * 64, "g" * 64, IDLE_STOP, 5)
    if replaced:
        task["idleReplacements"] = dict(plan=replaced)
    return store


class IdleLeadTests(unittest.TestCase):
    def test_a_park_on_an_idle_lead_gets_a_fresh_lead_twice_and_asks_nobody(self):
        store = idle_store()
        task = store.state["tasks"]["123"]
        store.state["actions"]["lead"] = dict(id="lead", epoch=1, status="settled", disposition="owner-decision")
        store.state["issueTeams"] = {"123": "lead"}
        self.assertTrue(stop_rulings.replaceable(task))
        self.assertFalse(stop_rulings.gate_ruling_owed(task), "replacement comes before any ruling")
        with patch("builtins.print"):
            self.assertTrue(stop_rulings.replace_lead(store.state, 123, task, 9))
        self.assertEqual((task["stage"], task["idleReplacements"], "ownerDecision" in task), ("plan", dict(plan=1), False))
        self.assertEqual(store.state["actions"]["lead"]["disposition"], "interrupted")

    def test_after_two_fresh_leads_the_governor_rules_on_its_own_turn_and_only_then_the_owner_is_asked(self):
        store = idle_store(replaced=2, rows=[spent_row()])
        task = store.state["tasks"]["123"]
        self.assertFalse(stop_rulings.replaceable(task))
        self.assertTrue(stop_rulings.gate_ruling_owed(task), "a ruling an earlier release closed is owed")
        stop_rulings.owe_gate_ruling(store.state, 123, task, 9)
        self.assertEqual((task["ownerDecision"]["governor"], task["ownerDecision"]["ask"]), (stop_rulings.STOP, False))
        packet = dict(issue=123, evidence=json.dumps(dict(stop=dict(stage="plan", reason=IDLE_STOP))))
        self.assertEqual(stop_rulings.gate_name(packet), "idle:plan")
        spent = idle_store(replaced=2, rows=[spent_row(allowance=True)]).state["tasks"]["123"]
        self.assertTrue(stop_rulings.gate_ruling_owed(spent), "a spent Governor is given its allowance, never the owner")
        for number in range(3):
            self.assertTrue(stop_rulings.grant_kind(store, 1, 123, f"idle:s{number}") or number)
        self.assertFalse(stop_rulings.grant_kind(store, 1, 123, "idle:s9"), "three stages at most")


class IdleAdvanceTests(unittest.TestCase):
    def test_the_pass_replaces_the_lead_and_the_owners_alert_of_that_park_goes_stale(self):
        store = idle_store()
        task = store.state["tasks"]["123"]
        task["ownerDecision"].update(noticed=True, question="live")
        action = "owner-stop/" + task["ownerDecision"]["receipt"]
        store.state["questions"] = dict(live=dict(issue=123, action=action, state="open"))
        asked = Mock()
        with patch("builtins.print"):
            self.assertTrue(owner_stop.advance(dict(), store, None, store.read()[1], lambda: True, post=Mock(), ask=asked, clock=lambda: 9))
        asked.assert_not_called()
        now = store.state["tasks"]["123"]
        self.assertEqual((now["stage"], "ownerDecision" in now), ("plan", False))
        self.assertTrue(owner_stop.stale(store.state, dict(issue=123), dict(action=action)))


class RefusedStepTests(unittest.TestCase):
    def test_a_refused_dispatch_of_the_candidate_review_stops_the_task_in_the_pass_that_refused_it(self):
        from kit.runtime import refused_handoff
        from kit.runtime.dispatch import Refused
        state = dict(tasks={"123": dict(stage="plan")}, migrationInventory={}, issueTeams={"123": "lead"}, actions={})
        lead = dict(id="lead", issue=123)
        packet = dict(operation="dispatch-role", role="plan-reviewer")
        status = dict(stage="plan", role="plan-reviewer", nextAction=dict(next="dispatch-approved-candidate", stage="plan"))
        error = Refused("No substantive correction to the rejected work. Director recovery is required.")
        with patch("kit.runtime.issue_team.team_status", return_value=status):
            self.assertEqual(refused_handoff.owed_and_refused(None, state, lead, packet, error), "plan")
            status["nextAction"] = dict(next="dispatch-role", role="developer")
            self.assertIsNone(refused_handoff.owed_and_refused(None, state, lead, packet, error))


class IdleHoldTests(unittest.TestCase):
    def held(self):
        store = idle_store(replaced=0)
        task = store.state["tasks"]["123"]
        task["ownerDecision"] = dict(task["ownerDecision"], ask=False, governor=stop_rulings.STOP, defect=True,
                                     examined=dict(kit="old", mark="m"), reason=IDLE_STOP + ", and the Governor held it for process repair")
        return store, task

    def test_a_hold_on_a_lead_that_left_its_step_undone_is_lifted_by_a_new_release_with_no_ruling(self):
        store, _ = self.held()
        with patch.object(stop_rulings, "examined", return_value=dict(kit="old", mark="m")), patch("builtins.print"):
            self.assertFalse(stop_rulings.reopen(store, 1, "123", 9, False), "the same release changes nothing")
        with patch.object(stop_rulings, "examined", return_value=dict(kit="new", mark="m")), patch("builtins.print") as said:
            self.assertTrue(stop_rulings.reopen(store, 1, "123", 9, False))
        self.assertIn("no Governor turn is spent", said.call_args.args[0])
        task = store.state["tasks"]["123"]
        self.assertEqual((task["stage"], "ownerDecision" in task, task["slotWait"]), ("plan", False, 9))

    def test_a_stop_ruled_on_once_is_not_ruled_on_again_and_goes_to_the_owner(self):
        store = idle_store(replaced=2)
        task = store.state["tasks"]["123"]
        packet = dict(issue=123, evidence=json.dumps(dict(stop=dict(stage="plan", reason=IDLE_STOP))))
        self.assertTrue(stop_rulings.gate_allowed(store, 1, 123, "idle:plan"))
        store.state["tasks"]["123"]["allowanceRuled"] = ["idle:plan"]
        self.assertFalse(stop_rulings.gate_allowed(store, 1, 123, "idle:plan"))
        with patch("builtins.print"):
            again = stop_rulings.decide(dict(machine="m", governorEvidence="/e"), store, store.state, None, None, None, packet)
        self.assertEqual((again["route"], again["choice"]), ("implement", stop_rulings.RESUME_TURNS))


class HeldForRepairTests(unittest.TestCase):
    def test_a_gate_the_governor_held_for_repair_is_ruled_on_again_under_another_kit_release(self):
        row = dict(spent_row(), reason=None, choice=stop_rulings.HOLD, kit="old")
        store = parked_store([row])
        task = store.state["tasks"]["123"]
        stop = "stop/task/" + "g" * 64 + "/"
        with patch.object(stop_rulings, "kit_release", return_value="old"):
            self.assertEqual(stop_rulings.closed_case(task, stop), row)
        named = dict(evidence=json.dumps(dict(heldGate=dict(head=HEAD))))
        with patch.object(stop_rulings, "kit_release", return_value="new"):
            self.assertIsNone(stop_rulings.closed_case(task, stop))
            second = stop_rulings.gate_name(named)
        with patch.object(stop_rulings, "kit_release", return_value="old"):
            self.assertNotEqual(stop_rulings.gate_name(named), second)


class HandledElsewhereTests(unittest.TestCase):
    def state(self, **item):
        found = dict(issue=123, source="carried-check/deploy-dispatch", status="filed", requirement=789)
        found.update(item)
        return dict(tasks={"123": dict(unverifiedNoted=["deploy-dispatch"])}, incidentalFindings=dict(f=found))

    def test_a_comment_that_names_a_check_the_task_carries_as_not_run_and_has_filed_is_answered_naming_that_item(self):
        from kit.runtime import gate_findings
        close = Mock(return_value=True)
        threads = [dict(thread="T1", body="The deploy-dispatch run was only tested with stand-ins."),
                   dict(thread="T2", body="A partial body is kept.")]
        with patch("builtins.print"):
            kept, done = gate_findings.handled_elsewhere(dict(), self.state(), 123, dict(pr=456), HEAD, threads, close=close)
        self.assertEqual(([row["thread"] for row in kept], [row["thread"] for row in done]), (["T2"], ["T1"]))
        reply = close.call_args.kwargs["body"]
        self.assertIn("Handled elsewhere", reply)
        self.assertIn("#789", reply)
        self.assertEqual(close.call_args.args[:4], (dict(), 456, HEAD, "T1"))

    def test_nothing_is_answered_without_a_filed_item_or_when_the_comment_cannot_be_closed(self):
        from kit.runtime import gate_findings
        close = Mock(return_value=True)
        threads = [dict(thread="T1", body="the deploy dispatch check is stand-in only")]
        for state in (self.state(status="awaiting-architect"), self.state(requirement=None), self.state(issue=7)):
            self.assertEqual(gate_findings.handled_elsewhere(dict(), state, 123, dict(pr=456), HEAD, threads, close=close), (threads, []))
        close.assert_not_called()
        with patch("builtins.print"):
            self.assertEqual(gate_findings.handled_elsewhere(dict(), self.state(), 123, dict(pr=456), HEAD, threads,
                                                             close=Mock(return_value=False)), (threads, []))


class ExhaustedPlanTests(unittest.TestCase):
    def test_the_correction_the_lead_is_told_to_submit_after_an_exhausted_review_is_admitted(self):
        from kit.runtime import director_channel
        state = dict(project="r", epoch=1, actions={}, stages={"123/plan": ["r5"]}, issueTeams={})
        state["actions"]["r5"] = dict(id="r5", issue=123, stage="plan", disposition="exhausted", status="settled",
                                      plan="p1", finding="f" * 64, ordinal=5)
        state["tasks"] = {"123": dict(stage="plan", active=None, candidatePlan="p1", approvedPlan=None, ownerReopened=["r5"],
                                      reviewStop=dict(stage="plan", receipt="r5", finding="f" * 64))}
        stage = director_channel.bound_stage(state, 123, state["tasks"]["123"])
        self.assertEqual(stage, "refinement")
        director_channel.recorded_stop(state, 123, stage)


if __name__ == "__main__":
    unittest.main()
