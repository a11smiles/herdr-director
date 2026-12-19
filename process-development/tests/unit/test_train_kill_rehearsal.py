"""A broker cut off inside a train step: the broker that takes up its journal ends where an uninterrupted run ends.

Each case names the point where the first broker dies. The point lies after the hosted write of its step and before
the journal records it, the place where a second broker could write twice or lose the step. The world, its writers
and what is shipped code and what is played are described in train_kill_world.
"""
import tempfile
import unittest

from train_kill_world import play


class KillMidStep(unittest.TestCase):
    def ended(self, cuts=(), **scenario):
        with tempfile.TemporaryDirectory() as root:
            world = play(root, cuts=cuts, **scenario)
            return world, world.outcome()

    def rehearse(self, cases, **scenario):
        whole, wanted = self.ended(**scenario)
        self.assertEqual(wanted["train"]["state"], "MERGED", whole.refused)
        self.assertEqual({job["state"] for job in wanted["jobs"].values()}, {"complete"})
        for step, cuts in cases.items():
            with self.subTest(step=step, cuts=cuts):
                world, got = self.ended(cuts, **scenario)
                self.assertEqual((world.cuts, world.boots), ([], 1 + len(cuts)), "every cut was reached and a new broker started")
                self.assertEqual(world.writes, whole.writes, "each hosted write and each worker turn happened once")
                self.assertEqual(got, wanted, "the journal and the hosted project end as in the uninterrupted run")
        return whole

    def test_a_build_cut_off_in_any_step_is_taken_up_and_published_once(self):
        whole = self.rehearse({
            "assemble": ["assemble"], "build": ["build"], "publish build, branch pushed": ["publish:build:pushed"],
            "publish build, draft opened": ["publish:build:written"], "build metadata": ["metadata:build"],
            "build provenance": ["provenance"]})
        self.assertEqual([kind for kind, *_ in whole.writes][:3], ["push", "create", "metadata"])

    def test_a_promotion_cut_off_in_any_step_is_taken_up_and_merges_the_same_train(self):
        self.rehearse({
            "matrix": ["matrix"], "principal review": ["principal"], "publish findings": ["metadata:findings"],
            "final description": ["final"], "final provenance": ["provenance#2"], "mark ready": ["ready"],
            "hosted validation wait": ["validation"], "merge": ["merge"], "merge, first status": ["status"],
            "merge, last status": ["status#2"], "post-merge reconciliation": ["merge", "reconcile"]})
        # The first hosted validation fails: it is run again once, whichever broker sees the failure.
        failing = self.rehearse({"validation re-run": ["rerun"], "wait for the re-run": ["validation#2"]},
                                validation=("failure", "success"))
        self.assertEqual([kind for kind, *_ in failing.writes].count("rerun"), 1)
        # No member needs a principal review: the same steps without the findings.
        self.rehearse({"matrix": ["matrix"], "final description": ["final"], "merge": ["merge"]}, risk="R0")

    def test_a_rebuild_on_a_moved_base_cut_off_in_any_step_keeps_its_metadata_and_merges(self):
        cases = {"matrix, base moved": ["matrix"], "assemble": ["assemble#2"], "build": ["build#2"],
                 "publish build, branch pushed": ["publish:promotion:pushed"],
                 "publish build, description written": ["publish:promotion:written"],
                 "rebuilt metadata": ["metadata:promotion"], "matrix of the rebuilt train": ["matrix#2"],
                 "publish findings": ["metadata:findings"], "final description": ["final"], "merge": ["merge"]}
        whole = self.rehearse(cases, base_moves=True)
        self.assertEqual(whole.status, {1: "Merged", 2: "Merged", 3: "Merged"}, "the member that joined at the rebuild rides it")
        # Without a principal review nothing but the metadata step writes the block the final description needs.
        self.rehearse({key: cases[key] for key in ("publish build, description written", "rebuilt metadata")},
                      base_moves=True, risk="R0")


if __name__ == "__main__":
    unittest.main()
