"""coaching_publish.publish_review: the signed, independently approved review is published once under a fence."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import coaching_publish as cp
from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from kit.runtime.plans import save_bytes
from test_effects import MemoryStore


class PublishReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        witness = Path(temp.name) / "head"
        self.archive = witness.with_suffix(".coaching-evidence")
        report = dict(delivery=dict(files=["a.md"]))
        packet = dict(delivery=dict(files=["a.md"]))
        self.store = MemoryStore()
        self.store.state.update(owner=dict(machine="m"), project="r", actions=dict(act={}),
                                jobs=dict(slot=dict(state="reviewed", qaDisposition="approved", action="act",
                                                    assessment=save_bytes(self.archive, canonical(report)),
                                                    evidence=save_bytes(self.archive, canonical(packet)))))
        self.director = Mock(cfg=dict(witness=str(witness), machine="m", project="r", worktree="/w"), store=self.store)
        self.publish = Mock(return_value=dict(pr=3, head="h"))

    def job(self):
        return self.store.state["jobs"]["slot"]

    def run_review(self, enabled=True, **kw):
        with patch.object(cp, "prepare_publication", return_value=dict(base="main")) as prep, \
                patch.object(cp, "project_binding", return_value=dict(slug=kw.pop("slug", "r"))):
            result = cp.publish_review(self.director, "slot", lambda: enabled, read=Mock(), publish=self.publish)
        self.prep = prep
        return result

    def test_an_approved_review_records_its_intent_then_publishes_and_moves_to_checking(self):
        self.assertEqual(self.run_review(), dict(pr=3, head="h"))
        job = self.job()
        self.assertEqual((job["state"], job["published"]), ("checking-publication", dict(pr=3, head="h")))
        self.assertEqual((job["publicationIntent"], job["publishedFiles"]), (dict(base="main"), ["a.md"]))
        self.prep.assert_called_once()
        self.assertEqual(self.publish.call_args.args[1], dict(base="main"))
        # a review that already moved on returns its earlier publication without publishing again
        self.publish.reset_mock()
        self.assertEqual(self.run_review(), dict(pr=3, head="h"))
        self.publish.assert_not_called()

    def test_a_review_without_approval_or_ownership_publishes_nothing(self):
        self.assertIsNone(self.run_review(enabled=False))
        self.job()["qaDisposition"] = "rejected"
        with self.assertRaisesRegex(Refused, "independent approval"):
            self.run_review()
        self.job()["qaDisposition"] = "approved"
        self.job()["publicationIntent"] = dict(base="main")
        with self.assertRaisesRegex(Refused, "destination differs"):
            self.run_review(slug="other")
        self.publish.assert_not_called()
        self.store.state["owner"] = dict(machine="x")
        self.assertIsNone(self.run_review())

    def test_a_lost_race_is_retried_and_a_permanently_busy_journal_is_reported(self):
        self.job()["publicationIntent"] = dict(base="main")
        real = self.store.append
        attempts = []

        def append(base, state):
            attempts.append(base)
            if len(attempts) < 3:
                raise Conflict()
            return real(base, state)
        self.store.append = append
        self.run_review()
        self.assertEqual((len(attempts), self.job()["state"]), (3, "checking-publication"))
        self.job().update(state="reviewed")
        self.store.append = Mock(side_effect=Conflict())
        with self.assertRaisesRegex(Conflict, "changed concurrently"):
            self.run_review()
        # an intent that changed while publishing trips the fence before anything is recorded
        self.store.append = real
        self.publish.side_effect = lambda *a, fence, **k: (self.job().update(publicationIntent=dict(base="moved")), fence())
        with self.assertRaisesRegex(Refused, "lost its owner or signed review"):
            self.run_review()
