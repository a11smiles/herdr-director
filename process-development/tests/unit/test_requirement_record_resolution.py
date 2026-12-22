"""A gap the written record decides is resolved by an agent, never asked of the owner; only an undecided product choice is a Question."""
import io
import unittest

from kit.runtime import requirement_correction as rc
from kit.runtime.requirement_review import answered_criteria, record_resolution


def gaps(kind, affected, reason="They disagree."):
    return [dict(issue=i, criterion=1, reason=reason, conflict=kind, affected=affected) for i in affected]


class ResolutionTests(unittest.TestCase):
    ctx = dict(requirement=dict(number=2), tasks=[dict(number=7, state="open"), dict(number=8, state="open")], questions=[])

    def test_a_task_against_its_requirement_is_decided_by_the_requirement(self):
        found = gaps("contradiction", [2, 7])
        record_resolution(found, 2, [])
        self.assertEqual({g["resolution"] for g in found}, {"task-text"})

    def test_a_contradiction_is_decided_by_an_owner_answer_only_when_an_answered_question_ties_to_a_criterion_it_cites(self):
        ctx = dict(self.ctx, questions=[dict(number=5, resolved=True, ownerComments=[dict(id=11, body="Use A.")]),
                                        dict(number=6, resolved=True, ownerComments=[dict(id=12, body="Unrelated.")])])
        rows = [dict(issue=5, criteria=[3], answer=dict(comment=11, quote="Use A.")),
                dict(issue=6, criteria=[9], answer=dict(comment=12, quote="Unrelated."))]
        answers = answered_criteria(ctx, rows)
        tied = [dict(issue=2, criterion=3, reason="C3 vs C4", conflict="contradiction", affected=[2]),
                dict(issue=2, criterion=4, reason="C3 vs C4", conflict="contradiction", affected=[2])]
        record_resolution(tied, 2, answers)
        self.assertEqual([(g["resolution"], g["answerComment"]) for g in tied], [("owner-answer", 11)] * 2)
        unrelated = [dict(issue=2, criterion=1, reason="C1 vs C2", conflict="contradiction", affected=[2]),
                     dict(issue=2, criterion=2, reason="C1 vs C2", conflict="contradiction", affected=[2])]
        record_resolution(unrelated, 2, answers)
        self.assertTrue(all("resolution" not in g for g in unrelated), "an unrelated answered Question decides nothing")

    def test_a_process_note_an_open_question_or_an_uncited_comment_is_no_recorded_answer(self):
        note = "<!-- process-requirement-note --> noted"
        rows = [dict(issue=5, criteria=[3], answer=dict(comment=11, quote="noted")),
                dict(issue=6, criteria=[3], answer=dict(comment=12, quote="Yes.")),
                dict(issue=7, criteria=[3], answer=dict(comment=99, quote="Yes."))]
        ctx = dict(self.ctx, questions=[dict(number=5, resolved=True, ownerComments=[dict(id=11, body=note)]),
                                        dict(number=6, resolved=False, ownerComments=[dict(id=12, body="Yes.")]),
                                        dict(number=7, resolved=True, ownerComments=[dict(id=12, body="Yes.")])])
        self.assertEqual(answered_criteria(ctx, rows), [])

    def test_dependency_and_duplicate_conflicts_are_never_marked_and_stay_the_architects(self):
        found = gaps("duplicate-owner", [7, 8]) + gaps("dependency-conflict", [7, 8])
        record_resolution(found, 2, [])
        self.assertTrue(all("resolution" not in g for g in found))

    def test_a_decided_contradiction_is_no_question_and_becomes_the_analysts_item_and_an_undecided_one_stays_a_question(self):
        decided = gaps("contradiction", [2, 7], "Task text says A, criterion 1 says B.")
        record_resolution(decided, 2, [])
        undecided = gaps("contradiction", [8], "Product choice nobody decided.")
        verdict = dict(ready=False, next="correct-requirement", gaps=[*decided, *undecided])
        self.assertEqual([g["reason"] for g in rc.conflicts(verdict)], ["Product choice nobody decided."])
        items, _ = rc.correction_items({}, self.ctx, dict(verdict, findings=[]))
        self.assertEqual([i["issue"] for i in items], [7])
        self.assertIn("The Requirement's written criteria win", items[0]["reason"])
        byanswer = gaps("contradiction", [2], "Criterion 1 contradicts criterion 3.")
        record_resolution(byanswer, 2, [dict(question=5, criteria={1}, comment=11)])
        items, _ = rc.correction_items({}, self.ctx, dict(ready=False, gaps=byanswer, findings=[]))
        self.assertEqual(items[0]["issue"], 2)
        self.assertIn("owner comment 11", items[0]["reason"])

    def test_the_hold_names_who_moves_next_and_counts_the_gaps_resolved_from_the_record(self):
        decided = gaps("contradiction", [2, 7])
        record_resolution(decided, 2, [])
        verdict = dict(receipt="r", gaps=[*decided, *gaps("duplicate-owner", [7, 8])])
        out = io.StringIO()
        rc.OWNED.clear()
        rc.say_owner(2, 7, verdict, verdict, rc.CORRECTING, out=out)
        said = out.getvalue()
        self.assertIn("Requirement #2: 2 gap(s) resolved from the record, 0 Question(s) for the owner", said)
        self.assertIn("business analyst", said)
        self.assertIn("architect", said)
        rc.say_owner(2, 7, verdict, verdict, rc.CORRECTING, out=out)
        self.assertEqual(out.getvalue(), said)


