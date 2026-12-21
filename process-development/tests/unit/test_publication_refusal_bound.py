"""A refusal that changes its words each pass is still the one that has stood: its bound is reached."""
import unittest

from kit.runtime.task_publication import refusal_since


class RefusalSince(unittest.TestCase):
    def test_the_same_kind_of_refusal_at_the_same_stage_keeps_its_start_whatever_its_words(self):
        first=dict(stage="verify-task-completion",error="Refused",detail="d1")
        self.assertEqual(refusal_since(None,first,clock=lambda:100),100)
        recorded=dict(first,since=100)
        again=dict(stage="verify-task-completion",error="Refused",detail="d2 (journal took commit 41 during each of six reads)")
        self.assertEqual(refusal_since(recorded,again,clock=lambda:900),100)

    def test_another_kind_of_refusal_or_stage_starts_again(self):
        recorded=dict(stage="verify-task-completion",error="Refused",detail="d",since=100)
        self.assertEqual(refusal_since(recorded,dict(stage="verify-task-completion",error="OSError",detail="d"),clock=lambda:900),900)
        self.assertEqual(refusal_since(recorded,dict(stage="publish-task-pr",error="Refused",detail="d"),clock=lambda:900),900)


if __name__=="__main__":
    unittest.main()
