"""A Task returned to work after its lead ended with its Ready gets that lead replaced, so the head of the queue asks for its seat."""
import unittest

from kit.runtime import director, review_wait
from kit.runtime.broker import CapacityFull


def waiting(stage, lead, **extra):
    return dict(dict(stage=stage, slotEpoch=3, slotWait=100, slotResumed=True, active=None, scope_evidence="e", iterationStart="2026-01-01"), **extra)


def project():
    """#123 and #456 were returned to development with comments after their leads ended with Ready; #789 is a blocker seated."""
    ready = dict(status="settled", disposition="approved", readyReceipt="r", epoch=3, stage="issue-team")
    return dict(project="p", epoch=3, owner={}, landedTasks={}, stages={}, slotLent={}, issueTeams={"123": "l1", "456": "l2", "789": "l3"},
                tasks={"123": waiting("development", "l1", correction="c", slotWait=100), "456": waiting("development", "l2", correction="c", slotWait=200),
                       "789": dict(stage="development", slotEpoch=3, active="a", scope_evidence="e")},
                actions={"l1": dict(ready, id="l1", issue=123), "l2": dict(ready, id="l2", issue=456),
                         "l3": dict(id="l3", issue=789, stage="issue-team", epoch=3, status="acknowledged", terminal="t3")})


def swept(state):
    done = []
    write = lambda store, snap, enabled, key, task, change: change(snap, snap["tasks"][key]) or True
    review_wait.sweep(None, state, lambda: True, write=write, clock=lambda: 500, out=done.append, seen={}, monotonic=lambda: 0)
    return done


def asks(state, issue, occupied=(789,)):
    try:
        director.require_slot(state, set(occupied), 3, issue)
        return "admitted"
    except CapacityFull as error:
        return str(error)


class EndedLeadTests(unittest.TestCase):
    def test_the_lead_that_ended_with_its_ready_is_replaced_and_the_head_of_the_queue_is_admitted(self):
        state = project()
        self.assertEqual(len(swept(state)), 2)
        self.assertEqual([state["actions"][key]["disposition"] for key in ("l1", "l2")], ["interrupted", "interrupted"])
        # Two seats are free and held by nobody else: the head asks first and is admitted, the next one behind it too.
        self.assertEqual((asks(state, 123), asks(state, 456)), ("admitted", "admitted"))
        # With one seat free only the head is admitted; the other waits its turn behind it.
        self.assertEqual((asks(state, 123, (789, 321)), asks(state, 456, (789, 321))),
                         ("admitted", "project issue cap reached: the Task waits for the next free team slot"))

    def test_a_task_with_nothing_owed_keeps_its_ended_lead(self):
        state = project()
        state["tasks"]["123"].update(stage="verify-task-completion", completionCheck=dict(next="complete"))
        self.assertEqual(len(swept(state)), 1)
        self.assertEqual(state["actions"]["l1"]["disposition"], "approved")


if __name__ == "__main__":
    unittest.main()