class ArchitectRouteTests(unittest.TestCase):
    def test_a_task_text_contradiction_whose_tasks_have_all_started_goes_to_the_architect_in_the_first_pass_and_the_hold_stays(self):
        from kit.runtime.correction_release import holds_nothing
        found = gaps("contradiction", [2, 7], "Task 7 says A, criterion 1 says B.")
        record_resolution(found, 2, [])
        verdict = dict(requirement=2, receipt="r", gaps=found)
        started = {"tasks": {"7": dict(stage="development", approvedPlan="p")}}
        routed = rc.architect_gaps(started, verdict)
        self.assertEqual(len(routed), 2)
        self.assertIn("started Task(s) #7", routed[0]["reason"])
        self.assertIn("Requirement's written criteria win", routed[0]["reason"])
        self.assertEqual(holds_nothing(started, 2, verdict), set(), "contradictions hold their Task until the text is corrected")
        # a Task the analyst may still write is the analyst's, not the architect's
        self.assertEqual(rc.architect_gaps({}, verdict), [])
        dep = gaps("dependency-conflict", [7, 8])
        self.assertEqual(rc.architect_gaps({}, dict(requirement=2, gaps=dep)), dep)
        out = io.StringIO()
        rc.OWNED.clear()
        rc.say_owner(2, 7, verdict, verdict, None, out=out, routed={" ".join(r["origin"].split()) for r in routed})
        self.assertIn("the architect, whose finding has the started Task's own lead correct its text", out.getvalue())

    def test_the_backoff_for_unmet_items_is_ten_twenty_then_forty_minutes_at_most(self):
        self.assertEqual([rc.backoff(n) for n in (3, 4, 5, 9, 500)], [600, 1200, 2400, 2400, 2400])


class QuestionOwnerTests(unittest.TestCase):
    def filed(self, affected, anchor):
        calls = []
        def raise_question(cfg, store, binding, enabled, issue, receipt, packet, question, *, conflict=None):
            calls.append(issue)
            return "id" + str(issue)
        class Store:
            def read(self): return 1, dict(productQuestions={}, questionPublications={})
        gap = dict(issue=affected[0], criterion=1, reason="Undecided product choice.", conflict="contradiction", affected=affected)
        from unittest import mock
        with mock.patch.object(rc, "owned_state", lambda *a: (1, dict(productQuestions={}, questionPublications={}))):
            rc.file_conflicts({}, Store(), {}, lambda: True, 2, anchor, dict(receipt="r", gaps=[gap]), raise_question=raise_question)
        return calls

    def test_the_question_is_filed_under_the_task_the_gap_names_never_the_task_under_review(self):
        self.assertEqual(self.filed([2, 8], anchor=7), [8])
        self.assertEqual(self.filed([2], anchor=7), [2], "a gap among the Requirement's own criteria holds no Task")

    def test_a_task_held_on_a_question_is_one_the_gap_named_and_a_published_unrelated_task_stays_on_the_train(self):
        from kit.runtime import question_hold
        state = dict(tasks={"7": dict(stage="review"), "8": dict(stage="plan")},
                     productQuestions={"k": dict(issue=8, status="filed", number=40)})
        self.assertEqual(question_hold.held_issues(state), {8})
        observed = dict(candidates=[dict(issues=[7], pr=1, head="a"), dict(issues=[8], pr=2, head="b")])
        kept = question_hold.without_held(state, observed)
        self.assertEqual([row["pr"] for row in kept["candidates"]], [1])


if __name__ == "__main__":
    unittest.main()
