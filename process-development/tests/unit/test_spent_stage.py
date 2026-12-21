"""A correction with no development turn left stops the Task at once, parked, with the open finding named."""
import copy
import unittest
from unittest.mock import Mock, patch

from kit.runtime import owner_stop
from kit.runtime.alerts import question_text
from kit.runtime.dispatch import new_state
from kit.runtime.owner_stop import OwnerStops, finding_summary, route_spent, spent_correction

HEAD = "h" * 40


def spent(turns=5):
    """Issue 7 at conformance: its last review rejected the delivered head and development has used every turn."""
    state = new_state("r")
    state.update(epoch=1, owner=dict(machine="m", terminal="t1"))
    for n in range(1, turns + 1):
        state["actions"][f"d{n}"] = dict(id=f"d{n}", issue=7, stage="development", ordinal=n, status="settled", epoch=1,
                                         disposition="approved", head=HEAD)
        state["stages"].setdefault("7/development", []).append(f"d{n}")
    state["actions"]["c1"] = dict(id="c1", issue=7, stage="conformance", ordinal=1, status="settled", epoch=1,
                                  disposition="revision-required", inputHead=HEAD, finding="f" * 64)
    state["stages"]["7/conformance"] = ["c1"]
    state["actions"]["lead"] = dict(id="lead", issue=7, stage="issue-team", epoch=1, status="acknowledged")
    state["issueTeams"] = {"7": "lead"}
    state["tasks"] = {"7": dict(stage="conformance", active=None, artifact=f"d{turns}", criteria=["AC1"], approvedPlan="p")}
    return state


class SpentStageTests(unittest.TestCase):
    def test_a_refused_correction_is_recognised_only_when_development_is_spent(self):
        state = spent()
        self.assertEqual(spent_correction(state, 7, state["tasks"]["7"])["id"], "c1")
        for label, change in (("a turn is left", lambda s: s["stages"]["7/development"].pop()),
                              ("the owner added turns", lambda s: s["tasks"]["7"].update(ownerTurns=dict(development=5))),
                              ("a worker is active", lambda s: s["tasks"]["7"].update(active="x")),
                              ("the review approved", lambda s: s["actions"]["c1"].update(disposition="approved")),
                              ("a new head awaits review", lambda s: s["actions"]["c1"].update(inputHead="g" * 40)),
                              ("another stage", lambda s: s["tasks"]["7"].update(stage="development")),
                              ("a delivery gate", lambda s: s["tasks"]["7"].update(gateDecision=dict(reason="x")))):
            with self.subTest(label):
                other = copy.deepcopy(state)
                change(other)
                self.assertIsNone(spent_correction(other, 7, other["tasks"]["7"]))
        self.assertEqual(finding_summary(dict(observed=" Referer  keeps\nthe name. ")), "Referer keeps the name.")
        self.assertEqual(finding_summary(dict(kind="plan-findings", findings=[dict(expected="first")])), "first")
        self.assertEqual(finding_summary(dict(observed="word " * 100), limit=20), "word word word word (shortened)")
        self.assertEqual(finding_summary("x"), "")

    def test_the_task_is_parked_for_the_governor_and_resumes_at_its_review_stage(self):
        state = spent()
        task = state["tasks"]["7"]
        # A review that left no recorded finding still goes to the Governor, as a stop without a finding.
        state["actions"]["c1"].pop("finding")
        with patch("kit.runtime.director_channel.correction_for_head", return_value=dict(id="c1")):
            route_spent(state, 7, task, 9, "Referer keeps the name.")
        own = task["ownerDecision"]
        self.assertEqual((task["stage"], own["stage"], own["resume"], own["asked"], own["governor"], own["ask"]),
                         ("owner-decision", "development", "conformance", "c1", "stop", False))
        self.assertEqual(own["stopped"], "the development turn budget is used up and the conformance review still has an "
                                         "open finding: Referer keeps the name")
        self.assertEqual((state["actions"]["lead"]["status"], state["actions"]["lead"]["disposition"]), ("settled", "owner-decision"))
        own = dict(stage="development", resume="conformance", receipt="c1", reason=own["stopped"])
        packet = owner_stop.packet(state, 7, task, own)
        title, text = question_text(dict(issue=7), dict(packet, reason="Task #7 is parked: " + own["reason"]), None)
        self.assertNotIn("\n", title + text)
        self.assertIn("open finding: Referer keeps the name. Task #7 stopped at development", text)
        self.assertEqual(packet["options"], [owner_stop.RESUME], "keeping it parked is no answer the process offers (audit/gate)")
        before = copy.deepcopy(state)
        route_spent(state, 7, task, 10)
        self.assertEqual(state, before)
        owner_stop.resume(state, 7, task)
        self.assertEqual((task["stage"], task["ownerTurns"], state["actions"]["lead"]["disposition"]),
                         ("conformance", dict(development=5), "interrupted"))
        self.assertFalse({"spentStage", "ownerDecision"} & set(task))
        self.assertIsNone(spent_correction(state, 7, task))
        # a recorded finding goes to the Governor, and the owner is not asked
        state = spent()
        route_spent(state, 7, state["tasks"]["7"], 9)
        self.assertEqual((state["tasks"]["7"]["ownerDecision"]["governor"], state["tasks"]["7"]["ownerDecision"]["ask"]), ("c1", False))

    def test_the_sweep_routes_a_spent_task_and_runs_on_its_own_timer(self):
        state = spent()
        store = Mock()
        store.read.side_effect = lambda: (1, state)
        posted = []
        with patch.object(owner_stop, "summarize", return_value="Referer keeps the name."):
            self.assertTrue(owner_stop.advance({}, store, None, copy.deepcopy(state), lambda: True,
                                               post=lambda *a: posted.append(a), ask=Mock()))
        self.assertEqual((state["tasks"]["7"]["stage"], state["tasks"]["7"]["spentStage"]["summary"], posted),
                         ("owner-decision", "Referer keeps the name.", []))
        landed = spent()
        landed["landedTasks"] = {"7": {}}
        self.assertFalse(owner_stop.advance({}, store, None, landed, lambda: True, post=Mock(), ask=Mock()))
        now = [100]
        work = Mock(side_effect=[None, RuntimeError("x")])
        service = OwnerStops(dict(machine="m", worktree="/w"), store, lambda: True, clock=lambda: now[0], work=work)
        service.poll()
        service.thread.join()
        service.poll()
        self.assertEqual(work.call_count, 1)
        now[0] += 15
        service.poll()
        service.thread.join()
        self.assertEqual(work.call_count, 2)
        with patch("kit.runtime.config.project_binding", return_value=dict(slug="r")), \
                patch.object(owner_stop, "advance") as advance:
            OwnerStops(dict(machine="m", worktree="/w"), store, lambda: False).sweep()
            OwnerStops(dict(machine="other", worktree="/w"), store, lambda: True).sweep()
            advance.assert_not_called()
            OwnerStops(dict(machine="m", worktree="/w"), store, lambda: True).sweep()
            advance.assert_called_once()


if __name__ == "__main__":
    unittest.main()
