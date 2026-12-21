"""A pull request whose head moved past the head its Task records is measured again for its own head, and the step the
process owns holds no seat: the shape of Task #366 (PR #761) at verify-task-completion."""
import runtime_loaded  # noqa: F401
import copy
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import head_retarget, refused_handoff, review_wait, seat_yield, stop_rulings
from kit.runtime.pull_review import ReviewTargetChanged

OLD, NEW = "9" * 40, "5" * 40


def live_state():
    """Task #366 as the journal held it: the head that answers review comments is on PR #761 ahead of the recorded head."""
    act = lambda stage, **row: dict(dict(stage=stage, issue=366, status="settled", epoch=11), **row)
    actions = {
        "art": act("development", id="art", head=NEW, disposition="approved", inputHead="f" * 40),
        "conf": act("conformance", id="conf", inputHead=NEW, disposition="approved"),
        "qa1": act("qa", id="qa1", inputHead=OLD, disposition="approved", assessment="a1"),
        "qa2": act("qa", id="qa2", inputHead=NEW, disposition="approved", assessment="a2"),
        "c1": act("completion", id="c1", inputHead=OLD, disposition="approved"),
        "c2": act("completion", id="c2", inputHead=NEW, disposition="referred-to-owner"),
        "lead": dict(id="lead", issue=366, stage="issue-team", status="acknowledged", epoch=11, terminal="t6sv"),
    }
    task = dict(stage="verify-task-completion", active=None, artifact="art", qaReceipt="qa1", slotWait=5, slotResumed=True,
                publication=dict(pr=761, head=OLD, pushed=NEW, merged=False),
                completionCheck=dict(head=OLD, next="review-task-security", pr=761),
                publicationError=dict(stage="verify-task-completion", error="ReviewTargetChanged", since=1),
                securityReview=dict(head=OLD, verdict="fail", base="b"), ownerTurns={"completion": 3},
                historyBaseline=dict(remaining=dict(completion=5)))
    return dict(epoch=11, owner={}, actions=actions, issueTeams={"366": "lead"}, landedTasks={}, tasks={"366": task},
                stages={"366/conformance": ["conf"], "366/qa": ["qa1", "qa2"], "366/completion": ["c1", "c2"]})


class Store:
    def __init__(self, state):
        self.state = state

    def read(self):
        return 0, copy.deepcopy(self.state)

    def append(self, tip, state):
        self.state = copy.deepcopy(state)


class RetargetTests(unittest.TestCase):
    def test_a_pull_request_holding_the_approved_delivered_head_returns_the_task_to_completion_for_it(self):
        state = live_state()
        task = state["tasks"]["366"]
        said = head_retarget.retarget(state, 366, task, NEW, 100)
        self.assertIn("No Governor turn is spent", said)
        self.assertEqual((task["stage"], task["qaReceipt"], task["completionCheck"], task["publicationError"]), ("completion", "qa2", None, None))
        self.assertEqual((task["ownerReopened"], task["rechecks"], task["slotWait"]), (["c2"], {"completion": "art"}, 100))
        self.assertGreaterEqual(task["ownerTurns"]["completion"], 3)

    def test_a_head_nobody_approved_or_already_retargeted_twice_is_left_to_the_existing_path(self):
        for change in (lambda s: s["actions"].pop("qa2"), lambda s: s["stages"].update({"366/conformance": []}),
                       lambda s: s["tasks"]["366"].update(headRetargets=[dict(to=NEW)] * 2),
                       lambda s: s["tasks"]["366"].update(active="x")):
            state = live_state()
            change(state)
            state["stages"]["366/qa"] = [k for k in state["stages"]["366/qa"] if k in state["actions"]]
            self.assertIsNone(head_retarget.retarget(state, 366, state["tasks"]["366"], NEW, 1))
        state = live_state()
        self.assertIsNone(head_retarget.retarget(state, 366, state["tasks"]["366"], "7" * 40, 1))
        self.assertIsNone(head_retarget.retarget(state, 366, state["tasks"]["366"], OLD, 1))

    def test_the_journal_is_written_once_from_the_head_the_host_holds(self):
        store, lines = Store(live_state()), []
        binding = dict(slug="o/r")
        self.assertTrue(head_retarget.retarget_task(store, binding, 366, read_head=lambda b, pr: NEW, out=lines.append))
        self.assertEqual((store.state["tasks"]["366"]["stage"], len(lines)), ("completion", 1))
        self.assertFalse(head_retarget.retarget_task(store, binding, 366, read_head=lambda b, pr: NEW, out=lines.append))
        self.assertIsNone(head_retarget.pull_head(binding, 761, read=lambda args: {}))

    def test_a_refused_dispatch_for_a_moved_head_retargets_instead_of_stopping_the_task(self):
        channel = SimpleNamespace(store=Store(live_state()), cfg=dict(worktree="w"))
        error = ReviewTargetChanged("PR head differs from the request")
        with patch("kit.runtime.config.project_binding", return_value=dict(slug="o/r")), \
                patch.object(head_retarget, "retarget_task", return_value=True) as moved, \
                patch("kit.runtime.dispatch_wait.note_refusal", return_value=False):
            self.assertFalse(refused_handoff.stop_refused_dispatch(channel, dict(issue=366, id="lead"), dict(operation="dispatch-role"), error))
        moved.assert_called_once()


