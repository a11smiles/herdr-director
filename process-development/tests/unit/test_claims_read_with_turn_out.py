"""The seat side (the queue, the resting check) reads a Task's file claim exactly as the dispatch side does: a claimant
narrowed off a file stops holding it while any turn but one that writes its branch is out, so the waiter is queued and
admitted together; and a writing turn recorded under a string issue number still keeps the claim."""
import tempfile
import unittest

from kit.runtime import director
from kit.runtime.admission import FilesHeld, check_files

NOW = 1797944000
STAGES = ("plan", "refinement", "qa", "governor", "security", "delivery-review")


def world(stage, row_stage, issue=12):
    """Task 12 was narrowed off d.ts (scope a.ts) and still records the claim; `stage` turn of it is out. Task 11 gave its seat up waiting for d.ts."""
    row = dict(stage=row_stage, active="T", slotWait=None, iterationStart="2026-12-01",
               resources=dict(files=["a.ts"], sql=False, heavy=False),
               scopeNarrowings=[dict(removed=["d.ts"])],
               launchAdmission=dict(policy="launch-rules", hotFiles=[], writeFiles=["a.ts", "d.ts"]))
    waiter = dict(stage="development", active=None, slotWait=5, slotYielded=5, iterationStart="2026-12-01",
                  seatYields=[dict(kind="files", blockers=[12], at=5, mark="m")],
                  launchAdmission=dict(policy="launch-rules", hotFiles=[], writeFiles=["d.ts"]))
    return dict(project="o/r", epoch=1, landedTasks={}, issueTeams={}, tasks={"11": waiter, "12": row},
                actions={"T": dict(id="T", issue=issue, stage=stage, status="acknowledged", epoch=1)},
                fileWaits={"11": dict(since=1, files=["d.ts"], lead="gone", role="developer")})


def outcome(state):
    """(the waiter is in the queue, the dispatch admits it)."""
    with tempfile.TemporaryDirectory() as root:
        try:
            check_files(dict(root=root, project={}), state, 11, ["d.ts"])
            admitted = True
        except FilesHeld:
            admitted = False
    return 11 in director.slot_queue(state, NOW), admitted


class SeatReadsTheClaimAsDispatchDoes(unittest.TestCase):
    def test_a_turn_that_cannot_write_the_branch_frees_the_waiter_for_queue_and_dispatch_alike(self):
        for stage in STAGES:
            with self.subTest(stage=stage):
                self.assertEqual(outcome(world(stage, "plan")), (True, True))

    def test_a_development_turn_out_holds_the_waiter_in_both(self):
        self.assertEqual(outcome(world("development", "development")), (False, False))

    def test_a_writing_turn_under_a_string_issue_number_holds_the_waiter_in_both(self):
        self.assertEqual(outcome(world("development", "development", issue="12")), (False, False))
