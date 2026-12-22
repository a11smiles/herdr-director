"""A completion turn that settles revision-required is routed: it carries a finding, the finding becomes the development
correction, and the stage limits still end the loop. A bare one is refused, and old bare rows in the record are tolerated."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from kit.runtime.broker import Broker, Refused
from kit.runtime.context import recovery_brief, stop_guidance
from kit.runtime.dispatch import acknowledge
from kit.runtime.worker_receipts import action_area, issue_grant
from kit.runtime.workflow import authorize_stage, begin_task, finish_stage
from test_effects import MemoryStore

HEAD, PLAN, FINDING = "b" * 40, "a" * 64, "f" * 64
CRITERION = "Reuse the existing verified receipt."


def completion_world(store):
    """A Task whose development, conformance and QA approved head HEAD, standing at completion."""
    store.state["owner"] = dict(machine="m", terminal="t1")
    begin_task(store.state, 1, [CRITERION])
    store.state["actions"]["dev1"] = dict(id="dev1", issue=1, stage="development", status="settled", disposition="approved",
                                          head=HEAD, inputHead=None, plan=PLAN)
    store.state["stages"]["1/development"] = ["dev1"]
    for stage in ("conformance", "qa"):
        key = stage[:3] + "1"
        store.state["actions"][key] = dict(id=key, issue=1, stage=stage, status="settled", disposition="approved",
                                           inputHead=HEAD, plan=PLAN)
        store.state["stages"][f"1/{stage}"] = [key]
    store.state["tasks"]["1"].update(stage="completion", approvedPlan=PLAN, artifact="dev1")


def guidance_of(state):
    return stop_guidance(state, 1)


def stops_of(state):
    return recovery_brief(state)["review_stops"]


class RoutedCase(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.tip = 1
        completion_world(self.store)
        self.destination = Mock(return_value="t1")
        self.broker = Broker("r", self.store, Mock(), {"completion": self.destination, "development": self.destination},
                             lambda: 100, machine="m", verify_finding=Mock(return_value=None),
                             load_finding=lambda action: dict(kind="criterion-gap", criterion=CRITERION,
                                                              expected="reused", observed="repeated"))

    def turn(self):
        """The completion turn the Task's architect holds, acknowledged."""
        action = authorize_stage(self.store.state, 1, "completion", 1)
        acknowledge(self.store.state, action["id"], 1, "t2")
        action.update(plan=PLAN, inputHead=HEAD)
        self.store.tip += 1
        return action

    def settle(self, action, **extra):
        request = dict(schema=1, operation="settle", project="r", issue=1, stage="completion", cause=action["id"], epoch=1,
                       expires=500, target="revision-required", **extra)
        return self.broker.apply(request, "sig")


class BareRevisionTests(RoutedCase):
    def test_a_bare_revision_is_refused_and_names_what_to_supply(self):
        action = self.turn()
        with self.assertRaisesRegex(Refused, "completion.*finding.*approved"):
            self.settle(action)
        self.assertEqual(self.store.state["actions"][action["id"]]["status"], "acknowledged")

    def test_old_bare_rows_are_no_finding_and_the_next_step_is_a_completion_turn(self):
        old = dict(id="c0", issue=1, stage="completion", status="settled", disposition="revision-required", inputHead=HEAD)
        self.store.state["actions"]["c0"] = old
        self.store.state["stages"]["1/completion"] = ["c0"]
        self.assertIsNone(guidance_of(self.store.state))
        self.assertEqual(stops_of(self.store.state), [])


class FindingTests(RoutedCase):
    def test_a_finding_is_recorded_and_the_next_owed_step_is_the_development_correction(self):
        action = self.turn()
        self.settle(action, finding=FINDING)
        task = self.store.state["tasks"]["1"]
        self.assertEqual((self.store.state["actions"][action["id"]]["finding"], task["stage"], task["active"]),
                         (FINDING, "completion", None))
        guidance = guidance_of(self.store.state)
        self.assertEqual((guidance["next"], guidance["receipt"], guidance["finding"]),
                         ("dispatch-verified-correction", action["id"], FINDING))

    def test_the_correction_goes_to_development_and_conformance_qa_and_completion_follow(self):
        action = self.turn()
        self.settle(action, finding=FINDING)
        sent = self.broker._correct_finding(dict(schema=1, operation="correct-finding", project="r", issue=1, epoch=1,
                                                 expires=101, receipt=action["id"]))
        task = self.store.state["tasks"]["1"]
        self.assertEqual((sent["stage"], sent["reviewReceipt"], task["stage"], task["active"]),
                         ("development", action["id"], "development", sent["id"]))
        state = self.store.state
        state["tasks"]["1"]["publication"] = dict(pr=7, head=HEAD)  # workflow.py:408 owes completion again once published
        acknowledge(state, sent["id"], 1, "t1")
        state["actions"][sent["id"]]["head"] = "c" * 40
        state["tasks"]["1"]["artifact"] = sent["id"]  # as broker.py:637 does when the developer head is verified
        finish_stage(state, 1, sent["id"], 1, "approved")
        self.assertEqual((state["tasks"]["1"]["stage"], sorted(state["tasks"]["1"]["rechecks"])),
                         ("conformance", ["completion", "conformance", "qa"]))


class BoundTests(RoutedCase):
    def test_the_stage_limit_ends_repeated_completion_revisions_in_the_existing_stop(self):
        for number in range(5):
            action = self.turn()
            self.settle(action, finding=chr(97 + number) * 64)
        self.assertEqual(self.store.state["actions"][action["id"]]["disposition"], "exhausted")
        self.assertEqual(self.store.state["tasks"]["1"]["stage"], "owner-decision")

    def test_a_finding_repeated_on_an_unchanged_head_stops_as_a_repeated_conformance_finding_does(self):
        first = self.turn()
        self.settle(first, finding=FINDING)
        second = self.turn()
        self.settle(second, finding=FINDING)
        stop = self.store.state["tasks"]["1"].get("reviewStop")
        self.assertEqual((stop or {}).get("receipt"), second["id"])


class WorkerTests(unittest.TestCase):
    def test_the_worker_refuses_a_bare_completion_revision_and_says_what_to_supply(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = MemoryStore()
            completion_world(store)
            action = authorize_stage(store.state, 1, "completion", 1)
            acknowledge(store.state, action["id"], 1, "t2")
            task = store.state["tasks"]["1"]
            cfg = dict(project="r", machine="m", checkoutRoot=str(root / "workers"), workerImage="image",
                       witness=str(root / "head"), governorEvidence=str(root / "governor"),
                       targets={"completion": {"role": "architect"}}, taskSources={"1": dict(revision=HEAD, repository=str(root))})
            area = action_area(cfg, action["id"])
            area.mkdir(parents=True)
            issue_grant(cfg, action, ["docker", "run", "image"], base=HEAD, criteria=task["criteria"])
            env = dict(os.environ, PROCESS_WORKER_GRANT=str(area / "grant"), PROCESS_WORKER_OUTBOX=str(area / "outbox"))
            reply = subprocess.run([area / "grant/process-worker", "settle", "revision-required"], env=env,
                                   capture_output=True, text=True, timeout=60)
            self.assertNotEqual(reply.returncode, 0)
            self.assertRegex(reply.stderr, r"completion.*finding.*approved")
            self.assertEqual(json.dumps(sorted(p.name for p in (area / "outbox").glob("*.finding"))), "[]")


if __name__ == "__main__":
    unittest.main()
