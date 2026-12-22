"""What one selection pass answers after it seated queued pull requests: every seat it gave is launched and said, in queue order.

The pass seats the next queued entry while a seat is free (director_channel.select). A later answer or failure of the same
pass never takes a seat that was given back out of the answer: the cycle record names it, and the log says each one."""
import contextlib
import io
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_seats_fill_in_one_pass import waiting


class PassAnswerTests(unittest.TestCase):
    def run_pass(self, forced, *, entries=(451, 452, 453), seats=4, capacity=True, park=(), after=1):
        """One real `select` of the Director channel in a rehearsal world; the answer of selection number `after`+1 is `forced`
        (a dict to answer, or an exception to raise); the earlier ones are the real ones."""
        from liveness_world import two_iterations
        from kit.runtime import director_channel
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        world = two_iterations(self.root.name, ready=False)
        world.seats = seats
        waiting(world, list(entries))
        for issue in park:
            entry = world.store.state["migrationInventory"][str(issue)]
            entry["ownerDecision"] = dict(pr=entry["pr"], head=entry["head"], ask=True, reason="its owner decides")
        said = io.StringIO()
        with world.installed():
            real, calls = director_channel.register_selected, []
            def answering(*args, **kwargs):
                calls.append(1)
                if len(calls) > after and forced is not None:
                    if isinstance(forced, BaseException):
                        raise forced
                    return dict(forced)
                return real(*args, **kwargs)
            director_channel.register_selected = answering
            world.channel.cfg["automaticSources"] = True
            if not capacity:
                world.channel.broker.capacity = None
            with contextlib.redirect_stderr(said):
                answer = world.channel.select((), frozenset(), frozenset(), world.store.state["epoch"])
            director_channel.register_selected = real
            return answer, list(world.store.state["issueTeams"]), said.getvalue(), world

    def test_a_later_answer_that_starts_nothing_leaves_the_seat_given_in_the_answer(self):
        for later in ("await-existing-pr-ci", "correct-task-readiness", "await-requirement-review", "no-eligible-task", "refresh-selection"):
            with self.subTest(later=later):
                answer, teams, said, _ = self.run_pass(dict(next=later, iteration="week"), entries=(451, 452))
                self.assertEqual((answer["next"], answer["issue"], teams), ("dispatched", 451, ["451"]))

    def test_a_later_answer_that_starts_a_task_is_returned_for_the_caller_to_launch_and_names_the_seats_already_given(self):
        answer, teams, said, _ = self.run_pass(dict(next="dispatch", issue=999, iteration="week"), entries=(451, 452))
        self.assertEqual((answer["next"], answer["issue"], answer.get("also")), ("dispatch", 999, [451]))
        self.assertIn("#451", said)

    def test_every_seat_given_in_the_pass_is_answered_and_said_in_queue_order(self):
        answer, teams, said, _ = self.run_pass(None, entries=(451, 452, 453))
        self.assertEqual((teams, answer["issue"], answer.get("also")), (["451", "452", "453"], 453, [451, 452]))
        self.assertIn("seated #451, #452, #453", said)

    def test_a_failure_of_the_next_measurement_after_a_seat_is_said_with_its_cause_and_the_seat_stands(self):
        from kit.runtime.dispatch import Refused
        from kit.runtime.journal import Conflict, RemoteUnavailable
        for error in (Refused("selection lost its owner"), Conflict("journal"), RemoteUnavailable("journal remote unavailable"),
                      OSError("disk"), subprocess.TimeoutExpired("gh", 60), KeyError("head"), ValueError("bad")):
            with self.subTest(error=type(error).__name__):
                answer, teams, said, _ = self.run_pass(error, entries=(451, 452))
                self.assertEqual((answer["next"], answer["issue"], teams), ("dispatched", 451, ["451"]))
                self.assertIn("after seating #451", said)
                self.assertIn(type(error).__name__, said)

    def test_a_failure_before_any_seat_is_given_still_fails_the_pass(self):
        with self.assertRaises(OSError):
            self.run_pass(OSError("disk"), entries=(451,), after=0)

    def test_a_parked_entry_between_two_ready_ones_is_passed_over_and_the_others_are_seated_in_order(self):
        answer, teams, said, _ = self.run_pass(None, entries=(451, 452, 453), park=(452,))
        self.assertEqual((teams, answer["issue"], answer.get("also")), (["451", "453"], 453, [451]))

    def test_the_seat_cap_holds_and_the_queue_order_decides_who_is_left_waiting(self):
        answer, teams, said, _ = self.run_pass(None, entries=(451, 452, 453), seats=2)
        self.assertEqual(teams, ["451", "452"])

    def test_without_a_measured_capacity_the_pass_seats_one_entry_and_not_the_whole_queue(self):
        answer, teams, said, _ = self.run_pass(None, entries=(451, 452, 453), capacity=False)
        self.assertEqual(teams, ["451"])

    def test_a_journal_blip_while_deciding_on_another_seat_leaves_the_seat_given_in_the_answer(self):
        from kit.runtime import director_channel
        with patch.object(director_channel.DirectorChannel, "queued_pulls", side_effect=OSError("journal blip")):
            answer, teams, said, _ = self.run_pass(None, entries=(451, 452))
        self.assertEqual((answer["next"], answer["issue"], teams), ("dispatched", 451, ["451"]))
        self.assertIn("after seating #451", said)

    def test_a_pass_seats_no_more_than_its_bound(self):
        from kit.runtime import director_channel
        with patch.object(director_channel, "SEATS_PER_PASS", 2):
            answer, teams, said, _ = self.run_pass(None, entries=(451, 452, 453, 454), seats=6)
        self.assertEqual(teams, ["451", "452"])


if __name__ == "__main__":
    unittest.main()
