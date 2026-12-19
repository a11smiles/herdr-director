"""An implementation choice the first reading does not settle is ruled by the Governor, not put to the owner."""
import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from kit.runtime import choice_ruling, implementation_choice
from kit.runtime.dispatch import BudgetExhausted
from kit.runtime.plans import read_plan
from test_choice_refusal import assigned
from test_effects import MemoryStore

UNVERIFIED = "Keep the isolated install and zip with symlinks; relies on zip deploy restoring symlinks, which is unverified here."
HOISTED = "Use a hoisted layout so neither package holds a symlink; changes the planned install step."
UNSETTLED = "the evidence did not settle the implementation choice or its impact"


def governor(answers):
    """A Governor that leaves the first reading (unrated risk) unsettled and answers the ruling case from `answers`."""
    seen = []

    def evaluate(case):
        seen.append(case)
        ruling = dict(case, actor="codex-governor", model="gpt-6.2-astra", nextActor="developer", criterion=case["criteria"][0])
        if case["risk"] == "unknown":
            ruling.update(choice=None, indeterminate=True, impact="unknown", impactEvidence=None, decidingEvidence=None,
                          closure="The packet contains no observed deployment result.")
        else:
            ruling.update(answers(case))
        return dict(ruling=ruling, signature="fixture")
    return evaluate, seen


def asked(root, area, env, task, run):
    """Send the developer's proposal with the worker command, run `run` once the request is out, return the reply."""
    path = root / "options.json"
    path.write_text(json.dumps(dict(criterion=task["criteria"][0], options=[UNVERIFIED, HOISTED])))
    with subprocess.Popen([area / "grant/process-worker", "choice", path], env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True) as cli:
        try:
            for _ in range(200):
                if list((area / "outbox").glob("choice-*.json")):
                    break
                time.sleep(.02)
            run()
            output, error = cli.communicate(timeout=10)
        finally:
            if cli.poll() is None:
                cli.kill()
    return json.loads(output)


class RulingCaseTests(unittest.TestCase):
    FIRST = dict(project="r", issue=11, action="implementation/" + "a" * 64, category="implementation", risk="unknown",
                 criteria=["AC1"], nextActors=["developer"], options=["measure-nested-signal-exit", UNVERIFIED, HOISTED],
                 evidence=json.dumps(dict(criterion="AC1", revision="b" * 40, stage="development", planDigest="p" * 64,
                                          registeredCheck=dict(path="heavy-lock.py"))), measurement="m" * 64)

    def test_the_case_states_the_rule_and_carries_the_options_the_criteria_and_the_plan_to_quote(self):
        from kit.runtime.governor import quoted, validate_packet
        case = choice_ruling.packet(self.FIRST, dict(criteria=["AC1", "AC2"]), "## Criterion 1\n" + "step " * 4000)
        validate_packet(case)
        facts = json.loads(case["evidence"])
        self.assertEqual((case["action"], case["risk"], case["options"]),
                         (self.FIRST["action"], "medium", [UNVERIFIED, HOISTED, choice_ruling.OWNER]))
        self.assertEqual((facts["options"], facts["writtenCriteria"], len(facts["planBeginning"]), "registeredCheck" in facts),
                         ([UNVERIFIED, HOISTED], ["AC1", "AC2"], choice_ruling.EXCERPT, False))
        self.assertIn("does not rest on behaviour that nobody has verified", facts["question"])
        self.assertIn("only when the options differ in what a written criterion delivers", facts["question"])
        self.assertTrue(quoted("relies on zip deploy restoring symlinks, which is unverified here.", case["evidence"]))
        self.assertNotEqual(case["measurement"], self.FIRST["measurement"])
        self.assertEqual(choice_ruling.owner_packet(case)["options"], [UNVERIFIED, HOISTED])

    def test_the_outcome_is_the_ruled_option_a_product_difference_for_the_owner_or_the_plan(self):
        case = choice_ruling.packet(self.FIRST, dict(criteria=["AC1"]), None)
        ruled = choice_ruling.outcome(case, dict(route="implement", choice=HOISTED, criterion="AC1", closure="Install hoisted.",
                                                 action=case["action"]))
        self.assertEqual((ruled["route"], ruled["choice"], ruled["ruledBy"]), ("implement", HOISTED, "governor"))
        owner = choice_ruling.outcome(case, dict(route="implement", choice=choice_ruling.OWNER, criterion="AC1",
                                                 closure="One deploys the web app only,\nthe other both apps."))
        self.assertEqual((owner["route"], owner["product"]), ("owner", True))
        self.assertEqual(owner["reason"], "the options differ in what a written criterion delivers. Criterion: AC1 "
                                          "Difference: One deploys the web app only, the other both apps.")
        for name, result in (("an answer that settles nothing", dict(route="owner")),
                             ("a refused answer", dict(route="owner", reason="governor answer refused: check")),
                             ("no turn", dict(route="owner", reason="the Governor's own turns for this Task are used up"))):
            with self.subTest(name):
                stands = choice_ruling.outcome(case, result)
                self.assertEqual((stands["route"], "question" in stands), (choice_ruling.PLAN_STANDS, False))
                self.assertIn("Nobody else is asked: the approved plan stands.", stands["reason"])
        self.assertEqual(choice_ruling.outcome(case, dict(route="await-evidence"))["route"], "await-evidence")

    def test_a_governor_with_no_turn_left_gets_the_one_turn_of_a_new_kind_of_decision(self):
        case = choice_ruling.packet(self.FIRST, dict(criteria=["AC1"]), None)
        cfg = dict(machine="m", governorEvidence="e")
        for name, turns, given, expected in (("a turn is left", [dict(route="implement")], [], "implement"),
                                             ("the kind's turn is given", [BudgetExhausted("spent"), dict(route="implement")], [True], "implement"),
                                             ("the kind had its turn", [BudgetExhausted("spent")], [False], "owner"),
                                             ("the given turn is refused too", [BudgetExhausted("spent")] * 2, [True], "owner")):
            with self.subTest(name):
                run, grant = Mock(side_effect=turns), Mock(side_effect=given)
                result = choice_ruling.decide(cfg, Mock(), 1, Mock(), Mock(), case, decide_case=run, grant=grant)
                self.assertEqual((result["route"], run.call_count, grant.call_count), (expected, len(turns), len(given)))
                if given:
                    self.assertEqual(grant.call_args.args[2:], (11, choice_ruling.KIND))


