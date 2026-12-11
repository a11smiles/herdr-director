"""A proposed Requirement split is accepted only when every criterion, Task and prerequisite keeps one owner."""
from copy import deepcopy
import unittest
from unittest.mock import patch

import test_requirement_split as base
from kit.runtime import requirement_split as split
from kit.runtime.dispatch import Refused
from kit.runtime.requirement_split import check_partition, pinned_writer, sibling_scopes, signed_siblings


class PartitionFixture(unittest.TestCase):
    setUp = base.SiblingFilingTests.setUp

    def partition(self, change=None, *, oversized=False, outcomes=None, context=None):
        report = deepcopy(self.report)
        context = deepcopy(context or self.context)
        if change:
            change(report, context)
        criteria = {row["criterion"]: row for row in report["criteria"]}
        names = ["Release the runner", "Keep the first signal"] if outcomes is None else outcomes
        return check_partition(context, report, criteria, names, oversized)


class CheckPartitionTests(PartitionFixture):
    def test_each_malformed_or_unsafe_assignment_is_refused_with_its_reason(self):
        groups = lambda report: report["requirementSplit"]
        table = [
            ("a Requirement split needs at least two", lambda r, c: r.update(requirementSplit=groups(r)[:1])),
            ("a Requirement split needs at least two", lambda r, c: r.update(requirementSplit="x")),
            ("needs an outcome, criteria and direct Tasks", lambda r, c: groups(r)[0].update(extra=1)),
            ("distinct observable outcome", lambda r, c: groups(r)[0].update(outcome=" ")),
            ("distinct observable outcome", lambda r, c: groups(r)[1].update(outcome=groups(r)[0]["outcome"].upper())),
            ("invalid criterion assignment", lambda r, c: groups(r)[0].update(criteria=[])),
            ("invalid Task assignment", lambda r, c: groups(r)[0].update(tasks="3")),
            ("unknown or repeated Task", lambda r, c: groups(r)[0].update(tasks=[99])),
            ("unknown or repeated criterion", lambda r, c: groups(r)[1].update(criteria=[1, 2, 3])),
            ("exceeds ten direct Tasks", lambda r, c: (c["tasks"].extend(dict(number=n, criteria=[]) for n in range(5, 15)), groups(r)[0].update(tasks=[3] + list(range(5, 15))))),
            ("assign every original criterion and every direct Task", lambda r, c: groups(r)[1].update(criteria=[2])),
            ("each independently observed outcome needs its named sibling", lambda r, c: groups(r)[0].update(outcome="Another")),
            ("supporting work cannot duplicate an original delivery criterion",
             lambda r, c: groups(r).__setitem__(slice(None), [dict(outcome="Release the runner", criteria=[1, 2, 3], tasks=[3]),
                                                             dict(outcome="Keep the first signal", criteria=[], tasks=[4], supports=[
                                                                 dict(original=2, task=4, criterion=1)])])),
        ]
        for message, change in table:
            with self.subTest(message):
                with self.assertRaisesRegex(Refused, message):
                    self.partition(change)
        with self.assertRaisesRegex(Refused, "no measured reason to split"):
            self.partition(outcomes=["Only one"])
        accepted = self.partition()
        self.assertEqual((accepted["feature"], accepted["source"], len(accepted["groups"])), (1, 2, 2))
        self.assertEqual(self.partition(outcomes=["Only one"], oversized=True)["source"], 2)

    def test_supporting_scope_prerequisites_and_iteration_capacity_are_preserved(self):
        def supporting(**ref):
            def change(report, context):
                context["tasks"][1]["criteria"] = ["Back it up.", "Keep the first signal after restart."]
                report["requirementSplit"][:] = [
                    dict(outcome="Release the runner", criteria=[1, 2, 3], tasks=[3]),
                    dict(outcome="Keep the first signal", criteria=[], tasks=[4], supports=[dict(original=2, task=4, criterion=1)])]
                report["requirementSplit"][1]["supports"][0].update(ref)
            return change
        for label, ref, message in (("shape", dict(extra=1), "must cite a written Task criterion"),
                                    ("bad type", dict(task="4"), "must cite a written Task criterion"),
                                    ("unowned", dict(original=1), "unowned or unrelated Task criterion"),
                                    ("range", dict(criterion=9), "unowned or unrelated Task criterion")):
            with self.subTest(label), self.assertRaisesRegex(Refused, message):
                self.partition(supporting(**ref))
        with self.assertRaisesRegex(Refused, "supporting sibling needs existing Task criteria"):
            self.partition(lambda r, c: r["requirementSplit"][0].update(supports=[]))
        def lost(report, context):
            supporting()(report, context)
            report["requirementSplit"][1]["supports"] = [dict(original=2, task=4, criterion=2)]
        with self.assertRaisesRegex(Refused, "unowned or unrelated|lost its supporting|keep its direct"):
            self.partition(lost)
        def prerequisite(report, context):
            context["tasks"][1]["dependencies"] = [dict(rule="same-parent-peer", number=3, repository="O/R")]
        with self.assertRaisesRegex(Refused, "invalidate a native Task prerequisite"):
            self.partition(prerequisite)
        def capacity(report, context):
            context["capacity"] = dict(durationDays=1)
        with patch.object(split, "dependency_fit", return_value=dict(longestKnownMinutes=24 * 60 + 1)), \
                self.assertRaisesRegex(Refused, "exceeds its measured iteration duration"):
            self.partition(capacity)
        with patch.object(split, "dependency_fit", return_value=dict(longestKnownMinutes=None)):
            self.assertEqual(self.partition(capacity)["source"], 2)


class SiblingScopeTests(PartitionFixture):
    def test_sibling_bodies_copy_the_original_text_and_refuse_text_that_would_change(self):
        context = deepcopy(self.context)
        partition = self.partition()
        scopes = sibling_scopes(context, partition)
        self.assertEqual([s["originalCriteria"] for s in scopes], [[1], [2, 3]])
        self.assertEqual((scopes[0]["existing"], scopes[1]["existing"]), (2, None))
        support = dict(partition, groups=[dict(outcome="Release the runner", criteria=[1, 2, 3], tasks=[3]),
                                          dict(outcome="Back it up", criteria=[], tasks=[4],
                                               supports=[dict(original=2, task=4, criterion=1)])])
        scopes = sibling_scopes(context, support)
        self.assertEqual(scopes[1]["supports"][0]["task"], 4)
        self.assertIn("Task #4 criterion 1", scopes[1]["body"])
        context["requirement"]["criteria"][0] = "Line one\nline two"
        with self.assertRaisesRegex(Refused, "changed the original acceptance text"):
            sibling_scopes(context, partition)

    def test_a_pinned_writer_must_belong_to_the_same_project_and_descend_from_the_reviewed_revision(self):
        calls = []
        def git(root, *args):
            calls.append(args)
            return "other" if args[0] == "rev-parse" else ""
        source = dict(root="/clone", slug="o/r", branch="main")
        same = dict(source)
        self.assertIs(pinned_writer(same, "other", git), same)
        self.assertEqual([c[0] for c in calls], ["rev-parse"])
        with patch("kit.runtime.config.project_binding", return_value=dict(slug="o/r", branch="main")):
            pinned = pinned_writer(dict(source), "wanted", git)
        self.assertEqual(pinned["slug"], "o/r")
        self.assertIn(("checkout", "--detach", "wanted"), calls)
        with patch("kit.runtime.config.project_binding", return_value=dict(slug="x/y", branch="main")), \
                self.assertRaisesRegex(Refused, "different project"):
            pinned_writer(dict(source), "wanted", git)
