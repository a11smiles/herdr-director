"""A malformed record (an AttributeError from a missing dict) in one Task or PR never aborts the scan of the others."""
import io
import contextlib
import unittest
from unittest.mock import Mock, patch

from kit.runtime.dispatch import new_state
from test_effects import MemoryStore


class ScansTotal(unittest.TestCase):
    def test_idle_answers_false_for_a_lead_whose_step_cannot_be_read(self):
        from kit.runtime.dispatch_wait import idle
        state = new_state("r")
        with patch("kit.runtime.issue_team.owed_step", side_effect=AttributeError("none")):
            self.assertFalse(idle(Mock(), state, dict(id="l", issue=1)))

    def test_one_existing_pr_that_raises_does_not_stop_the_next(self):
        from kit.runtime.owner_park import park_exhausted
        store = MemoryStore()
        store.state.update(project="o/r", epoch=1, owner=dict(machine="m", terminal="t"))
        store.state["migrationInventory"] = {str(n): dict(next="resume-existing-pr", pr=100 + n, head="a" * 40, row={}) for n in (1, 2)}
        calls = []
        def restore(cfg, state, issue, entry):
            calls.append(issue)
            if issue == 1:
                raise AttributeError("'NoneType' has no attribute 'get'")
            raise KeyError("stop here")
        with patch("kit.runtime.referral.restore_grants", restore), contextlib.redirect_stderr(io.StringIO()):
            park_exhausted(dict(machine="m"), store, dict(slug="o/r"), store.read()[1], lambda: True)
        self.assertEqual(calls, [1, 2])


if __name__ == "__main__":
    unittest.main()


class WaitingOnKept(unittest.TestCase):
    def test_a_cleaned_outbox_does_not_lose_the_dependency_wait(self):
        from kit.runtime import dependency_wait as d
        state = new_state("r")
        state["epoch"] = 1
        state["actions"]["a1"] = dict(id="a1", issue=790, stage="development", status="acknowledged", disposition=None)
        state["tasks"] = {"790": dict(stage="development", active="a1")}
        store = MemoryStore()
        store.state.update(state)
        d.note_waiting({}, store, store.read()[1], store.read()[1]["actions"]["a1"], dict(target="referred-to-owner"),
                       read=lambda cfg, i: dict(waitingOn=[771]))
        self.assertEqual(store.read()[1]["actions"]["a1"]["waitingOn"], [771])
        later = store.read()[1]
        later["actions"]["a1"].update(status="settled", disposition="referred-to-owner")
        later["stages"]["790/development"] = ["a1"]
        later["tasks"]["790"] = dict(stage="owner-decision", active=None, ownerDecision=dict(stage="development", ask=False))
        found = d.owed({}, later, 790, later["tasks"]["790"], lambda n: True, read=lambda cfg, i: None)
        self.assertEqual(found[1], [771])
