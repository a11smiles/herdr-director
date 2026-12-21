"""A review the process already dispatched is not asked of a seated lead, and what the process writes to the Task while
a lead dispatches it is no change of the assignment (Task #488, PR #888: refused and sent to the Governor)."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import unittest
from unittest.mock import Mock, patch

from kit.runtime import foresee
from kit.runtime.issue_team import delegate_security

HEAD = "b" * 40


def live_488(**task):
    """#488 at 11:55Z: verify-task-completion, its check owes the security review, which the process reserved at 11:54."""
    record = dict(stage="verify-task-completion", active=None, publication=dict(pr=888, head=HEAD),
                  completionCheck=dict(head=HEAD, next="review-task-security", pr=888), slotWait=100)
    record.update(task)
    return dict(project="p", epoch=11, owner=dict(machine="m"), landedTasks={}, issueTeams={}, slotLent={},
                stages={"488/security": ["s1"]}, actions=dict(s1=dict(id="s1", issue=488, stage="security", head=HEAD, status="launched")),
                tasks={"488": record})


class SecurityInHandTests(unittest.TestCase):
    def test_a_review_the_process_dispatched_for_the_published_head_takes_no_lead_until_it_is_recorded(self):
        state = live_488()
        where = foresee.standing(state, 488, 1000, None)
        self.assertEqual(where[0], "process")
        self.assertIn("is out or settled", where[1])
        state["tasks"]["488"]["securityReview"] = dict(head=HEAD, action="s1")
        self.assertNotEqual(foresee.standing(state, 488, 1000, None)[0], "process", "recorded for this head: nothing left to publish")
        state = live_488()
        state["actions"]["s1"]["head"] = "a" * 40
        self.assertNotEqual(foresee.standing(state, 488, 1000, None)[0], "process", "a review of an older head is no review of this one")


class StableAssignmentTests(unittest.TestCase):
    def channel(self, live):
        channel = Mock()
        channel.cfg = dict(witness="/w/head", worktree="/w", machine="m")
        channel.enabled.return_value = True
        channel.store.read.return_value = (1, live)
        return channel

    def test_what_the_process_writes_to_the_task_meanwhile_does_not_refuse_the_dispatch(self):
        state = live_488()
        written = live_488(securityReview=dict(head=HEAD, action="s1"), seatYields=[dict(kind="process")], stallSince=5,
                           completionCheck=dict(head=HEAD, next="review-task-security", pr=888, rerun=1))
        def security(cfg, store, capacity, enabled, binding, st, issue, storage, fence):
            fence()
        with patch("kit.runtime.config.project_binding", return_value={}), patch("kit.runtime.reviewer_launch.run_task_security", security):
            self.assertEqual(delegate_security(self.channel(written), state, 488)["head"], HEAD)
