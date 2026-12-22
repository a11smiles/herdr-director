"""The starts lane's admission against the real signed journal, through the real advance(): its reads (GitHub, git, the project's
launch rules) and the source preparation run before the journal's writer hold is taken; inside the hold are only the claims
verified again on the head as it is and the write."""
import runtime_loaded  # noqa: F401
import io
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

from kit.runtime import journal, task_publication as tp
from kit.runtime.dispatch import Refused

from test_change_queue_live import Fixture


class AdmissionHoldLive(unittest.TestCase):
    def setUp(self):
        self.fixture = Fixture()
        self.addCleanup(self.fixture.cleanup)
        self.serving, self.rival = self.fixture.serving, self.fixture.rival
        tip, state = self.rival.read_fresh()
        state.update(owner=dict(machine="m"), tasks={
            "0": dict(stage="development", recheckClaims=True, approvedPlan="p", launchAdmission=dict(requiresStart=True)),
            "1": dict(stage="development", n=0)})
        self.rival.append(tip, state)
        d = self.fixture.root
        self.cfg = dict(machine="m", witness=str(d/"witness"), worktree=str(d), targets={})
        p = patch.object(tp, "project_binding", return_value=dict(slug="fixture"))
        p.start()
        self.addCleanup(p.stop)
        self.held_during = []

    def rival_writes(self, **fields):
        tip, state = self.rival.read_fresh()
        state["tasks"]["1"].update(fields)
        self.rival.append(tip, state)

    def run_start(self, admission, claims=None, check_start=None):
        job = tp.TaskPublication(self.cfg, self.serving, lambda: True, admission=admission,
                                 check_start=check_start or (lambda issue: self.held_during.append(("check", journal.holding()))),
                                 lane="starts")
        job.claims = claims
        self.addCleanup(job.close)
        with patch.object(journal, "HOLD_WAIT", 6), redirect_stderr(io.StringIO()):
            job.advance()
        return self.rival.read_fresh()[1]["tasks"]["0"]

    def test_the_reads_of_an_admission_are_made_before_the_hold_and_only_the_claims_inside_it(self):
        def admission(state, issue):
            self.held_during.append(("admission", journal.holding()))
            self.rival_writes(n=1)   # the record moves during the read: the claims are verified again, under the hold
            return dict(writeFiles=["a.py"])

        def claims(state, issue):
            self.held_during.append(("claims", journal.holding()))
        task = self.run_start(admission, claims)
        self.assertEqual(self.held_during, [("check", False), ("admission", False), ("claims", True)])
        self.assertEqual(task["launchAdmission"], dict(writeFiles=["a.py"]))
        self.assertFalse(task["recheckClaims"])

    def test_a_record_that_moved_while_the_admission_read_is_still_recorded_when_the_claims_still_hold(self):
        def admission(state, issue):
            self.rival_writes(n=1)   # an unrelated change lands during the long read
            return dict(writeFiles=["a.py"])
        task = self.run_start(admission, lambda state, issue: None)
        self.assertEqual(task["launchAdmission"], dict(writeFiles=["a.py"]))

    def test_a_file_claimed_by_another_task_while_the_admission_read_is_not_recorded_as_free(self):
        def admission(state, issue):
            self.rival_writes(launchAdmission=dict(writeFiles=["a.py"]))
            return dict(writeFiles=["a.py"])

        def claims(state, issue):
            if state["tasks"]["1"].get("launchAdmission", {}).get("writeFiles"):
                raise Refused("write scope overlaps task #1")
        task = self.run_start(admission, claims)
        self.assertTrue(task["recheckClaims"])
        self.assertEqual(task["launchAdmission"], dict(requiresStart=True))
        self.assertEqual(task["publicationError"]["error"], "Refused")

    def test_without_a_claims_check_a_moving_record_is_measured_again_a_bounded_number_of_times(self):
        reads = []

        def admission(state, issue):
            reads.append(1)
            self.rival_writes(n=len(reads))
            return dict(writeFiles=["a.py"])
        task = self.run_start(admission)
        self.assertEqual(len(reads), getattr(tp, "ADMIT_TRIES", 5))
        self.assertTrue(task["recheckClaims"])


if __name__ == "__main__":
    unittest.main()
