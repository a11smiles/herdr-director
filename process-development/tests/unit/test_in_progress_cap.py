"""The project's cap bounds the Tasks under way, not only the seats; a Task starts only when nothing under way holds what it needs."""
import io
import tempfile
import unittest
from contextlib import redirect_stderr

from kit.runtime import in_progress, scope_intake, start_gate
from kit.runtime.scope_intake import register_selected
from test_effects import MemoryStore

SINCE = "2026-12-01T00:00:00+00:00"
FRESH = dict(createdAt="2026-12-02T00:00:00Z", closedByPullRequestsReferences=dict(totalCount=0), body="")
WRITTEN = ["One result"]
LIVE = {157: [601], 341: [769, 770, 771], 342: [759, 760], 346: [792, 793, 794], 347: [346], 480: [488], 790: [771], 792: [826]}


def parked(blocked_on, reason="waits for the Tasks that block it", **more):
    return dict(stage="owner-decision", active=None, ownerDecision=dict(waitsOnTasks=blocked_on, reason=reason, **more),
                answerBlockers=blocked_on)


def under_way(extra=0):
    """The 13:42Z shape: eight Tasks parked on others, and as many more started Tasks as are asked for (parked on a Task that has not started)."""
    tasks = {str(n): parked(blocked) for n, blocked in LIVE.items()}
    for n in range(extra):
        tasks[str(500 + n)] = parked([900 + n])
    return tasks


class Fixture(unittest.TestCase):
    def state(self, tasks, **more):
        store = MemoryStore()
        store.state.update(owner=dict(machine="m"), scopeIntake=dict(issue=10, since=SINCE), tasks=tasks, **more)
        self.store = store
        return store.read()[1]

    def run_selection(self, tasks, rows, cap=3, **options):
        self.state(tasks)
        said = io.StringIO()
        in_progress.SAID.clear()
        with tempfile.TemporaryDirectory() as tmp, redirect_stderr(said):
            result = register_selected(dict(witness=tmp + "/head", machine="m"), self.store,
                                       dict(slug="r", root=tmp, project=dict(director=dict(settings=dict(holdExistingBacklog=True)))),
                                       dict(iteration="week", issues=rows, others=options.pop("others", []), starts=options.pop("starts", {})),
                                       [], 1, lambda: True, origin="o", capacity=lambda: (cap, set()),
                                       observe=lambda binding, row: (dict(FRESH), list(WRITTEN)), ready=lambda *_: True,
                                       blockers=lambda *_: [], clock=lambda: 1000, **options)
        return result, said.getvalue(), self.store.read()[1]["tasks"]


class CountTests(Fixture):
    def test_every_started_unfinished_task_counts_whether_seated_queued_or_parked(self):
        state = self.state(under_way(13))
        self.assertEqual(in_progress.count(state), 21)
        self.assertEqual(in_progress.room(state, 3), 0)
        self.assertEqual(in_progress.refusal(state, 3, 999), "project Task cap reached: 21 Tasks are in progress and the cap is 3")
        self.assertEqual(in_progress.summary(state, 3), "In progress: 21 of cap 3 (21 parked)")
        self.assertIsNone(in_progress.summary(self.state(under_way(0)), 9))

    def test_below_the_cap_one_task_may_start_and_a_started_task_is_never_refused(self):
        state = self.state({"1": parked([900]), "2": parked([901])})
        self.assertEqual((in_progress.room(state, 3), in_progress.refusal(state, 3, 999)), (1, None))
        full = self.state({str(n): parked([900 + n]) for n in range(3)})
        self.assertIsNotNone(in_progress.refusal(full, 3, 999))
        self.assertIsNone(in_progress.refusal(full, 3, 1), "a Task the process already started is not a new start")

    def test_a_task_waiting_only_for_the_owners_answer_or_delivered_is_not_counted(self):
        tasks = under_way(0)
        tasks["600"] = dict(stage="owner-decision", active=None, ownerDecision=dict(question="Which colour?", reason="a product Question"))
        tasks["601"] = dict(stage="complete", active=None)
        state = self.state(tasks)
        self.assertEqual(in_progress.count(state), 8)
        self.assertEqual([issue for issue, _ in in_progress.started(state)[1]], [600])


class BlockerExceptionTests(Fixture):
    def test_the_blocker_of_a_parked_task_starts_at_the_cap_and_nothing_else_does(self):
        state = self.state(under_way(13))
        self.assertEqual(in_progress.exempt(state, 826), 792)
        self.assertIsNone(in_progress.refusal(state, 3, 826))
        self.assertIsNone(in_progress.exempt(state, 999))
        self.assertEqual(in_progress.blockers(state)[601], 157)
        self.assertEqual(in_progress.blockers(state)[346], 347)


