import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from kit.runtime import bootstrap
from kit.runtime.director_channel import past_conflicts, where
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from kit.runtime import tracker


def lost_race():
    raise Conflict("project changed during machine admission")


class JournalRaceTests(unittest.TestCase):
    def test_a_step_that_lost_the_journal_race_is_run_again_and_says_so(self):
        said, step = [], Mock(side_effect=[Conflict("changed"), Conflict("changed"), "seated"])
        self.assertEqual(past_conflicts(step, said=said.append), "seated")
        self.assertEqual(step.call_count, 3)
        self.assertEqual(len(said), 2)
        self.assertIn("Selection step repeated (2 of 4): the journal changed under it, 'changed'", said[0])

    def test_a_step_that_keeps_losing_fails_and_other_failures_are_not_repeated(self):
        step = Mock(side_effect=Conflict("changed"))
        with self.assertRaises(Conflict):
            past_conflicts(step, tries=3, said=lambda text: None)
        self.assertEqual(step.call_count, 3)
        broken = Mock(side_effect=ValueError("bad"))
        with self.assertRaises(ValueError):
            past_conflicts(broken, said=lambda text: None)
        broken.assert_called_once()

    def test_a_logged_failure_names_the_callers_that_led_to_it(self):
        def writer():
            lost_race()
        try:
            writer()
        except Conflict as error:
            text = where(error)
        self.assertIn("lost_race (from ", text)
        self.assertIn(" writer < ", text)


def board(counts):
    """A two-page board read whose reported item count follows `counts`, one value per page read."""
    counts, calls = list(counts), []
    def read(args):
        if args[0] == "project":
            return dict(id="P")
        calls.append(args)
        first = not any(a.startswith("cursor=") for a in args)
        node = dict(id="a" if first else "b", isArchived=True)
        return dict(data=dict(node=dict(items=dict(totalCount=counts.pop(0), nodes=[node],
                                                    pageInfo=dict(hasNextPage=first, endCursor="c" if first else None)))))
    return read, calls


BINDING = dict(project=dict(tracker=dict(kind="github-project", number=1, owner="o", statusField="Status")))


class BoardReadTests(unittest.TestCase):
    def test_a_board_that_moved_between_pages_is_read_again_from_the_start(self):
        read, calls = board([2, 3, 2, 2])
        _, count, rows, _ = tracker.project_items(BINDING, "query", read)
        self.assertEqual((count, rows, len(calls)), (2, [], 4))

    def test_a_board_that_never_holds_still_is_refused_after_its_tries(self):
        read, calls = board([2, 3] * 3)
        with self.assertRaises(Refused) as moved:
            tracker.project_items(BINDING, "query", read, tries=3)
        self.assertEqual((str(moved.exception), len(calls)), ("Project changed during pagination", 6))


class FreeSeatTests(unittest.TestCase):
    def test_a_seat_is_free_while_fewer_issues_than_the_cap_hold_one(self):
        state = dict(epoch=1, tasks={"1": dict(stage="development", slotEpoch=1)}, actions={})
        channel = SimpleNamespace(broker=SimpleNamespace(capacity=lambda: (2, set())))
        self.assertTrue(bootstrap.seat_is_free(channel, state))
        state["tasks"]["2"] = dict(stage="plan", slotEpoch=1)
        self.assertFalse(bootstrap.seat_is_free(channel, state))

    def test_an_unsent_turn_is_finished_and_its_failure_does_not_end_the_pass(self):
        channel = SimpleNamespace(recover_delivery=Mock(side_effect=RuntimeError("launch failed")))
        bootstrap.finish_unsent(channel, dict(status="reserved", transport="not-sent"))
        channel.recover_delivery.assert_called_once()
        bootstrap.finish_unsent(channel, dict(status="acknowledged", transport="send-claimed"))
        channel.recover_delivery.assert_called_once()

    def test_the_first_waiting_task_that_can_start_is_taken_before_one_past_its_plan(self):
        state = dict(tasks={"5": dict(stage="development"), "6": dict(stage="plan")}, actions={})
        waiting = [(5, state["tasks"]["5"]), (6, state["tasks"]["6"])]
        self.assertEqual(bootstrap.startable_first(state, waiting)[0], 6)
        self.assertEqual(bootstrap.startable_first(state, waiting[:1])[0], 5)


if __name__ == "__main__":
    unittest.main()
