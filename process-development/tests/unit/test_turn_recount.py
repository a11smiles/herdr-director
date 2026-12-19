"""Turns lost to a fault of the process are not counted, and a stop nobody in the process can move asks its owner."""
import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from kit.runtime import convergence, dispatch, operational, owner_stop, stop_rulings, worker_receipts
from kit.runtime.dispatch import Refused

SPENT = "dispatching refinement was refused because the stage has no turn left (stage limit reached); only a ruling gives it one"


def held_task():
    """A Task as #434 stood: five refinement turns, one of them referred and held for process repair, a turn ended with
    a yielded seat, and the Governor's five turns all spent on holding it for process repair."""
    turn = lambda key, stage, how="approved", **more: dict(id=key, issue=7, stage=stage, status="settled", disposition=how,
                                                           epoch=1, cause="c", terminal="t1", **more)
    actions = {key: turn(key, "refinement") for key in ("r1", "r2", "r4", "r5")}
    actions["r3"] = turn("r3", "refinement", "referred-to-owner")
    actions["y1"] = turn("y1", "refinement", "interrupted", idleClosed=dict(seatYielded=True))
    actions.update({key: turn(key, "governor") for key in ("g1", "g2", "g3", "g4", "g5")})
    rulings = [dict(stage="stop", case=f"stop/task/{name}/{index}", choice="hold-for-process-repair", reason="repair the validator", at=index)
               for index, name in enumerate(("r3", "e1", "e2", "e3", "e4"))]
    own = dict(governor="stop", defect=True, examined=dict(kit="an earlier release", mark="m"), stage="refinement", resume="plan",
               receipt="rc", asked="a1", stopped=SPENT, reason=SPENT + ", and " + stop_rulings.NO_TURNS, at=1, ask=False)
    task = dict(stage="owner-decision", criteria=["AC1"], active=None, governorRulings=rulings, ownerDecision=own)
    return dict(project="r", epoch=1, owner=dict(machine="m"), actions=actions, tasks={"7": task}, issueTeams={},
                stages={"7/refinement": ["r1", "r2", "r3", "y1", "r4", "r5"], "7/governor": ["g1", "g2", "g3", "g4", "g5"]})


class TurnRecountTests(unittest.TestCase):
    def test_a_stage_stopped_as_spent_goes_on_when_the_turns_lost_to_a_process_fault_are_left_out(self):
        state = held_task()
        task = state["tasks"]["7"]
        self.assertEqual([dispatch.process_fault_turns(state, 7, stage) for stage in ("refinement", "plan", "governor")], [1, 0, 5])
        self.assertEqual(stop_rulings.spent_stage(task["ownerDecision"]), "refinement")
        what = stop_rulings.reexamine(state, 7, task, 50)
        self.assertIn("its refinement stage has a turn again", what)
        self.assertIn("no Governor turn is spent on it", what)
        self.assertEqual((task["stage"], task.get("ownerDecision"), task["slotWait"]), ("plan", None, 50))
        self.assertNotIn("processFaultTurns", task, "no rejection of a no-change plan was there to record")
        # A rejection of the declared no-change plan by a review not told what such a plan is judged on is recorded
        # as lost at the re-examination, and stays so when a later draft replaces the plan; one told the rule counts.
        state = held_task()
        task = state["tasks"]["7"]
        review = lambda key, plan, **more: dict(id=key, issue=7, stage="plan", status="settled", disposition="revision-required",
                                                epoch=1, cause="c", terminal="t2", plan=plan, **more)
        state["actions"].update(p1=review("p1", "earlier"), p2=review("p2", "nochange"), p3=review("p3", "nochange", routeRule=1))
        state["stages"]["7/plan"] = ["p1", "p2", "p3"]
        task["noRepositoryChange"] = dict(plan="nochange", reason="live settings only")
        self.assertEqual(operational.unruled_reviews(state, 7, task), ["p2"])
        stop_rulings.reexamine(state, 7, task, 50)
        self.assertEqual(task["processFaultTurns"], ["p2"])
        task["noRepositoryChange"] = dict(plan="a later draft", reason="live settings only")
        self.assertEqual((dispatch.process_fault_turns(state, 7, "plan"), operational.note_unruled(state, 7, task)), (1, []))
        self.assertIn("No development, conformance, QA or delivery step is expected", operational.REVIEW_NOTE)
        self.assertIn("the owner's answer to the Alert, which the process records with the Task, is that record", operational.REVIEW_NOTE)
        # A referred turn whose stop the Governor gave a way on, and a Governor ruling that did, are turns.
        state = held_task()
        for row in state["tasks"]["7"]["governorRulings"]:
            row.update(choice="resume-with-turns", statement="do it", criterion="AC1")
        self.assertEqual([dispatch.process_fault_turns(state, 7, stage) for stage in ("refinement", "governor")], [0, 0])

    def test_a_stop_with_the_stage_and_the_governor_truly_spent_asks_its_owner_once_with_the_counts(self):
        state = held_task()
        task = state["tasks"]["7"]
        for row in task["governorRulings"]:
            row.update(choice="resume-with-turns", statement="do it", criterion="AC1")
        task["governorRulings"].append(dict(stage="stop", case="stop/task/a1/5", reason=stop_rulings.NO_TURNS, at=9))
        asked = {key: value for key, value in task["ownerDecision"].items() if key not in ("defect", "examined", "reason")}
        own = stop_rulings.task_stop(state, 7, task, dict(asked, reason=SPENT), 60)
        self.assertEqual((own["ask"], own["governorSpent"], "governor" in own, "defect" in own), (True, True, False, False))
        self.assertEqual(own["reason"], SPENT + ", and " + stop_rulings.NO_TURNS + ". Turns used: refinement 5, governor 5")
        task["ownerDecision"] = own
        self.assertIsNone(convergence.owed_ruling(state, 7, task, 61), "it is not sent back to the Governor")
        self.assertIn("Answer the Alert for this Task in Herdr", owner_stop.notice(own))
        packet = owner_stop.packet(state, 7, task, own)
        self.assertEqual(packet["options"], [owner_stop.RESUME, owner_stop.HOLD])
        kept = copy.deepcopy(state)
        rec = dict(issue=7)
        owner_stop.apply(state, rec, dict(action=packet["action"], options=packet["options"]), task, owner_stop.RESUME)
        self.assertEqual((task["stage"], task["ownerTurns"]["governor"], task["ownerTurns"]["refinement"], rec["applied"]), ("plan", 5, 5, True))
        task = kept["tasks"]["7"]
        owner_stop.apply(kept, dict(issue=7), dict(action=packet["action"], options=packet["options"]), task, owner_stop.HOLD)
        self.assertEqual((task["stage"], task["ownerDecision"]["held"]), ("owner-decision", True))
        # A lost turn among them leaves the stop the Governor's, with nobody asked for a budget.
        state = held_task()
        task = state["tasks"]["7"]
        task["governorRulings"].append(dict(stage="stop", case="stop/task/a1/5", choice="hold-for-process-repair", reason="x", at=9))
        own = stop_rulings.task_stop(state, 7, task, dict(asked, reason=SPENT), 60)
        self.assertEqual((own["governor"], own["ask"], own["defect"]), ("stop", False, True))