class SeatTests(unittest.TestCase):
    def test_the_live_state_is_a_step_of_the_process_and_needs_no_team(self):
        state = live_state()
        task = state["tasks"]["366"]
        self.assertTrue(review_wait.process_holds_lead(state, "366", task))
        del task["publicationError"]
        self.assertFalse(review_wait.process_holds_lead(state, "366", task))
        task["processStep"] = dict(step="verify-task-completion", head=OLD)
        self.assertTrue(review_wait.process_holds_lead(state, "366", task))

    def test_a_lead_seated_for_it_is_stood_down_once_and_the_task_is_carried_by_the_process(self):
        state, lines = live_state(), []
        store = Store(state)
        self.assertFalse(review_wait.process_carried(state, "366"))
        write = lambda s, snap, enabled, key, task, change: (change(s.state, s.state["tasks"][key]), True)[1]
        for _ in range(2):
            review_wait.sweep(store, copy.deepcopy(store.state), lambda: True, write=write, out=lines.append, seen={})
        self.assertEqual(len([line for line in lines if "stood down" in line]), 1)
        self.assertTrue(review_wait.process_carried(store.state, "366"))
        self.assertFalse(any(k in store.state["tasks"]["366"] for k in ("slotWait", "slotResumed")))

    def test_a_ruling_that_resumes_a_refused_process_step_queues_no_seat(self):
        state = live_state()
        task = state["tasks"]["366"]
        task.pop("slotWait"), task.pop("publicationError"), task.pop("slotResumed")
        task.update(stage="owner-decision", ownerDecision=dict(governor=stop_rulings.STOP, asked="k", stage="verify-task-completion",
                    resume="verify-task-completion", receipt="r", refused="verify-task-completion", stopped="x"))
        state["owner"] = dict(machine="m")
        packet = dict(action="stop/task/k/0", options=[stop_rulings.RESUME_TURNS])
        result = dict(route="implement", choice=stop_rulings.RESUME_TURNS, criterion="c", closure="Go on")
        store = Store(state)
        with patch.object(stop_rulings, "ran", return_value=None), patch.object(stop_rulings, "kit_release", return_value="k1"):
            stop_rulings.apply_task({}, store, 11, 366, packet, result, 50)
        after = store.state["tasks"]["366"]
        self.assertEqual((after["stage"], "slotWait" in after, after["processStep"]["step"]), ("verify-task-completion", False, "verify-task-completion"))
        self.assertTrue(seat_yield.process_step_held(store.state["tasks"]["366"]))


if __name__ == "__main__":
    unittest.main()
