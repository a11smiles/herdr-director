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
from runtime_loaded import load_runtime

load_runtime()  # a test here replaces time.time: no runtime module may be loaded for the first time under that

LEAD = "1" * 64
TEXT = "## Criterion 1\n> one\nThe owner reads the live setting.\n## Scope\n- `a.py`\n"


def plan_review(state):
    """The plan review of Task #7's candidate, as the broker reserves it."""
    return admitted_stage(state, 7, "plan", "director/review", 1, require_plan=True)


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


class ExpiredOwnResultTests(unittest.TestCase):
    def test_an_expired_result_of_an_own_assignment_is_handed_back_in_the_pass_with_the_exact_command(self):
        import time
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            cfg, store, turn, area = drafted(tmp)
            (area / "outbox/draft.json").write_text((area / "draft").read_text())
            later = time.time() + 3601
            with patch.object(worker_receipts.time, "time", return_value=later), self.assertRaises(worker_receipts.SettlementRefused) as refused:
                worker_receipts.receive(cfg, store, turn)
            reason = str(refused.exception)
            grant = "/run/process-grant/team-stages/" + turn + "/grant"
            self.assertTrue(reason.endswith(f"PROCESS_WORKER_GRANT={grant} PROCESS_WORKER_OUTBOX=/run/team-stage-out/{turn} "
                                            f"{grant}/process-worker settle approved /run/team-stage-out/{turn}/draft.json"))
            self.assertIn("ran out before the process read it", reason)
            # The holder was proved by the signature, so the acknowledgment stands and the next result needs none.
            self.assertEqual((store.state["actions"][turn]["status"], store.state["tasks"]["7"].get("candidatePlan")), ("acknowledged", None))
            sent, looked = [], []
            worker_receipts.return_settlement(cfg, store, area, turn, reason, send=lambda *a: sent.append(a),
                                              observe=lambda key, parent, cwd: looked.append(key) or dict(state="live", address="t1"))
            self.assertEqual((looked, [terminal for terminal, _ in sent]), ([LEAD], ["t1"]))
            self.assertIn("process-worker settle approved /run/team-stage-out/" + turn + "/draft.json", sent[0][1])
            self.assertFalse((area / "outbox/settle.json").exists(), "the slot is free for the same result")
            env = dict(os.environ, PROCESS_WORKER_GRANT=str(area / "grant"), PROCESS_WORKER_OUTBOX=str(area / "outbox"), HC_TERMINAL_ID="t1")
            subprocess.run([area / "grant/process-worker", "settle", "approved", area / "outbox/draft.json"], env=env, capture_output=True, check=True)
            settled = worker_receipts.receive(cfg, store, turn)
            self.assertEqual((settled["disposition"], bool(store.state["tasks"]["7"]["candidatePlan"])), ("approved", True))

    def test_only_an_own_assignment_past_its_hour_is_handed_back_and_the_command_names_what_it_can(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, store, turn, area = drafted(tmp)
            action = store.state["actions"][turn]
            request = json.loads((area / "outbox/settle.json").read_text())["request"]
            self.assertIsNone(worker_receipts.expired_own(area, action, request, request["expires"] - 1))
            late = worker_receipts.expired_own(area, action, request, request["expires"])
            self.assertTrue(late.endswith("process-worker settle approved <the file you settled with>"))
            self.assertTrue(worker_receipts.settle_again(area, action, dict(target="referred-to-owner")).endswith("process-worker settle referred-to-owner"))
            (area / "attached-in-lead").unlink()
            self.assertIsNone(worker_receipts.expired_own(area, action, request, request["expires"] + 10))
            self.assertFalse(worker_receipts.own_assignment(area, action))

    def test_the_worker_command_replaces_its_own_response_once_that_has_run_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, store, turn, area = drafted(tmp)
            file = area / "outbox/settle.json"
            first = json.loads(file.read_text())
            env = dict(os.environ, PROCESS_WORKER_GRANT=str(area / "grant"), PROCESS_WORKER_OUTBOX=str(area / "outbox"), HC_TERMINAL_ID="t1")
            again = lambda: subprocess.run([area / "grant/process-worker", "settle", "approved", area / "draft"], env=env, capture_output=True, check=True)
            again()
            self.assertEqual(json.loads(file.read_text()), first, "a response that still holds is kept")
            file.unlink()
            file.write_text(json.dumps(dict(first, request=dict(first["request"], expires=1))))
            again()
            fresh = json.loads(file.read_text())["request"]
            self.assertGreater(fresh["expires"], first["request"]["expires"] - 5)
            self.assertEqual({k: v for k, v in fresh.items() if k != "expires"}, {k: v for k, v in first["request"].items() if k != "expires"})


class SeatKeptForAResultTests(unittest.TestCase):
    def test_no_seat_is_given_up_over_an_own_turn_whose_result_waits_to_be_read_or_was_refused_only_for_its_order(self):
        from unittest.mock import patch
        from kit.runtime import seat_yield
        with tempfile.TemporaryDirectory() as tmp:
            cfg, store, turn, area = drafted(tmp)
            state = store.state
            lead = state["actions"][LEAD]
            self.assertEqual(seat_yield.unread_result(cfg, state, lead), turn)
            channel = Mock(cfg=cfg, enabled=lambda: True)
            with patch.object(seat_yield, "idle_step", side_effect=AssertionError("the seat was judged")):
                self.assertFalse(seat_yield.yield_idle_seat(channel, area, state, lead, waiting=lambda area: False))
            for reason, kept in ((worker_receipts.UNACKNOWLEDGED, turn), ("expired request", turn), ("missing plan scope", None)):
                with self.subTest(reason):
                    state["actions"][turn]["receiptRefusal"] = dict(reason=reason, count=3)
                    self.assertEqual(seat_yield.unread_result(cfg, state, lead), kept)
            state["actions"][turn].pop("receiptRefusal")
            (area / "outbox/settle.json").unlink()
            self.assertIsNone(seat_yield.unread_result(cfg, state, lead), "nothing handed in")
            self.assertIsNone(seat_yield.unread_result({}, state, lead), "no worker areas configured")


class OwedReviewTests(unittest.TestCase):
    def test_the_review_of_an_admitted_candidate_is_a_dispatch_the_process_sends(self):
        from kit.runtime.issue_team import sent_role
        status = dict(stage="plan", role="plan-reviewer", nextAction=dict(next="dispatch-approved-candidate", stage="plan"))
        self.assertEqual(sent_role(status, "dispatch-approved-candidate"), "plan-reviewer")
        self.assertIsNone(sent_role(dict(status, stage="conformance"), "dispatch-approved-candidate"), "a step of another stage")
        self.assertIsNone(sent_role(dict(status, nextAction=dict(next="submit-corrected-plan", stage="plan")), "submit-corrected-plan"))


if __name__ == "__main__":
    unittest.main()
