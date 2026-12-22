import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import contextlib
import io
import json
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import coaching_metadata, wait_faults
from kit.runtime.authority import canonical
from kit.runtime.plans import save_bytes
from test_effects import MemoryStore

SLOT, HEAD = "window", "a" * 40


class Rounds(unittest.TestCase):
    """A coaching window's architect turns that settle with no assessment, through the real check_publication."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store, self.now, self.launched = MemoryStore(), [1000], []
        state = self.store.state
        state["owner"] = dict(machine="local", terminal="director")
        cfg = dict(machine="local", project=state["project"], worktree=folder.name, witness=str(Path(folder.name) / "head"))
        self.archive = Path(folder.name) / "head.coaching-evidence"
        self.director = SimpleNamespace(cfg=cfg, store=self.store, broker=SimpleNamespace(capacity=None))
        self.packet = dict(slot=SLOT, pr=12, head=HEAD, body="Lane: Standard\n")
        delivery = save_bytes(self.archive, canonical(dict(delivery=dict(patch="diff"))))
        state.setdefault("jobs", {})[SLOT] = dict(job="coaching", state="checking-publication", lane="Standard",
                                                  published=dict(pr=12, head=HEAD), assessment=delivery)
        self.pull = dict(pr=12, head=HEAD, base="main", baseOid="b" * 40, state="OPEN", body="Lane: Standard\n", unresolved=[])
        evidence = dict(risk=dict(floor="R1", intermediate=dict(verdict="not required")), confidence=dict(ceiling="C2"),
                        lane=dict(value="Standard"))
        self.measurement = dict(current=True, valid=False, validationReport="", evidence=evidence)
        self.binding = dict(root=folder.name, slug=state["project"], branch="main")

    def job(self):
        return self.store.read()[1]["jobs"][SLOT]

    def settle(self, number, disposition):
        receipt = "t%d" % number
        self.store.state["actions"][receipt] = dict(stage="coaching-metadata", cause=SLOT, pr=12, inputHead=HEAD,
                                                    status="settled", disposition=disposition,
                                                    evidence=save_bytes(self.archive, canonical(self.packet)))
        self.store.state["stages"].setdefault(SLOT + "/metadata", []).append(receipt)
        self.store.state["jobs"][SLOT]["metadataAction"] = receipt

    def launch(self, *args, **kwargs):
        self.launched.append(kwargs.get("limit"))
        attempts = self.store.state["stages"].setdefault(SLOT + "/metadata", [])
        if len(attempts) >= kwargs.get("limit", 5):
            raise coaching_metadata.Refused("coaching metadata reached its five-turn limit")
        self.settle(len(attempts) + 1, "reserved")
        self.store.state["actions"]["t%d" % len(attempts)].update(status="reserved")

    def check(self):
        said = io.StringIO()
        with patch("kit.runtime.config.project_binding", return_value=self.binding), \
                patch("kit.runtime.pull_review.review_checkout", side_effect=lambda _: nullcontext(self.binding)), \
                patch("kit.runtime.pull_review.inspect_pull", side_effect=lambda *a, **k: dict(self.pull)), \
                patch("kit.runtime.pull_review._read_metadata", return_value=self.measurement), \
                patch("kit.runtime.coaching_metadata.launch_metadata", self.launch), \
                patch("time.time", lambda: self.now[0]), contextlib.redirect_stderr(said):
            coaching_metadata.check_publication(self.director, SLOT, lambda: True)
        return said.getvalue()

    def test_an_undelivered_turn_keeps_its_disposition_and_the_next_pass_assigns_a_fresh_turn(self):
        self.settle(1, "interrupted")
        self.check()
        self.assertEqual((self.job()["metadataAction"], self.job()["undelivered"]), (None, ["interrupted"]))
        self.check()
        self.assertEqual(self.launched, [5])

    def test_a_spent_round_says_why_waits_and_the_next_round_gets_more_turns(self):
        for number in range(1, 5):
            self.settle(number, "reserved")
        self.store.state["jobs"][SLOT]["undelivered"] = ["interrupted", "interrupted", "exhausted", "interrupted"]
        self.settle(5, "exhausted")
        self.check()
        said = self.check()
        self.assertIn("5 assessment turns ended without an assessment", said)
        self.assertIn("interrupted, interrupted, exhausted, interrupted, exhausted", said)
        self.assertEqual((self.job()["retryAt"], self.launched), (1060, []))
        self.assertEqual([row["kind"] for row in wait_faults.faults(self.store.state, [], 1000, 3)], ["assessment-undelivered"])
        self.assertEqual(self.check(), "")
        self.now[0] = 1061
        self.check()
        self.assertEqual(self.launched, [10])


class RealLaunch(unittest.TestCase):
    """launch_metadata's own admission (not a copy of it) across two rounds, for both kinds of project job."""

    @contextlib.contextmanager
    def reserve(self, kind, limit):
        store = MemoryStore()
        state = store.state
        state["owner"] = dict(machine="local", terminal="director")
        state["epoch"] = 1
        slot = "o/r/" + kind
        job = dict(job=kind, state="checking-publication", published=dict(pr=12, head=HEAD))
        state.setdefault("jobs", {})[slot] = job
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(machine="local", project=state["project"], worktree=tmp, targets=dict(completion=dict(
                role="architect", harness="codex", model="docs")))
            director = SimpleNamespace(cfg=cfg, store=store, broker=SimpleNamespace(capacity=None))
            pull = dict(pr=12, head=HEAD, body="Lane: Standard\n")
            wanted = {"coaching": "coaching-metadata", "validator-update": "validator-metadata"}[kind]

            def deliver(cfg, store, capacity, enabled, binding, args, admit, *rest, **kwargs):
                return admit(state, None, wanted, slot, 1)
            def launch():
                with patch("kit.runtime.reviewer_launch.deliver_train_review", deliver):
                    return coaching_metadata.launch_metadata(
                        director, {}, slot, state, pull, dict(evidence={}), Path(tmp), "diff", lambda: None, lambda: True,
                        kind=kind, limit=limit(job))
            yield state, job, launch, slot

    def test_the_admission_limit_follows_the_rounds_of_the_job_for_both_kinds(self):
        for kind, tries in (("coaching", 5), ("validator-update", 2)):
            with self.subTest(kind=kind):
                limit = lambda job, tries=tries: coaching_metadata.turn_limit(job, tries)
                with self.reserve(kind, limit) as (state, job, launch, slot):
                    for _ in range(tries):
                        launch()
                        job["metadataAction"] = None
                    with self.assertRaises(coaching_metadata.Refused):
                        launch()
                    job["metadataRounds"] = 1
                    launch()
                    self.assertEqual(len(state["stages"][slot + "/metadata"]), tries + 1)


