"""A Task parked on a blocker that the process itself linked, whose Requirement review finds that very edge unsupported,
is released by the process in the same pass: the tracker link is removed and no owner is asked."""
import io
import unittest
from unittest.mock import patch

from kit.runtime.dispatch import new_state
from kit.runtime.question_hold import blocker_reason, disputed_edges, release_disputed
from test_effects import MemoryStore

R341 = ("await-product-question (#341 is blocked by #771 and #770 and #769, but its criterion (401 signed-out state, 404 page) "
        "does not use the account id or per-account queue they deliver.)")
R346 = ("await-requirement-correction (#346 lists #792, #793 and #794 as dependencies. No tracked file shows #346 consuming an "
        "identifier produced by them.)")
R792 = ("await-requirement-correction (Criterion 6 and 7 require no difference in content from prototypes, while criterion 2 and "
        "Task #826 require the timed-sets line to stay.)")


def parked(waits, resume="development"):
    return dict(stage="owner-decision", active=None, slotEpoch=1, answerBlockers=list(waits),
                ownerDecision=dict(stage=resume, resume=resume, receipt="r", ask=False, at=1, waitsOnTasks=list(waits),
                                   reason=blocker_reason(list(waits))))


def record():
    state = new_state("r")
    state.update(epoch=1, owner=dict(machine="host", terminal="t1"))
    state["tasks"] = {"341": parked([769, 770, 771]), "346": parked([792, 793, 794], "plan"), "792": parked([826])}
    state["slotLent"] = {"769": dict(at=1, reason=R341), "770": dict(at=1, reason="correct-task-readiness (Condition 5 failed: #769.)"),
                         "794": dict(at=1, reason=R346), "826": dict(at=1, reason=R792)}
    state["taskRecovery"] = {"771": dict(admissionHold="Task #771 under Requirement #131 requires " + R341),
                             "792": dict(admissionHold="Task #792 requires " + R346)}
    return state


class DisputedEdgeTests(unittest.TestCase):
    def test_only_edges_the_review_calls_unsupported_are_found(self):
        self.assertEqual(sorted(disputed_edges(record())), [(341, 769), (341, 770), (341, 771), (346, 792), (346, 793), (346, 794)])

    def test_the_edge_is_unlinked_and_the_task_returns_to_delivery_in_the_same_pass(self):
        store = MemoryStore()
        store.state.update(record())
        unlinked = []
        with patch("sys.stderr", io.StringIO()) as log:
            for _ in range(3):
                release_disputed(store, store.read()[1], lambda: True, dict(slug="r"),
                                 write=lambda binding, verb, task, other: unlinked.append((verb, task, other)))
        tasks = store.read()[1]["tasks"]
        self.assertEqual(sorted(unlinked), [("unblock", 341, 769), ("unblock", 341, 770), ("unblock", 341, 771),
                                    ("unblock", 346, 792), ("unblock", 346, 793), ("unblock", 346, 794)])
        # the review names the whole group, so both Tasks are released; 792's blocker #826 is a criterion conflict, kept
        self.assertEqual((tasks["341"]["stage"], "ownerDecision" in tasks["341"]), ("development", False))
        self.assertEqual((tasks["346"]["stage"], "ownerDecision" in tasks["346"]), ("plan", False))
        self.assertEqual(tasks["792"]["ownerDecision"]["waitsOnTasks"], [826])
        self.assertEqual(log.getvalue().count("no longer waits on"), 6)

    def test_a_task_with_no_blocker_left_is_released(self):
        store = MemoryStore()
        state = record()
        state["tasks"] = {"341": parked([769])}
        store.state.update(state)
        with patch("sys.stderr", io.StringIO()):
            release_disputed(store, store.read()[1], lambda: True, dict(slug="r"), write=lambda *a: None)
        task = store.read()[1]["tasks"]["341"]
        self.assertNotIn("ownerDecision", task)
        self.assertEqual((task["stage"], task["slotWait"] > 0), ("development", True))

    def test_a_refused_unlink_leaves_the_record_and_is_retried(self):
        from kit.runtime.dispatch import Refused
        store = MemoryStore()
        state = record()
        state["tasks"] = {"341": parked([769])}
        store.state.update(state)
        def refuse(*a):
            raise Refused("tracker down")
        with patch("sys.stderr", io.StringIO()):
            self.assertFalse(release_disputed(store, store.read()[1], lambda: True, dict(slug="r"), write=refuse))
        self.assertEqual(store.read()[1]["tasks"]["341"]["ownerDecision"]["waitsOnTasks"], [769])

    def test_a_parked_task_names_the_step_that_holds_each_blocker(self):
        from kit.runtime.foresee import standing
        state = record()
        state["epoch"] = 1
        state["tasks"]["346"]["ownerDecision"]["waitsOnTasks"] = [794]
        word, detail = standing(state, 346, 100, None)
        self.assertEqual(word, "parked")
        self.assertIn("[#794 waits on await-requirement-correction", detail)

    def test_tasks_parked_on_each_other_in_a_ring_are_broken_at_the_task_parked_last(self):
        from kit.runtime.question_hold import cyclic_edges
        store = MemoryStore()
        state = record()
        state["slotLent"] = {}
        state["taskRecovery"] = {}
        state["tasks"] = {"1": parked([2]), "2": parked([3]), "3": parked([1]), "4": parked([1])}
        for number, at in (("1", 10), ("2", 20), ("3", 30), ("4", 40)):
            state["tasks"][number]["ownerDecision"]["at"] = at
        self.assertEqual(cyclic_edges(state), [(3, 1)])      # 4 waits on the ring but is not in it
        store.state.update(state)
        unlinked = []
        with patch("sys.stderr", io.StringIO()):
            release_disputed(store, store.read()[1], lambda: True, dict(slug="r"), write=lambda b, v, t, o: unlinked.append((t, o)))
        self.assertEqual(unlinked, [(3, 1)])
        self.assertEqual(store.read()[1]["tasks"]["3"]["stage"], "development")
        self.assertEqual(cyclic_edges(store.read()[1]), [])

    def test_other_wordings_of_an_unsupported_dependency_are_found(self):
        state = record()
        state["tasks"] = {"342": parked([759, 760])}
        state["slotLent"] = {}
        state["taskRecovery"] = {"760": dict(admissionHold="Task #760 under Requirement #132 requires correct-requirement "
                                                           "(#342 #342 has a native same-parent-peer dependency on #760, but #342's "
                                                           "criterion uses none of it)")}
        self.assertEqual(disputed_edges(state), [(342, 760)])
        state["taskRecovery"]["760"]["admissionHold"] = ("Task #760 requires resolve-requirement-correction (#342 is registered as "
                                                         "depending on #760, but no input of #760 is used by #342's delivery)")
        self.assertEqual(disputed_edges(state), [(342, 760)])


