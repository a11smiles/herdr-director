"""One ordered queue: started work first, a net new Task only when no queue entry is ready."""
import io
import unittest
from unittest.mock import patch

from kit.runtime import queue_first as qf
from kit.runtime.dispatch import new_state


def state_of(*issues, **more):
    state = new_state("o/r")
    state.update(epoch=1, owner=dict(machine="m", terminal="t1"))
    state["tasks"] = {str(n): dict(dict(stage="complete", criteria=["AC1"]), **more.get(str(n), {})) for n in issues}
    return state


def row(issue, place, since=None, reason=""):
    return dict(issue=issue, place=place, since=since, stage="complete", reason=reason, who="process")


class OrderTests(unittest.TestCase):
    def test_the_queue_is_first_in_first_out_with_the_train_comment_first(self):
        state = state_of(1, 2, 3, 4)
        rows = [row(3, "resting", 300, "waits for review"), row(1, "queued", 100), row(2, "process", 200, "hosted checks"),
                row(4, "queued", 400)]
        with patch("kit.runtime.director.queue_rank", lambda s, i: 0 if i == 4 else 1):
            classes = qf.classify(state, rows, now=1000)
        self.assertEqual([r["issue"] for r in classes["queue"]], [4, 1, 2, 3])
        self.assertEqual([r["position"] for r in classes["queue"]], [1, 2, 3, 4])
        self.assertEqual([r["ready"] for r in classes["queue"]], [True, True, False, False])
        self.assertEqual(classes["queue"][0]["waitsFor"], "a comment owed on the draft train")

    def test_each_entry_records_what_it_waits_for_from_the_journal_facts(self):
        state = state_of(1, 2, 3, 4, 5, 6, **{
            "2": dict(completionCheck=dict(next="await-task-checks"), publication=dict(pr=22)),
            "3": dict(completionCheck=dict(next="review-task-security")),
            "4": dict(stage="complete", publication=dict(pr=44)),
            "5": dict(gateCorrection=dict(digest="d"), publication=dict(pr=55)),
            "6": dict(seatYields=[dict(reason="its dispatch is held by the process")])})
        rows = [row(1, "queued", 1), row(2, "process", 2, "x"), row(3, "process", 3, "x"), row(4, "resting", 4, "y"),
                row(5, "queued", 5), row(6, "resting", 6, "ignored")]
        with patch("kit.runtime.seat_yield.comments_since", lambda *a: False):
            waits = {r["issue"]: r["waitsFor"] for r in qf.classify(state, rows, now=10)["queue"]}
        self.assertEqual(waits, {1: "a free seat", 2: "hosted checks (CI) of PR #22", 3: "the security review",
                                 4: "the hourly delivery review of PR #44", 5: "a failed delivery gate to correct of PR #55",
                                 6: "its dispatch is held by the process"})
        with patch("kit.runtime.seat_yield.comments_since", lambda *a: True):
            self.assertEqual(qf.waits_for(state, 1, state["tasks"]["1"], rows[0]), "a review comment owed")


class GuardTests(unittest.TestCase):
    def queue(self, size):
        state = state_of(*range(1, size + 1))
        return state, [row(n, "resting", n, "yielded") for n in range(1, size + 1)]

    def test_net_new_is_refused_when_a_queue_entry_is_ready_or_the_queue_is_over_three_times_the_cap(self):
        state = state_of(1, 2)
        with patch("kit.runtime.foresee.waiting", lambda s, now, cap=None: [row(1, "queued", 1), row(2, "resting", 2)]):
            self.assertEqual(qf.refusal(state, 3), "Net new refused: queue entry #1 is ready")
        state, rows = self.queue(10)
        with patch("kit.runtime.foresee.waiting", lambda s, now, cap=None: rows):
            self.assertIn("the queue holds 10 entries, over 3 times the seat cap (9)", qf.refusal(state, 3))
            self.assertIsNone(qf.refusal(state, 6))
        state, rows = self.queue(9)
        with patch("kit.runtime.foresee.waiting", lambda s, now, cap=None: rows):
            self.assertIsNone(qf.guard_refusal(state, 3))

    def test_entries_that_wait_for_a_process_fix_are_not_in_the_queue_and_do_not_count(self):
        state, rows = self.queue(9)
        rows += [row(20 + n, "held", n, "process holds") for n in range(5)]
        classes = qf.classify(state, rows, now=100)
        self.assertEqual((len(classes["queue"]), len(classes["fix"])), (9, 5))
        self.assertFalse(qf.over_guard(state, classes["queue"], 3))

    def test_the_faults_name_a_ready_entry_that_waited_with_a_free_seat_and_a_queue_over_its_guard(self):
        state, rows = self.queue(10)
        rows[0] = row(1, "queued", 0)
        found = qf.faults(state, rows, 3600, cap=3)
        self.assertEqual([f["kind"] for f in found], ["queue-ready-unseated", "queue-over-guard"])
        self.assertIn("is seated first on the next pass", found[0]["text"])
        self.assertEqual(qf.faults(state_of(1), [row(1, "queued", 3500)], 3600, cap=3), [])


class LineTests(unittest.TestCase):
    def test_a_net_new_task_and_a_seat_from_the_queue_each_say_one_line(self):
        state = state_of(1, 2)
        rows = [row(1, "queued", 1), row(2, "resting", 2, "yielded")]
        with patch("kit.runtime.foresee.waiting", lambda s, now, cap=None: rows):
            self.assertEqual(qf.seat_line(state, 1), "Seat given to #1 from the queue (position 1, waited for a free seat)")
            self.assertIsNone(qf.seat_line(state, 9))
            self.assertEqual(qf.started_line(state, 9, 3), "Net new #9 started: no queue entry is ready (2 waiting: "
                                                        "#1 (a free seat), #2 (yielded))")
        out = io.StringIO()
        qf.SAID.clear()
        qf.say("k", "once", out)
        qf.say("k", "once", out)
        self.assertEqual(out.getvalue(), "once\n")


if __name__ == "__main__":
    unittest.main()
