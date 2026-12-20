import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from kit.runtime import director
from kit.runtime.director_channel import DirectorChannel, unselected

def held_by(state, live, now):
    from kit.runtime import seats as definition
    return definition.holders(state, live, now)



def journal(lead_status="settled", **entry):
    """Task #160 with its team at work, complete Task #432 whose lead is still open, and existing PR #440 of Task #413
    whose developer turn has ended."""
    actions = dict(
        lead160=dict(id="lead160", issue=160, stage="issue-team", status="acknowledged", epoch=3, terminal="t1"),
        lead432=dict(id="lead432", issue=432, stage="issue-team", status="acknowledged", epoch=3, terminal="t2"),
        lead413=dict(id="lead413", issue=413, stage="issue-team", status=lead_status, epoch=3, terminal="t3"),
        fix413=dict(id="fix413", issue=413, stage="development", status="settled", epoch=3, terminal="t4", existingPr=440))
    return dict(epoch=3, actions=actions, issueTeams={"160": "lead160", "432": "lead432", "413": "lead413"},
                tasks={"160": dict(stage="qa", slotEpoch=3, scope_evidence="e"), "432": dict(stage="complete", slotEpoch=3)},
                migrationInventory={"413": dict(dict(pr=440, head="h", next="resume-existing-pr"), **entry)}, landedTasks={})


class SeatTests(unittest.TestCase):
    def test_an_existing_pull_request_whose_team_has_ended_holds_no_seat(self):
        live = {"t1", "t2"}
        # #432 is complete and waits for its delivery review: its lead has no step, so it holds no seat.
        self.assertEqual(director.seat_holders(journal(), live), ["#160 qa (lead live)"])
        seated = director.seat_holders(journal("acknowledged"), live | {"t3"})
        self.assertEqual(seated[1], "#413 existing PR #440 (lead live)")
        self.assertEqual(len(seated), 2)

    def test_a_seat_says_when_its_lead_is_recorded_but_not_running_or_unowned(self):
        gone = director.seat_holders(journal("acknowledged"), {"t1", "t2"})
        self.assertIn("#413 existing PR #440 (lead launching)", gone, "a recorded lead counts for the launch grace only")
        from kit.runtime import seats
        late = held_by(dict(journal("acknowledged"), actions=dict(journal("acknowledged")["actions"],
                             lead413=dict(journal("acknowledged")["actions"]["lead413"], acknowledgedAt=100))), {"t1", "t2"}, 100 + seats.LAUNCH_GRACE + 1)
        self.assertNotIn(413, late, "after the launch grace a lead recorded but not running holds no seat")
        stray = director.seat_holders(journal(), {"t1", "t2", "t9"})
        self.assertIn("terminal t9, which no recorded action owns", stray)

    def test_a_finished_existing_pull_request_stays_out_of_the_seats(self):
        done = journal(completionCheck=dict(next="complete"))
        self.assertEqual(len(director.seat_holders(done, {"t1", "t2"})), 1)


class SilenceTests(unittest.TestCase):
    def channel(self, capacity):
        return SimpleNamespace(broker=SimpleNamespace(capacity=capacity))

    def test_a_pass_that_selects_nothing_says_why_once_until_the_reason_changes(self):
        said, channel = [], SimpleNamespace()
        for reason in ("every team seat is taken (3): #160", "every team seat is taken (3): #160", None, "its terminal is gone"):
            DirectorChannel.say_no_selection(channel, reason, out=said.append)
        self.assertEqual(said, ["Selection not run: every team seat is taken (3): #160", "Selection not run: its terminal is gone"])

    def test_a_pass_that_ended_without_asking_selection_gives_its_reason(self):
        out = dict(next="reconcile-existing-action", stage="qa", receipt="abcdef0123", observed=False)
        self.assertEqual(unselected(out), "the qa turn abcdef01 is still out and its terminal is not open: it is recovered first")
        self.assertEqual(unselected(dict(out, observed=True)), "the qa turn abcdef01 is still out and its terminal is open")
        self.assertEqual(unselected(dict(next="await-project-admission", issue=4, reason="load")), "Task #4 waits for the machine: load")
        for chosen in (dict(next="dispatched", issue=4), dict(next="no-eligible-task", reason="nothing ready"), {}):
            self.assertIsNone(unselected(chosen))

    def test_full_seats_name_who_holds_each_one(self):
        text = DirectorChannel.full_seats(self.channel(lambda: (3, {"t1", "t2", "t3"})), journal("acknowledged"))
        self.assertEqual(text, "every team seat is taken (3): #160 qa (lead live); #413 existing PR #440 (lead live)")
        unread = DirectorChannel.full_seats(self.channel(Mock(side_effect=OSError("hc"))), journal())
        self.assertRegex(unread, r"^every team seat is taken, and who holds them could not be read \(OSError at director_channel\.py:\d+ in full_seats\)$")


if __name__ == "__main__":
    unittest.main()
