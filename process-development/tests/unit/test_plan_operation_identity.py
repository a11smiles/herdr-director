"""The same repeated-delivery-gate stop is the same Task, the same published head and the same gates named: never the reviewer's wording."""
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path

from kit.runtime.authority import canonical
from kit.runtime.plans import save_bytes
from kit.runtime.scheduled_review import ScheduledReview
from kit.runtime.stop_rulings import RESUME_TURNS
from test_plan_operation_bounds import review_again
from test_plan_operation_return import HEAD, ISSUE, PR, WHY, stop, world
from test_stop_rulings import ruled

OTHER = "b" * 40


def reworded(cfg, store, findings, *, head=None):
    """A fresh review run of the Task, as the next scheduled review makes it, whose findings are these words."""
    review_again(cfg, store)
    _, state = store.read()
    state["actions"]["rev-2"]["assessment"] = save_bytes(Path(cfg["witness"]).with_suffix(".review-evidence"), canonical(dict(
        pr=PR, criteria=[dict(number=1, result="passed", evidence="x")], findings=findings)))
    if head:
        state["actions"]["rev-2"]["head"] = head
    store.append(store.read()[0], state)


def stop_again(cfg, store, head):
    job = ScheduledReview(cfg, store, lambda: True)
    job.pool.shutdown()
    _, state = store.read()
    with redirect_stderr(StringIO()):
        assert job.stop_spent(state, ISSUE, dict(pr=PR, head=head), state["actions"]["rev-2"], 3, WHY)
    return store.read()[1]["tasks"][str(ISSUE)]


class IdentityTests(unittest.TestCase):
    def test_a_second_stop_on_the_same_head_naming_the_same_gates_in_other_words_is_the_same_stop(self):
        cfg, store = world(self)
        _, state = store.read()
        state["tasks"][str(ISSUE)]["planOperation"] = dict(head=HEAD)  # the plan was already returned for this head
        store.append(store.read()[0], state)
        stop(cfg, store)
        ruled(cfg, store, RESUME_TURNS, closure="Correct the operation within the code.")
        reworded(cfg, store, ["G12 — the coverage threshold of the filtered test command is not met (43.75% of 100%); O2 cannot exit 0."])
        task = stop_again(cfg, store, "a" * 40)
        self.assertEqual((task["ownerDecision"]["defect"], ruled(cfg, store, RESUME_TURNS)), (True, []))

    def test_the_same_gates_on_another_published_head_are_a_new_stop(self):
        cfg, store = world(self)
        stop(cfg, store)
        ruled(cfg, store, RESUME_TURNS, closure="Correct the operation within the code.")
        reworded(cfg, store, ["G12 / required plan operation O2: the filtered test command exited 1 on this head."], head=OTHER)
        task = stop_again(cfg, store, OTHER)
        self.assertFalse(task["ownerDecision"].get("defect"))
        self.assertEqual(len(ruled(cfg, store, RESUME_TURNS)), 1)


if __name__ == "__main__":
    unittest.main()