class RecordTests(unittest.TestCase):
    def test_a_ruled_option_amends_the_plan_every_later_turn_is_told_and_ends_the_alert_that_asked_the_owner(self):
        store = MemoryStore()
        action = "implementation/" + "a" * 64
        store.state.update(epoch=1, tasks={"11": dict(approvedPlan="p" * 64)}, actions={"a" * 64: dict(status="acknowledged")},
                           questions=dict(old=dict(issue=11, details="d1"), new=dict(issue=11, details="d2")))
        details = dict(action=action)
        self.assertFalse(choice_ruling.stale(store.state, store.state["questions"]["old"], details), "not ruled yet")
        self.assertEqual(choice_ruling.brief(store.state["tasks"]["11"]), "")
        ruled = dict(route="implement", action=action, criterion="AC1", choice=HOISTED, closure="Install with\nnode-linker=hoisted.")
        self.assertTrue(choice_ruling.record(store, 1, 11, ruled, None, 50))
        task = store.state["tasks"]["11"]
        self.assertEqual(task["planAmendments"], [dict(case=action, criterion="AC1", choice=HOISTED, plan="p" * 64, at=50,
                                                       statement="Install with node-linker=hoisted.")])
        self.assertTrue(choice_ruling.stale(store.state, store.state["questions"]["old"], details))
        self.assertFalse(choice_ruling.stale(store.state, store.state["questions"]["old"], dict(action="owner-stop/x")))
        told = choice_ruling.brief(task)
        self.assertIn("each ruling amends the approved plan: where a step of the plan differs, the ruling governs", told)
        self.assertIn(json.dumps(HOISTED) + ". Install with node-linker=hoisted.", told)
        self.assertEqual(choice_ruling.brief(dict(task, approvedPlan="q" * 64)), "", "a later plan has its own text")
        # A product difference keeps its own Question open and withdraws any other Alert of the choice.
        self.assertTrue(choice_ruling.record(store, 1, 11, dict(route="owner", action=action), "new", 60))
        self.assertEqual(len(store.state["tasks"]["11"]["planAmendments"]), 1)
        self.assertEqual([choice_ruling.stale(store.state, store.state["questions"][key], details) for key in ("old", "new")],
                         [True, False])
        self.assertFalse(choice_ruling.record(store, 1, 12, ruled, None, 70), "no such Task")

    def test_an_alert_of_a_choice_is_withdrawn_when_the_turn_that_asked_has_ended(self):
        turn = "b" * 64
        state = dict(tasks={"11": {}}, actions={turn: dict(status="acknowledged")})
        rec, details = dict(issue=11, details="d1"), dict(action="implementation/" + turn)
        self.assertFalse(choice_ruling.stale(state, rec, details), "the turn is out and can still take the answer")
        state["actions"][turn]["status"] = "settled"
        self.assertTrue(choice_ruling.stale(state, rec, details))
        self.assertFalse(choice_ruling.stale(state, rec, dict(action="implementation/" + "c" * 64)), "a turn this journal does not hold")


