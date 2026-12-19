"""Turns lost to a fault of the process are not counted, and a stop nobody in the process can move asks its owner."""
import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kit.runtime import convergence, dispatch, operational, owner_park, owner_stop, stop_rulings, worker_receipts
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


def spent_task_park():
    """The stop of a registered Task whose Governor has truly no turn left: (state, record, park)."""
    state = held_task()
    task = state["tasks"]["7"]
    for row in task["governorRulings"]:
        row.update(choice="resume-with-turns", statement="do it", criterion="AC1")
    task["governorRulings"].append(dict(stage="stop", case="stop/task/a1/5", reason=stop_rulings.NO_TURNS, at=9))
    asked = {key: value for key, value in task["ownerDecision"].items() if key not in ("defect", "examined", "reason")}
    return state, task, stop_rulings.task_stop(state, 7, task, dict(asked, reason=SPENT), 60)


STOPPED = "it referred the correction without delivering a change"


def spent_entry_park():
    """The same for an existing pull request: (state, record, park)."""
    turn = lambda key, stage, how="approved": dict(id=key, issue=7, stage=stage, status="settled", disposition=how, epoch=1,
                                                   cause="c", terminal="t1")
    rulings = [dict(stage="stop", case=f"stop/pr/9-h1/{index}", choice="resume-with-turns", statement="do it", criterion="AC1",
                    reason="act on it", at=index, ran=index) for index in range(5)]
    rulings.append(dict(stage="stop", case="stop/pr/9-h1/5", reason=stop_rulings.NO_TURNS, at=9))
    entry = dict(pr=9, head="h1", next="resume-existing-pr", governorRulings=rulings)
    state = dict(project="r", epoch=1, actions={**{f"d{n}": turn(f"d{n}", "development", "referred-to-owner") for n in range(3)},
                                                **{f"g{n}": turn(f"g{n}", "governor") for n in range(5)}},
                 stages={"7/development": ["d0", "d1", "d2"], "7/governor": [f"g{n}" for n in range(5)]},
                 migrationInventory={"7": entry}, tasks={}, issueTeams={})
    asked = dict(pr=9, head="h1", stage="development", reason=STOPPED, noticed=True, quiet=True)
    return state, entry, stop_rulings.entry_stop(state, 7, entry, asked, 60)


def spent_convergence_park():
    """The same for a correction loop that did not converge (convergence.rule): (state, record, park)."""
    from test_convergence import FINDING, gone_to_governor
    from test_effects import MemoryStore
    state = gone_to_governor()
    store = MemoryStore()
    store.state = state
    with tempfile.TemporaryDirectory() as tmp, patch("kit.runtime.governor.decide_case", side_effect=dispatch.BudgetExhausted("spent")):
        cfg = dict(machine="m", project="r", witness=str(Path(tmp, "head")), governorEvidence=str(Path(tmp, "evidence")),
                   targets=dict(convergence=dict(harness="claude", model="opus")))
        load = lambda action: FINDING
        packet = lambda *args: convergence.case_packet(*args, load=load, respond=lambda *a: None, repository=lambda *a: None)
        convergence.rule(cfg, store, Mock(), evaluate=Mock(), clock=lambda: 20, packet=packet, load=load)
    task = store.state["tasks"]["7"]
    return store.state, task, task["ownerDecision"]


class GovernorSpentEndTests(unittest.TestCase):
    """Every stop a Governor case can end on with no turn left to rule: who is asked. A stop that would be parked
    with nobody asked goes to its owner: one notice, one Alert of two options, and a resumption that gives the
    Governor five turns with the stages. The implementation choice goes on by the approved plan instead."""
    PARKS = (("a registered Task's stop", spent_task_park, False),
             ("an existing pull request's stop", spent_entry_park, True),
             ("a correction loop that did not converge", spent_convergence_park, False))

    def test_a_stop_the_governor_has_no_turn_left_for_asks_its_owner_wherever_the_case_was_opened(self):
        for name, build, entry in self.PARKS:
            with self.subTest(name):
                state, record, own = build()
                self.assertEqual((own.get("governorSpent"), "governor" in own, "defect" in own), (True, False, False))
                self.assertIn(", and " + stop_rulings.NO_TURNS + ". Turns used: ", own["reason"])
                record["ownerDecision"] = own
                if entry:
                    self.assertTrue(stop_rulings.asks_owner(own))
                    self.assertIn(own["reason"], owner_park.notice(record, own, None))
                    packet = owner_park.alert_packet(state, 7, own)
                    owner_park.apply(state, dict(issue=7), dict(action=packet["action"], options=packet["options"]), owner_park.RESUME)
                    self.assertEqual(packet["options"], [owner_park.RESUME, owner_park.HOLD])
                else:
                    self.assertTrue(own["ask"])
                    self.assertIsNone(convergence.owed_ruling(state, 7, record, 61), "it is not sent back to the Governor")
                    self.assertIn("Answer the Alert for this Task in Herdr", owner_stop.notice(own))
                    packet = owner_stop.packet(state, 7, record, own)
                    owner_stop.apply(state, dict(issue=7), dict(action=packet["action"], options=packet["options"]), record, owner_stop.RESUME)
                    self.assertEqual(packet["options"], [owner_stop.RESUME, owner_stop.HOLD])
                self.assertEqual((record.get("ownerDecision"), record["ownerTurns"]["governor"]), (None, 5))
        with self.subTest("an implementation choice goes on by the approved plan, and says nobody else is asked"):
            from kit.runtime import choice_ruling
            case = dict(action="implementation/w1", issue=7)
            stands = choice_ruling.outcome(case, dict(route="owner", reason=stop_rulings.NO_TURNS))
            self.assertEqual(stands["route"], choice_ruling.PLAN_STANDS)
            self.assertIn(stop_rulings.NO_TURNS, stands["reason"])


