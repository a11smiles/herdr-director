"""A stuck coverage step is abandoned by how long it has RUN, never by how long it has been queued.

A step queued for a permit or for its Requirement's turn has not started: it is not abandoned, it keeps its place, and its permit is
never given back twice. A step that really hangs is abandoned and started again, and the hung thread can no longer write anything:
every write a coverage step makes (journal, GitHub-side, a session launch) is refused to a step that was superseded."""
import io
import subprocess
import threading
import time
import unittest
from unittest.mock import patch

from kit.runtime import coverage_wait, planning_filing, tracker


def ask(project, issue, step, wait, **kwargs):
    return coverage_wait.bounded(project, issue, step, wait, **kwargs)


def until(condition, seconds=5):
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.01)
    return condition()


class World(unittest.TestCase):
    def setUp(self):
        self.cap = threading.BoundedSemaphore(2)
        self.said = io.StringIO()
        for patcher in (patch.object(coverage_wait, "CAP", self.cap), patch.object(coverage_wait, "STUCK_AFTER", 0.5),
                        patch("sys.stderr", self.said)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        self.addCleanup(coverage_wait.RUNNING.clear)
        self.addCleanup(coverage_wait.GROUPS.clear)
        self.lock = threading.Lock()
        self.calls, self.now, self.peak = {}, 0, 0

    def step(self, hold):
        def run(issue):
            with self.lock:
                self.calls[issue] = self.calls.get(issue, 0) + 1
                self.now += 1
                self.peak = max(self.peak, self.now)
            try:
                time.sleep(hold)
                return dict(issue=issue, ready=True, next="ready")
            finally:
                with self.lock:
                    self.now -= 1
        return run


class QueuedStepTests(World):
    def test_a_step_still_queued_for_a_permit_is_never_abandoned_whatever_its_age_since_submission(self):
        work = self.step(0.4)
        for issue in range(1, 5):                      # two permits: 1, 2 run 0.4 s, then 3, 4 run 0.4 s
            ask("p", issue, work, 0)
        time.sleep(0.6)                                # 3 and 4 were submitted 0.6 s ago (> 0.5) but started 0.2 s ago
        for issue in range(1, 5):
            ask("p", issue, work, 0)
        until(lambda: all(coverage_wait.collected("p", n) for n in range(1, 5)))
        time.sleep(0.1)
        self.assertEqual((self.calls, self.peak, "abandoned" in self.said.getvalue(), self.cap._value), ({1: 1, 2: 1, 3: 1, 4: 1}, 2, False, 2))

    def test_queued_siblings_of_one_requirement_run_one_at_a_time_in_the_order_asked(self):
        order, gate = [], self.step(0.3)
        def work(issue):
            order.append(issue)
            return gate(issue)
        for issue in (1, 2, 3):
            ask("p", issue, work, 0, group=9)
        time.sleep(0.6)                                # 2 and 3 are older than STUCK_AFTER since submission, yet have not started
        for issue in (1, 2, 3):
            ask("p", issue, work, 0, group=9)
        until(lambda: all(coverage_wait.collected("p", n) for n in (1, 2, 3)))
        self.assertEqual((order, self.peak, self.calls), ([1, 2, 3], 1, {1: 1, 2: 1, 3: 1}))


class HungStepTests(World):
    def hang(self, issue):
        with self.lock:
            self.calls[issue] = self.calls.get(issue, 0) + 1
            first = self.calls[issue] == 1
        if first:
            self.release.wait(5)
        return dict(issue=issue, ready=True, next="ready")

    def test_a_step_that_has_run_past_the_bound_is_abandoned_and_started_again_with_its_permit_given_back_once(self):
        ask("p", 1, self.hang, 0)
        until(lambda: coverage_wait.age("p", 1) is not None and coverage_wait.age("p", 1) > 0.5)
        ask("p", 1, self.hang, 0)
        until(lambda: self.calls.get(1) == 2)
        self.assertEqual((self.calls[1], "abandoned" in self.said.getvalue()), (2, True))
        self.release.set()
        until(lambda: self.cap._value == 2)
        time.sleep(0.1)
        again = ask("p", 1, self.hang, 1)       # the replacement's own answer: it ended without a permit given back twice
        self.assertEqual((self.cap._value, again["next"]), (2, "ready"))

    def test_a_hung_step_of_a_requirement_does_not_hold_its_siblings_for_ever(self):
        quick = self.step(0.01)
        work = lambda issue: self.hang(issue) if issue == 1 else quick(issue)
        ask("p", 1, work, 0, group=9)
        ask("p", 2, work, 0, group=9)
        until(lambda: coverage_wait.age("p", 1) is not None and coverage_wait.age("p", 1) > 0.5)
        ask("p", 1, work, 0, group=9)
        self.assertTrue(until(lambda: self.calls.get(1) == 2 and self.calls.get(2, 0) == 1))


class FenceTests(World):
    """After a step is superseded, nothing it does writes: the journal, the issue editor, a lane note, a session launch."""
    def superseded(self):
        seen = {}
        def hung(issue):
            if seen.setdefault(issue, 0) == 0:
                seen[issue] = 1
                self.release.wait(5)
                seen["late"] = self.late()
            return dict(issue=issue, ready=True, next="ready")
        ask("p", 1, hung, 0)
        until(lambda: coverage_wait.age("p", 1) is not None and coverage_wait.age("p", 1) > 0.5)
        ask("p", 1, hung, 0)
        self.release.set()
        until(lambda: "late" in seen)
        return seen["late"]

    def late(self):
        return None

    def test_a_superseded_step_cannot_append_to_the_journal_and_a_current_step_can(self):
        class Store:
            appended = []
            def read(self):
                return 1, {}
            def append(self, tip, state):
                self.appended.append(state)
        store, enabled = coverage_wait.fenced(Store(), lambda: True)
        self.late = lambda: [type(error).__name__ for error in self.try_append(store)]
        self.assertEqual((self.superseded(), len(Store.appended)), (["Superseded"], 0))
        self.try_append(store)
        self.assertEqual((len(Store.appended), enabled()), (1, True))   # outside any step the proxy is the store itself: no fence applies

    def try_append(self, store):
        errors = []
        try:
            store.append(1, {})
        except coverage_wait.Superseded as error:
            errors.append(error)
        return errors

    def test_a_superseded_step_reads_the_gate_as_closed(self):
        _, enabled = coverage_wait.fenced(object(), lambda: True)
        self.late = enabled
        self.assertEqual(self.superseded(), False)

    def test_a_superseded_step_cannot_run_the_issue_editor_or_a_lane_note(self):
        calls = []
        def run(*args, **kwargs):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, "{}", "")
        def writes():
            out = []
            for write in (lambda: planning_filing.edit_issue(dict(root="/tmp"), "comment", 5, text="t", run=run),
                          lambda: tracker.assign_default_lane("/tmp", 5, run=run)):
                try:
                    with patch.object(planning_filing, "argv_for", lambda program: ["editor"]), \
                            patch("kit.runtime.config.registered_program", lambda source, role: "editor"):
                        write()
                except coverage_wait.Superseded:
                    out.append("refused")
                except Exception as error:
                    out.append(type(error).__name__)
            return out
        self.late = writes
        outcome = self.superseded()
        self.assertEqual((outcome, [call for call in calls if call[0][1:3] != ["issue", "view"]]), (["refused", "refused"], []))
