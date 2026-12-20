"""A successor plan that needs one more file: its lead widens the recorded decision, is told the command, or the
Governor grants the scope."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import issue_team, scope_amendment, stop_rulings
from kit.runtime.dispatch import Refused

LEAD, TURN = "l" * 64, "r" * 64
DRAFT = "# Plan\n## Criterion 1\n> It works.\nBuild it.\n## Scope\n- `infra/main.tf`\n- `infra/outputs.tf`\n"


def journal(files=("infra/main.tf",), **task):
    lead = dict(id=LEAD, issue=123, stage="issue-team", status="acknowledged", epoch=11, terminal="t1")
    turn = dict(id=TURN, issue=123, stage="refinement", status="acknowledged", epoch=11, terminal="t1",
                architectRequest=dict(lead=LEAD, selfStage="refinement"))
    decision = dict(approved="old", criteria=["It works."], source="lead", reason="first",
                    resources=dict(files=list(files), sql=False, heavy=False))
    row = dict(dict(stage="plan", active=TURN, candidatePlan="cand", criteria=["It works."], scopeDecision="dec",
                    scopeDecisions=dict(dec=decision), resources=decision["resources"],
                    scopeAmendments=[dict(decision="dec", files=["x"])]), **task)
    return dict(project="o/r", epoch=11, owner=dict(machine="m", terminal="t0"), actions={LEAD: lead, TURN: turn},
                issueTeams={"123": LEAD}, tasks={"123": row}, landedTasks={},
                stages={"123/plan": [], "123/refinement": [TURN]})


class Store:
    def __init__(self, state):
        self.state = state

    def read(self):
        return 0, json.loads(json.dumps(self.state))

    def append(self, tip, state):
        self.state = state


class Area(unittest.TestCase):
    """A stage area holding the settlement the process handed back for scope."""
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.area = Path(scratch.name)
        (self.area / "grant").mkdir()
        (self.area / "outbox").mkdir()
        (self.area / "grant/settle-refused.json").write_text(json.dumps(
            dict(receipt=TURN, assessment="a1", reason=scope_amendment.draft_refusal(123, ["infra/outputs.tf"]))))
        (self.area / "outbox/a1.assessment").write_text(json.dumps(dict(issue=123, previous="cand", text=DRAFT)))
        patcher = patch("kit.runtime.worker_receipts.action_area", return_value=self.area)
        patcher.start()
        self.addCleanup(patcher.stop)


class WidenTests(unittest.TestCase):
    def test_a_second_amendment_replaces_the_decision_and_keeps_the_plan_turn_and_reviews(self):
        store = Store(journal())
        channel = SimpleNamespace(store=store, cfg={})
        reply = scope_amendment.amend_successor(channel, store.state, store.state["actions"][LEAD],
                                                dict(add=["infra/outputs.tf"], reason="finding 1 needs the output"), clock=lambda: 9)
        task = store.state["tasks"]["123"]
        self.assertEqual((reply["next"], reply["files"]), ("settle-successor-draft", ["infra/main.tf", "infra/outputs.tf"]))
        self.assertEqual((task["scopeDecision"], task["stage"], task["active"], task["candidatePlan"]),
                         (reply["decision"], "plan", TURN, "cand"))
        self.assertEqual(task["resources"]["files"], ["infra/main.tf", "infra/outputs.tf"])
        self.assertEqual(task["scopeAmendments"][-1], dict(decision=reply["decision"], files=["infra/outputs.tf"],
                                                           successor=True, replaces="dec", at=9, lead=LEAD))
        self.assertIn("finding 1 needs the output", task["scopeDecisions"][reply["decision"]]["reason"])
        self.assertEqual(store.state["stages"], journal()["stages"])

    def test_widening_is_bounded_and_needs_a_new_file_and_an_open_successor(self):
        state = journal()
        with self.assertRaisesRegex(Refused, "already in the recorded"):
            scope_amendment.widen_successor(state, 123, ["infra/main.tf"], "why", "lead", 1)
        for name in ("a.tf", "b.tf"):
            scope_amendment.widen_successor(state, 123, [name], "why", "lead", 1)
        with self.assertRaisesRegex(Refused, "already widened 2 times"):
            scope_amendment.widen_successor(state, 123, ["c.tf"], "why", "lead", 1)
        approved = journal(approvedPlan="p")
        self.assertIsNone(scope_amendment.successor_task(approved, 123))
        with self.assertRaisesRegex(Refused, "no successor plan"):
            scope_amendment.widen_successor(approved, 123, ["c.tf"], "why", "lead", 1)

    def test_the_lead_command_reaches_the_successor_path_only_without_a_refused_developer_handoff(self):
        state = journal()
        with patch.object(scope_amendment, "read_decision", return_value=dict(add=["infra/outputs.tf"], reason="why")), \
                patch.object(scope_amendment, "amend_successor", return_value="widened") as widen, \
                patch.object(scope_amendment, "amend", return_value="amended"):
            self.assertEqual(scope_amendment.decide(None, None, state, state["actions"][LEAD], dict(id="d")), "widened")
            state["actions"][TURN].update(stage="development", scopeRefusal=dict(reason="x", files=["y"]))
            self.assertEqual(scope_amendment.decide(None, None, state, state["actions"][LEAD], dict(id="d")), "amended")
        self.assertEqual(widen.call_count, 1)


class CarriedTests(unittest.TestCase):
    """What approved turns changed beyond an earlier plan is on the branch: every later scope of the Task carries it."""

    def state(self):
        state = journal()
        gate = dict(issue=123, stage="development", status="settled", epoch=11)
        state["actions"].update(
            d1=dict(gate, id="d1", disposition="approved", outOfPlan=["tools/check.mjs", ".github/workflows/ci.yml"]),
            d2=dict(gate, id="d2", disposition="approved", outOfPlan=["infra/tests/a.tftest.hcl", "tools/check.mjs"]),
            d3=dict(gate, id="d3", disposition="interrupted", outOfPlan=["never/delivered.ts"]),
            d4=dict(gate, id="d4", issue=9, disposition="approved", outOfPlan=["other/task.ts"]))
        return state

    def test_the_files_of_approved_turns_beyond_their_plan_are_carried_and_no_others(self):
        self.assertEqual(scope_amendment.carried(self.state(), 123),
                         [".github/workflows/ci.yml", "infra/tests/a.tftest.hcl", "tools/check.mjs"])
        self.assertEqual(scope_amendment.carried(journal(), 123), [])

    def test_a_widened_successor_and_a_new_successor_decision_both_list_them(self):
        state = self.state()
        identity = scope_amendment.widen_successor(state, 123, ["infra/outputs.tf"], "needs the output", "lead", 9)
        self.assertEqual(state["tasks"]["123"]["scopeDecisions"][identity]["resources"]["files"],
                         [".github/workflows/ci.yml", "infra/main.tf", "infra/outputs.tf", "infra/tests/a.tftest.hcl", "tools/check.mjs"])
        state = self.state()
        task = state["tasks"]["123"]
        task.update(approvedPlan="p1", active="dev", scopeAmendments=[])
        handoff = dict(id="dev", issue=123, stage="development", plan="p1", scopeRefusal=dict(files=["infra/outputs.tf"]))
        with patch("kit.runtime.plans.extract_scope", return_value=["infra/main.tf"]):
            request = scope_amendment.successor_request(state, dict(project="o/r"), 123, handoff, dict(add=["infra/outputs.tf"], reason="why"),
                                                        state["actions"][LEAD], lambda plan: "plan", clock=lambda: 9)
        self.assertEqual(request["resources"]["files"],
                         [".github/workflows/ci.yml", "infra/main.tf", "infra/outputs.tf", "infra/tests/a.tftest.hcl", "tools/check.mjs"])


class ToldTests(Area):
    def test_the_refusal_and_the_reminder_name_the_command_with_the_differing_files(self):
        wanted = 'process-director amend-plan-scope 123 --add infra/outputs.tf --reason "<why the criteria need them>"'
        self.assertIn(wanted, scope_amendment.draft_refusal(123, ["infra/outputs.tf"]))
        self.assertTrue(scope_amendment.draft_refusal(123, ["a"]).startswith(scope_amendment.DRAFT_MARK))
        self.assertNotIn("amend-plan-scope", scope_amendment.draft_refusal(123, []))
        state = journal()
        step = issue_team.owed_step_of({}, state, state["actions"][TURN])
        self.assertIn("the draft adds infra/outputs.tf to the recorded scope decision", step)
        self.assertIn(wanted + " now and settle the draft again", step)

    def test_the_gap_is_read_from_the_refused_draft_and_is_empty_once_the_decision_admits_it(self):
        state = journal()
        self.assertEqual(scope_amendment.draft_gap({}, state, state["actions"][TURN]), ["infra/outputs.tf"])
        scope_amendment.widen_successor(state, 123, ["infra/outputs.tf"], "why", "lead", 1)
        self.assertEqual(scope_amendment.draft_gap({}, state, state["actions"][TURN]), [])
        self.assertNotIn("amend-plan-scope", issue_team.owed_step_of({}, state, state["actions"][TURN]))
        (self.area / "grant/settle-refused.json").write_text(json.dumps(dict(receipt=TURN, assessment="a1", reason="other")))
        self.assertEqual(scope_amendment.draft_gap({}, journal(), journal()["actions"][TURN]), [])


class StopTests(Area):
    def told(self, state, count=1, at=1_000):
        step = issue_team.owed_step_of({}, state, state["actions"][TURN])
        state["actions"][LEAD]["idleReminders"] = dict(step=hashlib.sha256(step.encode()).hexdigest()[:16], count=count, at=at)

    def sweep(self, state, now=2_000, working=False):
        def write(store, snapshot, enabled, key, task, change):
            change(state, state["tasks"][key])
            return True
        info = dict(state="live", address="t1", status=dict(state="working" if working else "idle"), status_ms=1)
        said = []
        done = scope_amendment.sweep(dict(worktree="/w"), None, state, lambda: True, write=write, clock=lambda: now,
                                     observe=lambda *a: info, out=said.append)
        return done, said

    def test_a_lead_told_once_that_does_not_decide_is_stopped_for_a_ruling_that_can_grant_the_scope(self):
        state = journal()
        self.told(state)
        done, said = self.sweep(state)
        task = state["tasks"]["123"]
        own = task["ownerDecision"]
        self.assertTrue(done)
        self.assertEqual((task["stage"], own["governor"], own["resume"], own["scope"], task["active"]),
                         ("owner-decision", stop_rulings.STOP, "plan", ["infra/outputs.tf"], None))
        self.assertEqual((state["actions"][LEAD]["disposition"], state["actions"][TURN]["disposition"]),
                         ("owner-decision", "interrupted"))
        self.assertIn("the Governor can grant the scope", said[0])
        packet = stop_rulings.case(dict(project="o/r"), state, 123, task, own, words=lambda *a: None, load=lambda *a: None)
        self.assertEqual(packet["options"][0], stop_rulings.GRANT_SCOPE)
        self.assertIn("infra/outputs.tf", packet["evidence"])

    def test_the_lead_keeps_the_step_until_it_was_told_and_a_grace_period_passed_and_while_it_works(self):
        untold, early, busy = journal(), journal(), journal()
        self.told(early, at=1_900)
        self.told(busy)
        for state, working in ((untold, False), (early, False), (busy, True)):
            self.assertEqual(self.sweep(state, working=working)[0], False)
            self.assertEqual(state["tasks"]["123"]["stage"], "plan")

    def test_a_ruling_that_grants_the_scope_widens_the_decision_and_resumes_the_task_at_plan(self):
        state = journal()
        self.told(state)
        self.sweep(state)
        store = Store(state)
        own = state["tasks"]["123"]["ownerDecision"]
        packet = dict(action=f"stop/task/{own['asked']}/0", options=[stop_rulings.GRANT_SCOPE, "resume-with-turns"])
        result = dict(route="implement", choice=stop_rulings.GRANT_SCOPE, criterion="It works.", closure="Criterion 1 needs the output.")
        row = stop_rulings.apply_task(dict(project="o/r"), store, 11, 123, packet, result, 3_000)
        task = store.state["tasks"]["123"]
        self.assertEqual((row["choice"], task["stage"]), (stop_rulings.GRANT_SCOPE, "plan"))
        self.assertEqual(task["resources"]["files"], ["infra/main.tf", "infra/outputs.tf"])
        self.assertEqual(task["scopeAmendments"][-1]["governor"], packet["action"])
        self.assertNotIn("ownerDecision", task)


if __name__ == "__main__":
    unittest.main()
