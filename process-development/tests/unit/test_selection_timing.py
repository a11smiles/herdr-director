"""A selection pass reads once what its Tasks share, and says where a slow step spent its seconds."""
import json
import unittest
from unittest.mock import Mock, patch

from kit.runtime import iteration_fit, pass_reads, requirement_size, step_clock, tracker
from kit.runtime.pass_reads import during, once

BINDING = dict(slug="o/r", project=dict(tracker=dict(number=5, owner="o", iterationField="Iteration", statusField="Status")))


def gh(answer):
    return Mock(returncode=0, stdout=json.dumps(answer), stderr="")


class PassReads(unittest.TestCase):
    def setUp(self):
        self.addCleanup(pass_reads.MEMO.clear)
        self.addCleanup(step_clock.SPENT.clear)

    def test_what_the_tasks_of_one_requirement_share_is_read_once_inside_a_pass_and_always_outside_one(self):
        measure = Mock(side_effect=lambda: {"tasks": [1, 2]})
        inside = during(lambda: [once("size", BINDING, 2, tracker.query, measure) for _ in range(3)])()
        self.assertEqual((measure.call_count, inside[0], inside[2]), (1, {"tasks": [1, 2]}, {"tasks": [1, 2]}))
        inside[0]["tasks"].append(9)    # a copy each time: the caller's change reaches nobody else
        self.assertEqual(once("size", BINDING, 2, tracker.query, measure), {"tasks": [1, 2]})
        self.assertEqual(measure.call_count, 2)
        # another reader (a test's, a rehearsal's) is never given a shared answer
        during(lambda: [once("size", BINDING, 2, object(), measure) for _ in range(2)])()
        self.assertEqual(measure.call_count, 4)

    def test_sibling_tasks_of_one_requirement_are_sized_by_one_read_of_it_in_a_pass(self):
        answer = {"data": {"repository": {"nameWithOwner": "o/r", "issue": {"number": 0, "issueType": {"name": "Task"},
                                                                          "parent": {"number": 2, "issueType": {"name": "Requirement"},
                                                                                     "repository": {"nameWithOwner": "o/r"}}}}}}
        def ask(argv, **_):
            number = int(argv[argv.index("-F") + 1].split("=")[1])
            return gh(dict(data=dict(repository=dict(answer["data"]["repository"], issue=dict(answer["data"]["repository"]["issue"], number=number)))))
        size = Mock(return_value={"tasks": [3, 4], "requirement": 2})
        with patch.object(requirement_size, "requirement_size", size), patch.object(tracker.subprocess, "run", side_effect=ask):
            during(lambda: [requirement_size.task_sizing(BINDING, n, read=tracker.query) for n in (3, 4)])()
            self.assertEqual(size.call_count, 1)
            [requirement_size.task_sizing(BINDING, n, read=tracker.query) for n in (3, 4)]
        self.assertEqual(size.call_count, 3)


class BoardAndClock(unittest.TestCase):
    def setUp(self):
        self.addCleanup(pass_reads.MEMO.clear)
        self.addCleanup(step_clock.SPENT.clear)

    def test_the_boards_pages_are_read_once_for_every_requirement_of_a_pass(self):
        with patch.object(tracker.subprocess, "run", return_value=gh({"id": "P"})) as run:
            def two_requirements():
                for _ in range(2):
                    iteration_fit.shared(BINDING, tracker.query)(["project", "view", "5"])
            during(two_requirements)()
            self.assertEqual(run.call_count, 1)
            two_requirements()
        self.assertEqual(run.call_count, 3)

    def test_nothing_is_warmed_outside_a_pass_or_for_another_reader(self):
        with patch.object(iteration_fit.threading, "Thread") as thread:
            iteration_fit.warm_board(BINDING, tracker.query)
            during(lambda: iteration_fit.warm_board(BINDING, object()))()
            thread.assert_not_called()
            during(lambda: [iteration_fit.warm_board(BINDING, tracker.query) for _ in range(2)])()
        self.assertEqual(thread.call_count, 1)

    def test_a_github_read_charges_its_seconds_and_the_words_name_where_they_went(self):
        before = step_clock.snapshot()
        with patch.object(tracker.subprocess, "run", return_value=gh({"id": "P"})):
            tracker.query(["project", "view", "5"])
        spent = step_clock.since(before)
        self.assertEqual(list(spent), ["GitHub reads"])
        step_clock.charge("programs", 2.5)
        self.assertEqual(step_clock.words(step_clock.since(before)).split(", ")[0].endswith("1 GitHub reads"), True)
        self.assertIn("2 s in 1 programs", step_clock.words(step_clock.since(before)))
        self.assertEqual(step_clock.words({}), "no time in reads")


if __name__ == "__main__":
    unittest.main()