class TurnRecountTests(unittest.TestCase):
    def test_a_stage_stopped_as_spent_goes_on_when_the_turns_lost_to_a_process_fault_are_left_out(self):
        state = held_task()
        task = state["tasks"]["7"]
        self.assertEqual([dispatch.process_fault_turns(state, 7, stage) for stage in ("refinement", "plan", "governor")], [1, 0, 5])
        self.assertEqual(stop_rulings.spent_stage(task["ownerDecision"]), "refinement")
        # The stop of a stage's last turn is the same stop in its other words; a spent stage with a finding is not.
        self.assertEqual(stop_rulings.spent_stage(dict(stopped="the plan turn budget is used up")), "plan")
        self.assertIsNone(stop_rulings.spent_stage(dict(stopped="the plan turn budget is used up and the qa review still has an open finding")))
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
        # The journal keeps the declaration of the newest draft only: a rejected no-change plan that a draft naming a
        # file replaced before the rule existed is known by its stored text.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "head.plans")
            root.mkdir()
            texts = {name: f"## Criterion 1\nAC1\n\n## Scope\n\n{scope}\n".encode()
                     for name, scope in (("declared", "No repository change: live settings only"), ("file", "- `docs/a.txt`"))}
            digests = {name: hashlib.sha256(raw).hexdigest() for name, raw in texts.items()}
            for name, raw in texts.items():
                (root / digests[name]).write_bytes(raw)
            state = held_task()
            task = state["tasks"]["7"]
            state["actions"].update(p1=review("p1", digests["declared"]), p2=review("p2", digests["file"]), p3=review("p3", "0" * 64))
            state["stages"]["7/plan"] = ["p1", "p2", "p3"]
            declares = operational.stored_declaration(dict(witness=str(Path(tmp, "head"))))
            self.assertEqual((operational.unruled_reviews(state, 7, task), operational.unruled_reviews(state, 7, task, declares)), ([], ["p1"]))
        self.assertIn("No development, conformance, QA or delivery step is expected", operational.REVIEW_NOTE)
        self.assertIn("the owner's answer to the Alert, which the process records with the Task, is that record", operational.REVIEW_NOTE)
        # A referred turn whose stop the Governor gave a way on, and a Governor ruling that did, are turns.
        state = held_task()
        for row in state["tasks"]["7"]["governorRulings"]:
            row.update(choice="resume-with-turns", statement="do it", criterion="AC1")
        self.assertEqual([dispatch.process_fault_turns(state, 7, stage) for stage in ("refinement", "governor")], [0, 0])

    def test_a_stop_with_the_stage_and_the_governor_truly_spent_asks_its_owner_once_with_the_counts(self):
        state, task, own = spent_task_park()
        asked = {key: value for key, value in held_task()["tasks"]["7"]["ownerDecision"].items() if key not in ("defect", "examined", "reason")}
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


class FindingRowsTests(unittest.TestCase):
    def test_a_plan_reviews_findings_are_kept_bounded_for_the_journal_with_its_settlement(self):
        from unittest.mock import patch
        from kit.runtime import reviews
        finding = dict(kind="plan-findings", findings=[dict(kind="criterion-gap", criterion="AC1", expected="e", observed="o" * 400),
                                                       dict(kind="extra-step", step="run it twice", observed="no criterion needs it")])
        rows = reviews.finding_rows(finding)
        self.assertEqual(rows, [dict(number=1, kind="criterion-gap", criterion="AC1", observed="o" * 300),
                                dict(number=2, kind="extra-step", observed="no criterion needs it")])
        self.assertEqual(len(reviews.finding_rows(dict(kind="plan-findings", findings=[dict(kind="extra-step")] * 30))), reviews.FINDING_ROWS)
        self.assertEqual(reviews.finding_rows(dict(kind="scope", observed="x")), [dict(number=1, kind="scope", observed="x")])
        with tempfile.TemporaryDirectory() as tmp:
            area = Path(tmp)
            (area / "outbox").mkdir()
            raw = json.dumps(finding).encode()
            digest = hashlib.sha256(raw).hexdigest()
            (area / "outbox" / (digest + ".finding")).write_bytes(raw)
            state = dict(tasks={"7": dict(criteria=["AC1"])}, actions={})
            with patch.object(worker_receipts, "read_plan", return_value=b"plan"), patch.object(worker_receipts, "retain_finding"):
                kept = worker_receipts.verify_worker_finding({"witness": str(area / "head")}, area, state, dict(issue=7, stage="plan", plan="p"), digest)
            self.assertEqual(kept, rows, "the broker records what the verifier returns as the action's findingRows")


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
