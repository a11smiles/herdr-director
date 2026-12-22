"""A gap the written record decides is resolved by an agent, never asked of the owner; only an undecided product choice is a Question."""
import io
import unittest

from kit.runtime import requirement_correction as rc
from kit.runtime.requirement_review import record_resolution


def gaps(kind, affected, reason="They disagree."):
    return [dict(issue=i, criterion=1, reason=reason, conflict=kind, affected=affected) for i in affected]


class ResolutionTests(unittest.TestCase):
    ctx = dict(requirement=dict(number=2), tasks=[dict(number=7, state="open"), dict(number=8, state="open")], questions=[])

    def test_a_task_against_its_requirement_is_decided_by_the_requirement(self):
        found = gaps("contradiction", [2, 7])
        record_resolution(found, 2, self.ctx)
        self.assertEqual({g["resolution"] for g in found}, {"task-text"})

    def test_two_requirement_criteria_or_one_against_an_answer_are_decided_by_the_recorded_owner_answer_only_when_there_is_one(self):
        undecided = gaps("contradiction", [2])
        record_resolution(undecided, 2, self.ctx)
        self.assertNotIn("resolution", undecided[0])
        answered = gaps("contradiction", [2])
        record_resolution(answered, 2, dict(self.ctx, questions=[dict(number=5, ownerComments=[dict(id=11, created="t")])]))
        self.assertEqual(answered[0]["resolution"], "owner-answer")

    def test_dependency_and_duplicate_conflicts_are_never_marked_and_stay_the_architects(self):
        found = gaps("duplicate-owner", [7, 8]) + gaps("dependency-conflict", [7, 8])
        record_resolution(found, 2, self.ctx)
        self.assertTrue(all("resolution" not in g for g in found))

    def test_a_decided_contradiction_is_no_question_and_becomes_the_analysts_item_and_an_undecided_one_stays_a_question(self):
        decided = gaps("contradiction", [2, 7], "Task text says A, criterion 1 says B.")
        record_resolution(decided, 2, self.ctx)
        undecided = gaps("contradiction", [8], "Product choice nobody decided.")
        verdict = dict(ready=False, next="correct-requirement", gaps=[*decided, *undecided])
        self.assertEqual([g["reason"] for g in rc.conflicts(verdict)], ["Product choice nobody decided."])
        items, _ = rc.correction_items({}, self.ctx, dict(verdict, findings=[]))
        self.assertEqual([i["issue"] for i in items], [7])
        self.assertIn("The Requirement's written criteria win", items[0]["reason"])
        answered = dict(self.ctx, questions=[dict(number=5, ownerComments=[dict(id=11, created="t")])])
        byanswer = gaps("contradiction", [2], "Criterion 1 contradicts criterion 3.")
        record_resolution(byanswer, 2, answered)
        items, _ = rc.correction_items({}, answered, dict(ready=False, gaps=byanswer, findings=[]))
        self.assertEqual(items[0]["issue"], 2)
        self.assertIn("owner comment 11", items[0]["reason"])

    def test_the_hold_names_who_moves_next_and_counts_the_gaps_resolved_from_the_record(self):
        decided = gaps("contradiction", [2, 7])
        record_resolution(decided, 2, self.ctx)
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


if __name__ == "__main__":
    unittest.main()
