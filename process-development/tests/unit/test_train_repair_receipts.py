import tempfile
import unittest
from pathlib import Path

from kit.runtime.authority import canonical
from kit.runtime.plans import save_bytes
from kit.runtime.review_repair import published_conflicts


class EmptyTrainRepairTests(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.witness = Path(area.name) / "head"
        self.storage = self.witness.with_suffix(".build-evidence")
        self.pull = dict(pr=440, head="a" * 40)
        self.drop = dict(self.pull, reason="conflict", files=["docs/data-model.md"],
                         against_pr=None, run="new")
        self.record = dict(train="train/2026-12-09-0130", included=[], dropped=[self.drop])

    def collect(self, payload):
        digest = save_bytes(self.storage, canonical(payload))
        job = dict(job="train-build", state="complete", result="empty-train", receipt=digest,
                   assembly=save_bytes(self.storage, canonical(dict(run="new", record=self.record))))
        conflicts = published_conflicts(dict(witness=str(self.witness)), dict(jobs={"slot":job}), [self.pull])
        return digest, conflicts

    def test_all_members_dropped_still_authorizes_the_confirmed_conflict(self):
        result = dict(exit=0, pr=None, pushed=False, problems=[],
                      dropped=[dict(pr=440, reason="conflict", issue=413, result="commented")])
        digest, conflicts = self.collect(dict(record=self.record, result=result))
        self.assertEqual(conflicts, {(440,self.pull["head"]):dict(record=digest, train=self.record["train"],
                                                                  drop=self.drop)})

    def test_inventory_only_empty_train_does_not_authorize_repair(self):
        _, conflicts = self.collect(dict(branch=self.record["train"], prs=[], prior=None))
        self.assertEqual(conflicts, {})

    def test_a_drop_carried_from_an_earlier_run_is_not_a_new_repair(self):
        self.record["dropped"] = [dict(self.drop, run="old")]
        result = dict(exit=0, pr=None, pushed=False, problems=[], dropped=[])
        _, conflicts = self.collect(dict(record=self.record, result=result))
        self.assertEqual(conflicts, {})