class ChoiceRouteTests(unittest.TestCase):
    def test_an_open_alert_that_asked_the_owner_an_engineering_choice_is_ruled_and_withdrawn(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store, cfg, task, area, env = assigned(root)
            first, seen = governor(lambda case: {})
            # The earlier release: an unsettled first reading asked the owner.
            earlier = Mock()
            earlier.packet.side_effect = lambda packet, *rest: packet
            earlier.decide.return_value = dict(route="owner", reason=UNSETTLED)
            earlier.outcome.side_effect = lambda case, result: result
            earlier.owner_packet.side_effect = lambda case: case
            with patch.object(implementation_choice, "choice_ruling", earlier):
                reply = asked(root, area, env, task, lambda: implementation_choice.handle_choices(cfg, store, Mock(), first))
            key = reply["question"]
            self.assertEqual((reply["route"], store.state["questions"][key]["state"], len(seen)), ("owner", "pending", 1))
            ruling, seen = governor(lambda case: dict(
                choice=HOISTED, indeterminate=False, closure="Install with node-linker=hoisted; it replaces the planned install step.",
                decidingEvidence="relies on zip deploy restoring symlinks, which is unverified here."))
            implementation_choice.handle_choices(cfg, store, Mock(), ruling)
            self.assertEqual([case["risk"] for case in seen], ["medium"], "the first reading is not asked again")
            digest = next((area / "outbox").glob("choice-*.json")).stem.removeprefix("choice-")
            told = json.loads(subprocess.check_output([area / "grant/process-worker", "decision", digest], env=env, text=True))
            self.assertEqual((told["route"], told["choice"], told["ruledBy"]), ("implement", HOISTED, "governor"))
            state = store.state
            details = json.loads(read_plan(Path(cfg["witness"]).with_suffix(".alerts"), state["questions"][key]["details"]))
            self.assertTrue(choice_ruling.stale(state, state["questions"][key], details))
            self.assertEqual([row["choice"] for row in state["tasks"]["11"]["planAmendments"]], [HOISTED])
            self.assertEqual(list(state["questions"]), [key], "no second Alert")
            implementation_choice.handle_choices(cfg, store, Mock(), ruling)
            self.assertEqual(len(seen), 1, "a ruled choice is not ruled again")

    def test_the_owner_is_asked_only_a_difference_in_what_a_criterion_delivers_and_told_which_and_how(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store, cfg, task, area, env = assigned(root)
            differs, seen = governor(lambda case: dict(
                choice=choice_ruling.OWNER, indeterminate=False, closure="The first serves signed-in users only.",
                decidingEvidence="Reuse the existing verified receipt."))
            reply = asked(root, area, env, task, lambda: implementation_choice.handle_choices(cfg, store, Mock(), differs))
            self.assertEqual(([case["risk"] for case in seen], reply["route"], reply["product"]), (["unknown", "medium"], "owner", True))
            state = store.state
            question = state["questions"][reply["question"]]
            details = json.loads(read_plan(Path(cfg["witness"]).with_suffix(".alerts"), question["details"]))
            self.assertEqual(details["options"], [UNVERIFIED, HOISTED])
            self.assertEqual(details["reason"], "the options differ in what a written criterion delivers. Criterion: "
                             + task["criteria"][0] + " Difference: The first serves signed-in users only.")
            self.assertFalse(choice_ruling.stale(state, question, details))
            self.assertNotIn("planAmendments", state["tasks"]["11"])
            implementation_choice.handle_choices(cfg, store, Mock(), differs)
            self.assertEqual(len(seen), 2, "a product Question waits for its owner")

    def test_a_choice_nobody_rules_leaves_the_plan_standing_and_asks_nobody(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store, cfg, task, area, env = assigned(root)
            silent, seen = governor(lambda case: dict(choice=None, indeterminate=True, closure="Nothing decides it.",
                                                      decidingEvidence=None))
            reply = asked(root, area, env, task, lambda: implementation_choice.handle_choices(cfg, store, Mock(), silent))
            self.assertEqual((reply["route"], len(seen), store.state.get("questions", {})), (choice_ruling.PLAN_STANDS, 2, {}))
            self.assertIn("the approved plan stands", reply["reason"])
            self.assertEqual(store.state["tasks"]["11"]["choiceRuled"][reply["action"]]["route"], choice_ruling.PLAN_STANDS)


if __name__ == "__main__":
    unittest.main()
