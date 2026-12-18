"""A head the process moved is measured again from a new registration, and a refused verification never loops unowned."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from kit.runtime import issue_team, migration_completion, owner_park, worker_receipts as wr
from kit.runtime.dispatch import Refused
from test_migration_advance import HEAD, MigrationAdvanceTests

NEXT = "c" * 40


class ReregistrationTests(unittest.TestCase):
    def setUp(self):
        fixture = MigrationAdvanceTests("setUp")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        for name in ("store", "digest", "advance", "entry", "real_complete"):
            setattr(self, name, getattr(fixture, name))

    def test_a_published_correction_drops_what_was_measured_on_the_old_head(self):
        state = self.store.state
        state["actions"]["fix"] = dict(id="fix", issue=7, epoch=1, head=NEXT, inputHead=HEAD, repairPr=8)
        self.entry().update(completionCheck=dict(next="resolve-existing-pr-gates"), completionSource=self.digest, completionCheckedAt=5,
                            delivery=dict(mergeable="CONFLICTING"), planGate=dict(approved=False), securityReview=dict(head=HEAD))
        wr.record_repair_publication(self.store, dict(owner=state["owner"]), dict(epoch=1, head=NEXT), "fix", "published")
        entry = self.entry()
        self.assertEqual((entry["head"], entry["evidence"], entry["securityReview"]), (NEXT, self.digest, dict(head=HEAD)))
        self.assertFalse(set(migration_completion.MEASURED) & set(entry))

    def test_an_archive_of_an_earlier_head_is_dropped_once_and_the_new_head_is_left_to_be_measured(self):
        never = Mock(side_effect=AssertionError("an old measurement is never verified against a new head"))
        self.entry().update(head=NEXT, completionCheck=dict(next="resolve-existing-pr-gates", failed=["mergeable"]), completionCheckedAt=0)
        said = self.advance(never)
        self.assertIn("Existing Task #7 was measured on aaaaaaaaaaaa and its PR is at cccccccccccc", said)
        self.assertEqual(self.entry(), dict(pr=8, head=NEXT, evidence=self.digest))
        self.assertEqual(self.advance(never), "")
        # an archive that belongs to another Task is still refused, and counted
        self.entry().update(head=HEAD, verifyCompletion=True)
        self.entry().update(pr=80)
        self.assertIn("Existing Task #7 verification pending: Refused: migration archive differs from registered task", self.advance(never))

    def test_a_repeated_refusal_is_said_once_then_handed_to_the_lead_and_cleared_by_a_measurement(self):
        refuse = Mock(side_effect=Refused("project Complete writer needs readback (exit 2)"))
        said = [self.advance(refuse) for _ in range(5)]
        reason = "Refused: project Complete writer needs readback (exit 2)"
        self.assertEqual(said, [f"Existing Task #7 verification pending: {reason}\n", "",
                                f"Existing Task #7 verification refused 3 times ({reason}): it is now its lead's step\n", "", ""])
        self.assertEqual(self.entry()["verificationRefusal"], dict(reason=reason, count=3, head=HEAD))
        state = self.store.state
        state.update(epoch=1, issueTeams={"7": "lead"})
        self.entry().update(next="resume-existing-pr")
        state["actions"].update(lead=dict(id="lead", issue=7, stage="issue-team", status="acknowledged", epoch=1, terminal="t1"),
                                qa=dict(id="qa", issue=7, stage="qa", status="settled", disposition="approved", epoch=1, existingPr=8, inputHead=HEAD))
        channel = SimpleNamespace(cfg=dict(machine="m", targets=dict(qa=dict(role="qa"))), enabled=lambda: True)
        owed = issue_team.owed_step(channel, state, state["actions"]["lead"])
        self.assertTrue(owed.startswith("resolve-existing-pr-verification: The process could not verify PR #8 for completion 3 times: " + reason), owed)
        # a different reason starts its own count, and a completed measurement clears the record
        self.assertIn("verification pending: Refused: another", self.advance(Mock(side_effect=Refused("another"))))
        self.assertEqual(self.entry()["verificationRefusal"]["count"], 1)
        self.advance(self.real_complete())
        self.assertNotIn("verificationRefusal", self.entry())

    def test_a_referred_correction_of_the_current_head_parks_the_pr_whatever_stage_it_needs_next(self):
        state = dict(epoch=1, actions=dict(dev=dict(id="dev", issue=7, stage="development", status="settled", epoch=1,
                                                    disposition="referred-to-owner", repairPr=8, inputHead=HEAD, ciRejection="c")),
                     stages={"7/development": ["dev"]}, migrationInventory={"7": dict(next="resume-existing-pr", pr=8, head=HEAD)})
        entry = state["migrationInventory"]["7"]
        self.assertEqual(owner_park.needed_stage(state, 7, entry), "qa")
        # a referred hosted check parks only once the failure was measured as the pull request's own
        self.assertIsNone(owner_park.closed_stage(state, 7, entry))
        entry["ciFailure"] = dict(head=HEAD, outside=False)
        self.assertEqual(owner_park.closed_stage(state, 7, entry), "development")
        self.assertIsNone(owner_park.closed_stage(state, 7, dict(entry, head=NEXT)))


if __name__ == "__main__":
    unittest.main()