class SelectionTests(Fixture):
    def test_at_twenty_one_started_tasks_nothing_new_starts_and_the_log_says_why(self):
        rows = [dict(issue=700, parent=9, status="Planned")]
        result, said, tasks = self.run_selection(under_way(13), rows)
        self.assertNotIn("700", tasks)
        self.assertNotEqual(result.get("next"), "dispatch")
        self.assertIn("Selection not run: 21 Tasks are in progress and the cap is 3", said)
        self.assertIn("In progress: 21 of cap 3 (21 parked)", said)

    def test_one_below_the_cap_one_task_starts_and_the_earlier_iteration_goes_first(self):
        rows = [dict(issue=701, parent=9, status="Planned", iteration="later"), dict(issue=700, parent=8, status="Planned", iteration="week")]
        tasks = {"1": parked([900]), "2": parked([901])}
        result, said, after = self.run_selection(tasks, rows, starts=dict(week="2026-12-14", later="2027-01-25"))
        self.assertEqual((result["next"], result["issue"]), ("dispatch", 700))
        self.assertIn("700", after)
        self.assertNotIn("701", after)

    def test_a_blocker_of_a_parked_task_that_has_not_started_starts_at_the_cap(self):
        tasks = under_way(13)
        rows = [dict(issue=999, parent=9, status="Planned"), dict(issue=826, parent=7, status="Planned")]
        result, said, after = self.run_selection(tasks, rows)
        self.assertEqual((result["next"], result["issue"]), ("dispatch", 826))
        self.assertIn("Task #826 starts at the cap: Task #792 waits on it", said)
        self.assertNotIn("999", after)


class UnstartedWhileDependencyUnfinishedTests(Fixture):
    def test_a_task_that_would_write_what_a_started_sibling_writes_is_not_started_and_the_log_names_it(self):
        tasks = {"345": dict(stage="development", active=None, slotWait=1, resources=dict(files=["apps/site/src/pages/features.html"]))}
        others = [dict(issue=345, parent=134, status="In Progress")]
        rows = [dict(issue=794, parent=134, status="Planned"), dict(issue=367, parent=33, status="Planned")]
        result, said, after = self.run_selection(tasks, rows, cap=10, others=others)
        self.assertNotIn("794", after)
        self.assertIn("367", after, "work of another Requirement that shares nothing still starts")
        self.assertEqual(result["issue"], 367)

    def test_nothing_startable_says_which_started_task_each_candidate_waits_on(self):
        tasks = {"345": dict(stage="development", active=None, slotWait=1, resources=dict(files=[]))}
        others = [dict(issue=345, parent=134, status="In Progress")]
        rows = [dict(issue=794, parent=134, status="Planned"), dict(issue=826, parent=134, status="Planned")]
        result, said, after = self.run_selection(tasks, rows, cap=10, others=others)
        self.assertEqual(sorted(after), ["345"])
        self.assertIn("Passed over #794: waits for Task #345", said)
        self.assertIn("Passed over #826: waits for Task #345", said)

    def test_siblings_of_one_requirement_are_not_started_together_when_their_files_are_unknown(self):
        rows = [dict(issue=794, parent=134, status="Planned"), dict(issue=826, parent=134, status="Planned")]
        result, said, after = self.run_selection({}, rows, cap=10)
        self.assertEqual(sorted(after), ["794"])


class StartGateTests(Fixture):
    def test_a_task_waits_for_a_started_sibling_that_writes_the_same_files_or_whose_files_are_unknown(self):
        tasks = {"345": dict(stage="development", resources=dict(files=["apps/site/src/pages/features.html"]), parent=134),
                 "346": dict(stage="development", resources=dict(files=[]), parent=134)}
        state = self.state(tasks)
        none = start_gate.waits_on(state, 794, [], 134)
        self.assertEqual([number for number, _ in none], [345, 346], "a Task that names no files waits for its Requirement's started Tasks")
        same = start_gate.waits_on(state, 794, ["apps/site/src/pages/features.html"], 134)
        self.assertIn("writes the same files", dict(same)[345])
        self.assertEqual(start_gate.waits_on(state, 794, ["apps/mobile/a.ts"], 77), [])
        self.assertIn("waits for Task #345", start_gate.words(same))

    def test_a_task_never_waits_for_the_task_that_waits_on_it(self):
        state = self.state({"792": parked([826]), "346": parked([792])})
        held = start_gate.waits_on(state, 826, [], 5, {792: 5, 346: 5})
        self.assertEqual([number for number, _ in held], [346], "Task #792 is parked on #826, so #826 does not wait for it")
