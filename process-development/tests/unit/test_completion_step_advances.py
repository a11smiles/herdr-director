"""A Task at the completion step is advanced by the process alone: a failed check run that a later run of the same check
superseded is not counted, and the time its gates have stood failed survives a broker restart."""
import contextlib
import copy
import io
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import adjudication, gate_findings as gates, task_publication as tp
from kit.runtime.plans import save_bytes
from kit.runtime.pull_review import inspect_pull, superseded_failures
from test_effects import MemoryStore
from test_pull_review import BINDING, HEAD, page

HEAD2 = "b" * 40


def run(number, name, conclusion, status="COMPLETED", workflow="trusted-train", suite=None):
    return {"__typename": "CheckRun", "id": f"run-{number}", "databaseId": number, "name": name, "status": status,
            "conclusion": conclusion,
            "checkSuite": {"id": f"suite-{suite or number}",
                           "workflowRun": {"id": f"wf-{suite or number}", "databaseId": number, "runAttempt": 1,
                                           "workflow": {"name": workflow}}}}


def status(context, state, created):
    return {"__typename": "StatusContext", "id": f"{context}-{created}", "context": context, "state": state, "createdAt": created}


def measured(rows, state="FAILURE"):
    data = page([], count=0)
    rollup = data["data"]["repository"]["pullRequest"]["commits"]["nodes"][0]["commit"]["statusCheckRollup"]
    rollup.update(state=state, contexts=dict(totalCount=len(rows), pageInfo=dict(hasNextPage=False), nodes=rows))
    return inspect_pull(BINDING, 8, HEAD, read=Mock(return_value=data))


class SupersededChecks(unittest.TestCase):
    def test_a_failed_run_with_a_later_successful_run_of_the_same_check_is_not_a_failure(self):
        old = [run(10, "validate", "FAILURE"), run(11, "validate", "FAILURE")]
        for label, rows, want in (
                ("later success", old + [run(20, "validate", "SUCCESS"), run(21, "verify", "SUCCESS", workflow="ci")], "SUCCESS"),
                ("later run still running", old + [run(20, "validate", None, status="IN_PROGRESS")], "FAILURE"),
                ("no later run", old + [run(9, "validate", "SUCCESS")], "FAILURE"),
                ("another workflow's success", old + [run(20, "validate", "SUCCESS", workflow="ci")], "FAILURE"),
                ("another check's success", old + [run(20, "verify", "SUCCESS")], "FAILURE"),
                ("failed status context", old + [run(20, "validate", "SUCCESS"), status("ci/x", "FAILURE", "2026-01-02")], "FAILURE"),
                ("status context failed then passed", old + [run(20, "validate", "SUCCESS"), status("ci/x", "FAILURE", "2026-01-01"),
                                                              status("ci/x", "SUCCESS", "2026-01-02")], "SUCCESS")):
            with self.subTest(label):
                self.assertEqual(measured(rows)["checkRollup"], want)

    def test_the_helper_reads_only_completed_failures_and_needs_one_for_each(self):
        self.assertFalse(superseded_failures([run(1, "validate", "SUCCESS")]))
        self.assertTrue(superseded_failures([run(1, "validate", "TIMED_OUT"), run(2, "validate", "SUCCESS")]))
        self.assertFalse(superseded_failures([run(1, "a", "FAILURE"), run(2, "b", "FAILURE"), run(3, "a", "SUCCESS")]))


class StallSurvivesARestart(unittest.TestCase):
    def publication(self):
        return tp.TaskPublication({}, None, lambda: True)

    def test_the_first_sight_is_written_once_and_read_back_after_a_restart(self):
        first = self.publication()
        task = {}
        key = ("361", HEAD, ("checks",))
        first.stalled["361"] = (key, time.monotonic())
        changes = first._persist_stall("361", task, None)
        self.assertEqual(changes["stallSince"]["key"], ["361", HEAD, ["checks"]])
        task.update(changes)
        self.assertIsNone(first._persist_stall("361", task, None), "a pass in which nothing changed writes nothing")
        restarted = self.publication()
        task["stallSince"]["at"] = int(time.time()) - 1700
        restarted._seed_stall("361", task)
        self.assertEqual(restarted.stalled["361"][0], key)
        self.assertAlmostEqual(time.monotonic() - restarted.stalled["361"][1], 1700, delta=5)

    def test_the_record_is_cleared_when_the_stall_ends_and_a_decision_clears_it_with_its_own_changes(self):
        task = dict(stallSince=dict(key=["361", HEAD, ["checks"]], at=1))
        broker = self.publication()
        self.assertEqual(broker._persist_stall("361", task, None), dict(stallSince=None))
        self.assertEqual(broker._persist_stall("361", task, dict(stage="adjudicate-delivery-gate")),
                         dict(stage="adjudicate-delivery-gate", stallSince=None))
        self.assertIsNone(broker._persist_stall("361", {}, None))


class ReleaseChangeKeepsTheStall(unittest.TestCase):
    def test_a_decision_found_under_an_earlier_release_is_measured_in_the_next_pass_and_decided_at_once_if_it_stands(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        cfg = dict(machine="m", project="r", witness=str(root / "head"), governorEvidence=str(root / "evidence"))
        digest = save_bytes(root / "head.pr-evidence", b"gates")
        decision = dict(gate="checks+provenance", head=HEAD, digest=digest, receipt="e" * 64, exhausted=[],
                        reason="delivery gates stayed failed: checks, provenance", kit="old")
        store = MemoryStore()
        store.state.update(project="r", epoch=1, owner=dict(machine="m", terminal="d"), actions={}, stages={},
                           tasks={"361": dict(stage="adjudicate-delivery-gate", active=None, criteria=["It works."],
                                              publication=dict(pr=707, head=HEAD), gateDecision=decision)})
        with patch.object(gates, "release", return_value="new"), contextlib.redirect_stderr(io.StringIO()):
            adjudication.adjudicate_gate(cfg, store, copy.deepcopy(store.state), 361, None, Mock())
        task = store.state["tasks"]["361"]
        self.assertEqual(task["stage"], "verify-task-completion")
        broker = tp.TaskPublication({}, None, lambda: True)
        broker._seed_stall("361", task)
        result = dict(next="resolve-task-gates", head=HEAD, failed=["provenance", "checks"], evidence=None)
        state = dict(tasks=store.state["tasks"])
        decided = gates.stalled(state, 361, root / "head.pr-evidence", result, broker.stalled, time.monotonic())
        self.assertEqual(decided["gateDecision"]["gate"], "checks+provenance")
        other = gates.stalled(state, 361, root / "head.pr-evidence", dict(result, failed=["threads"]),
                              tp.TaskPublication({}, None, lambda: True).stalled, time.monotonic())
        self.assertIsNone(other, "a verdict that changed on the new measurement starts its own wait")


if __name__ == "__main__":
    unittest.main()
