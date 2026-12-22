"""A delivery review that is Not Ready for a required plan operation no change in scope can make pass is run again until the
process stops for a Governor ruling. The Governor can then return the plan to its architect, once for a head; the second
identical stop for the same finding takes the process-defect path instead of sending the developer again."""
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from kit.runtime.authority import canonical
from kit.runtime.dispatch import new_state
from kit.runtime.plans import save_bytes
from kit.runtime.scheduled_review import ScheduledReview
from kit.runtime.stop_rulings import HOLD, PRODUCT, RESUME_TURNS
from test_effects import MemoryStore
from test_stop_rulings import harness, ruled

RETURN = "return-plan-operation"
HEAD, ISSUE, PR = "a" * 40, 7, 50
PLAN = "p" * 64
FINDING = ("G12 / required plan operation O2: the filtered test command exited 1. All 14 assertions passed, but function "
           "coverage was 43.75% against 100%. Verify the required invocation exits 0 at the submitted head.")
WHY = "the gates its Not Ready named were measured again and hold"


def world(test, *, findings=(FINDING,), reviews=1):
    """Task #7, complete and published at HEAD, whose delivery review said Not Ready with every criterion passed."""
    cfg, store = harness(test, new_state("r"))
    state = store.state
    state.update(epoch=1, owner=dict(machine="m"), issueTeams={str(ISSUE): "lead"})
    review = dict(id="rev-1", issue=ISSUE, stage="delivery-review", status="settled", disposition="revision-required", head=HEAD,
                  ordinal=1, epoch=1)
    review["assessment"] = save_bytes(Path(cfg["witness"]).with_suffix(".review-evidence"), canonical(dict(
        pr=PR, criteria=[dict(number=1, result="passed", evidence="test output")], findings=list(findings))))
    state["actions"].update({"rev-1": review, "dev-1": dict(id="dev-1", issue=ISSUE, stage="development", status="settled",
                             disposition="approved", head=HEAD, inputHead=HEAD),
                             "lead": dict(id="lead", issue=ISSUE, stage="issue-team", epoch=1, status="acknowledged")})
    state["stages"].update({f"{ISSUE}/delivery-review": ["rev-1"], f"{ISSUE}/development": ["dev-1"]})
    state["tasks"] = {str(ISSUE): dict(stage="complete", active=None, artifact="dev-1", rechecks={}, approvedPlan=PLAN, candidatePlan=PLAN,
                                       criteria=["The page lists every sponsor."], started=dict(plan=PLAN, head=HEAD),
                                       publication=dict(pr=PR, head=HEAD), completionCheck=dict(next="complete", pr=PR, head=HEAD),
                                       ownerReopened=[], resolved=[])}
    store.append(0, state)
    return cfg, store


def stop(cfg, store, *, review="rev-1"):
    """The process stops the Task for the Governor as it does when the review was run to its limit."""
    job = ScheduledReview(cfg, store, lambda: True)
    job.pool.shutdown()
    _, state = store.read()
    from contextlib import redirect_stderr
    from io import StringIO
    with redirect_stderr(StringIO()):
        wrote = job.stop_spent(state, ISSUE, dict(pr=PR, head=HEAD), state["actions"][review], 3, WHY)
    assert wrote
    return store.read()[1]["tasks"][str(ISSUE)]


class OptionTests(unittest.TestCase):
    def test_the_repeated_delivery_gate_stop_offers_the_return_of_the_plan_and_no_other_stop_does(self):
        cfg, store = world(self)
        stop(cfg, store)
        seen = ruled(cfg, store, RESUME_TURNS)
        self.assertEqual(seen[0]["options"], [RESUME_TURNS, RETURN, PRODUCT, HOLD])
        self.assertIn(RETURN, seen[0]["question"])
        with self.subTest("a stop of another kind is not offered it"):
            from test_stop_rulings import stopped_task
            cfg, other = harness(self, stopped_task())
            self.assertNotIn(RETURN, ruled(cfg, other, RESUME_TURNS)[0]["options"])


if __name__ == "__main__":
    unittest.main()