class Correction(unittest.TestCase):
    def test_a_blocking_security_finding_resets_the_metadata_rounds_with_the_turn(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage, archive, head, slot = Path(tmp) / "review", Path(tmp) / "coaching", "d" * 40, "window"
            packet = dict(issue=None, pr=12, head=head, slot=slot, blockAtLevel="R2")
            action = dict(issue=None, pr=12, head=head, stage="security", slot=slot, status="settled",
                          disposition="revision-required", evidence=save_bytes(storage, canonical(packet)))
            finding = dict(level="R2", path="a.md", line=4, body="Remove it.")
            report = dict(issue=None, pr=12, head=head, evidence=action["evidence"], verdict="fail", findings=[finding])
            action["assessment"] = save_bytes(storage, canonical(report))
            job = dict(published=dict(pr=12, head=head), publishedFiles=["a.md"], metadataRounds=2, retryAt=5,
                       undelivered=["interrupted"], metadataFault=dict(round=2))
            state = dict(jobs={slot: job}, actions=dict(signed=action), stages={})
            changes = coaching_metadata.correction_from_security(
                state, slot, dict(action="signed", head=head, verdict="fail", review=9), storage, archive)
        self.assertEqual((changes["metadataFault"], changes["metadataRounds"], changes["undelivered"], changes["retryAt"]),
                         (None, 0, [], 0))
