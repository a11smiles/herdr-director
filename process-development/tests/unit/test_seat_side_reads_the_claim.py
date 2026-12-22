"""A Task that gave its seat up for files, whose recorded blocker was narrowed before claims were trimmed, is queued and
its dispatch admitted: the seat side and the dispatch side read the blocker's claim through one rule."""
import tempfile
import unittest

from kit.runtime.admission import check_files
from test_process_step_takes_no_seat import FILES, queue, task, world


def narrowed_blocker():
    """Task 2 (at plan, no turn) was narrowed to other.py but still records a claim on src/app.py."""
    return dict(stage="plan", slotEpoch=3, active=None, resources=dict(files=["other.py"], sql=False, heavy=False),
                launchAdmission=dict(policy="launch-rules", hotFiles=[], writeFiles=["other.py", *FILES]))


def dispatch_admits(state, issue, names):
    with tempfile.TemporaryDirectory() as root:
        return check_files(dict(root=root, project={}), state, issue, names)


class SeatSideReadsTheClaim(unittest.TestCase):
    def waiting(self):
        return task("development", slotWait=500, slotYielded=500, resources=dict(files=FILES, sql=False, heavy=False),
                    seatYields=[dict(kind="files", blockers=[2], mark="m", reason="r")])

    def test_a_waiter_whose_recorded_blocker_no_longer_claims_its_files_is_queued_and_admitted(self):
        state = world(**{"1": self.waiting(), "2": narrowed_blocker()})
        self.assertEqual((queue(state), dispatch_admits(state, 1, FILES)), ([1], (FILES, [])))

    def test_a_waiter_whose_recorded_blocker_still_claims_its_files_stays_out_of_the_queue(self):
        blocker = narrowed_blocker()
        blocker["resources"]["files"] = ["other.py", *FILES]
        state = world(**{"1": self.waiting(), "2": blocker})
        # it holds its files only while a turn writes them: its development turn is out
        state.setdefault("actions", {})["w2"] = dict(id="w2", issue=2, stage="development", status="sent")
        self.assertEqual(queue(state), [])
