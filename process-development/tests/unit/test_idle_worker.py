"""A hosted worker's tool outlasts a busy worker, and no acknowledged worker sits idle with its assignment unsettled."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kit.runtime import hosted_worker, idle_worker
from kit.runtime.dispatch import BudgetExhausted, acknowledge, record_launch, refunded_turns, reserve
from kit.runtime.worker import worker_argv
from kit.runtime.worker_receipts import ReceiptCollector, action_area
from test_effects import MemoryStore


def turns_given_back(state, issue, stage):
    return refunded_turns(state, issue, stage)


def next_turn(state, cause):
    return reserve(state, 7, "qa", cause, 1, existing_qa="b" * 40)


class ToolTests(unittest.TestCase):
    def test_a_worker_too_busy_to_start_the_tool_is_tried_again_and_then_answered_with_the_reason(self):
        message = dict(jsonrpc="2.0", id=4, method="tools/call", params={})
        busy = SimpleNamespace(returncode=126, stdout=b"")
        clock = iter(range(0, 1000, 5))
        naps = []
        run = Mock(side_effect=[busy, OSError("fork"), SimpleNamespace(returncode=0, stdout=b"ok")])
        forward = lambda run, limit=60: hosted_worker.forward_tool("/d", "c", message, run=run, clock=lambda: next(clock),
                                                                   sleep=naps.append, limit=limit)
        self.assertEqual(forward(run), (b"ok", None))
        self.assertEqual((run.call_count, naps), (3, [1, 2]))
        self.assertEqual(run.call_args.kwargs["input"], json.dumps(message).encode() + b"\n")
        self.assertEqual(forward(Mock(return_value=busy), limit=20)[1], hosted_worker.BUSY)
        self.assertEqual(forward(Mock(return_value=SimpleNamespace(returncode=1, stdout=b"partial"))), (b"partial", None))
        slow = Mock(side_effect=subprocess.TimeoutExpired("d", 310))
        self.assertEqual(forward(slow), (None, hosted_worker.SLOW))
        self.assertEqual(slow.call_count, 1)
        reply = json.loads(hosted_worker.unavailable_reply(message, hosted_worker.BUSY))
        self.assertTrue(reply["result"]["isError"])
        self.assertEqual(json.loads(reply["result"]["content"][0]["text"]), dict(exit=None, error="UNAVAILABLE", stderr=hosted_worker.BUSY))
        self.assertEqual(json.loads(hosted_worker.unavailable_reply(dict(id=2, method="ping"), "r"))["error"], dict(code=-32000, message="r"))
        self.assertIsNone(hosted_worker.unavailable_reply(dict(method="notifications/initialized"), "r"))
        with tempfile.TemporaryDirectory() as scratch:
            hosted_worker.note_outage(Path(scratch) / "o.json", "r", clock=lambda: 9)
            self.assertEqual(json.loads((Path(scratch) / "o.json").read_text()), dict(at=9, reason="r"))
            hosted_worker.note_outage(Path(scratch) / "missing/o.json", "r")
            hosted_worker.note_outage(None, "r")

    def test_every_worker_may_start_enough_processes_for_an_install_or_a_test_run(self):
        for options in (dict(), dict(browser=True), dict(matrix=True)):
            self.assertIn("--pids-limit=256", worker_argv("sha256:" + "a" * 64, ["true"], **options))


class IdleWorkerTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        tmp = scratch.name
        self.cfg = dict(machine="m", project="r", worktree=tmp, checkoutRoot=tmp, witness=str(Path(tmp) / "head"))
        self.store = MemoryStore()
        state = self.store.state
        state["owner"] = dict(machine="m", terminal="director")
        state["migrationInventory"] = {"7": dict(next="resume-existing-pr", pr=4, head="b" * 40,
                                                 delivery=dict(checks="SUCCESS", qaWithoutExactHead=[1]))}
        self.receipt = self.launch("existing-pr-qa/one")
        self.sent, self.ran = [], []
        self.status = dict(state="idle")
        self.now = 10_000

    def launch(self, cause):
        state = self.store.state
        row = next_turn(state, cause)
        row.update(existingPr=4, inputHead="b" * 40)
        state["workerLaunchParents"] = {row["id"]: "t9"}
        record_launch(state, row["id"], 1, "worker")
        acknowledge(state, row["id"], 1, "worker")
        row["acknowledgedAt"] = 1000
        area = action_area(self.cfg, row["id"])
        (area / "grant").mkdir(parents=True)
        (area / "outbox").mkdir()
        (area / "grant/hosted-interactive").touch()
        (area / "grant/key").write_text("k")
        self.area = area
        return row["id"]

    def attend(self, receipt=None):
        info = dict(state="live", address="worker", status=self.status, status_ms=9_000_000)
        with patch("kit.runtime.worker_receipts.release"):
            return idle_worker.attend(self.cfg, self.store, self.area, receipt or self.receipt, clock=lambda: self.now,
                                      read=lambda *a: info, send=lambda *a: self.sent.append(a),
                                      run=lambda argv, **k: self.ran.append(argv))

    def action(self):
        return self.store.state["actions"][self.receipt]

    def test_an_idle_acknowledged_worker_is_reminded_twice_and_then_its_turn_is_ended(self):
        self.now = 9_000 + idle_worker.REMIND_AFTER - 1
        self.assertIsNone(self.attend())
        self.now += 1
        self.assertEqual(self.attend(), "reminded")
        self.assertEqual(self.sent[0][0], "worker")
        for words in ("Your qa assignment for #7 is acknowledged but not settled", "call it again",
                      "process-worker settle", "not a reason to stop without settling"):
            self.assertIn(words, self.sent[0][1])
        self.assertEqual(self.action()["idleReminders"], dict(count=1, at=self.now))
        self.assertIsNone(self.attend())
        (self.area / "grant/settle-refused.json").write_text("{}")
        (self.area / idle_worker.OUTAGE).write_text("{}")
        self.now += idle_worker.REMIND_AFTER
        self.assertEqual(self.attend(), "reminded")
        self.assertIn("settle-refused.json says what to correct", self.sent[1][1])
        self.assertIn("at its process limit", self.sent[1][1])
        self.now += idle_worker.REMIND_AFTER
        self.assertEqual(self.attend(), "ended")
        self.assertEqual((len(self.sent), self.ran), (2, [["hc", "kill", "worker"]]))
        action = self.action()
        self.assertEqual((action["status"], action["disposition"], action["idleClosed"]),
                         ("settled", "interrupted", dict(terminal="worker", reminders=2, at=self.now, toolOutage=True)))
        self.assertFalse((self.area / "grant/key").exists())
        self.assertIsNone(self.attend())

    def test_a_worker_blocked_on_a_dialog_or_failed_is_reminded_and_then_ended_like_an_idle_one(self):
        for state in ("blocked", "error"):
            with self.subTest(state):
                self.setUp()
                self.status = dict(state=state)
                self.now = 9_000 + idle_worker.REMIND_AFTER
                self.assertEqual(self.attend(), "reminded")
                self.now += idle_worker.REMIND_AFTER
                self.assertEqual(self.attend(), "reminded")
                self.now += idle_worker.REMIND_AFTER
                self.assertEqual(self.attend(), "ended")

    def test_a_working_settling_or_differently_recovered_worker_is_left_alone(self):
        self.now = 20_000
        cases = dict(working=lambda: self.status.update(state="working"),
                     submitted=lambda: (self.area / "outbox/settle.json").write_text("{}"),
                     headless=lambda: (self.area / "grant/hosted-interactive").unlink(),
                     lead=lambda: self.action().update(architectRequest=dict(selfStage="qa")),
                     director=lambda: self.action().update(terminal="director"),
                     limited=lambda: self.action().update(rateHolds=dict(a=dict(wakeAt=1))),
                     filing=lambda: self.action().update(stage="backlog-filing"),
                     retired=lambda: self.store.state.update(retirement=dict(at=1)))
        for name, change in cases.items():
            with self.subTest(name):
                self.setUp()
                self.now = 20_000
                change()
                self.assertIsNone(self.attend())
                self.assertEqual(self.sent, [])
        self.setUp()
        self.now = 20_000
        with self.subTest("another terminal now holds the action's label"):
            self.assertIsNone(idle_worker.idle_since(self.action(), dict(state="live", address="other", status=self.status)))
            self.assertIsNone(idle_worker.idle_since(self.action(), None))

    def test_a_developer_is_closed_for_its_refill_and_other_stages_are_only_reminded(self):
        self.now = 20_000
        for stage, outcome in (("development", "ended"), ("completion", None)):
            with self.subTest(stage):
                self.setUp()
                self.now = 20_000
                self.store.state["actions"][self.receipt].update(stage=stage, idleReminders=dict(count=2, at=1))
                self.assertEqual(self.attend(), outcome)
                action = self.action()
                self.assertEqual(action["status"], "acknowledged")
                self.assertEqual(bool(action.get("idleClosed")), stage == "development")
                self.assertEqual(self.ran, [["hc", "kill", "worker"]] if outcome else [])
                self.assertTrue((self.area / "grant/key").exists())

    def test_the_ended_turn_is_followed_by_a_new_one_and_an_outage_costs_no_turn(self):
        state = self.store.state
        first = self.receipt
        state["actions"][first].update(idleReminders=dict(count=2, at=1))
        self.now = 20_000
        (self.area / idle_worker.OUTAGE).write_text("{}")
        self.assertEqual(self.attend(), "ended")
        state = self.store.state
        self.assertEqual(turns_given_back(state, 7, "qa"), 1)
        again = next_turn(state, "existing-pr-qa/one")
        self.assertNotEqual(again["id"], first)
        self.assertEqual((again["status"], again["ordinal"]), ("reserved", 2))
        with self.subTest("the last counted turn ends its stage unless the tool was out"):
            action = dict(id="x", issue=9, stage="qa", ordinal=5, terminal="t", status="acknowledged")
            task = dict(stage="qa", active="x")
            live = dict(actions=dict(x=action), tasks={"9": task}, stages={"9/qa": ["x"]})
            idle_worker.end_turn(live, action, 5, False)
            self.assertEqual((action["disposition"], task["stage"], task["active"]), ("exhausted", "owner-decision", None))
            action.update(status="acknowledged")
            task.update(stage="qa", active="x")
            idle_worker.end_turn(live, action, 5, True)
            self.assertEqual((action["disposition"], task["stage"], task["active"]), ("interrupted", "qa", None))

    def test_the_collector_attends_each_waiting_worker_once_a_minute(self):
        clock = Mock(return_value=100)
        collector = ReceiptCollector(self.cfg, self.store, clock=clock)
        collector.project_prefix = self.area.name[:-64]
        (self.area / "received-ack").touch()
        with patch("kit.runtime.idle_worker.attend", return_value="reminded") as attend, patch("builtins.print"):
            collector.poll()
            clock.return_value = 130
            collector.poll()
            self.assertEqual(attend.call_count, 1)
            clock.return_value = 161
            collector.poll()
            self.assertEqual(attend.call_count, 2)
            attend.side_effect = subprocess.TimeoutExpired("hc", 15)
            clock.return_value = 300
            collector.poll()
            (self.area / "received-settle").touch()
            clock.return_value = 400
            collector.poll()
            self.assertEqual(attend.call_count, 3)


if __name__ == "__main__":
    unittest.main()
