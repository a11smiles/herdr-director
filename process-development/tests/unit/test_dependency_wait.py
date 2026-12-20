"""A development referral that names an open Task as its prerequisite is a dependency wait, not a stop: the Task is
blocked by that Task like any Task that waits for another, no Governor or owner is asked, and it resumes by itself."""
import copy
import unittest
from unittest.mock import Mock, patch

from kit.runtime import dependency_wait, owner_stop
from kit.runtime.dispatch import new_state
from kit.runtime.foresee import waiting
from kit.runtime.question_hold import QuestionHolds

BINDING = dict(slug="r")
CFG = dict(machine="m", project="r")


class Store:
    def __init__(self, state):
        self.state, self.writes = state, 0

    def read(self):
        return self.writes, copy.deepcopy(self.state)

    def append(self, tip, state):
        self.state, self.writes = copy.deepcopy(state), self.writes + 1
        return self.writes


def referred(stopped=None, rulings=0):
    """Task 123 was referred by its developer; Task 456 is its prerequisite. `stopped` is the park an earlier release
    made of that referral (a Governor stop held for process repair), or None for a referral not yet seen."""
    state = new_state("r")
    state.update(epoch=1, owner=dict(machine="m", terminal="t1"))
    state["actions"]["d1"] = dict(id="d1", issue=123, stage="development", ordinal=1, status="settled", epoch=1,
                                  disposition="referred-to-owner")
    state["stages"]["123/development"] = ["d1"]
    state["tasks"] = {"123": dict(stage="owner-decision", active=None, approvedPlan="p", criteria=["AC1"])}
    if stopped:
        state["tasks"]["123"]["ownerDecision"] = stopped
        state["tasks"]["123"]["governorRulings"] = [
            dict(stage="stop", choice="hold-for-process-repair", case=f"stop/task/d1/{n}", at=n) for n in range(rulings)]
    return state


STOP = dict(stage="development", resume="development", receipt="r1", ask=False, at=1, governor="stop", defect=True, noticed=True,
            asked="a1", reason="the development worker referred it without delivering a change, and the Governor held it")


class DependencyWaitTests(unittest.TestCase):
    def advance(self, store, said, *, is_open=lambda number: True):
        link = Mock()
        post = Mock()
        owner_stop.advance(CFG, store, BINDING, store.read()[1], lambda: True, post=post, ask=Mock(), clock=lambda: 50,
                           issue_open=is_open, link=link, read=lambda cfg, key: said)
        return link, post

    def test_the_referral_names_prerequisites_by_number_and_only_a_dependency_referral_does(self):
        self.assertEqual(dependency_wait.named(dict(**{"class": "dependency"}, waitingOn=456)), [456])
        self.assertEqual(dependency_wait.named(dict(waitingOn=["#456", 123, "456", True, "x"])), [456, 123])
        self.assertEqual(dependency_wait.named(dict(**{"class": "other"}, reason="needs #456 first")), [])
        self.assertEqual(dependency_wait.named(None), [])

    def test_a_referral_naming_an_open_task_blocks_the_task_on_it_with_no_governor_turn_and_no_owner(self):
        store = Store(referred())
        link, post = self.advance(store, {"class": "dependency", "waitingOn": 456})
        task = store.state["tasks"]["123"]
        own = task["ownerDecision"]
        link.assert_called_once_with(BINDING, "blocked-by", 123, 456, answer=True)
        self.assertEqual((task["stage"], own["waitsOnTasks"], own["ask"], "governor" in own), ("owner-decision", [456], False, False))
        self.assertEqual((task["answerBlockers"], task["processFaultTurns"]), ([456], ["d1"]))
        self.assertEqual([(row["who"], row["place"]) for row in waiting(store.state, 60)], [("Task #456", "parked")])
        self.assertIn("Task #456 blocks it and is delivered first", own["reason"])
        post.assert_not_called()
        _, told = self.advance(store, {"class": "dependency", "waitingOn": 456})
        self.assertIn("Task #456 blocks it", told.call_args.args[2])

    def test_a_referral_naming_a_closed_task_no_task_or_another_stop_is_what_it_was(self):
        for said, is_open in (({"class": "dependency", "waitingOn": 456}, lambda number: False),
                              ({"class": "other", "reason": "needs a decision"}, lambda number: True),
                              ({"class": "dependency", "waitingOn": 123}, lambda number: True), (None, lambda number: True)):
            store = Store(referred())
            link, _ = self.advance(store, said, is_open=is_open)
            link.assert_not_called()
            self.assertNotIn("waitsOnTasks", store.state["tasks"]["123"].get("ownerDecision") or {})
            self.assertNotIn("dependencyWait", store.state["tasks"]["123"])
        state = referred(dict(STOP, waitsOn=[518]))
        self.assertIsNone(dependency_wait.owed(CFG, state, 123, state["tasks"]["123"], lambda number: True,
                                               read=lambda cfg, key: {"waitingOn": 456}))
        state["tasks"]["123"]["ownerDecision"] = {}
        state["landedTasks"] = {"456": {}}
        self.assertIsNone(dependency_wait.owed(CFG, state, 123, state["tasks"]["123"], lambda number: True,
                                               read=lambda cfg, key: {"waitingOn": 456}))

    def test_a_task_a_governor_stop_already_holds_for_process_repair_converts_on_the_first_pass(self):
        store = Store(referred(STOP, rulings=7))
        link, _ = self.advance(store, {"class": "dependency", "waitingOn": 456})
        task = store.state["tasks"]["123"]
        link.assert_called_once()
        self.assertEqual((task["ownerDecision"]["waitsOnTasks"], "governor" in task["ownerDecision"], task["stage"]),
                         ([456], False, "owner-decision"))
        self.assertEqual(len(task["governorRulings"]), 7)
        # The seven rulings stay recorded as held for process repair: the existing credit counts each as no Governor turn.
        self.assertEqual({row["choice"] for row in task["governorRulings"]}, {"hold-for-process-repair"})
        self.assertEqual(task["processFaultTurns"], ["d1"])
        again, _ = self.advance(store, {"class": "dependency", "waitingOn": 456})
        again.assert_not_called()

    def test_the_task_resumes_by_itself_when_its_prerequisite_is_delivered_and_not_before(self):
        store = Store(referred(STOP, rulings=1))
        self.advance(store, {"class": "dependency", "waitingOn": 456})
        state = store.state
        state["tasks"]["123"]["ownerDecision"]["waitsOnTasks"] = [456]
        holds = QuestionHolds(dict(machine="m", project="r", worktree="/w"), store, lambda: True, clock=lambda: 100,
                              read=lambda args: dict(state="open"), queue=Mock(), report=lambda binding, issue: dict(relationships=[]))
        with patch("kit.runtime.config.project_binding", lambda worktree: dict(BINDING)):
            for opened, stage in (("open", "owner-decision"), ("closed", "development")):
                holds.read = lambda args, opened=opened: dict(state=opened)
                holds.looked = 0
                holds.sweep()
                holds.looked = 0
                holds.sweep()
                self.assertEqual(store.state["tasks"]["123"]["stage"], stage)
        task = store.state["tasks"]["123"]
        self.assertEqual(("ownerDecision" in task, bool(task["slotWait"]), task["ownerReopened"]), (False, True, ["d1"]))


if __name__ == "__main__":
    unittest.main()
