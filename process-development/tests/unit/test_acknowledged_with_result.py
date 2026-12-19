"""An assignment a lead carries out in its own session and settles without acknowledging is read in the same pass."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from kit.runtime import worker_receipts
from kit.runtime.broker import admitted_stage
from kit.runtime.dispatch import Refused, record_launch
from kit.runtime.worker_receipts import action_area, issue_grant
from test_effects import MemoryStore

LEAD = "1" * 64
TEXT = "## Criterion 1\n> one\nThe owner reads the live setting.\n## Scope\n- `a.py`\n"


def drafted(tmp, *, own=True, marked=True, acknowledged=False):
    """Task #7 at plan with a refinement turn launched and its draft settled by the real worker command."""
    store = MemoryStore()
    state = store.state
    state.update(owner=dict(machine="host", terminal="t0"), tasks={"7": dict(stage="plan", active=None, criteria=["one"])},
                 issueTeams={"7": LEAD})
    state["actions"][LEAD] = dict(id=LEAD, issue=7, stage="issue-team", status="acknowledged", epoch=1, terminal="t1")
    action = admitted_stage(state, 7, "refinement", "director/draft", 1, require_plan=True)
    if own:
        action["architectRequest"] = dict(lead=LEAD, selfStage="refinement")
    record_launch(state, action["id"], 1, "t1" if own else "t2")
    store.append(0, state)
    cfg = dict(project="r", machine="host", checkoutRoot=tmp, workerImage="image", witness=tmp + "/witness", worktree=tmp)
    area = action_area(cfg, action["id"])
    area.mkdir()
    issue_grant(cfg, action, ["docker", "run", "image", "harness"], criteria=["one"])
    if own and marked:
        (area / "attached-in-lead").touch()
    env = dict(os.environ, PROCESS_WORKER_GRANT=str(area / "grant"), PROCESS_WORKER_OUTBOX=str(area / "outbox"), HC_TERMINAL_ID="t1")
    (area / "draft").write_text(json.dumps(dict(issue=7, previous=None, text=TEXT)))
    for args in ([["ack"]] if acknowledged else []) + [["settle", "approved", area / "draft"]]:
        subprocess.run([area / "grant/process-worker", *args], env=env, capture_output=True, check=True)
    return cfg, store, action["id"], area


class AcknowledgedWithResultTests(unittest.TestCase):
    def test_an_own_session_draft_settled_without_an_acknowledgment_is_the_candidate_within_the_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, store, turn, area = drafted(tmp)
            self.assertFalse((area / "outbox/ack.json").exists())
            self.assertEqual(store.state["actions"][turn]["status"], "launched")
            settled = worker_receipts.receive(cfg, store, turn)
            task, row = store.state["tasks"]["7"], store.state["actions"][turn]
            self.assertEqual((settled["status"], settled["disposition"]), ("settled", "approved"))
            self.assertEqual((row["acknowledgedWith"], row["terminal"], "receiptRefusal" in row), ("result", "t1", False))
            self.assertTrue(task["candidatePlan"])
            self.assertEqual((Path(cfg["witness"]).with_suffix(".plans") / task["candidatePlan"]).read_text(), TEXT)

    def test_the_refusal_stands_where_the_result_does_not_carry_what_an_acknowledgment_proves(self):
        for name, world in (("a worker in its own terminal", dict(own=False)),
                            ("an assignment the process did not put in the lead's session", dict(marked=False))):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                cfg, store, turn, area = drafted(tmp, **world)
                with self.assertRaisesRegex(Refused, "settled before it was acknowledged"):
                    worker_receipts.receive(cfg, store, turn)
                self.assertEqual((store.state["actions"][turn]["status"], store.state["tasks"]["7"].get("candidatePlan")), ("launched", None))
        with self.subTest("a result signed with another key"), tempfile.TemporaryDirectory() as tmp:
            cfg, store, turn, area = drafted(tmp)
            packet = json.loads((area / "outbox/settle.json").read_text())
            (area / "outbox/settle.json").unlink()
            (area / "outbox/settle.json").write_text(json.dumps(dict(packet, signature=packet["signature"][::-1])))
            with self.assertRaises(Exception):
                worker_receipts.receive(cfg, store, turn)
            self.assertEqual(store.state["actions"][turn]["status"], "launched")

    def test_the_acknowledgment_is_said_once_and_a_refusal_of_an_own_assignment_is_told_to_the_lead_in_the_same_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, store, turn, area = drafted(tmp)
            said = []
            action = store.state["actions"][turn]
            self.assertTrue(worker_receipts.own_session(area, action))
            trust = worker_receipts.Authority(area / "allowed")
            first = worker_receipts.acknowledge_with_result(store, trust, area, action, clock=lambda: 77, out=said.append)
            again = worker_receipts.acknowledge_with_result(store, trust, area, action, clock=lambda: 99, out=said.append)
            self.assertEqual((first["status"], first["acknowledgedAt"], again["acknowledgedAt"], len(said)), ("acknowledged", 77, 77, 1))
            self.assertIn("acknowledged with its result", said[0])
            self.assertFalse(worker_receipts.own_session(area, store.state["actions"][turn]), "it is acknowledged now")
        with tempfile.TemporaryDirectory() as tmp:
            cfg, store, turn, area = drafted(tmp)
            sent, looked = [], []

            def observe(key, parent, cwd):
                looked.append(key)
                return dict(state="live", address="t1")
            lines = worker_receipts.note_receipt_refusal(cfg, store, {}, turn, "Refused missing plan scope", send=lambda *a: sent.append(a),
                                                         observe=observe)
            self.assertEqual((looked, len(lines)), ([LEAD], 1), "the lead's own terminal is the one that is found and told")
            self.assertEqual(sent, [("t1", "The process refused your handoff: missing plan scope. Correct it and settle again, "
                                           "or say in your report why it must stand.")])


if __name__ == "__main__":
    unittest.main()
