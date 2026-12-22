"""The backlog service's own entry point (`drive`), over several passes, on the live shapes: the journal and the exact writes."""
import hashlib
import io
import tempfile
import unittest
from unittest import mock
from unittest.mock import Mock

from kit.runtime import analyst, requirement_drive as drive
from kit.runtime.authority import canonical
from test_effects import MemoryStore

BINDING = dict(slug="o/r", root=".", project=dict(tracker=dict(requirementCoverage=True)))
TASK_CRITERIA = ["Do it."]
DIGEST = hashlib.sha256(canonical(TASK_CRITERIA)).hexdigest()


class DriveEndToEndTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cfg = dict(machine="m", witness=temp.name + "/head")
        self.store = MemoryStore()
        self.store.state.update(project="o/r", owner=dict(machine="m"), epoch=1, productQuestions={}, questionPublications={},
                                tasks={"770": dict(stage="plan", criteria=TASK_CRITERIA), "863": dict(stage="plan", criteria=TASK_CRITERIA)})
        self.writes = []
        self.now = [100000]
        self.memory = {}

    def tracker(self, args, *a, **k):
        """The `query` boundary: reads answer with an empty record, any write is recorded and must not happen here."""
        self.writes.append(list(args))
        return {}

    def verdict(self):
        """Live #131: a duplicate owner (the architect's), a contradiction of Task #863 against its Requirement's criterion that the
        record decides, and one product choice no record decides."""
        return dict(requirement=131, ready=False, next="correct-requirement", receipt="r1", findings=[], taskCriteria={"770": DIGEST},
                    delivers={"770": [1]}, gaps=[
                        dict(issue=341, criterion=1, reason="Both #341 and #923 deliver the 404 text.", conflict="duplicate-owner", affected=[341, 923]),
                        dict(issue=863, criterion=1, reason="#863 says Not available, criterion 3 says Site404.", conflict="contradiction",
                             resolution="task-text", affected=[131, 863]),
                        dict(issue=131, criterion=4, reason="Criterion 4 and criterion 5 disagree on queued sets.", conflict="contradiction",
                             affected=[131])])

    def passes(self, count, review, step):
        for _ in range(count):
            drive.drive(self.cfg, self.store, BINDING, lambda: True, None, memory=self.memory, review=review, step=step,
                        clock=lambda: self.now[0], out=io.StringIO())
            self.now[0] += drive.EVERY

    def test_live_131_a_written_correction_with_nothing_for_the_analyst_is_routed_once_closed_and_then_quiet(self):
        self.store.state["requirementCorrections"] = {"131": dict(status="written", anchor=770, turns=2)}
        verdict = self.verdict()
        ready = Mock(return_value=dict(ready=True, size=dict(requirement=131), gaps=[]))
        def review(cfg, store, binding, issue, enabled, capacity):
            return analyst.task_review(cfg, store, binding, issue, enabled, capacity, ready=ready, review=lambda *a: dict(verdict),
                                       correct=lambda found=None: None, file=lambda found: None)
        def step(cfg, store, binding, requirement, anchor, enabled, capacity):
            return drive.carry(cfg, store, binding, requirement, anchor, enabled, capacity, assess=lambda *a, **k: dict(verdict),
                               advance=lambda *a, **k: None, out=io.StringIO())
        with mock.patch("kit.runtime.requirement_correction.query", self.tracker), mock.patch("kit.runtime.analyst.warm_board", create=True), \
                mock.patch("kit.runtime.iteration_fit.warm_board", lambda *a: None):
            self.passes(1, review, step)
            state = self.store.read()[1]
            findings = list(state["incidentalFindings"].values())
            self.assertEqual([(f["status"], f["source"]) for f in findings], [("awaiting-architect", "requirement-correction/131")])
            asked = list(state["productQuestions"].values())
            # the one undecided choice is the owner's Question, filed under the Requirement it names (no Task), once
            self.assertEqual([(q["issue"], q["status"]) for q in asked], [(131, "pending")])
            self.assertEqual(state["requirementCorrections"]["131"]["status"], "closed")
            self.assertEqual(self.writes, [], "no issue was edited and nothing was written to the tracker")
            tip = self.store.read()[0]
            self.passes(3, review, step)
            self.assertEqual((self.store.read()[0], self.writes), (tip, []), "later passes write nothing to the journal or the tracker")

    def test_a_correction_waiting_on_a_question_is_driven_on_every_bound_without_a_seat_or_selection(self):
        self.store.state["requirementCorrections"] = {"134": dict(status="question", anchor=794)}
        seen = []
        self.passes(3, lambda cfg, store, binding, issue, enabled, capacity: seen.append(issue), lambda *a: None)
        self.assertEqual(seen, [794, 794, 794])

    def test_a_review_that_asks_a_correction_with_no_row_is_driven_to_its_first_step(self):
        self.store.state["stages"] = {"140/requirement-review": ["rcpt"]}
        context = dict(tasks=[dict(number=7, state="open", criteria=["c"])])
        verdict = dict(ready=False, next="correct-requirement")
        steps = []
        with mock.patch("kit.runtime.requirement_correction.standing", lambda cfg, st, n: (context, verdict)), \
                mock.patch("kit.runtime.requirement_correction.unstarted_tasks", lambda st, ctx: [7]), \
                mock.patch("kit.runtime.requirement_correction.unheld", lambda *a: False):
            self.passes(3, lambda *a: dict(requirement=140), lambda cfg, store, binding, requirement, anchor, *a: steps.append((requirement, anchor)))
        # Its step is tried on every bound until the step itself records the correction's row (the stub step records none):
        # a step that failed once is tried again, as the installed scan does.
        self.assertEqual(steps, [(140, 7)] * 3, "driven on every bound while no row exists")


if __name__ == "__main__":
    unittest.main()
