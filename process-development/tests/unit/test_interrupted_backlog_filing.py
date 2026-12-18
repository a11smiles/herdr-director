import unittest
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from kit.runtime.dispatch import reserve
from kit.runtime import debt_filing
from kit.runtime.worker_receipts import action_area
from test_effects import MemoryStore


class InterruptedBacklogFilingTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.state = self.store.state
        self.state["owner"] = dict(machine="m", terminal="replacement")
        self.state["incidentalFindings"] = {"finding":dict(issue=413, status="awaiting-architect")}
        self.worker = reserve(self.state, 413, "backlog-filing", "finding", 1)
        self.worker.update(status="launched", terminal="worker")
        self.state["workerLaunchParents"] = {self.worker["id"]:"original"}
        folders = TemporaryDirectory()
        self.addCleanup(folders.cleanup)
        self.cfg = dict(machine="m", project=self.state["project"], worktree="/project", checkoutRoot=folders.name)
        self.out = action_area(self.cfg, self.worker["id"]) / "outbox"
        self.out.mkdir(parents=True)
        self.key = self.out.parent / "grant" / "key"
        self.key.parent.mkdir()
        self.key.write_bytes(b"fixture")

    def observe(self, terminal_state):
        lookup = Mock(return_value=dict(address="worker", state=terminal_state))
        debt_filing.observe_filing_exit(self.cfg, self.store, self.worker, lambda: True, read=lookup)
        lookup.assert_called_once_with(self.worker["id"], "original", "/project")

    def test_finished_unacknowledged_filing_can_resume_under_its_original_turn_budget(self):
        with patch("kit.runtime.worker_receipts.release", side_effect=OSError("temporarily unavailable")):
            with self.assertRaises(OSError):
                self.observe("finished")
        pending = self.store.state["actions"][self.worker["id"]]
        self.assertEqual(pending["status"], "launched")
        self.assertTrue(pending["filingExitConfirmed"])
        lookup = Mock(side_effect=AssertionError("the finished terminal was already confirmed"))
        debt_filing.observe_filing_exit(self.cfg, self.store, pending, lambda: True, read=lookup)
        self.assertFalse(self.key.exists())
        state = self.store.state
        self.assertEqual(state["actions"][self.worker["id"]]["disposition"], "interrupted")
        self.assertEqual(state["incidentalFindings"]["finding"]["status"], "awaiting-architect")
        second = reserve(state, 413, "backlog-filing", "finding", 1)
        self.assertNotEqual(second["id"], self.worker["id"])
        self.assertEqual((second["cause"], second["ordinal"]), ("finding", 2))
        self.assertEqual(reserve(state, 413, "backlog-filing", "finding", 1), second)

    def test_live_filing_worker_retains_its_single_assignment(self):
        self.observe("live")
        self.assertEqual(self.store.state["actions"][self.worker["id"]]["status"], "launched")
        # a worker that sits idle at its prompt past the deadline is closed and its turn ends
        since = 1000
        self.store.state["actions"][self.worker["id"]]["sendClaimedAt"] = since
        idle = dict(address="worker", state="live", status=dict(state="done"))
        run = Mock()
        for now, closed in ((since + 1799, False), (since + 1800, True)):
            debt_filing.observe_filing_exit(self.cfg, self.store, self.store.state["actions"][self.worker["id"]], lambda: True,
                                            read=lambda *_: idle, clock=lambda: now, run=run)
            action = self.store.state["actions"][self.worker["id"]]
            self.assertEqual((action["status"] == "settled", run.call_count), (closed, 2 * closed))
        self.assertEqual((action["disposition"], action["idleClosed"], run.call_args_list[0].args[0]),
                         ("interrupted", True, ["hc", "kill", "worker"]))
        self.assertFalse(self.key.exists())

    def test_finished_worker_with_an_acknowledgment_waits_for_receipt_collection(self):
        (self.out / "ack.json").touch()
        debt_filing.observe_filing_exit(self.cfg, self.store, self.worker, lambda: True,
                                        read=lambda *_: dict(address="worker", state="finished"))
        self.assertEqual(self.store.state["actions"][self.worker["id"]]["status"], "launched")
        # a session whose terminal is gone, with nothing submitted, can never settle: its turn ends and frees its slot
        self.store.state["actions"][self.worker["id"]]["reservedAt"] = 1000
        for now, ended in ((1299, False), (1300, True)):
            debt_filing.observe_filing_exit(self.cfg, self.store, self.store.state["actions"][self.worker["id"]], lambda: True,
                                            read=lambda *_: None, clock=lambda: now)
            action = self.store.state["actions"][self.worker["id"]]
            self.assertEqual((action["status"] == "settled", action.get("terminalGone", False)), (ended, ended))
        self.assertEqual((action["disposition"], self.key.exists()), ("interrupted", False))
