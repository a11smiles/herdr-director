"""Task #759 (project glory): a conformance rejection about SEVEN tracker issue texts, answered unchanged on the head.

The rejection is right about the texts and wrong about nothing in code. Development could change no issue, the review
refused the head as already judged, and the kit had no way to send the business analyst to a started Task's finding. The
same shape is built here from the live record (process-development/tests: the #759 fixture of test_answered_correction)."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import copy
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import answered_correction, scope_amendment, text_correction, workflow
from kit.runtime.dispatch import Refused
from kit.runtime.stop_rulings import reopen as reopen_hold
from kit.runtime.task_recovery import assignment
from test_answered_correction import HEAD, live

SEVEN = [204, 205, 228, 229, 276, 282, 283]
CRITERION = ("Given the screen Tasks #204 (F06-R03-T02), #205 (F06-R03-T03), #282 (F14-R01-T03), #283 (F14-R01-T04), #276 "
             "(F13-R01-T02), #228 (F08-R03-T03), #229 (F08-R03-T04), when their issues are read beside `backlog/`, then the "
             "Acceptance criteria section of each of those seven issues contains a criterion that the screen shows the #342 "
             "EmptyState when that list is empty.")
RULING = ("The Acceptance criteria section of each of the seven GitHub issues must contain, directly after criterion 1, the "
          "line already in its backlog file. The architect dispatches the business analyst to make these seven edits through "
          "the registered issue writer.")
FINDING = "The tracker issue texts of #204, #205, #228, #229, #276, #282 and #283 do not contain the EmptyState criterion."


def body(n, extra=""):
    return f"### Context\n\nTask {n}\n\n### Acceptance criteria\n\n- [ ] 1. The screen lists its rows.{extra}\n"


def world(stage="conformance", started=()):
    state = live(stage)
    task = state["tasks"]["759"]
    task.update(criteria=[CRITERION], governorRulings=[dict(stage="conformance", receipt="conf1", statement=RULING)])
    for n in started:
        state["tasks"][str(n)] = dict(stage="development", artifact="x", active=None)
    issues = {n: dict(number=n, state="open", title=f"T{n}", body=body(n), type=dict(name="Task")) for n in SEVEN}
    return state, issues


class Store:
    def __init__(self, state):
        self.state = state

    def read(self):
        return 0, self.state

    def append(self, tip, new):
        self.state = new


class Tracker:
    def __init__(self, issues):
        self.issues, self.written = issues, []

    def read(self, argv):
        number = int(argv[-1].rsplit("/", 1)[1]) if not argv[-1].endswith("/parent") else int(argv[-1].split("/")[-2])
        if argv[-1].endswith("/parent"):
            return dict(number=40, type=dict(name="Requirement"))
        return dict(self.issues[number])

    def edit(self, binding, number, text, head, fence):
        fence()
        self.issues[number]["body"] = text
        self.written.append(number)


def run(store, tracker, review, **options):
    cfg = dict(machine="m", worktree="w")
    with patch.object(text_correction, "texts", return_value=(FINDING, RULING)):
        found = text_correction.pending(cfg, store.state, "759", store.state["tasks"]["759"])
        return text_correction.advance(cfg, store, dict(slug="r"), lambda: True, "759", found, read=tracker.read, review=review,
                                       edit=tracker.edit, head=lambda binding: "b" * 40, out=SimpleNamespace(write=lambda t: 0, flush=lambda: 0),
                                       **options)


class TextFindingTests(unittest.TestCase):
    def test_the_issues_a_finding_names_are_the_ones_the_task_names_and_a_reference_is_not_one(self):
        state, _ = world()
        task = state["tasks"]["759"]
        self.assertEqual(text_correction.named(task, 759, FINDING, RULING), SEVEN)
        with patch.object(text_correction, "texts", return_value=(FINDING, RULING)):
            found = text_correction.pending({}, state, "759", task)
        self.assertEqual((found["issues"], found["stop"]["receipt"]), (SEVEN, "conf1"))
        with self.subTest("a finding about code names no text"), patch.object(text_correction, "texts", return_value=("the loop leaks", "")):
            self.assertIsNone(text_correction.pending({}, state, "759", task))
        with self.subTest("a correction nobody answered is not owed"), patch.object(text_correction, "texts", return_value=(FINDING, RULING)):
            state["tasks"]["759"]["correctionReceipts"] = {}
            self.assertIsNone(text_correction.pending({}, state, "759", state["tasks"]["759"]))


class TextCorrectionTests(unittest.TestCase):
    def test_the_analyst_is_sent_for_exactly_the_named_issues_and_what_it_writes_is_read_back_and_recorded(self):
        state, issues = world()
        store, tracker = Store(state), Tracker(issues)
        sent = []
        def review(packet):
            sent.append(packet)
            return dict(next="await-task-text-review", receipt="turn1")
        self.assertEqual(run(store, tracker, review), "turn")
        self.assertEqual([row["number"] for row in sent[0]["issues"]], SEVEN)
        self.assertEqual((sent[0]["task"], sent[0]["ruling"][:20]), (759, RULING[:20]))
        self.assertEqual(store.state["tasks"]["759"]["textCorrection"]["status"], "turn")
        bodies = [dict(issue=n, body=body(n).replace("rows.", "rows.\n- [ ] 2. When the list is empty, the screen shows the #342 EmptyState.")) for n in SEVEN]
        done = lambda packet: dict(next="reviewed", receipt="turn1", bodies=bodies)
        self.assertEqual(run(store, tracker, done), "settled")
        task = store.state["tasks"]["759"]
        self.assertEqual(sorted(tracker.written), SEVEN)
        self.assertEqual((task["textCorrection"]["status"], len(task["textDigest"])), ("settled", 64))
        self.assertEqual(task["reviewPermit"], dict(receipt="conf1", candidate=HEAD))
        with self.subTest("an issue a team started is the owner's: a Question is filed, nothing of it is edited"):
            state, issues = world(started=[276])
            store, tracker, filed = Store(state), Tracker(issues), []
            def ask(cfg, st, binding, enabled, issue, receipt, packet, question):
                filed.append((issue, packet["requirement"]["number"], question["title"]))
                st.state["productQuestions"] = {"q1": dict(issue=issue, source=receipt, status="pending")}
                return "q1"
            run(store, tracker, review, raise_question=ask)
            self.assertEqual(filed, [(759, 40, "Reword the written criteria of started #276?")])
            self.assertNotIn(276, [row["number"] for row in sent[-1]["issues"]])

    def test_a_turn_that_fails_twice_is_spent_and_the_governor_has_it(self):
        state, issues = world()
        store, tracker = Store(state), Tracker(issues)
        failed = lambda packet: dict(next="resolve-task-text-review", receipt="t")
        self.assertEqual(run(store, tracker, failed), "turn")
        self.assertEqual(run(store, tracker, failed), "spent")
        self.assertEqual(store.state["tasks"]["759"]["textCorrection"]["status"], "spent")

    def test_a_correction_that_names_other_text_or_drops_a_criterion_is_refused(self):
        _, issues = world()
        packet = dict(text=204, digest="d", revision="r", issues=[dict(number=204, title="t", body=body(204)),
                                                                   dict(number=205, title="t", body=body(205))])
        assigned = dict(issue=204, contextDigest="d", inputHead="r")
        good = dict(text=204, bodies=[dict(issue=204, body=body(204, "\n- [ ] 2. A new criterion."))])
        text_correction.verify_text(packet, assigned, good, "approved")
        for bad, why in ((dict(text=204, bodies=[dict(issue=300, body=body(300))]), "another issue"),
                         (dict(text=204, bodies=[dict(issue=204, body=body(204).replace("lists its rows", "lists nothing"))]), "changed criterion"),
                         (dict(text=204, bodies=[dict(issue=204, body=body(204))]), "unchanged")):
            with self.subTest(why), self.assertRaises(Refused):
                text_correction.verify_text(packet, assigned, bad, "approved")


class TextCorrectionLiveTests(unittest.TestCase):
    """What the first live run showed: a third turn past the bound, and a refusal of a settlement that had nothing to change."""
    def test_an_end_recorded_meanwhile_is_never_taken_back_by_a_pass_that_began_before_it(self):
        state, issues = world()
        store, tracker = Store(state), Tracker(issues)
        def review(packet):
            state["tasks"]["759"]["textCorrection"] = dict(receipt="conf1", status="settled", textDigest="a" * 64)
            return dict(next="await-task-text-review", receipt="late")
        self.assertEqual(run(store, tracker, review), "turn")
        self.assertEqual(state["tasks"]["759"]["textCorrection"]["status"], "settled")

    def test_the_third_turn_is_never_sent_and_the_correction_ends_with_one_fault_line(self):
        state, issues = world()
        state["actions"]["t2"] = dict(id="t2", status="settled", disposition="revision-required", contextDigest="x")
        state["tasks"]["759"]["textCorrection"] = dict(receipt="conf1", status="turn", turns=2, failed=0, action="t2")
        sent, lines = [], []
        out = SimpleNamespace(write=lambda t: lines.append(t), flush=lambda: 0)
        with patch.object(text_correction, "texts", return_value=(FINDING, RULING)):
            found = text_correction.pending({}, state, "759", state["tasks"]["759"])
            outcome = text_correction.advance(dict(machine="m"), Store(state), dict(slug="r"), lambda: True, "759", found, read=Tracker(issues).read,
                                              review=lambda p: sent.append(p), head=lambda b: "b" * 40, out=out)
        self.assertEqual((outcome, sent, state["tasks"]["759"]["textCorrection"]["status"]), ("spent", [], "spent"))
        self.assertEqual(len([t for t in lines if "Process fault" in t]), 1)

    def test_texts_that_read_as_the_recorded_correction_wrote_them_settle_without_a_turn(self):
        state, issues = world()
        store, tracker, sent = Store(state), Tracker(issues), []
        state["tasks"]["759"]["textDigest"] = text_correction.digest({n: issues[n]["body"] for n in SEVEN})
        self.assertEqual(run(store, tracker, lambda p: sent.append(p)), "settled")
        self.assertEqual((sent, state["tasks"]["759"]["textCorrection"]["status"]), ([], "settled"))

    def test_texts_that_already_read_as_ruled_are_settled_as_current_and_nothing_is_written(self):
        state, issues = world()
        store, tracker = Store(state), Tracker(issues)
        done = lambda packet: dict(next="reviewed", receipt="t", bodies=[], current=True)
        self.assertEqual(run(store, tracker, done), "settled")
        self.assertEqual((tracker.written, len(state["tasks"]["759"]["textDigest"])), ([], 64))
        packet = dict(text=204, digest="d", revision="r", issues=[dict(number=204, title="t", body=body(204))])
        assigned = dict(issue=204, contextDigest="d", inputHead="r")
        text_correction.verify_text(packet, assigned, dict(text=204, bodies=[], current=True), "approved")
        with self.assertRaisesRegex(Refused, "settle approved"):
            text_correction.verify_text(packet, assigned, dict(text=204, bodies=[]), "revision-required")


class TextDigestTests(unittest.TestCase):
    def test_the_same_head_and_plan_are_judged_again_only_when_the_texts_they_judged_changed(self):
        state, _ = world()
        task = state["tasks"]["759"]
        state["actions"]["conf1"].update(plan=task["approvedPlan"], inputHead=HEAD)
        task["reviewStop"]["stage"] = "conformance"
        self.assertTrue(workflow.held_receipt(state, 759, "conformance", task), "no text change: the head stays judged")
        task["textDigest"] = "d" * 64
        self.assertIsNone(workflow.held_receipt(state, 759, "conformance", task), "texts changed: the head is judged again")
        state["actions"]["conf1"]["texts"] = "d" * 64
        self.assertTrue(workflow.held_receipt(state, 759, "conformance", task), "judged with these texts: held again")


class GovernorBoundTests(unittest.TestCase):
    def test_an_answered_rejection_that_names_no_text_goes_to_the_governor_in_the_same_pass(self):
        state, _ = world()
        task = state["tasks"]["759"]
        self.assertEqual(assignment(state, "759", task)["next"], "await-governor-receipt")
        store = SimpleNamespace(read=lambda: (0, state), append=lambda tip, new: None)
        write = lambda st, snap, enabled, key, t, change: not change(state, state["tasks"][key])
        with patch.object(text_correction, "texts", return_value=("the loop leaks", "")):
            changed = text_correction.sweep({}, store, state, lambda: True, write=write, out=lambda t: 0)
        self.assertTrue(changed)
        task = state["tasks"]["759"]
        self.assertEqual((task["stage"], task["spentStage"]["receipt"], task["spentStage"]["unchanged"]),
                         ("owner-decision", "conf1", True))
        with self.subTest("a Task whose dispute the Governor already holds is not handed over twice"):
            state, _ = world()
            state["tasks"]["759"]["disputeCase"] = dict(state="pending", receipt="conf1")
            self.assertFalse(text_correction.escalate({}, store, state, lambda: True, "759", state["tasks"]["759"], write=write))

    def test_the_guidance_names_who_holds_the_step_and_never_a_dispatch_nothing_can_perform(self):
        state, _ = world()
        task = state["tasks"]["759"]
        stop = task["reviewStop"]
        self.assertIn("hands this loop to the Governor in this pass", answered_correction.held_step(state, task, stop, None))
        task["textCorrection"] = dict(receipt="conf1", status="turn")
        self.assertIn("business analyst correct", answered_correction.held_step(state, task, stop, None))
        task["textCorrection"] = dict(receipt="conf1", status="settled")
        self.assertIsNone(answered_correction.held_step(state, task, stop, None))


class ParkedTaskTests(unittest.TestCase):
    def test_the_759_park_is_lifted_after_its_texts_are_corrected_and_not_before(self):
        state, issues = world("owner-decision")
        task = state["tasks"]["759"]
        store = SimpleNamespace(read=lambda: (0, state), append=lambda tip, new: None)
        self.assertFalse(reopen_hold(store, 1, "759", 400, False), "no text correction yet: the park stays")
        task["textCorrection"] = dict(receipt="conf1", status="settled", textDigest="e" * 64)
        task["textDigest"] = "e" * 64
        self.assertTrue(reopen_hold(store, 1, "759", 400, False))
        task = state["tasks"]["759"]
        self.assertEqual((task["stage"], "ownerDecision" in task), ("conformance", False))
        self.assertEqual(assignment(state, "759", task)["next"], "dispatch")

    def test_the_sweep_runs_with_every_release_repair(self):
        state, _ = world()
        calls = []
        names = ("lift_no_file_stops", "withdraw_void", "settle_gates", "reroute_referred")
        store = SimpleNamespace(read=lambda: (0, state))
        with patch("kit.runtime.operational.park_stopped", return_value=False), \
                patch.multiple(scope_amendment, **{name: (lambda *a, **k: False) for name in names}), \
                patch.object(text_correction, "sweep", side_effect=lambda *a, **k: calls.append(1) or True):
            self.assertTrue(scope_amendment.release_repairs({}, store, state, lambda: True))
        self.assertEqual(calls, [1])


if __name__ == "__main__":
    unittest.main()
