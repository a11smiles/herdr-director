"""The selection pass and its coverage step look at the journal through `view`: nothing is copied, and their uses never change the state.

Each entry point below runs against a store that serves only a frozen state (its `read` raises), so a use that changes what it was
shown raises TypeError here and not in the broker."""
import contextlib
import copy
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import journal
from kit.runtime.journal import FrozenDict, _freeze


def _thaw_state(state):
    return json.loads(json.dumps(state))


class Looking:
    """A store that only shows: `read()` is the copy a writer takes, and these callers must not take it."""
    def __init__(self, state, reads=()):
        self.state = _freeze(state)
        self.looked, self.allowed = 0, set(reads)

    def read(self):
        # Only a caller named in `reads` (a use the converted sites do not include) may take the copy.
        if sys._getframe(1).f_code.co_name not in self.allowed:
            raise AssertionError("a read-only caller copied the whole journal state")
        return "tip", copy.deepcopy(_thaw_state(self.state))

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


FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "liveness" / "adopted-failed-check.json"


class DeepSelectionTests(unittest.TestCase):
    """The converted sites reached only deep in the selection pass, on the whole rehearsal of it (the liveness world, GitHub stubbed
    by it) with a store that can show: nothing may fall back to `read`, and nothing may change what it was shown."""

    def test_a_pass_that_seats_queued_entries_looks_through_view_at_every_converted_site_and_changes_nothing_it_sees(self):
        import traceback
        from liveness_world import Store, seated, two_iterations
        from test_seats_fill_in_one_pass import waiting
        looked, copied = set(), []
        class Showing(Store):
            def view(self):
                frames = [f for f in traceback.extract_stack()[:-1] if "/runtime/" in f.filename and f.name != "look"]
                if frames:
                    looked.add((frames[-1].filename.rsplit("/", 1)[-1], frames[-1].name))
                tip, state = Store.read(self)
                return tip, _freeze(state)
            def read(self):
                frames = [f for f in traceback.extract_stack()[:-1] if "/runtime/" in f.filename]
                if len(frames) > 1 and frames[-1].name == "look":
                    copied.append((frames[-2].filename.rsplit("/", 1)[-1], frames[-2].name))
                return Store.read(self)
        with tempfile.TemporaryDirectory() as root:
            world = two_iterations(root, ready=False)
            world.seats = 6
            waiting(world, [451, 452, 453, 454])
            world.store.__class__ = Showing
            with world.installed():
                failed = world.step(60)
            cap, held = seated(world)
            self.assertEqual((failed, copied), ([], []))
            self.assertEqual(held, {451, 452, 453, 454})
            # select, its enabled() closure, the next-entry check (queued_pulls through seat_free) all looked
            self.assertLessEqual({("director_channel.py", "select"), ("director_channel.py", "enabled"), ("director_channel.py", "seat_free")},
                                 looked)
            noise = [line for line in world.log if "TypeError" in line or "cannot be changed" in line]
            self.assertEqual(noise, [])


