"""A finding is one list line of the Not Ready comment; its sub-points are continuation lines that start with no list
marker, so the review queue counts the finding once."""
import importlib.util
from pathlib import Path
import unittest

from kit.runtime import delivery_publish

HEAD = "a" * 40


def counted(text):
    path = Path(delivery_publish.__file__).parents[1]/"scripts"/"review-queue.py"
    spec = importlib.util.spec_from_file_location("review_queue",path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    comment = [dict(createdAt="2026-12-22T10:00:00Z",url="u",
                    body=text+"\n<!-- review-verdict head=%s verdict=Not Ready at=2026-12-22T10:00:00Z -->\n" % HEAD)]
    marker,_ = module.last_review(comment,"Not Ready")
    return len(marker["findings"])


class FindingCountTests(unittest.TestCase):
    def test_a_finding_with_three_sub_points_counts_once_and_two_findings_count_twice(self):
        one = "The record is stale in three places:\n- row typecheck says BLOCKED\n* row lint says BLOCKED\n1. gate G17 says pending"
        text = delivery_publish.verdict_comment(dict(findings=[one],checks=["Verified the head."]))
        self.assertEqual(counted(text),1)
        two = delivery_publish.verdict_comment(dict(findings=[one,"- Criterion 4 is not shown.\n  - evidence missing"],checks=["Verified."]))
        self.assertEqual(counted(two),2)

    def test_the_sub_points_stay_in_the_comment_as_indented_continuation_lines(self):
        text = delivery_publish.verdict_comment(dict(findings=["Stale rows:\n- typecheck\n- lint"],checks=["Verified."]))
        lines = text.splitlines()
        self.assertEqual(lines[:2],["Findings:","- Stale rows:"])
        self.assertTrue(all(line.startswith("  ") and not line.strip().startswith(("-","*")) for line in lines[2:4]))
        self.assertIn("typecheck",lines[2])


class CheckLinesTests(unittest.TestCase):
    def test_a_check_line_that_starts_with_a_dash_is_not_a_finding(self):
        text = delivery_publish.verdict_comment(dict(findings=["Criterion 4 is not shown."],
                                                     checks=["- Ran the unit tests on the head.","* Read the diff.","1. Verified the head."]))
        self.assertEqual(counted(text),1)
        self.assertEqual(counted("Findings:\n- one\n- two\n\nChecks:\n- ran it\n"),2)
        self.assertEqual(counted("- legacy one\n- legacy two\n"),2)
