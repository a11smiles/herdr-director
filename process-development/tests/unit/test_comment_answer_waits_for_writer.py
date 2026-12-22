"""A Task that answers review comments on its own published pull request waits for another Task that is WRITING a file of its
scope, exactly like any other developer dispatch; while it writes its answer the other Task is refused. Never two writers."""
import unittest

from kit.runtime import admission
from test_files_held_only_while_written import Base, MINE, task, turn


class CommentAnswerAndWriter(Base):
    def comments_on(self, number, pr=900):
        self.state["tasks"][str(number)].update(stage="development", gateCorrection=dict(digest="d"))
        self.state.setdefault("reviewThreads", {})[str(pr)] = dict(head="h" * 40, issue=number, threads=[dict(id="T1")])

    def test_the_comment_answer_waits_while_another_task_writes_the_shared_file_and_goes_when_it_stops(self):
        self.tasks(**{"361": task("qa", pr=900), "484": task("development")})
        self.state["actions"] = {"t2": turn(484)}
        self.comments_on(361)
        with self.assertRaises(admission.FilesHeld) as held:
            admission.claim_conflict(self.state, 361)
        self.assertIn("task #484", str(held.exception))
        with self.assertRaises(admission.FilesHeld):
            admission.check_files(self.binding, self.state, 361, MINE)
        self.state["actions"]["t2"]["status"] = "settled"
        admission.claim_conflict(self.state, 361)
        admission.check_files(self.binding, self.state, 361, MINE)

    def test_the_task_asks_in_both_orders_and_only_one_writes(self):
        for first in (361, 484):
            with self.subTest(first=first):
                self.setUp()
                self.tasks(**{"361": task("qa", pr=900), "484": task("development")})
                self.comments_on(361)
                self.state["actions"] = {"t1": turn(first)}
                second = 484 if first == 361 else 361
                with self.assertRaises(admission.FilesHeld):
                    admission.claim_conflict(self.state, second)

    def test_the_comment_answer_is_admitted_when_no_other_task_writes_its_files(self):
        self.tasks(**{"361": task("qa", pr=900), "484": task("qa", pr=901)})
        self.comments_on(361)
        admission.claim_conflict(self.state, 361)
        admission.check_files(self.binding, self.state, 361, MINE)


if __name__ == "__main__":
    unittest.main()
