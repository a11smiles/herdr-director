"""A Requirement with no correction row is read for its correction once per change of what is read, never once per pass."""
import contextlib
import io
import unittest
from unittest import mock

from kit.runtime import requirement_drive as drive
from test_effects import MemoryStore

BINDING = dict(project=dict(tracker=dict(requirementCoverage=True)))
VERDICT = dict(ready=False, next="correct-requirement")
CONTEXT = dict(tasks=[dict(number=7, state="open", criteria=["c"])])


def reading(standing):
    return (mock.patch("kit.runtime.requirement_correction.standing", standing),
            mock.patch("kit.runtime.requirement_correction.unstarted_tasks", lambda st, ctx: [7]),
            mock.patch("kit.runtime.requirement_correction.unheld", lambda *a: False))


class UnrowedReadTests(unittest.TestCase):
    def test_a_correction_turn_keyed_under_a_task_number_is_no_requirements_review_and_is_not_read(self):
        # requirement_correction.py:246 and prior_work.py key a correction turn under its ANCHOR TASK
        state = dict(stages={"9/requirement-review": ["turn"]}, requirementCorrections={},
                     actions={"turn": dict(planningSubject="correction", status="settled")})
        calls, said = [], io.StringIO()
        def standing(cfg, st, n):
            calls.append(n)
            raise KeyError("context")
        a, b, c = reading(standing)
        with a, b, c, contextlib.redirect_stderr(said):
            for _ in range(3):
                self.assertEqual(drive.unrowed({}, state, {}), [])
        self.assertEqual((calls, said.getvalue()), ([], ""))

    def test_an_unreadable_review_is_named_once_and_not_read_again_until_its_turn_changes(self):
        state = dict(stages={"140/requirement-review": ["r1"]}, requirementCorrections={}, actions={"r1": {}})
        calls, said, memory = [], io.StringIO(), {}
        def standing(cfg, st, n):
            calls.append(n)
            raise ValueError("packet gone")
        a, b, c = reading(standing)
        with a, b, c, contextlib.redirect_stderr(said):
            for _ in range(3):
                drive.unrowed({}, state, memory)
            self.assertEqual((len(calls), said.getvalue().count("review not read")), (1, 1))
            state["stages"]["140/requirement-review"].append("r2")
            state["actions"]["r2"] = {}
            drive.unrowed({}, state, memory)
        self.assertEqual(len(calls), 2)


class DriveUnrowedTests(unittest.TestCase):
    def test_a_requirement_waiting_on_an_owner_question_is_reviewed_again_only_when_what_it_reads_changed(self):
        store = MemoryStore()
        store.state.update(stages={"140/requirement-review": ["r1"]}, requirementCorrections={}, actions={"r1": {}},
                           productQuestions={"1": dict(status="open")})
        seen, now, memory = [], [1000], {}
        a, b, c = reading(lambda cfg, st, n: (CONTEXT, VERDICT))
        with a, b, c:
            for _ in range(10):
                drive.drive({}, store, BINDING, lambda: True, None, memory=memory,
                            review=lambda *x: seen.append(x) or dict(ready=False), step=lambda *x: None, clock=lambda: now[0])
                now[0] += drive.EVERY + 1
            self.assertEqual(len(seen), 1)
            store.state["productQuestions"]["1"]["status"] = "answered"
            for _ in range(3):
                drive.drive({}, store, BINDING, lambda: True, None, memory=memory,
                            review=lambda *x: seen.append(x) or dict(ready=False), step=lambda *x: None, clock=lambda: now[0])
                now[0] += drive.EVERY + 1
        self.assertEqual(len(seen), 2)

    def drive_passes(self, store, passes, step, memory, start=5000):
        seen, now = [], [start]
        a, b, c = reading(lambda cfg, st, n: (CONTEXT, VERDICT))
        with a, b, c, contextlib.redirect_stderr(io.StringIO()):
            for _ in range(passes):
                drive.drive({}, store, BINDING, lambda: True, None, memory=memory, step=step,
                            review=lambda *x: seen.append(x) or dict(ready=False), clock=lambda: now[0])
                now[0] += drive.EVERY + 1
        return seen

    def waiting_store(self):
        store = MemoryStore()
        store.state.update(stages={"140/requirement-review": ["r1"]}, requirementCorrections={}, actions={"r1": {}})
        return store

    def test_a_step_that_failed_once_with_an_os_error_is_run_again_on_the_next_due_pass(self):
        steps = []
        def step(*args):
            steps.append(args)
            if len(steps) == 1:
                raise OSError("disk")
        self.drive_passes(self.waiting_store(), 2, step, {})
        self.assertEqual(len(steps), 2)

    def test_a_question_resolved_by_its_publication_alone_gets_its_correction_started_on_the_next_due_pass(self):
        store, memory, steps = self.waiting_store(), {}, []
        store.state["questionPublications"] = {"9": dict(destination="Open")}
        self.drive_passes(store, 1, lambda *a: steps.append(a), memory)
        store.state["questionPublications"]["9"]["destination"] = "Resolved"
        self.drive_passes(store, 1, lambda *a: steps.append(a), memory, start=5000 + drive.EVERY + 1)
        self.assertEqual(len(steps), 2)
