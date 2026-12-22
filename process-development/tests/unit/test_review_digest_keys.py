"""A new review of a Requirement is triggered by what the review judges, and by nothing the process itself writes or measures."""
import unittest
from copy import deepcopy

from kit.runtime.analyst import BRIEF
from kit.runtime.planning_filing import atomic_item
from kit.runtime.requirement_context import same_writing


def context():
    task = lambda n: dict(number=n, title=f"T{n}", state="open", outcomes=["o"], criteria=["Does it."], budget=dict(status="missing", observations=[]),
                          decisionContext=["- Budget: unmeasured\n- Lane: tools"], ownerComments=[], dependencies=[])
    return dict(repository="o/r", checkConflicts=True, decisionOwner="owner", feature=dict(number=1, ownerComments=[]),
                requirement=dict(number=2, criteria=["Show it."], ownerComments=[]), tasks=[task(7), task(8)],
                questions=[dict(number=5, body="?", resolved=False, ownerComments=[])],
                size=dict(requirement=2, iteration="i", tasks=[7, 8], questions=1, proposedCount=2, overLimit=False,
                          otherIteration=[], placementDecision=None, ready=True))


class DigestKeyTests(unittest.TestCase):
    def test_what_the_process_writes_or_measures_asks_no_new_review(self):
        before = context()
        for label, change in [
                ("budget line", lambda c: c["tasks"][0].update(decisionContext=["- Budget: 30 minutes\n- Lane: tools"], budget=dict(status="reported"))),
                ("size measures", lambda c: c["size"].update(proposedCount=3, overLimit=True, ready=False)),
                ("process comment", lambda c: c["requirement"].update(ownerComments=[dict(id=1, body="<!-- process-requirement-note -->")])),
                ("workload", lambda c: c.update(workload=dict(cycle=None)))]:
            now = deepcopy(before)
            change(now)
            with self.subTest(label):
                self.assertTrue(same_writing(before, now))

    def test_what_the_review_judges_asks_a_new_review(self):
        before = context()
        for label, change in [
                ("Task criteria", lambda c: c["tasks"][0].update(criteria=["Does it differently."])),
                ("Requirement criteria", lambda c: c["requirement"].update(criteria=["Show it twice."])),
                ("Task set", lambda c: c["tasks"].pop()),
                ("a dependency edge, which dependency-conflict gaps judge", lambda c: c["tasks"][0].update(dependencies=[dict(number=8, repository="o/r")])),
                ("an owner's answer", lambda c: c["questions"][0].update(ownerComments=[dict(id=9, body="Yes.")])),
                ("iteration placement", lambda c: c["size"].update(otherIteration=[8])),
                ("decision context other than the budget", lambda c: c["tasks"][0].update(decisionContext=["- Budget: unmeasured\n- Lane: other"]))]:
            now = deepcopy(before)
            change(now)
            with self.subTest(label):
                self.assertFalse(same_writing(before, now))


class BriefRulesTests(unittest.TestCase):
    def test_the_brief_states_the_output_rules_the_validator_enforces_and_its_own_example_passes_it(self):
        for part in ('exactly the keys title, body, covers', 'at most 256 characters', '"### Outcome"', '- [ ] 1. <result>',
                     'The words "and"', 'one entry for each unowned', 'never its text', 'exactly {"issue":<number>,"criterion":<number>,"quote"',
                     "the Requirement's written criteria win", "the later recorded owner statement wins"):
            self.assertIn(part, BRIEF)
        self.assertEqual(atomic_item(dict(title="Pricing page states per athlete per month",
                                          body="### Outcome\nThe built Pricing page names its unit.\n\n### Acceptance criteria\n\n- [ ] 1. Given the built "
                                               "Pricing page, when its text is read, then it says \"per athlete per month\".")).count("then"), 1)


if __name__ == "__main__":
    unittest.main()
