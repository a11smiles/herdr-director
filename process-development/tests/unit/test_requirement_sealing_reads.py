"""Only a definite answer seals a Task. A read that fails for any other reason (timeout, 5xx, rate limit, a 404 with no proof the repository can be
read) never seals and never unholds: the Task stays held, is left out of the turns, is read again after a back-off, and the fault is said once. A seal
belongs to the verdict it was made for, and a newly chosen anchor is checked before it carries a turn."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import json
import unittest
from unittest.mock import patch

from kit.runtime import requirement_correction as rc, tracker
import test_requirement_correction as base
from test_requirement_sealed import LEDGER, SEALED, WRITABLE
from test_requirement_sealing_bounds import Counting


def answered(status):
    """The exception tracker.query raises when `gh` answers with this HTTP status, as its stdout carries it."""
    done = type("Done", (), dict(returncode=1, stdout=json.dumps(dict(message="x", status=str(status))), stderr=""))
    with patch("kit.runtime.tracker.subprocess.run", return_value=done):
        try:
            tracker.query(["api", "repos/o/r/issues/1"])
        except Exception as error:  # noqa: BLE001
            return error
    return None


class ReadCase(Counting):
    def setUp(self):
        super().setUp()
        self.repo = None
        self.tasks = {"601": 1, "158": 1}

    def read(self, args):
        if args[1] == "repos/o/r":
            self.reads.append("repo")
            if self.repo:
                raise self.repo
            return dict(full_name="o/r")
        return super().read(args)

    def held(self, issue):
        return not rc.blocking(self.verdict(SEALED, WRITABLE), issue, self.tasks, rc.fault_pairs(self.store.state, 32))["ready"]


class RateLimitTests(ReadCase):
    def test_a_rate_limit_for_five_passes_holds_both_tasks_files_nothing_backs_the_reads_off_and_says_the_fault_once_then_the_turn_is_sent(self):
        self.broken.update({601: rc.Refused("rate limit"), 158: rc.Refused("rate limit")})
        for _ in range(5):
            self.assertEqual(self.step(self.verdict(SEALED, WRITABLE)), rc.CORRECTING)
            self.assertTrue(self.held(601) and self.held(158), "held on every pass")
            self.now += 700
        self.assertEqual((self.sent, self.findings()), ([], 0))
        self.assertLess(self.reads.count(158), 5, "the reads are backed off, not made on every pass")
        said = self.out.getvalue()
        self.assertEqual((said.count("cannot read Task #601"), said.count("cannot read Task #158")), (1, 1))
        self.broken.clear()
        self.now += 4000
        self.assertEqual(self.step(self.verdict(SEALED, WRITABLE)), rc.CORRECTING)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent_tasks(), [[158, 601]])

    def test_one_task_that_cannot_be_read_stays_held_while_the_other_is_sent_in_the_same_pass(self):
        self.broken[601] = rc.Refused("503")
        self.assertEqual(self.step(self.verdict(SEALED, WRITABLE)), rc.CORRECTING)
        self.assertEqual(self.sent_tasks(), [[158]])
        self.assertTrue(self.held(601))


class NotFoundTests(ReadCase):
    def test_a_404_with_the_repository_unreadable_is_not_sealed_and_stays_held(self):
        self.broken.update({601: answered(404), 158: answered(404)})
        self.repo = rc.Refused("no access")
        self.assertEqual(self.step(self.verdict(SEALED, WRITABLE)), rc.CORRECTING)
        self.assertEqual((self.sent, self.findings()), ([], 0))
        self.assertTrue(self.held(601) and self.held(158))

    def test_a_404_with_the_repository_readable_is_sealed_and_filed_once(self):
        self.broken[601] = answered(404)
        self.assertEqual(self.step(self.verdict(SEALED, WRITABLE)), rc.CORRECTING)
        self.assertEqual((self.sent_tasks(), self.findings()), ([[158]], 1))
        self.assertFalse(self.held(601))

    def test_a_deleted_issue_is_gone_whatever_else_cannot_be_read(self):
        self.broken.update({601: answered(410), 158: rc.Refused("timeout")})
        self.repo = rc.Refused("no access")
        self.step(self.verdict(SEALED, WRITABLE))
        self.assertEqual(self.findings(), 1)
        self.assertFalse(self.held(601))


class VerdictTests(ReadCase):
    def test_a_seal_made_for_an_earlier_verdict_holds_nothing_back_the_moment_a_newer_verdict_stands(self):
        self.bodies[601] = base.TASK + LEDGER
        self.step(self.verdict(SEALED))
        self.assertFalse(self.held(601), "sealed for the standing verdict")
        self.reviewed("d" * 64)
        self.assertTrue(self.held(601), "held again at once, before the correction reads it")


class AnchorTests(ReadCase):
    def test_a_newly_chosen_anchor_is_read_in_the_pass_before_it_carries_the_turn(self):
        self.bodies[601] = base.TASK + LEDGER
        self.store.state["tasks"]["158"] = dict(stage="plan")
        item = dict(issue=32, reason="Criterion 3 of the Requirement states no observable result.")
        self.assertEqual(self.step(self.verdict(SEALED, item)), rc.CORRECTING)
        self.assertEqual(len(self.sent), 1)
        self.assertIn(158, self.reads)


class StatusTests(unittest.TestCase):
    def test_a_404_and_a_410_are_told_apart_and_both_are_gone(self):
        self.assertIsInstance(answered(404), tracker.Gone)
        self.assertNotIsInstance(answered(404), tracker.Deleted if hasattr(tracker, "Deleted") else ())
        self.assertIsInstance(answered(410), tracker.Gone)
        self.assertEqual(type(answered(410)).__name__, "Deleted")


if __name__ == "__main__":
    unittest.main()
