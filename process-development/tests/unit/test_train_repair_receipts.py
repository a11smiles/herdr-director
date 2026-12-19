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

    def test_a_member_a_promotion_rebuild_left_out_for_a_conflict_is_found_in_the_promotions_record(self):
        from kit.runtime.review_repair import conflict_reference
        cfg = dict(witness=str(self.witness))
        rebuilt = self.witness.with_suffix(".matrix-evidence")
        kept = dict(pr=441, head="b" * 40)
        build = dict(train=self.record["train"], head="c" * 40, included=[self.pull, kept], dropped=[])
        again = dict(build, head="d" * 40, included=[kept], dropped=[dict(self.drop, against_pr=441)])
        def published(storage, record):
            return dict(pr=7, branch=record["train"], head=record["head"], record=save_bytes(storage, canonical(record)))
        jobs = {"o/r/train-build/2026-12-09T01:00:00+00:00": dict(job="train-build", state="complete",
                                                                  publication=published(self.storage, build)),
                "o/r/train-promotion/2026-12-09T01:30:00+00:00": dict(job="train-promotion", state="reserved",
                    publication=dict(published(rebuilt, again), promotion=True))}
        found = published_conflicts(cfg, dict(jobs=jobs), [self.pull, kept])
        self.assertEqual(list(found), [(440, self.pull["head"])], "the member the rebuild kept is no conflict")
        rejection = found[(440, self.pull["head"])]
        self.assertEqual((rejection["drop"]["against_pr"], rejection["train"]), (441, self.record["train"]))
        self.assertEqual(conflict_reference(self.storage, rejection)["revision"], "d" * 40)
        # A later build that takes the pull request again is the newest word on it.
        jobs["o/r/train-build/2026-12-09T02:00:00+00:00"] = dict(job="train-build", state="complete",
                                                                 publication=published(self.storage, dict(build, head="e" * 40)))
        self.assertEqual(published_conflicts(cfg, dict(jobs=jobs), [self.pull]), {})
        # A promotion that only observed its train holds no record of its own.
        jobs = {"o/r/train-promotion/2026-12-09T01:30:00+00:00": dict(job="train-promotion", state="reserved")}
        self.assertEqual(published_conflicts(cfg, dict(jobs=jobs), [self.pull]), {})

    def test_inventory_only_empty_train_does_not_authorize_repair(self):
        _, conflicts = self.collect(dict(branch=self.record["train"], prs=[], prior=None))
        self.assertEqual(conflicts, {})

    def test_a_drop_carried_from_an_earlier_run_is_not_a_new_repair(self):
        self.record["dropped"] = [dict(self.drop, run="old")]
        result = dict(exit=0, pr=None, pushed=False, problems=[], dropped=[])
        _, conflicts = self.collect(dict(record=self.record, result=result))
        self.assertEqual(conflicts, {})
