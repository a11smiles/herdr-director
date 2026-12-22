"""The selection pass and its coverage step look at the journal through `view`: nothing is copied, and their uses never change the state.

Each entry point below runs against a store that serves only a frozen state (its `read` raises), so a use that changes what it was
shown raises TypeError here and not in the broker."""
import unittest
from unittest.mock import Mock

from kit.runtime import journal
from kit.runtime.journal import FrozenDict, _freeze


class Looking:
    """A store that only shows: `read()` is the copy a writer takes, and these callers must not take it."""
    def __init__(self, state):
        self.state = _freeze(state)
        self.looked = 0

    def read(self):
        raise AssertionError("a read-only caller copied the whole journal state")

    def view(self):
        self.looked += 1
        return "tip", self.state


class LookTests(unittest.TestCase):
    def test_a_store_that_can_show_is_looked_at_and_any_other_is_read(self):
        from kit.runtime.journal import look
        shown = Looking(dict(a=1))
        self.assertEqual((look(shown), shown.looked), (("tip", shown.state), 1))
        plain = Mock(spec=["read"])
        plain.read.return_value = ("t", dict(a=2))
        loose = Mock()
        loose.read.return_value = ("t", dict(a=3))
        self.assertEqual((look(plain), look(loose)), (("t", dict(a=2)), ("t", dict(a=3))))
        self.assertIsInstance(shown.state, FrozenDict)


class EntryPointTests(unittest.TestCase):
    def channel(self, state):
        from kit.runtime.director_channel import DirectorChannel
        channel = object.__new__(DirectorChannel)
        channel.cfg, channel.store, channel.broker = dict(project="p", worktree="/nowhere"), Looking(state), Mock(capacity=None)
        return channel

    def test_a_paused_selection_answers_from_a_view(self):
        channel = self.channel(dict(taskIntakePaused=True))
        self.assertEqual(channel.select([], frozenset(), [], 1)["next"], "no-eligible-task")

    def test_the_free_seat_and_queued_pull_checks_use_a_view_and_change_nothing(self):
        state = dict(project="p", epoch=1, tasks={}, actions={}, migrationInventory={"5": dict(next="resume-existing-pr")}, slotLent={})
        channel = self.channel(state)
        channel.broker.capacity = lambda: (3, set())
        self.assertTrue(channel.seat_free())
        self.assertEqual(channel.queued_pulls(channel.store.view()[1], frozenset()), [])

    def test_a_task_review_without_coverage_looks_at_the_state(self):
        from kit.runtime import analyst
        review = analyst.task_review
        store = Looking(dict(requirementSplits={}, scopeReconciliations={}))
        binding = dict(project=dict(tracker=dict()))
        result = review(dict(), store, binding, 7, lambda: True, None)
        self.assertEqual((result["ready"], store.looked), (True, 1))

    def test_the_place_audit_report_looks_at_the_state(self):
        from kit.runtime import places
        store = Looking(dict(project="other"))
        from kit.runtime.dispatch import Refused
        from unittest.mock import patch
        with patch("kit.runtime.config.project_binding", return_value=dict(slug="p")), self.assertRaises(Refused):
            places.report(dict(worktree="/nowhere"), store)
        self.assertEqual(store.looked, 1)


if __name__ == "__main__":
    unittest.main()
