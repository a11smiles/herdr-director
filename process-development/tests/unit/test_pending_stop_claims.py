"""A claimant parked only for the Governor's ruling, which returns it to the stage it was at, has not let go of its files:
the seat order and the dispatch ask one predicate, so no lead is seated for a dispatch that would be refused."""
import tempfile
import unittest

from kit.runtime import admission, seat_yield
from kit.runtime.admission import FilesHeld


def world(stop):
    """Task 12 (A) develops f.yml and stands earlier in the line; Task 11 (B) gave its seat up to wait for f.yml. A is
    at owner-decision with `stop` as its ownerDecision, returning to development."""
    grant = lambda *names: dict(policy="launch-rules", hotFiles=[], writeFiles=list(names))
    return dict(project="o/r", epoch=1, landedTasks={}, actions={}, issueTeams={}, migrationInventory={},
                fileWaits={"11": dict(since=1, files=["f.yml"], lead="gone", role="developer")},
                tasks={"11": dict(stage="plan", active=None, slotWait=50, slotYielded=50, iterationStart="2026-12-01",
                                  publication=dict(pr=1), launchAdmission=grant("f.yml"),
                                  seatYields=[dict(kind="files", at=50, mark="m", blockers=[12])]),
                       "12": dict(stage="owner-decision", active=None, iterationStart="2026-12-01", publication=dict(pr=2),
                                  launchAdmission=grant("f.yml"), ownerDecision=stop)})


PENDING = dict(stage="development", resume="development", governor="stop", ask=False, reason="stopped")


def refusal(state, root):
    try:
        admission.check_files(dict(root=root, project={}), state, 11, ["f.yml"])
    except FilesHeld as held:
        return str(held)
    return None


def asked(state):
    """(files free for B, B rests instead of being seated, the dispatch refusal)"""
    with tempfile.TemporaryDirectory() as root:
        state["tasks"]["11"]["seatYields"][0]["mark"] = seat_yield.mark(state, 11)
        return (admission.files_free(state, 11, ["f.yml"], 100), seat_yield.resting(state, 11, 100), refusal(state, root))


class PendingStopClaims(unittest.TestCase):
    def test_a_claimant_parked_for_a_ruling_that_returns_it_to_development_keeps_its_files(self):
        self.assertEqual(asked(world(dict(PENDING))), (False, True, "write scope overlaps task #12"))

    def test_a_defect_hold_or_an_owner_question_has_released_the_files_and_one_lead_is_seated(self):
        for stop in (dict(PENDING, defect=True), dict(PENDING, governor=None, ask=True, productQuestion="q", waitsOn="q")):
            with self.subTest(stop=stop):
                self.assertEqual(asked(world(stop)), (True, False, None))