W342 = ("await-requirement-review (#342 carries a native same-parent-peer dependency on #760, but #342 states 'Blocked by: none'. "
        "#760 rewrites a criterion line in backlog/ and delivers no input the EmptyState code or copy uses; no registered "
        "source shows use of any #760 output.)")


class ReviewerWordingTests(unittest.TestCase):
    def state(self, reason):
        state = new_state("r")
        state["tasks"] = {"342": parked([760], "qa")}
        state["slotLent"] = {"760": dict(at=1, reason=reason)}
        return state

    def test_every_live_wording_and_the_structured_finding_name_the_edge(self):
        for reason in (W342, R341.replace("#341", "#342").replace("#771 and #770 and #769", "#760"),
                       R346.replace("#346", "#342").replace("#792, #793 and #794", "#760"),
                       "await-requirement-review (#342 is registered as depending on #760, but no input is used.)",
                       "await-requirement-review (unsupported dependency #342 -> #760: the criterion reads nothing of it)"):
            self.assertEqual(disputed_edges(self.state(reason)), [(342, 760)], reason)
        self.assertEqual(disputed_edges(self.state("await-requirement-review (#342 depends on #760 for its page.)")), [])

    def test_a_reported_edge_is_checked_against_the_native_edges_and_written_in_a_fixed_form(self):
        from kit.runtime.requirement_review import unsupported_edge, Refused
        gap = dict(issue=342, reason="uses none of it", kind="unsupported-dependency", edge=dict(task=342, blocker=760))
        tasks = {342: dict(dependencies=[dict(number=760)])}
        self.assertTrue(unsupported_edge(gap, tasks)["reason"].startswith("unsupported dependency #342 -> #760: "))
        with self.assertRaises(Refused):
            unsupported_edge(dict(gap, edge=dict(task=342, blocker=761)), tasks)


if __name__ == "__main__":
    unittest.main()


class ReviewReadsEdgesFresh(unittest.TestCase):
    def test_removing_an_open_edge_is_new_writing_so_the_requirement_is_reviewed_again(self):
        from kit.runtime.requirement_context import same_writing, written
        edge = dict(number=760, repository="o/r", state="open", type="Task", rule="same-parent-peer")
        def context(edges):
            task = dict(number=342, ownerComments=[], dependencies=edges, state="open")
            return dict(repository="o/r", delivered=[], requirement=dict(number=132, ownerComments=[]),
                        feature=dict(number=1, ownerComments=[]), tasks=[task], questions=[])
        before, after = context([edge]), context([])
        self.assertFalse(same_writing(before, after))
        self.assertNotEqual(written(before), written(after))
        # an edge to a Task delivered since is no new writing: that is the only edge change the review ignores
        self.assertTrue(same_writing(before, dict(after, delivered=[760])))
