"""A free seat is never left empty while a Task that can work waits for it: the queue head whose lead ended is replaced."""
import unittest
from types import SimpleNamespace

from kit.runtime import director, review_wait
from kit.runtime.broker import CapacityFull
from kit.runtime.director_channel import DirectorChannel


def project(**tasks):
    """Cap six, three seated. #366 was returned to completion by a retargeted head: its lead was stood down for the delivery
    review and the process queued the Task itself. #451 is an existing pull request of a later iteration."""
    stood = dict(id="l366", issue=366, stage="issue-team", epoch=3, status="settled", disposition=review_wait.STOOD_DOWN)
    seated = {str(n): dict(stage="development", slotEpoch=3, active="a%d" % n, scope_evidence="e", iterationStart="2026-11-30") for n in (1, 2, 3)}
    seated["366"] = dict(stage="completion", slotEpoch=3, slotWait=100, active=None, scope_evidence="e", iterationStart="2026-11-30")
    seated.update(tasks)
    return dict(project="p", epoch=3, owner={}, landedTasks={}, stages={}, slotLent={}, issueTeams={"366": "l366"},
                boardOrder=dict(working="2026-11-30"),
                migrationInventory={"451": dict(next="resume-existing-pr", slotWait=50, iterationStart="2027-01-25")},
                tasks=seated, actions={"l366": stood})


def swept(state):
    done = []
    write = lambda store, snap, enabled, key, task, change: change(snap, snap["tasks"][key]) or True
    review_wait.sweep(None, state, lambda: True, write=write, clock=lambda: 500, out=done.append, seen={}, monotonic=lambda: 0)
    return done


def admit(state, occupied, issue, cap=6):
    return director.require_slot(state, occupied, cap, issue)


def line(state):
    return director.slot_queue(state)


def returned(state, key):
    return review_wait.returned_to_work(state, key, state["tasks"][key])


def given_first(state, occupied):
    return director.seats_left_for_others(state, occupied, 6)


class QueueHeadTests(unittest.TestCase):
    def test_a_queued_task_whose_lead_was_stood_down_gets_it_replaced_so_its_seat_is_asked_for(self):
        state = project()
        self.assertTrue(returned(state, "366"))
        self.assertEqual(len(swept(state)), 1)
        # It keeps the place it waited from, and the admission now replaces the lead instead of handing back the ended one.
        self.assertEqual((state["actions"]["l366"]["disposition"], state["tasks"]["366"]["slotWait"]), ("interrupted", 100))
        self.assertEqual(swept(state), [])

    def test_a_queued_task_with_no_team_step_owed_keeps_its_ended_lead_and_holds_no_place(self):
        state = project()
        state["tasks"]["366"].update(stage="verify-task-completion", completionCheck=dict(next="complete"))
        self.assertEqual(swept(state), [])
        self.assertNotIn(366, line(state))

    def test_with_the_cap_raised_every_queued_task_that_can_work_is_admitted_and_new_work_goes_behind(self):
        state = project()
        swept(state)
        occupied = director.occupied_issues(state, set())
        self.assertEqual(sorted(occupied), [1, 2, 3])
        admit(state, occupied, 366)
        self.assertEqual(given_first(state, occupied)[0], "#366 waits in the slot queue and is given the free seat first")

    def test_an_existing_pull_request_of_a_later_iteration_never_holds_back_the_head_that_can_work(self):
        state = project(**{"4": dict(stage="development", slotEpoch=3, active="a4", scope_evidence="e"),
                           "5": dict(stage="development", slotEpoch=3, active="a5", scope_evidence="e")})
        swept(state)
        occupied = director.occupied_issues(state, set())
        # one seat left of six: the head takes it, and the later pull request behind it is told to wait
        admit(state, occupied, 366)
        with self.assertRaises(CapacityFull):
            admit(state, occupied, 451)
        self.assertEqual(line(state), [366, 451])


class MonitorTests(unittest.TestCase):
    def asked(self, channel, state, rows):
        return DirectorChannel.unlaunched_rows(channel, state, rows)

    def test_after_two_passes_the_line_names_the_task_the_reason_and_the_action_and_marks_the_lead_for_replacement(self):
        state = project()
        from kit.runtime import journal
        stored = []
        store = SimpleNamespace(read=lambda: (1, state), append=lambda tip, new: stored.append(new))
        channel = SimpleNamespace(ADMITTED=DirectorChannel.ADMITTED, store=store)
        rows = [(366, DirectorChannel.ADMITTED)]
        self.assertEqual(self.asked(channel, state, rows), rows)
        self.assertEqual(self.asked(channel, state, rows), rows)
        said = self.asked(channel, state, rows)
        self.assertEqual(said[0][0], 366)
        self.assertIn("waited more than 2 passes", said[0][1])
        self.assertIn("ended as awaits-delivery-review when the Task was returned to completion", said[0][1])
        self.assertIn("marked for replacement now", said[0][1])
        self.assertEqual(state["actions"]["l366"]["disposition"], "interrupted")

    def test_a_task_that_is_launched_in_time_starts_its_count_again(self):
        state = project()
        channel = SimpleNamespace(ADMITTED=DirectorChannel.ADMITTED, store=SimpleNamespace(read=lambda: (1, state), append=lambda *a: None))
        rows = [(366, DirectorChannel.ADMITTED)]
        self.assertEqual([self.asked(channel, state, rows) for _ in range(2)], [rows, rows])
        self.assertEqual(self.asked(channel, state, []), [])
        self.assertEqual(self.asked(channel, state, rows), rows)


class LaunchTests(unittest.TestCase):
    def test_an_admission_that_hands_back_an_ended_lead_marks_it_for_replacement_and_holds_the_head_back(self):
        from kit.runtime import task_recovery, head_refusal
        self.addCleanup(director.HEADS_REFUSED.clear)
        state = project()
        state["owner"] = dict(machine="m", terminal="t1")
        state["directorBootstrap"] = dict(epoch=3)
        state["tasks"]["366"]["scope_evidence"] = "e"
        ended = state["actions"]["l366"]
        store = SimpleNamespace(read=lambda: (1, state), append=lambda tip, new: None)
        channel = SimpleNamespace(enabled=lambda: True, cfg=dict(machine="m"), store=store, broker=SimpleNamespace(capacity=lambda: (6, set())),
                                  dispatch=lambda area, packet, live: ended)
        row = task_recovery.assignment(state, "366", state["tasks"]["366"])
        self.assertTrue(task_recovery._launch_pending(channel, "area", state["owner"], 3, "366", dict(row, issue=366, next="dispatch")))
        self.assertEqual(ended["disposition"], "interrupted")
        self.assertIn("ended as awaits-delivery-review", head_refusal.reason(state, 366))


if __name__ == "__main__":
    unittest.main()
