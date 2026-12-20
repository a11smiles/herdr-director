"""A Governor ruling that a later hold for process repair names as one that did not move the work was lost to the
process: it is credited, and a review loop parked for its owner on the Governor's spent turns goes back to the Governor."""
import unittest
import unittest.mock

from kit.runtime import dispatch, owner_stop

HOLD = "hold-for-process-repair"
SPENT = "the Governor's own turns for this Task are used up"


def state():
    rulings = [dict(stage="stop", case="stop/task/aaaaaaaa11112222/0", choice="resume-with-turns", at=1),
               dict(stage="stop", case="stop/task/bbbbbbbb11112222/1", choice=HOLD, at=2,
                    reason="the prior ruling (stop/task/aaaaaaaa.../0) did not move it"),
               dict(stage="stop", case="stop/task/cccccccc11112222/2", choice="resume-with-turns", at=3),
               dict(stage="conformance", case="convergence/conformance/r1/0", reason=SPENT, receipt="r1")]
    actions, keys = {}, []
    for ordinal in range(1, 7):
        key = f"g{ordinal}"
        actions[key] = dict(id=key, issue=123, stage="governor", status="settled", disposition="approved", ordinal=ordinal,
                            terminal="t", epoch=1, cause=f"c{ordinal}")
        keys.append(key)
    actions["r1"] = dict(id="r1", issue=123, stage="conformance", status="settled", disposition="revision-required",
                         ordinal=2, terminal="t", epoch=1, cause="x", finding="f", inputHead="h")
    own = dict(stage="development", resume="conformance", receipt="p1", reason="stopped, and " + SPENT, ask=True,
               governorSpent=True, at=5, stopped="stopped")
    task = dict(stage="owner-decision", active=None, governorRulings=rulings, ownerDecision=own, criteria=["AC1"],
                spentStage=dict(stage="development", back="conformance", receipt="r1", unchanged=True),
                historyBaseline=dict(remaining={}))
    task.pop("historyBaseline")
    return dict(project="r", epoch=1, actions=actions, tasks={"123": task}, landedTasks={}, reviewAssignments={},
                stages={"123/governor": keys, "123/conformance": ["r1"]})


class UnmovedRulingTests(unittest.TestCase):
    def test_only_a_stop_ruling_a_later_hold_names_is_credited(self):
        rulings = state()["tasks"]["123"]["governorRulings"]
        self.assertEqual([row["case"] for row in dispatch.unmoved_rulings(rulings)], ["stop/task/aaaaaaaa11112222/0"])

    def test_a_park_on_spent_governor_turns_with_a_credit_goes_back_to_the_governor_once(self):
        record = state()
        task = record["tasks"]["123"]
        self.assertTrue(owner_stop.governor_credited(record, 123, task))
        owner_stop.restore_governor(record, 123, task, 9)
        self.assertEqual(task["ownerDecision"]["governor"], "r1")
        self.assertFalse(task["ownerDecision"]["ask"])
        self.assertTrue(task["governorRulings"][-1]["credited"])
        fresh = state()
        fresh["tasks"]["123"]["ownerDecision"]["governorSpent"] = False
        self.assertFalse(owner_stop.governor_credited(fresh, 123, fresh["tasks"]["123"]))


if __name__ == "__main__":
    unittest.main()
