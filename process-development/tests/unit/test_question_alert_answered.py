import unittest
from unittest.mock import patch

from kit.runtime import owner_stop, question_hold
from kit.runtime.question_hold import await_answer, hold, prompt_sweep
from test_question_hold import ASKED, asking


def held_state():
    state = asking()
    task = state["tasks"]["7"]
    task["active"] = None
    hold(state, 7, task, ASKED, 9)
    return state, task


class AnsweredAlertTests(unittest.TestCase):
    def test_an_answered_question_withdraws_the_alert_and_a_follow_up_asks_again(self):
        state, task = held_state()
        own = task["ownerDecision"]
        details = dict(action="owner-stop/" + own["receipt"], options=["noted"])
        self.assertTrue(own["ask"])
        self.assertFalse(owner_stop.stale(state, dict(issue=7), details))
        self.assertTrue(await_answer(state, {518}))
        self.assertFalse(own["ask"])
        self.assertTrue(owner_stop.stale(state, dict(issue=7), details))
        self.assertFalse(await_answer(state, {518}))
        self.assertTrue(await_answer(state, set()))
        self.assertTrue(own["ask"])
        self.assertNotIn("answering", own)
        self.assertFalse(owner_stop.stale(state, dict(issue=7), details))

    def test_a_task_that_waits_on_two_questions_keeps_its_alert_until_both_are_answered(self):
        state, task = held_state()
        task["ownerDecision"]["waitsOn"] = [518, 519]
        self.assertFalse(await_answer(state, {518}))
        self.assertTrue(task["ownerDecision"]["ask"])
        self.assertTrue(await_answer(state, {518, 519}))
        self.assertFalse(task["ownerDecision"]["ask"])

    def test_an_early_assessment_says_so_in_the_log(self):
        said = []
        with patch.object(question_hold, "collect_delivery_queue", create=True), \
                patch("kit.runtime.jobs.collect_delivery_queue", return_value=dict(state="reserved")), \
                patch("builtins.print", lambda *a, **k: said.append(a[0])):
            state = dict(project="r", epoch=1)
            prompt_sweep(dict(machine="m"), None, state, dict(items=[dict(issue=518)]), {518}, {}, 1000, wall=lambda: 1797580805)
        self.assertEqual(len(said), 1)
        self.assertIn("#518", said[0])
        self.assertIn("started early", said[0])