class RouteRuleMarkTests(unittest.TestCase):
    def test_the_review_of_a_declared_no_change_plan_is_marked_as_told_the_route_rule(self):
        from test_acknowledged_with_result import drafted, plan_review
        for declared in (True, False):
            with self.subTest(declared=declared), tempfile.TemporaryDirectory() as tmp:
                cfg, store, turn, area = drafted(tmp)
                worker_receipts.receive(cfg, store, turn)
                state = store.state
                task = state["tasks"]["7"]
                if declared:
                    task["noRepositoryChange"] = dict(plan=task["candidatePlan"], reason="live settings only")
                else:
                    task.pop("noRepositoryChange", None)
                review = plan_review(state)
                self.assertEqual(review.get("routeRule"), operational.ROUTE_RULE if declared else None)


class DraftFieldsTests(unittest.TestCase):
    def test_a_draft_that_names_its_task_and_candidate_is_told_which_field_it_lacks(self):
        with tempfile.TemporaryDirectory() as tmp:
            area = Path(tmp)
            (area / "outbox").mkdir()
            action = dict(issue=7, previousPlan="p0", stage="refinement")
            state = dict(tasks={"7": dict(criteria=["AC1"], resourceAssessment="p0")})

            def refusal(draft):
                raw = json.dumps(draft).encode()
                digest = hashlib.sha256(raw).hexdigest()
                (area / "outbox" / (digest + ".assessment")).write_bytes(raw)
                env = SimpleNamespace(cfg={}, state=state, action=action, area=area, digest=digest)
                with self.assertRaises(Refused) as refused:
                    worker_receipts.assess_refinement(env)
                return str(refused.exception)
            named = dict(issue=7, previous="p0", text="## Criterion 1\nAC1\n")
            self.assertEqual(refusal(named), "draft must hold exactly the fields issue, previous, resources, text; it lacks resources")
            self.assertEqual(refusal(dict(named, resources={}, note="x")),
                             "draft must hold exactly the fields issue, previous, resources, text; it adds note")
            self.assertEqual(refusal(dict(named, resources={}, previous="p9")), "draft must identify the assigned Task and previous candidate")


if __name__ == "__main__":
    unittest.main()
