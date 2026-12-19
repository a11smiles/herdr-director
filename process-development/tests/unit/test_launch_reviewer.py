import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import copy
import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import reviewer_launch
from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.pull_review import ReviewEvidenceChanged, ReviewTargetChanged
from test_effects import MemoryStore

HEAD = "a" * 40


class LaunchReviewerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = dict(machine="m", project="o/r", worktree="/wt", witness=self.tmp.name + "/head",
                        targets={"delivery-review": dict(harness="codex", role="reviewer", model="m1")})
        self.archive = Path(self.cfg["witness"]).with_suffix(".review-evidence")
        self.store = MemoryStore()
        self.store.state["owner"] = dict(machine="m", terminal="t")
        self.pull = dict(repository="o/r", head=HEAD, updatedAt="1")
        self.task = dict(issue=7, criteria=[])
        self.packet = dict(patch=dict(sha256=save_bytes(self.archive, b"diff")), pull=self.pull, task=self.task,
                           metadata=dict(current=True, valid=True))
        self.prepared = dict(evidence=save_bytes(self.archive, canonical(self.packet)))
        self.row = dict(issue=7, pr=4, head=HEAD)
        self.binding = dict(slug="o/r", project=dict(tracker=dict(completion=dict(status="Complete"))))
        self.state = dict(queue=dict(items=[dict(issue=7)]), task=dict(self.task), pull=dict(self.pull), head=HEAD)
        self.delivered = []

    def launch(self, *, enabled=lambda: True, stale=False, **changes):
        state = dict(self.state, **changes)
        @contextmanager
        def checkout(_binding):
            yield dict(root="/src")
        patches = [patch.object(reviewer_launch, "project_binding", return_value=self.binding),
                   patch.object(reviewer_launch, "admit_review", side_effect=lambda cur, *a, **k: dict(id="row")),
                   patch.object(reviewer_launch, "status_queue", return_value=state["queue"]),
                   patch.object(reviewer_launch, "task_evidence", return_value=state["task"]),
                   patch.object(reviewer_launch, "inspect_pull", return_value=state["pull"]),
                   patch.object(reviewer_launch, "review_checkout", checkout),
                   patch.object(reviewer_launch, "stale_domains", return_value=stale),
                   patch.object(reviewer_launch, "refresh_attribution"),
                   patch.object(reviewer_launch.subprocess, "run"),
                   patch.object(reviewer_launch.subprocess, "check_output", return_value=state["head"] + "\n"),
                   patch.object(reviewer_launch, "deliver", side_effect=lambda *a, **k: self.delivered.append((a, k)) or "sent")]
        started = []
        for p in patches:
            started.append(p.start())
            self.addCleanup(p.stop)
        self.refresh, self.fetch = started[7], started[8]
        return reviewer_launch.launch_reviewer(self.cfg, self.store, None, enabled, "slot", self.row, self.prepared, "cause")

    def test_a_current_packet_is_delivered_with_its_patch_and_pinned_pull_head(self):
        self.assertEqual(self.launch(), "sent")
        args, kwargs = self.delivered[0]
        self.assertEqual(args[1:3], (7, "delivery-review"))
        self.assertEqual(set(kwargs), {"admit"})
        # A delivery review never waits for an issue-team slot: admission does not measure capacity.
        full = Mock(side_effect=AssertionError("capacity measured"))
        admit = reviewer_launch.reviewer_admission(self.cfg, lambda: True, full, "slot", self.prepared)
        self.assertEqual(admit(dict(owner=dict(machine="m")), 7, "delivery-review", "cause", 1), dict(id="row"))
        self.assertEqual(self.fetch.call_args.args[0][-1], f"refs/pull/4/head:refs/process/reviewer")
        send_files = None
        with patch.object(reviewer_launch, "send_reviewer", return_value="terminal") as send:
            self.assertEqual(args[5](dict(id="x")), "terminal")
            send_files = send.call_args.args[7]
        self.assertEqual(sorted(send_files), ["assignment-evidence.json", "change.patch", "packet.json"])
        self.assertEqual(send_files["change.patch"], b"diff")
        self.assertEqual(json.loads(send_files["assignment-evidence.json"]),
                         dict(issue=7, pr=4, head=HEAD, evidence=self.prepared["evidence"]))
        self.assertIs(send.call_args.kwargs["writable"], True)

    def test_a_paused_broker_unregistered_reviewer_or_changed_evidence_never_opens_a_terminal(self):
        self.assertFalse(self.launch(enabled=lambda: False))
        self.assertEqual(self.delivered, [])
        self.cfg["targets"] = {}
        with self.assertRaisesRegex(Refused, "requires a registered delivery reviewer"):
            self.launch()
        self.cfg["targets"] = {"delivery-review": dict(harness="codex", role="reviewer")}
        cases = [
            ("project binding", dict(binding=dict(self.binding, slug="x/y")), "project binding changed", Refused),
            ("left queue", dict(queue=dict(items=[dict(issue=8)])), "left the Complete queue", ReviewTargetChanged),
            ("task changed", dict(task=dict(self.task, issue=9)), "evidence changed before admission", ReviewEvidenceChanged),
            ("pull changed", dict(pull=dict(self.pull, head="b" * 40)), "evidence changed before admission", ReviewEvidenceChanged),
            ("head moved", dict(head="b" * 40), "head moved before worker launch", ReviewTargetChanged),
        ]
        for name, changes, message, error in cases:
            with self.subTest(name):
                changes = dict(changes)
                if "binding" in changes:
                    self.binding = changes.pop("binding")
                before = len(self.delivered)
                try:
                    with self.assertRaisesRegex(error, message):
                        self.launch(**changes)
                finally:
                    self.binding = dict(slug="o/r", project=dict(tracker=dict(completion=dict(status="Complete"))))
                self.assertEqual(len(self.delivered), before)

    def test_stale_attribution_is_repaired_and_requires_a_fresh_packet_unless_ownership_changed(self):
        def refresh_stale(metadata, *, enabled=lambda: True, epoch=1, stale=False):
            packet = dict(self.packet, metadata=metadata)
            with patch.object(reviewer_launch, "stale_domains", return_value=stale), \
                    patch.object(reviewer_launch, "refresh_attribution") as refresh:
                try:
                    return reviewer_launch.refresh_stale_attribution(self.cfg, self.store, enabled, epoch, dict(root="/src"),
                                                                     packet, self.row), refresh
                except ReviewEvidenceChanged as error:
                    self.assertIn("requires a new evidence packet", str(error))
                    return "refreshed", refresh
        outcome, refresh = refresh_stale(dict(current=False, valid=False, validationReport="stale"))
        self.assertEqual(outcome, "refreshed")
        self.assertEqual(refresh.call_args.args[1:3], (4, HEAD))
        self.assertEqual(refresh.call_args.kwargs, dict(derived_domains=False))
        outcome, refresh = refresh_stale(dict(current=True, valid=True), stale=True)
        self.assertEqual(outcome, "refreshed")
        self.assertTrue(refresh.call_args.kwargs["derived_domains"])
        for metadata, kwargs in ((dict(malformed=True, current=False), {}), (dict(current=True, valid=True), {})):
            outcome, refresh = refresh_stale(metadata, **kwargs)
            self.assertTrue(outcome)
            refresh.assert_not_called()
        for kwargs in (dict(enabled=lambda: False), dict(epoch=2)):
            outcome, refresh = refresh_stale(dict(current=False), **kwargs)
            self.assertIs(outcome, False)
            refresh.assert_not_called()


if __name__ == "__main__":
    unittest.main()
