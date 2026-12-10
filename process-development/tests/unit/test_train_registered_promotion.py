import unittest
from unittest.mock import patch

from kit.runtime.dispatch import Refused
from kit.runtime.train_bisect import registered_promotion


class RegisteredPromotionTests(unittest.TestCase):
    record = {"train": "train/night", "head": "a" * 40, "base": "b" * 40}

    def promotion(self):
        return {
            "job": "train-promotion", "state": "running",
            "next": "resolve-matrix-failures", "preparation": {"matrix": "current"},
            "promotion": {"branch": self.record["train"],
                          "train": {"head": self.record["head"], "base": self.record["base"]}},
        }

    def select(self, jobs):
        with patch("kit.runtime.cli.broker_request", return_value={"state": {"jobs": jobs}}) as broker:
            try:
                return registered_promotion({"slug": "owner/project"}, self.record)
            finally:
                broker.assert_called_once_with("owner/project", "state")

    def test_selects_only_the_active_promotion_for_this_train_and_exact_revisions(self):
        current = self.promotion()
        jobs = {"current": current}
        for key, value in (("head", "c" * 40), ("base", "d" * 40)):
            stale = self.promotion()
            stale["promotion"]["train"][key] = value
            jobs[key] = stale
        other_branch = self.promotion()
        other_branch["promotion"]["branch"] = "train/earlier"
        jobs.update(branch=other_branch, complete=dict(current, state="complete"),
                    assembly=dict(current, job="train-assembly"), queued=dict(current, next="wait"))
        state, train, preparation = self.select(jobs)
        self.assertEqual((state["jobs"], train, preparation),
                         (jobs, current["promotion"]["train"], current["preparation"]))

    def test_refuses_to_bisect_without_a_unique_matching_promotion(self):
        for jobs in ({}, {"one": self.promotion(), "two": self.promotion()}):
            with self.subTest(slots=list(jobs)), self.assertRaisesRegex(Refused, "one matching active promotion"):
                self.select(jobs)
