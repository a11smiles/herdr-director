"""No path starts a Task that the readiness test with ancestors refuses; a Task the sweep returned stays returned until that test passes."""
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import backlog_structure as bs
from kit.runtime import scope_intake
from kit.runtime.scope_intake import register_selected
from test_effects import MemoryStore

SINCE = "2026-12-01T00:00:00+00:00"
FRESH = dict(createdAt="2026-12-02T00:00:00Z", closedByPullRequestsReferences=dict(totalCount=0), body="")
FEATURE = ("Feature #23 is blocked by Feature #1: Requirements #26, #356, #479 not delivered (featureBlockers=planned)")


def held_770(root, issue):
    return FEATURE if issue == 770 else ""


class LiveShape(unittest.TestCase):
    """Task 770 sits under a Feature that another Feature blocks; Tasks 771 and 341 wait on it; Requirement review is on."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = folder.name
        self.store = MemoryStore()
        self.store.state.update(owner=dict(machine="m"), scopeIntake=dict(issue=10, since=SINCE))
        self.store.state["migrationInventory"] = {str(n): dict(ownerDecision=dict(waitsOnTasks=[770])) for n in (771, 341)}
        self.binding = dict(slug="r", root=self.root, project=dict(director=dict(settings=dict(holdExistingBacklog=True))))

    def select(self, numbers=(770, 772), **options):
        board = dict(iteration="week", issues=[dict(issue=n, parent=9 + n, status="Planned") for n in numbers])
        options.setdefault("ancestor", held_770)
        options.setdefault("observe", lambda binding, row: (dict(FRESH), ["One result"]))
        options.setdefault("ready", lambda *_: True)
        options.setdefault("coverage", lambda n: dict(issue=n, ready=True, next="bug-task-ready"))
        cfg = dict(machine="m", witness=self.root + "/head")
        return register_selected(cfg, self.store, self.binding, board, frozenset(), 1, lambda: True, **options)

    def test_net_new_selection_with_requirement_review_skips_the_task_its_ancestors_hold(self):
        result = self.select()
        self.assertEqual((result["next"], result["issue"]), ("dispatch", 772))
        self.assertNotIn("770", self.store.state["tasks"])
        alone = self.select(numbers=(770,))
        self.assertEqual(alone["next"], "no-eligible-task")
        self.assertNotIn("770", self.store.state["tasks"])

    def test_the_blocker_seat_is_not_given_to_a_blocker_that_cannot_start_and_the_seat_is_lent(self):
        board = dict(iteration="week", issues=[dict(issue=n, parent=9 + n, status="Planned") for n in (770, 772)])
        result = scope_intake.select_next(dict(machine="m", witness=self.root + "/head"), self.store, self.binding, board, frozenset(), 1,
                                          lambda: True, ancestor=held_770, blockers=lambda binding, issue: [],
                                          observe=lambda b, r: (dict(FRESH), ["One result"]), ready=lambda *_: True,
                                          coverage=lambda n: dict(issue=n, ready=True, next="bug-task-ready"))
        self.assertEqual(result["issue"], 772)
        self.assertNotIn("770", self.store.state["tasks"])
        self.assertIn("Feature #23", self.store.state["slotLent"]["770"]["reason"])

    def test_a_sibling_under_the_same_parent_does_not_join_the_start_group_past_the_test(self):
        board = dict(iteration="week", issues=[dict(issue=n, parent=9, status="Planned") for n in (772, 770)])
        result = scope_intake._select_next(dict(machine="m", witness=self.root + "/head"), self.store, self.binding, board, frozenset(), 1,
                                           lambda: True, ancestor=held_770, origin="o", capacity=lambda: (3, []),
                                           observe=lambda b, r: (dict(FRESH), ["One result"]), ready=lambda *_: True,
                                           coverage=lambda n: dict(issue=n, ready=True, next="bug-task-ready"))
        self.assertEqual(result["issue"], 772)
        self.assertNotIn("770", self.store.state["tasks"])


def journal(**tasks):
    from kit.runtime.dispatch import new_state
    state = new_state("r")
    state.update(epoch=1, owner=dict(machine="m", terminal="t1"))
    state["tasks"] = {str(k): dict(dict(stage="plan", active=None, criteria=["AC1"]), **v) for k, v in tasks.items()}
    return state


class ReturnedRecord(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
    def test_a_return_for_a_feature_blocker_is_recorded_and_selection_skips_it_before_any_read(self):
        state = journal(**{"770": dict(startGroup="o", groupOrder=0)})
        state["backlogReturns"] = {"770": dict(waitsOn=[], at=100, held=[FEATURE])}
        self.store.state.update(state)
        state = self.store.state
        self.assertEqual(bs.returned_held(state, 770), [FEATURE])
        self.assertEqual(bs.returned_wait(state, 770), [])
        # selection's first step: no tracker read happens for it
        def unread(*_):
            raise AssertionError("read")
        self.store.state.update(owner=dict(machine="m"), scopeIntake=dict(issue=10, since=SINCE), epoch=1)
        board = dict(iteration="week", issues=[dict(issue=770, parent=9, status="Planned")])
        result = scope_intake.select_next(dict(machine="m", witness="/nowhere"), self.store, dict(slug="r", root="r", project={}), board,
                                          frozenset(), 1, lambda: True, observe=unread, ready=unread)
        self.assertEqual(result["next"], "no-eligible-task")

    def test_the_record_clears_by_itself_when_the_readiness_test_passes_and_not_before(self):
        state = journal(**{"770": {}})
        bs.sweep_state(state, {"770": [(1, FEATURE)]}, 100)
        gap = lambda root, issue, ancestors=False: dict(gaps=[dict(issue=issue, reason=FEATURE, ancestor=True)])
        free = lambda root, issue, ancestors=False: dict(gaps=[])
        binding = dict(root="r")
        self.assertEqual(bs.returned_passing(binding, state, ready=gap), set())
        over = bs.returned_passing(binding, state, ready=free)
        self.assertEqual(over, {"770"})
        self.assertEqual(bs.sweep_state(state, {}, 200, over), (True, []))
        self.assertEqual(state["backlogReturns"], {})

    def test_the_second_return_within_an_hour_is_a_process_fault_named_once_with_the_path(self):
        state = journal()
        task = dict(startGroup="o", groupOrder=1)
        self.assertEqual(bs.note_return(state, "770", task, 100), "")
        second = bs.note_return(state, "770", task, 400)
        self.assertIn("returned to the backlog twice within an hour", second)
        self.assertIn("net new start group", second)
        self.assertEqual(bs.note_return(state, "770", {}, 800), "")
        self.assertEqual(bs.note_return(state, "770", {}, 9000), "")


class Launch(unittest.TestCase):
    def test_a_registered_task_without_work_to_keep_is_not_launched_under_a_held_ancestor(self):
        from kit.runtime import admission
        state = journal(**{"770": {}, "771": dict(publication=dict(pr=5))})
        with patch.object(admission, "ancestors_hold", return_value=FEATURE):
            self.assertIn("Feature #23", admission.unbegun_hold(dict(), state, 770))
            self.assertEqual(admission.unbegun_hold(dict(), state, 771), "")


if __name__ == "__main__":
    unittest.main()
