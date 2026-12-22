"""A Task at plan with no developer out holds its files against no Task that stands earlier in the line for files. It asks
for them again when its plan is approved, and then waits its turn: two developers never write one file at once."""
import tempfile
import unittest

from kit.runtime import admission
from kit.runtime.admission import FilesHeld


def world(a_stage="plan", a_pr=True, b_dev=False, a_dev=False, b_stage="development"):
    """Task 12 (A) holds f.yml with a published pull request; Task 11 (B), also published, stands earlier in the line for
    files by the kit's order (its stage is nearer to merging) and waits for f.yml."""
    grant = lambda *names: dict(policy="launch-rules", hotFiles=[], writeFiles=list(names))
    actions = {}
    if b_dev:
        actions["b"] = dict(id="b", issue=11, stage="development", status="acknowledged", epoch=1)
    if a_dev:
        actions["a"] = dict(id="a", issue=12, stage="development", status="acknowledged", epoch=1)
    return dict(project="o/r", epoch=1, landedTasks={}, actions=actions, issueTeams={}, migrationInventory={},
                fileWaits={"11": dict(since=1, files=["f.yml"], lead="gone", role="developer")},
                tasks={"11": dict(stage=b_stage, active="b" if b_dev else None, slotWait=None if b_dev else 5, iterationStart="2026-12-01",
                                  publication=dict(pr=1), launchAdmission=grant("f.yml")),
                       "12": dict(stage=a_stage, active="a" if a_dev else None, iterationStart="2026-12-01",
                                  publication=dict(pr=2) if a_pr else {}, launchAdmission=grant("f.yml"))})


def admitted(state, issue, root):
    """Whether the dispatch of this Task for f.yml is admitted now, and the refusal it gets otherwise."""
    try:
        admission.check_files(dict(root=root, project={}), state, issue, ["f.yml"])
    except FilesHeld as held:
        return str(held)
    return None


def free(state):
    return admission.files_free(state, 11, ["f.yml"], 100)


class PlanStageClaims(unittest.TestCase):
    def test_a_plan_stage_task_with_no_developer_out_does_not_hold_files_against_an_earlier_task(self):
        with tempfile.TemporaryDirectory() as root:
            state = world()
            self.assertEqual((free(state), admitted(state, 11, root)), (True, None))

    def test_its_approved_plan_asks_again_and_waits_for_the_developer_that_took_the_files(self):
        with tempfile.TemporaryDirectory() as root:
            state = world(b_dev=True)
            self.assertEqual(admitted(state, 11, root), None)
            state["tasks"]["12"]["stage"] = "development"
            self.assertEqual(admitted(state, 12, root), "write scope overlaps task #11")

    def test_a_plan_stage_task_with_a_developer_out_or_later_in_the_line_keeps_its_claim(self):
        with tempfile.TemporaryDirectory() as root:
            out = world(a_dev=True)
            self.assertEqual((free(out), admitted(out, 11, root)), (False, "write scope overlaps task #12"))
            earlier = world(b_stage="plan")
            earlier["tasks"]["12"]["stage"] = "development"
            self.assertEqual(admitted(earlier, 11, root), "write scope overlaps task #12")
