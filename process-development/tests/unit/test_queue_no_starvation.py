"""Every row of the slot queue is seated within a bounded number of seat turnovers, whatever returns ahead of it."""
from unittest.mock import Mock

from kit.runtime.director import PASSED_OVER_LIMIT, slot_queue
from kit.runtime.dispatch import new_state
from kit.runtime.issue_team import admit_team
from kit.runtime.workflow import begin_task


class QueueReplay:
    def __init__(self):
        state = self.state = new_state("r")
        state.update(epoch=1, owner=dict(machine="m", terminal="t0"))
        self.channel = Mock(cfg=dict(machine="m", project="r"))
        self.channel.enabled.return_value = True
        self.channel.broker.capacity.return_value = (3, set())
        self.channel.broker.check_iteration = None
        for issue in (11, 12):      # two Tasks that keep their seats all along
            begin_task(state, issue, ["Deliver"])
            state["tasks"][str(issue)].update(scope_evidence="v", slotEpoch=1, stage="development", active=None)
            state["actions"][f"lead{issue}"] = dict(id=f"lead{issue}", issue=issue, stage="issue-team", status="acknowledged",
                                                     epoch=1, terminal=f"t{issue}", transport="send-claimed")
            state.setdefault("issueTeams", {})[str(issue)] = f"lead{issue}"
        self.returning = (21, 22, 23)
        for issue in self.returning:     # earliest iteration: each yields its seat and comes back
            begin_task(state, issue, ["Deliver"])
            state["tasks"][str(issue)].update(scope_evidence="v", slotEpoch=1, stage="development", active=None,
                                              iterationStart="2026-11-30", slotWait=100 + issue)
        # an existing pull request of a later iteration, queued far longer than any of them
        state["migrationInventory"] = {"451": dict(next="resume-existing-pr", pr=461, head="h", slotWait=1,
                                                   iterationStart="2027-01-25")}
        self.now = 10_000

    def turnover(self):
        queue = slot_queue(self.state, self.now)
        head = queue[0]
        admit_team(self.channel, self.state, head, 1)
        lead = self.state["actions"][self.state["issueTeams"][str(head)]]
        if head in self.returning:
            # it yields the seat after its idle minutes and returns to the queue, behind nobody of its iteration
            lead.update(status="settled", disposition="interrupted")
            self.state["tasks"][str(head)].update(slotWait=self.now)
        else:
            lead.update(status="settled", disposition="interrupted")
            self.state["migrationInventory"][str(head)].update(slotWait=self.now)
        self.now += 400
        return head


def test_replay():
    world = QueueReplay()
    seated = [world.turnover() for _ in range(50)]
    return seated


import unittest


class NoStarvation(unittest.TestCase):
    def test_a_row_of_a_later_iteration_is_seated_within_a_bound_of_turnovers_with_tasks_returning_ahead_of_it(self):
        seated = test_replay()
        self.assertIn(451, seated)
        self.assertLessEqual(seated.index(451), PASSED_OVER_LIMIT + len(QueueReplay().returning))
        # and it is not a one-off: once seated it takes its place at the back, and is seated again
        self.assertGreaterEqual(seated.count(451), 50 // (PASSED_OVER_LIMIT + 8))
