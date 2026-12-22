"""A Task sent back to plan whose scope is narrowed stops claiming the files that left its scope at once, whatever its
stage; a widened scope claims nothing until the check at development admits it."""
import unittest

from kit.runtime import admission, scope_amendment


def world(stage="plan", files=("f.yml", "g.ts")):
    """Task 12 holds f.yml and g.ts; Task 11 waits (in line, earlier) for f.yml."""
    grant = lambda *names: dict(policy="launch-rules", hotFiles=[], writeFiles=list(names))
    decision = dict(approved="old", criteria=["c"], source="lead", reason="r", resources=dict(files=list(files), sql=False, heavy=False))
    return dict(project="o/r", epoch=1, landedTasks={}, actions={}, issueTeams={},
                fileWaits={"11": dict(since=1, files=["f.yml"], lead="gone", role="developer")},
                tasks={"11": dict(stage="development", active=None, slotWait=5, iterationStart="2026-12-01",
                                  launchAdmission=grant("h.ts")),
                       "12": dict(stage=stage, active=None, slotWait=None, iterationStart="2026-12-01", criteria=["c"],
                                  scopeDecision="dec", scopeDecisions=dict(dec=decision), resources=decision["resources"],
                                  launchAdmission=grant(*files))})


def narrowed(state, paths):
    scope_amendment.narrow_successor(state, 12, paths, 9)
    return state


def free(state):
    return admission.files_free(state, 11, ["f.yml"], 100)


def claimed(state, number):
    return admission.claimed_files(state["tasks"][str(number)])


class NarrowedClaims(unittest.TestCase):
    def test_a_narrowed_plan_stage_task_stops_claiming_the_removed_file_and_keeps_the_rest(self):
        state = world()
        self.assertEqual(claimed(state, 12), ["f.yml", "g.ts"])   # at plan it writes nothing now: the claim is recorded, it holds no one
        narrowed(state, ["g.ts"])
        self.assertEqual((free(state), claimed(state, 12)), (True, ["g.ts"]))

    def test_a_narrowing_that_leaves_the_file_in_scope_keeps_its_claim(self):
        state = narrowed(world(files=("f.yml", "g.ts", "k.ts")), ["f.yml", "g.ts"])
        self.assertEqual((free(state), claimed(state, 12)), (True, ["f.yml", "g.ts"]))

    def test_a_widened_scope_claims_nothing_until_development_asks(self):
        state = world(files=("g.ts",))
        scope_amendment.widen_successor(state, 12, ["f.yml"], "needs it", "lead", 10)
        self.assertEqual((claimed(state, 12), free(state)), (["g.ts"], True))
