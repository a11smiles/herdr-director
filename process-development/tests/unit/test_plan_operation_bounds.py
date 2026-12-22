"""The same delivery-gate stop, for the same head and finding, is not put to the Governor to send the developer a second time."""
import copy
import unittest

from kit.runtime.stop_rulings import RESUME_TURNS
from test_plan_operation_return import FINDING, HEAD, ISSUE, RETURN, stop, world
from test_stop_rulings import ruled


def review_again(cfg, store, name="rev-2"):
    """The developer's turn ended on the unchanged head and the delivery review, run again, says the same."""
    _, state = store.read()
    task = state["tasks"][str(ISSUE)]
    state["actions"][name] = dict(state["actions"]["rev-1"], id=name, ordinal=2)
    state["stages"][f"{ISSUE}/delivery-review"].append(name)
    state["actions"]["lead"].update(status="acknowledged")
    task.update(stage="complete", active=None)
    task.pop("governorBinding", None)
    store.append(store.read()[0], state)


class SameStopTests(unittest.TestCase):
    def test_a_second_identical_stop_after_resume_with_turns_is_a_process_defect_and_sends_no_developer(self):
        cfg, store = world(self)
        _, state = store.read()
        state["tasks"][str(ISSUE)]["planOperation"] = dict(head=HEAD)  # the plan was already returned for this head
        store.append(store.read()[0], state)
        stop(cfg, store)
        ruled(cfg, store, RESUME_TURNS, closure="Correct the operation within the code.")
        self.assertEqual(store.read()[1]["tasks"][str(ISSUE)]["stage"], "development")
        review_again(cfg, store)
        task = stop(cfg, store, review="rev-2")
        own = task["ownerDecision"]
        self.assertEqual((task["stage"], own["defect"], own["governor"]), ("owner-decision", True, "stop"))
        self.assertEqual(ruled(cfg, store, RESUME_TURNS), [], "the Governor is not asked to send the developer again")
        self.assertEqual(store.read()[1]["tasks"][str(ISSUE)]["stage"], "owner-decision")

    def test_a_different_finding_on_the_same_head_is_a_new_stop_for_the_governor(self):
        cfg, store = world(self)
        stop(cfg, store)
        ruled(cfg, store, RESUME_TURNS, closure="Correct the operation within the code.")
        review_again(cfg, store)
        _, state = store.read()
        from pathlib import Path
        from kit.runtime.authority import canonical
        from kit.runtime.plans import save_bytes
        state["actions"]["rev-2"]["assessment"] = save_bytes(Path(cfg["witness"]).with_suffix(".review-evidence"), canonical(dict(
            pr=50, criteria=[dict(number=1, result="passed", evidence="x")], findings=["G3: the card title measures 12px, not 14px."])))
        store.append(store.read()[0], state)
        task = stop(cfg, store, review="rev-2")
        self.assertFalse(task["ownerDecision"].get("defect"))
        self.assertEqual(len(ruled(cfg, store, RESUME_TURNS)), 1)


if __name__ == "__main__":
    unittest.main()
