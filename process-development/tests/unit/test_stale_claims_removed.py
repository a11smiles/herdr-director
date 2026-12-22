"""A claim on a file that the row itself records as having left the Task's scope holds nothing, even when the scope
gained entries that were never claimed, or a plan or refinement turn is out; a turn that can write the branch (a
developer or a repair) keeps it. A claim outside the scope with no such record is kept."""
import tempfile
import unittest

from kit.runtime import admission
from kit.runtime.admission import FilesHeld, check_files, held_by

SCOPE = ["s1.ts", "s2.ts", "s3.ts", "s4.ts", "s5.ts"]
CLAIMED = ["s1.ts", "s2.ts", "s3.ts", "x1.ts", "x2.ts"]


def world(turn=None, removed=("x1.ts", "x2.ts"), claimed=tuple(CLAIMED)):
    """Task 12 (at plan): five scope entries of which s4 and s5 were never claimed, five claims of which x1 and x2 left
    the scope by a recorded narrowing. Tasks 11 and 13 wait behind it."""
    row = dict(stage="plan", active=None, slotWait=None, iterationStart="2026-12-01",
               resources=dict(files=list(SCOPE), sql=False, heavy=False),
               scopeNarrowings=[dict(at=1, decision="d2", removed=list(removed), replaces="d1")] if removed else [],
               launchAdmission=dict(policy="launch-rules", hotFiles=[], writeFiles=list(claimed)))
    waiting = lambda: dict(stage="development", active=None, slotWait=5, iterationStart="2026-12-01",
                           launchAdmission=dict(policy="launch-rules", hotFiles=[], writeFiles=["z.ts"]))
    state = dict(project="o/r", epoch=1, landedTasks={}, actions={}, issueTeams={}, tasks={"11": waiting(), "12": row, "13": waiting()},
                 fileWaits={"11": dict(since=1, files=["x1.ts"], lead="gone", role="developer"),
                            "13": dict(since=2, files=["s1.ts"], lead="gone", role="developer")})
    if turn:
        row["active"] = "act1"
        state["actions"]["act1"] = dict(id="act1", issue=12, status="acknowledged", **turn)
    return state


def check(state, number=11, names=("x1.ts",)):
    with tempfile.TemporaryDirectory() as root:
        return check_files(dict(root=root, project={}), state, number, list(names))


class StaleClaimsRemoved(unittest.TestCase):
    def test_the_real_shape_frees_the_waiter_and_keeps_what_stayed_in_scope(self):
        state = world()
        # Task 12 is at plan and writes nothing: it holds no file (admission.writes_now); what it still claims is what stayed in scope
        self.assertEqual((held_by(state, 11, ["x1.ts"]), held_by(state, 11, ["x2.ts"]), held_by(state, 13, ["s1.ts"])), (None, None, None))
        self.assertEqual(check(state), (["x1.ts"], []))

    def test_a_plan_or_refinement_turn_out_does_not_keep_a_removed_claim(self):
        for stage in ("plan", "refinement", "plan-review", "qa"):
            state = world(turn=dict(stage=stage))
            with self.subTest(stage=stage):
                self.assertEqual((held_by(state, 11, ["x1.ts"]), check(state)), (None, (["x1.ts"], [])))

    def test_a_development_or_repair_turn_out_keeps_the_claim(self):
        for turn in (dict(stage="development"), dict(stage="recover-development"), dict(stage="delivery-review", repairPr=7, repairFiles=["x1.ts"])):
            state = world(turn=turn)
            with self.subTest(turn=turn):
                self.assertEqual(held_by(state, 11, ["x1.ts"]), 12)
                with self.assertRaises(FilesHeld):
                    check(state)

    def test_a_claim_outside_the_scope_with_no_removal_record_is_kept(self):
        state = world(removed=(), turn=dict(stage="development"))
        self.assertEqual(held_by(state, 11, ["x1.ts"]), 12)

    def test_a_scope_decision_that_listed_the_file_is_a_record_of_its_removal(self):
        state = world(removed=())
        state["tasks"]["12"]["scopeDecisions"] = {"d1": dict(resources=dict(files=SCOPE + ["x1.ts", "x2.ts"]))}
        self.assertEqual(held_by(state, 11, ["x1.ts"]), None)

    def test_the_trim_at_narrowing_follows_the_same_rule(self):
        proven, symlink = world()["tasks"]["12"], world(removed=())["tasks"]["12"]
        admission.trim_claims(proven)
        admission.trim_claims(symlink)
        self.assertEqual((proven["launchAdmission"]["writeFiles"], symlink["launchAdmission"]["writeFiles"]),
                         (["s1.ts", "s2.ts", "s3.ts"], CLAIMED))