class DeepReviewTests(unittest.TestCase):
    """`analyst.task_review` past its first look: each later look site is reached with a verdict that takes that branch. Its one other
    use of the store, `owned_state`, is the write path's read and is shown a view here."""

    def review(self, verdict, **more):
        from kit.runtime import analyst
        state = dict(project="p", requirementSplits={}, scopeReconciliations={}, tasks={}, migrationInventory={}, aggregateDeliveries={},
                     requirementCorrections={}, stages={}, actions={})
        store = Looking(state)
        binding = dict(slug="p", root="/nowhere", project=dict(tracker=dict(requirementCoverage=True)))
        ready = lambda root, issue: dict(ready=True, gaps=[], size=dict(requirement=70))
        with patch.object(analyst, "owned_state", lambda cfg, store, binding, enabled: store.view()):
            result = analyst.task_review(dict(machine="m", witness="/nowhere/w"), store, binding, 7, lambda: True, None, ready=ready,
                                         review=lambda *a: dict(verdict, taskCriteria={"7": "d"}), file=lambda found: None, **more)
        return result, store

    def test_a_ready_verdict_with_a_correction_under_way_looks_at_the_rewriting_tasks_and_the_final_state(self):
        result, store = self.review(dict(ready=True, next="ready"), correct=lambda verdict=None: "dispatched-correction")
        self.assertEqual((result["ready"], result["issue"]), (True, 7))
        self.assertGreaterEqual(store.looked, 3)   # owned_state, rewriting, the ready branch's state

    def test_a_correct_requirement_verdict_looks_at_the_state_for_the_gaps_that_hold_nothing(self):
        verdict = dict(ready=False, next="correct-requirement", requirement=70, findings=[], gaps=[dict(issue=7, reason="r")], proposedTasks=[])
        result, store = self.review(verdict, correct=lambda verdict=None: None)
        self.assertEqual(result["ready"], False)
        self.assertGreaterEqual(store.looked, 2)

    def test_a_review_that_is_out_asks_whether_the_task_is_left_unheld_from_a_view(self):
        verdict = dict(ready=False, next="await-requirement-review", requirement=70, gaps=[])
        result, store = self.review(verdict, correct=lambda verdict=None: None)
        self.assertEqual(result["ready"], False)
        self.assertGreaterEqual(store.looked, 2)


class DeepPlacesTests(unittest.TestCase):
    def binding(self, state):
        return dict(slug=state["project"], root="/nowhere", project=dict())

    def test_the_audit_report_of_a_real_recorded_state_lists_its_pull_requests_from_a_view(self):
        from kit.runtime import places
        state = json.loads(FIXTURE.read_text())
        store = Looking(state)
        rows = [dict(number=440, headRefName="issue-413-x", headRefOid="c" * 40, baseRefName="main", isDraft=False, mergeable="MERGEABLE",
                     closingIssuesReferences=[], body=""),
                dict(number=999, headRefName="elsewhere", headRefOid="d" * 40, baseRefName="main", isDraft=False, mergeable="MERGEABLE",
                     closingIssuesReferences=[], body="")]
        with tempfile.TemporaryDirectory() as root, patch("kit.runtime.config.project_binding", return_value=self.binding(state)):
            report = places.report(dict(worktree="/nowhere", witness=root + "/w"), store, lambda: (3, set()), read=lambda argv: rows)
        found = {row["pr"]: (row["issue"], row["place"]) for row in report["places"]}
        self.assertEqual((found[440][0], found[999]), (413, (None, "outside")))
        self.assertEqual(store.looked, 1)

    def test_the_validator_update_fence_looks_at_the_state_and_holds_for_another_epoch(self):
        from kit.runtime import places
        from kit.runtime.dispatch import Refused
        state = dict(project="p", epoch=4, owner=dict(machine="m"), tasks={}, migrationInventory={}, landedTasks={})
        store = Looking(state, reads=("sweep",))
        audit = places.PlaceAudit(dict(machine="m", worktree="/nowhere"), store, lambda: True)
        fences, held = [], []
        def update(cfg, binding, seen, *, fence):
            fences.append(fence())
            # the journal moves on to another epoch after this pass read its own: the fence sees it through the view
            store.state = _freeze(dict(state, epoch=9))
            try:
                fence()
            except Refused as error:
                held.append(str(error))
        said = io.StringIO()
        with patch("kit.runtime.config.project_binding", return_value=dict(slug="p", root="/nowhere", project=dict())), \
                contextlib.redirect_stderr(said):
            audit.sweep(pulls=lambda binding: [], hosted=lambda *a: None, update=update, threads=lambda *a, **k: None,
                        job=lambda *a: None)
        self.assertEqual((fences, held, said.getvalue()), ([None], ["the validator update belongs to the owning, enabled Director"], ""))


if __name__ == "__main__":
    unittest.main()
