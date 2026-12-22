"""A refinement turn is told, before and after its draft, exactly what the draft must carry; a refusal that repeats is a fault.

Live shape: a lead's own refinement turn was refused five times for "the revision omits a required probe" and "successor
resources differ from the recorded scope decision" with nothing named, then its seat was taken back and the cycle ran again."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import runtime_loaded  # noqa: F401
from kit.runtime import worker_receipts
from kit.runtime.dispatch import acknowledge, record_launch, reserve
from kit.runtime.scope_amendment import draft_refusal
from kit.runtime.worker_receipts import ReceiptCollector, SettlementRefused, action_area
from test_effects import MemoryStore
from test_broker_cli_destination import Fixture

PROBE = dict(id="c1-signin-setuser", criterion="After sign-in, Sentry.setUser receives only the user id and role.",
             entry="Submit the web sign-in form at /sign-in")


class RefinementHandoffTests(unittest.TestCase):
    def test_a_scope_refusal_names_each_missing_file_and_each_extra_file_against_the_recorded_decision(self):
        said = draft_refusal(7, ["b.ts"], missing=["a.ts"], decided=["a.ts", "c.ts"], given=["b.ts", "c.ts"])
        for text in ("a.ts", "b.ts", "recorded", "given"):
            self.assertIn(text, said)
        only_missing = draft_refusal(7, [], missing=["a.ts"], decided=["a.ts", "c.ts"], given=["c.ts"])
        self.assertIn("a.ts", only_missing)

    def test_the_refinement_brief_states_the_probes_the_prior_revision_carries(self):
        with tempfile.TemporaryDirectory() as scratch:
            fixture = Fixture("refinement", scratch, previousPlan="old")
            fixture.task.update(probeContracts=[PROBE])
            fixture.send()
            self.assertIn("c1-signin-setuser", fixture.brief)
            self.assertIn("process-probes", fixture.brief)

    def test_a_fresh_refinement_worker_is_told_what_its_predecessor_was_refused_for(self):
        with tempfile.TemporaryDirectory() as scratch:
            fixture = Fixture("refinement", scratch, previousPlan="old")
            fixture.state["stages"] = {"7/refinement": ["prior", fixture.action["id"]]}
            fixture.state["actions"]["prior"] = dict(status="settled", lastRefusal="the revision omits 1 required probe: c1-signin-setuser")
            fixture.send()
            self.assertIn("c1-signin-setuser", fixture.brief)
            self.assertIn("refused", fixture.brief)

    def test_the_same_refusal_three_times_for_one_refinement_turn_is_recorded_as_a_fault_of_that_turn(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg = dict(machine="m", project="r", checkoutRoot=tmp.name, witness=str(Path(tmp.name) / "head"), worktree=tmp.name)
        store = MemoryStore()
        store.state.update(owner=dict(machine="m", terminal="director"), tasks={"7": dict(criteria=["one"])})
        row = reserve(store.state, 7, "refinement", "one", 1)
        receipt = row["id"]
        store.state["workerLaunchParents"] = {receipt: "t9"}
        record_launch(store.state, receipt, 1, "worker")
        acknowledge(store.state, receipt, 1, "worker")
        area = action_area(cfg, receipt)
        (area / "grant").mkdir(parents=True)
        (area / "outbox").mkdir()
        (area / "grant/key").write_text("k")
        packet = dict(request=dict(operation="settle", cause=receipt, assessment="a" * 64), signature="s")
        (area / "outbox/settle.json").write_text(json.dumps(packet))
        collector = ReceiptCollector(cfg, store, clock=lambda: 10)
        collector.project_prefix = ""
        area.rename(Path(tmp.name) / receipt)
        for _ in range(3):
            collector.retry_after.clear()
            collector.next_scan = 0
            with patch.object(worker_receipts, "receive", side_effect=SettlementRefused("the revision omits 1 required probe: c1")), \
                    patch.object(worker_receipts, "return_settlement"):
                collector.poll()
        refusal = store.state["actions"][receipt].get("receiptRefusal")
        self.assertEqual((refusal or {}).get("count"), 3)


if __name__ == "__main__":
    unittest.main()
