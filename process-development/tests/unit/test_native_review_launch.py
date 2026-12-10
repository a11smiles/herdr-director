"""Admission and launch of an isolated native reviewer."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import native_review_worker as worker
from kit.runtime.dispatch import Refused
from kit.runtime.plans import read_plan
from test_effects import MemoryStore


class NativeReviewLaunchTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.witness = Path(directory.name) / "head"
        self.cfg = dict(machine="m", project="r", witness=str(self.witness), worktree=directory.name,
                        targets={"plan": dict(harness="codex", role="reviewer", model="gpt-x")})
        self.store = MemoryStore()
        self.store.state.update(project="r", owner={"machine": "m"})
        self.subject = dict(issue=7, operation="submit", version=1, candidate="c" * 64, head="f" * 40)
        self.measure = lambda cfg, state, request: (dict(subject=self.subject, prompt="Review"), 0, "ordinary")

    def review(self, enabled=lambda: True, **kwargs):
        return worker.review(self.cfg, self.store, dict(subject=self.subject), enabled, None,
                             measure=self.measure, clock=lambda: 100, **kwargs)

    def test_an_admitted_review_sends_one_reserved_launch_with_the_packet_and_evidence(self):
        sent = []
        def send_reviewer(cfg, store, enabled, source, head, spec, command, files, action, *, writable):
            sent.append((head, spec, command, files, action["status"], writable))
            return "terminal"
        with patch("kit.runtime.reviewer_launch.send_reviewer", send_reviewer), \
                patch.object(worker, "result", side_effect=lambda cfg, store, receipt, subject, **kw: receipt):
            receipt = self.review()
        head, spec, command, files, status, writable = sent[0]
        self.assertEqual((head, spec["role"], status, writable), ("f" * 40, "reviewer", "reserved", False))
        self.assertEqual(json.loads(files["packet.json"])["prompt"], "Review")
        evidence = json.loads(files["assignment-evidence.json"])["evidence"]
        self.assertEqual(read_plan(self.witness.with_suffix(".native-reviews"), evidence), files["packet.json"])
        self.assertEqual(self.store.state["actions"][receipt]["evidence"], evidence)
        self.assertIn("gpt-x", command)

    def test_review_refuses_without_the_owning_enabled_broker_and_spends_no_turn(self):
        for label, enabled, owner in (("disabled", lambda: False, "m"), ("foreign", lambda: True, "other")):
            self.store.state["owner"] = {"machine": owner}
            with self.subTest(label), self.assertRaisesRegex(Refused, "owning enabled broker"):
                self.review(enabled)
        self.assertEqual(self.store.state["actions"], {})
