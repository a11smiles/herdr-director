import unittest

from kit.runtime.train_bisect import next_probe


class TrainCulpritTests(unittest.TestCase):
    def test_a_failing_default_branch_or_an_unreproducible_commit_prevents_blaming_a_train_member(self):
        cases = [
            (["main", "member"], {"0": dict(passed=False, evidence="baseline"), "1": dict(passed=False, evidence="member-check")},
             dict(next="failure-predates-selection", evidence="baseline")),
            (["same", "same"], {"0": dict(passed=True, evidence="first"), "1": dict(passed=False, evidence="second")},
             dict(next="failure-not-reproducible", evidence="second")),
        ]
        for commits, observed, expected in cases:
            with self.subTest(expected=expected["next"]):
                self.assertEqual(next_probe(commits, observed), expected)

    def test_resuming_a_partially_measured_train_checks_the_missing_boundary_then_identifies_the_member(self):
        commits = ["base", "first", "second", "third", "fourth"]
        observed = {"0": dict(passed=True, evidence="base check"), "2": dict(passed=True, evidence="second check"),
                    "4": dict(passed=False, evidence="fourth check")}
        self.assertEqual(next_probe(commits, observed), dict(next="probe", index=3))
        observed["3"] = dict(passed=False, evidence="third check")
        self.assertEqual(next_probe(commits, observed),
                         dict(next="identified", index=3, passing="second check", failing="third check"))
