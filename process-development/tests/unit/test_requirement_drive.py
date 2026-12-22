"""A Requirement correction is carried to its end by the backlog service, not only by selection offering one of its Tasks."""
import io
import unittest

from kit.runtime import requirement_drive as drive
from kit.runtime.admission import LaunchHeld
from test_effects import MemoryStore

BINDING = dict(project=dict(tracker=dict(requirementCoverage=True)))


class DriveTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.state["requirementCorrections"] = {
            "131": dict(status="written", anchor=769, turns=2),
            "132": dict(status="closed", anchor=759),
            "134": dict(status="question", anchor=794),
            "135": dict(status="dispatched", anchor="x"),
            "136": dict(status="failed", anchor=800)}

    def test_each_open_correction_including_one_waiting_on_a_question_is_reviewed_through_its_anchor_task_and_closed_ones_are_not(self):
        seen, memory = [], {}
        done = drive.drive({}, self.store, BINDING, lambda: True, None, memory=memory,
                           review=lambda cfg, store, binding, issue, enabled, capacity: seen.append(issue), clock=lambda: 1000)
        self.assertEqual((seen, done), ([769, 794, 800], [131, 134, 136]))
        seen.clear()
        drive.drive({}, self.store, BINDING, lambda: True, None, memory=memory, review=lambda *a: seen.append(a), clock=lambda: 1001)
        self.assertEqual(seen, [], "bounded: not again within the interval")
        drive.drive({}, self.store, BINDING, lambda: True, None, memory=memory, review=lambda *a: seen.append(a), clock=lambda: 1000 + drive.EVERY)
        self.assertEqual(len(seen), 3)

    def test_one_failure_or_hold_never_stops_the_others(self):
        out, seen = io.StringIO(), []
        def review(cfg, store, binding, issue, enabled, capacity):
            if issue == 769:
                raise ValueError("bad read")
            seen.append(issue)
        self.assertEqual(drive.drive({}, self.store, BINDING, lambda: True, None, memory={}, review=review, out=out), [134, 136])
        self.assertIn("Requirement #131 correction not advanced", out.getvalue())
        def held(*a):
            raise LaunchHeld("paused")
        self.assertEqual(drive.drive({}, self.store, BINDING, lambda: True, None, memory={}, review=held), [])

    def test_projects_without_requirement_coverage_are_left_alone(self):
        self.assertEqual(drive.drive({}, self.store, dict(project=dict(tracker={})), lambda: True, None, memory={},
                                     review=lambda *a: self.fail("reviewed")), [])


class RulingFaultDriveTests(unittest.TestCase):
    """Question #802's live shape: Resolved long ago, its Requirement's last review lists it with criteria and no incorporated
    citation, and no correction row carries it. The ruling fault is said until the criterion is amended; the process must start
    the correction."""
    def setUp(self):
        import tempfile
        from pathlib import Path
        from kit.runtime.authority import canonical
        from kit.runtime.plans import save_bytes
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cfg = dict(witness=temp.name + "/head")
        archive = Path(self.cfg["witness"]).with_suffix(".requirement-evidence")
        def review(answer):
            report = dict(gaps=[dict(issue=131, reason="Criterion 2 does not incorporate the owner's answer on #802 (comment 7894115514)")],
                          questions=[dict(issue=802, criteria=[2], reason="Decides the text of the 404 and 500 pages.", answer=answer)])
            return save_bytes(archive, canonical(report))
        context = save_bytes(archive, canonical(dict(context=dict(tasks=[dict(number=769, state="open"), dict(number=790, state="open")]))))
        self.review = review
        store = MemoryStore()
        self.store = store
        from test_rulings import resolved
        store.state.update(project="o/r", owner=dict(machine="m"), epoch=1, tasks={"790": dict(stage="owner-decision", approvedPlan="p")})
        resolved(temp.name, store, 802, 131, "Requirement #131: 404 and 500 text", "Criterion 2 of #131.")
        store.state["actions"]["act802"]["settledAt"] = 1000
        store.state["actions"]["rev"] = dict(issue=131, stage="requirement-review", status="settled", evidence=context,
                                             assessment=review(dict(comment="7894115514", quote="use Site404", incorporated=[])))
        store.state["stages"] = {"131/requirement-review": ["rev"]}

    def test_a_ruling_unamended_past_its_bound_starts_the_correction_through_an_open_task_of_its_requirement(self):
        seen = []
        drive.drive(self.cfg, self.store, BINDING, lambda: True, None, memory={}, review=lambda c, s, b, issue, e, cap: seen.append(issue),
                    clock=lambda: 1000 + 899)
        self.assertEqual(seen, [], "not before the bound")
        done = drive.drive(self.cfg, self.store, BINDING, lambda: True, None, memory={},
                           review=lambda c, s, b, issue, e, cap: seen.append(issue), clock=lambda: 1000 + 900)
        self.assertEqual((seen, done), ([769], [131]), "an unstarted Task carries it, not the one in owner-decision")
        # once the review finds the criterion amended there is nothing to start
        self.store.state["actions"]["rev"]["assessment"] = self.review(
            dict(comment="7894115514", quote="use Site404", incorporated=[dict(criterion=2, quote="x")]))
        seen.clear()
        drive.drive(self.cfg, self.store, BINDING, lambda: True, None, memory={}, review=lambda *a: seen.append(a), clock=lambda: 5000)
        self.assertEqual(seen, [])
