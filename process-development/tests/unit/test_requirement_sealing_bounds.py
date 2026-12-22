"""Sealing a Task's body is read from the tracker only when a turn is about to be sent and never again for a sealed Task; a Task that is gone or
transferred is sealed at once; one that cannot be read is never taken out (it stays held and is read again later); a seal ends with its verdict; a Task closed as
not planned is dropped unfiled; each filer counts its own failures; the turn is carried by a Task that is not sealed."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import contextlib
import io
import json
import unittest
from unittest.mock import patch

from kit.runtime import analyst, requirement_correction as rc
from kit.runtime import tracker
import test_requirement_correction as base
from test_requirement_sealed import LEDGER, SEALED, WRITABLE, SealedCase
from test_requirement_routing import SeededCase


def answered(status):
    """The exception tracker.query raises when `gh` answers with this HTTP status, as its stdout carries it."""
    done = type("Done", (), dict(returncode=1, stdout=json.dumps(dict(message="x", status=str(status))), stderr=""))
    with patch("kit.runtime.tracker.subprocess.run", return_value=done):
        try:
            tracker.query(["api", "repos/o/r/issues/1"])
        except Exception as error:  # noqa: BLE001
            return error
    return None


class Counting(SealedCase):
    def setUp(self):
        super().setUp()
        self.reads = []
        self.broken = {}
        self.mismatch = set()

    def read(self, args):
        issue = args[1].rsplit("/", 1)[-1]
        if issue.isdigit():
            self.reads.append(int(issue))
            if int(issue) in self.broken:
                raise self.broken[int(issue)]
        row = super().read(args)
        if issue.isdigit() and int(issue) in self.mismatch:
            row["number"] = 9999
        return row

    def reviewed(self, name):
        """A second review of the Requirement, as the process records one."""
        state = self.store.state
        state["actions"][name] = dict(state["actions"][base.REVIEW], id=name, ordinal=2)
        state["stages"]["32/requirement-review"] = [base.REVIEW, name]
        return name


class ReadTests(Counting):
    def test_a_sealed_task_is_never_read_again_and_an_all_sealed_review_reads_nothing_on_later_passes(self):
        self.bodies[601] = base.TASK + LEDGER
        for _ in range(3):
            self.assertIsNone(self.step(self.verdict(SEALED)))
            if _ == 0:
                first = len(self.reads)
        self.assertEqual((self.sent, self.findings()), ([], 1))
        self.assertEqual(len(self.reads), first, "passes after the first read nothing")

    def test_a_pass_that_sends_no_turn_reads_no_task_for_sealing(self):
        seeded = SeededCase()
        self.store.state["requirementCorrections"] = {"32": dict(status="failed", anchor=158, turns=5, turnsFor="x", at=self.now,
                                                                 dispatches=[self.now - 600 * n for n in range(1, 6)])}
        key = rc.items_key([dict(WRITABLE)])
        row = self.store.state["requirementCorrections"]["32"]
        row.update(turnsFor=key, dispatchActions=[f"t{n}" for n in range(5)], turnKeys={f"t{n}": key for n in range(5)})
        self.assertEqual(self.step(self.verdict(WRITABLE)), rc.OWNER)
        self.assertEqual([n for n in self.reads if n in (158, 601)], [])
        del seeded


class GoneTests(Counting):
    def test_a_task_that_is_gone_on_the_tracker_is_sealed_at_once_and_the_rest_is_sent_in_the_same_pass(self):
        self.broken[601] = answered(404)
        self.assertEqual(self.step(self.verdict(SEALED, WRITABLE)), rc.CORRECTING)
        self.assertEqual((self.sent_tasks(), self.findings()), ([[158]], 1))

    def test_a_task_transferred_away_is_sealed_at_once(self):
        self.mismatch.add(601)
        self.assertEqual(self.step(self.verdict(SEALED, WRITABLE)), rc.CORRECTING)
        self.assertEqual((self.sent_tasks(), self.findings()), ([[158]], 1))

    def test_a_task_that_cannot_be_read_is_never_taken_out_it_stays_held_and_the_rest_is_sent(self):
        self.broken[601] = rc.Refused("timeout")
        self.assertEqual(self.step(self.verdict(SEALED, WRITABLE)), rc.CORRECTING)
        self.assertEqual(self.sent_tasks(), [[158]])
        self.assertEqual(self.findings(), 0, "nothing is filed for a Task that could not be read")
        self.assertNotIn((601, SEALED["reason"]), rc.fault_pairs(self.store.state, 32), "and it is not unheld")


class StaleSealTests(Counting):
    def test_a_task_sealed_while_closed_is_the_analysts_and_held_again_once_it_is_reopened_for_the_next_review(self):
        self.closed.add(601)
        tasks = {"601": 1, "158": 1}
        self.assertIsNone(self.step(self.verdict(SEALED)))
        pairs = rc.fault_pairs(self.store.state, 32)
        self.assertTrue(rc.blocking(self.verdict(SEALED), 601, tasks, pairs)["ready"], "sealed: holds nothing")
        self.closed.discard(601)
        again = self.reviewed("d" * 64)
        self.assertEqual(self.step(dict(self.verdict(SEALED), receipt=again)), rc.CORRECTING)
        self.assertEqual(self.sent_tasks(), [[601]])
        pairs = rc.fault_pairs(self.store.state, 32)
        self.assertFalse(rc.blocking(self.verdict(SEALED), 601, tasks, pairs)["ready"], "reopened: held like any Task with an open gap")


class DroppedTests(Counting):
    def test_a_task_closed_as_not_planned_is_dropped_without_a_filing_and_holds_nothing(self):
        self.closed.add(601)
        original = self.read
        def read(args):
            row = original(args)
            if row["number"] == 601:
                row["state_reason"] = "not_planned"
            return row
        self.read = read
        self.assertEqual(self.step(self.verdict(SEALED, WRITABLE)), rc.CORRECTING)
        self.assertEqual((self.sent_tasks(), self.findings()), ([[158]], 0))
        self.assertIn((601, SEALED["reason"]), rc.fault_pairs(self.store.state, 32))


class FilerTests(SealedCase):
    def test_each_filer_counts_its_own_streak_so_another_filers_success_never_hides_a_fault(self):
        text = [dict(WRITABLE, origin=WRITABLE["reason"])]
        err = io.StringIO()
        with patch("kit.runtime.correction_release.file_texts", side_effect=OSError("disk full")), contextlib.redirect_stderr(err):
            for _ in range(3):
                analyst._file_texts(self.cfg, self.store, self.binding, lambda: True, 32, text)
                analyst._file_edges(self.cfg, self.store, self.binding, lambda: True, 32, [])
        self.assertEqual(err.getvalue().count("Requirement correction fault"), 1)

    def test_the_journal_is_written_only_when_the_count_or_the_announcement_changes(self):
        text = [dict(WRITABLE, origin=WRITABLE["reason"])]
        with patch("kit.runtime.correction_release.file_texts", side_effect=OSError("disk full")), contextlib.redirect_stderr(io.StringIO()):
            for _ in range(3):
                analyst._file_texts(self.cfg, self.store, self.binding, lambda: True, 32, text)
            tip = self.store.read()[0]
            for _ in range(4):
                analyst._file_texts(self.cfg, self.store, self.binding, lambda: True, 32, text)
        self.assertEqual(self.store.read()[0], tip)


class AnchorTests(Counting):
    def test_the_turn_is_never_carried_by_a_sealed_task_and_that_task_is_not_withdrawn(self):
        self.bodies[601] = base.TASK + LEDGER
        self.store.state["tasks"].update({"601": dict(stage="plan"), "158": dict(stage="plan")})
        self.assertEqual(self.step(self.verdict(SEALED, WRITABLE)), rc.CORRECTING)
        self.assertEqual(self.sent[0]["packet"]["correction"], 158)
        self.assertIn("601", self.store.state["tasks"], "its registration was not taken back")


if __name__ == "__main__":
    unittest.main()
