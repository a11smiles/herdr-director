"""End to end: the promotion of a merged train reconciles Tasks whose delivered change the process republished
(runtime/promotion.py stamp_promotion, through the service's advance_slot with the real observe and reconcile steps and
scripts/train-promote.py --reconcile-only), against the GitHub stub with a real git origin."""
import json
import os
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from kit.runtime import promotion
from kit.runtime.config import project_binding
from kit.runtime.dispatch import Refused
from tests.e2e_project import TrainBoard, AUTOMATION

SLOT = "o/r/train-promotion/2026-12-22T06:30:00+00:00"


class MergedTrain(TrainBoard):
    def merged_train(self):
        train, members = self.board()
        env = dict(os.environ, **self.gh.env())
        for argv in (["pr", "ready", str(train), "-R", "o/r"],
                     ["pr", "merge", str(train), "-R", "o/r", "--merge", "--match-head-commit", self.gh.model()["branches"]["train/2026-12-22-0130"]["sha"]]):
            subprocess.run(["gh", *argv], env=env, check=True, capture_output=True)
        self.members = members
        return train

    def advance(self, tasks):
        """One pass of the promotion service over the slot, the real observe and reconcile; the journal keeps `tasks`."""
        state = self.store.state
        state["jobs"] = {SLOT: dict(job="train-promotion", slot=SLOT, state="reserved", epoch=1)}
        state["tasks"] = tasks
        state["actions"] = {"act": dict(head="e" * 40)}          # the delivered head, older than any the process published later
        binding = project_binding(str(self.root))
        witness = self.tmp / "witness"
        service = promotion.PromotionService(dict(worktree=str(self.root), witness=str(witness), machine="m"), self.store, lambda: True)
        self.addCleanup(service.close)
        with open(self.tmp / "lock", "a+b") as lock:
            run = SimpleNamespace(seam=SimpleNamespace(observe=promotion.observe_train, reconcile=promotion.reconcile_train),
                                  binding=binding, slot=SLOT, lock=lock, state=dict(state, epoch=1))
            with self.quiet():
                return service.advance_slot(run)

    def task(self, head, **extra):
        return {"launchAdmission": {"writeFiles": ["f3.txt"]}, "artifact": "act", "publication": dict(pr=self.members[0][0], head=head),
                **extra}

    def test_a_head_the_process_published_after_delivery_is_the_merged_head_and_the_claims_are_released(self):
        self.merged_train()
        member_head = self.members[0][1]
        self.advance({"3": self.task(member_head)})
        record = self.store.state["jobs"][SLOT]
        self.assertEqual((record["state"], record["promotion"]["train"]["merge"] is not None), ("complete", True))
        self.assertTrue(self.store.state["tasks"]["3"]["claimReleases"])
        self.assertEqual(self.store.state["tasks"]["3"]["launchAdmission"].get("writeFiles", []), [])
        # reading and reconciling a merged train writes the Merged status of the ready Tasks and nothing else
        self.assertEqual({self.gh.model()["project"]["items"][str(n)]["status"] for n in (3, 4, 5)}, {"Merged"})

    def test_another_head_published_after_delivery_is_refused_and_nothing_is_released(self):
        self.merged_train()
        with self.assertRaisesRegex(Refused, "verified PR differs from the claimed task's delivered head"):
            self.advance({"3": self.task("d" * 40)})
        self.assertEqual(self.store.state["jobs"][SLOT]["state"], "reserved")
        self.assertNotIn("claimReleases", self.store.state["tasks"]["3"])


if __name__ == "__main__":
    unittest.main()
