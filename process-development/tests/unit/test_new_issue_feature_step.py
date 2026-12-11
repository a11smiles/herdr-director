import contextlib
import datetime
import io
import unittest
from unittest.mock import patch

from test_new_issue_options import load_new_issue
from test_new_issue_remote import iteration


class NewIssueFeatureStepTests(unittest.TestCase):
    """The steps after the Created line: set the Iteration, follow the Feature, link, and name what is left to do."""
    def setUp(self):
        self.n = load_new_issue(self)
        self.status = self.n["set_status"]
        self.Failure = self.status.Failure
        self.ordered = [iteration(k) for k in range(1, 6)]
        self.field = {"id": "FIELD", "configuration": {"iterations": self.ordered, "completedIterations": []}}
        self.follow = self.n["Follow"](9, "MVP3", self.ordered, self.field)
        self.Child = self.n["Child"]
        self.writes = []
        patcher = patch.dict(self.n["settle_feature"].__globals__,
                             set_iteration=lambda project, number, target: self.writes.append(("feature", number, target)),
                             set_item_iteration=lambda project, item, target: self.writes.append(("item", item, target)),
                             today=lambda: datetime.date(2026, 12, 9))
        patcher.start()
        self.addCleanup(patcher.stop)

    def children(self, own="MVP3", item="FI", requirements=(), questions=()):
        return self.n["Children"](own, list(requirements), list(questions), item)

    def stream(self, reads):
        reads = list(reads)
        return patch.dict(self.n["settle_feature"].__globals__, feature_children=lambda number: reads.pop(0))

    def test_the_feature_is_set_to_its_furthest_requirement_and_checked_by_a_fresh_read(self):
        settle = self.n["settle_feature"]
        child = lambda number, title: self.Child("example/project", number, title, "I%d" % number)
        new = child(50, "MVP4")
        with self.stream([self.children("MVP3", requirements=[child(1, "MVP2"), new]),
                          self.children("MVP4", requirements=[child(1, "MVP2"), new])]):
            children, furthest, unchanged = settle(50, "MVP4", self.follow, "PROJECT")
        self.assertEqual((furthest, unchanged), ("MVP4", False))
        self.assertEqual(self.writes, [("feature", 9, ("FIELD", "I4"))])
        self.writes.clear()
        with self.stream([self.children("MVP4", requirements=[new])]):
            self.assertEqual(settle(50, "MVP4", self.follow, "PROJECT")[1:], ("MVP4", True))
        self.assertEqual(self.writes, [])
        with self.stream([self.children("MVP4", requirements=[child(50, None)])]):
            self.assertEqual(settle(50, "MVP4", self.follow, "PROJECT")[1], "MVP4")  # the computed placement stands in
        with self.stream([self.children("MVP2", requirements=[self.Child("other/repo", 50, "MVP5", "x"), child(1, "MVP2")]),
                          self.children("MVP5", requirements=[self.Child("other/repo", 50, "MVP5", "x"), child(1, "MVP2")])]):
            self.assertEqual(settle(50, "MVP2", self.follow, "PROJECT")[1], "MVP5")  # another repository's #50 is not ours

    def test_a_feature_that_never_settles_off_the_project_or_in_the_current_iteration_is_refused(self):
        settle = self.n["settle_feature"]
        new = self.Child("example/project", 50, "MVP4", "I")
        with self.stream([self.children("MVP1", requirements=[new])] * 3), self.assertRaisesRegex(
                self.Failure, "Feature #9's Iteration is MVP1, its furthest Requirement's is MVP4 after 3 attempts"):
            settle(50, "MVP4", self.follow, "PROJECT")
        self.assertEqual(len(self.writes), 2)
        with self.stream([self.children(item=None, requirements=[new])]), self.assertRaises(self.n["FeatureOffProject"]) as off:
            settle(50, "MVP4", self.follow, "PROJECT")
        self.assertEqual(off.exception.furthest, "MVP4")
        current = self.Child("example/project", 50, "MVP1", "I")
        with self.stream([self.children("MVP3", requirements=[current])]), self.assertRaisesRegex(
                self.Failure, "furthest Requirement's iteration MVP1 is the current iteration"):
            settle(50, "MVP1", self.follow, "PROJECT")

    def test_a_question_follows_the_feature_unless_that_would_write_the_current_iteration(self):
        follow_question = self.n["follow_question"]
        question = self.Child("example/project", 70, "MVP1", "QI")
        self.assertTrue(follow_question(self.Child("example/project", 70, "MVP4", "QI"), self.follow, "MVP4", "PROJECT"))
        self.assertEqual(self.writes, [])
        with patch.dict(follow_question.__globals__, read_back=lambda number, repository: {"Iteration": "MVP4"}):
            self.assertFalse(follow_question(question, self.follow, "MVP4", "PROJECT"))
        self.assertEqual(self.writes, [("item", "QI", ("FIELD", "I4"))])
        with patch.dict(follow_question.__globals__, read_back=lambda number, repository: {"Iteration": None}), \
                self.assertRaisesRegex(self.Failure, "Question #70's Iteration reads back as none \\(backlog\\), expected MVP4"):
            follow_question(question, self.follow, "MVP4", "PROJECT")
        with self.assertRaisesRegex(self.Failure, "Question other/repo#70's furthest Requirement's iteration MVP1 is the current iteration"):
            follow_question(self.Child("other/repo", 70, None, "QI"), self.follow, "MVP1", "PROJECT")
        self.assertEqual((self.n["reference"](question), self.n["reference"](self.Child("other/repo", 5, None, None))),
                         ("#70", "other/repo#5"))

    def test_the_feature_step_prints_each_follow_and_names_questions_missing_from_the_project(self):
        step = self.n["furthest_feature"]
        outcome = self.n["Children"]("MVP3", [], [self.Child("example/project", 71, "MVP3", "Q1"),
                                                   self.Child("example/project", 72, "MVP1", "Q2")], "FI")
        out = io.StringIO()
        with patch.dict(step.__globals__, settle_feature=lambda *a: (outcome, "MVP3", True),
                        follow_question=lambda child, follow, furthest, project: child.iteration == furthest), \
                contextlib.redirect_stdout(out):
            self.assertEqual(step(50, "https://u/50", self.follow, "PROJECT", "MVP3"), 0)
        self.assertEqual(out.getvalue().splitlines(), [
            "#9 Iteration: MVP3 (rule: a Feature's iteration is its furthest Requirement's, MVP3; unchanged)",
            "#71 Iteration: MVP3 (rule: a Question's iteration is its parent's, #9; unchanged)",
            "#72 Iteration: MVP3 (rule: a Question's iteration is its parent's, #9)"])
        off = self.n["Children"]("MVP3", [], [self.Child("example/project", 73, None, None)], "FI")
        with patch.dict(step.__globals__, settle_feature=lambda *a: (off, "MVP3", False)), contextlib.redirect_stdout(io.StringIO()), \
                self.assertRaisesRegex(self.Failure, "Question #73 is not on project 2; #50 \\(https://u/50\\) was created and left open; add #73 to the project"):
            step(50, "https://u/50", self.follow, "PROJECT", "MVP3")
        def not_on_project(*args):
            raise self.n["FeatureOffProject"]("MVP4")
        with patch.dict(step.__globals__, settle_feature=not_on_project), \
                self.assertRaisesRegex(self.Failure, "Feature #9 is not on project 2; #50 .* set its Iteration to MVP4"):
            step(50, "https://u/50", self.follow, "PROJECT", "MVP4")

    def test_guarded_calls_name_the_created_issue_and_keep_a_rate_limit_a_rate_limit(self):
        guarded = self.n["guarded"]
        self.assertEqual(guarded(5, "u", "advice", lambda: 7), 7)
        for error, kind, text in ((self.Failure("down"), self.Failure, "down; #5 (u) was created and left open; advice"),
                                  (self.status.RateLimited("limit"), self.status.RateLimited, "limit; #5"),
                                  (KeyError("k"), self.Failure, "unexpected gh output: KeyError('k')")):
            def call():
                raise error
            with self.subTest(text=text), self.assertRaises(kind) as caught:
                guarded(5, "u", "advice", call)
            self.assertIs(type(caught.exception), kind)
            self.assertIn(text, str(caught.exception))
        self.assertIs(type(self.n["same_kind"](self.status.RateLimited("x"), "m")), self.status.RateLimited)

    def test_differences_after_the_create_are_printed_per_field_and_exit_three(self):
        conclude = self.n["conclude"]
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(conclude(5, "u", []), 0)
            self.assertEqual(conclude(5, "u", [("Labels", ["a"], ["b"]), ("Iteration", "MVP1", None)]), 3)
        lines = err.getvalue().splitlines()
        self.assertEqual(lines[0], "new-issue: #5 (u) Labels is b, expected a")
        self.assertEqual(lines[1], "new-issue: #5 (u) Iteration is none (backlog), expected MVP1")
        self.assertIn("edit Labels, Iteration on the issue", lines[2])

    def test_fields_are_checked_after_the_iteration_is_set_and_a_partial_create_is_read_back(self):
        check, partial_create = self.n["check_fields"], self.n["partial_create"]
        actual = {field: [] if field in ("Labels", "Blocked-by") else None for field in self.n["FIELDS"]}
        expected = dict(actual)
        sets = []
        with patch.dict(check.__globals__, set_iteration=lambda project, number, target: sets.append((project, number, target)),
                        read_back=lambda number, repository=None: actual), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(check(5, "u", expected, "P", ("F", "I")), 0)
            self.assertEqual(check(5, "u", expected, "P", None), 0)
            self.assertEqual(check(5, "u", dict(expected, Milestone="M"), "P", None), 3)
        self.assertEqual(sets, [("P", 5, ("F", "I"))])
        partial = self.n["PartialCreate"]("boom", 5, "u")
        out = io.StringIO()
        with patch.dict(partial_create.__globals__, read_back=lambda number: actual), contextlib.redirect_stdout(out):
            self.assertEqual(partial_create(partial, expected), 0)
        self.assertTrue(out.getvalue().startswith("Created #5: u\n"))
        limited = self.n["PartialCreate"]("boom", 5, "u", True)
        with patch.dict(partial_create.__globals__, read_back=lambda number: self.fail("no read")), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(self.status.RateLimited):
            partial_create(limited, expected)

    def test_feature_links_are_made_in_order_and_a_failed_one_names_every_link_still_to_make(self):
        make, pending, unmade = self.n["make_links"], self.n["pending"], self.n["unmade"]
        made = []
        out = io.StringIO()
        with patch.dict(make.__globals__, edit_issue=type("E", (), {"link": staticmethod(lambda kind, a, b: made.append((kind, a, b)))})), \
                contextlib.redirect_stdout(out):
            make(5, "u", [(8, 9, True), (8, 10, False)], lambda link: ["advice %d" % link[1]])
        self.assertEqual(made, [("blocked-by", 8, 10)])
        self.assertEqual(out.getvalue().splitlines(), ["#8 is already blocked by #9", "advice 9", "advice 10"])
        def failing(kind, a, b):
            raise self.Failure("no link")
        with patch.dict(make.__globals__, edit_issue=type("E", (), {"link": staticmethod(failing)})), contextlib.redirect_stdout(io.StringIO()), \
                self.assertRaises(self.Failure) as caught:
            make(5, "u", [(8, 10, False), (8, 11, False), (8, 12, True)], lambda link: [])
        message = str(caught.exception)
        self.assertIn("no link; #5 (u) was created and left open", message)
        self.assertEqual(message.count("new-issue: add the link with"), 1)
        self.assertIn("edit-issue.sh blocked-by 8 11", message)
        self.assertEqual((pending(0, []), pending(0, [(1, 2, False)]), pending(0, [(1, 2, True)]), pending(2, [(1, 2, False)])), (0, 3, 0, 2))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(unmade(3, [(8, 9, False), (8, 10, True)]), 3)
            self.assertEqual(unmade(0, [(8, 9, False)]), 0)
        self.assertEqual(err.getvalue().count("add the link with"), 1)

    def test_a_rate_limit_ends_the_run_with_seventy_five_and_other_failures_with_three_naming_unmade_links(self):
        reported, naming = self.n["reported"], self.n["naming"]
        err = io.StringIO()
        def raising(error):
            def call():
                raise error
            return call
        with contextlib.redirect_stderr(err):
            self.assertEqual(reported(lambda: 0), 0)
            self.assertEqual(reported(raising(self.status.RateLimited("slow down"))), 75)
            self.assertEqual(reported(raising(self.Failure("bad"))), 3)
            self.assertEqual(reported(raising(KeyError("k"))), 3)
            self.assertEqual(naming([(8, 9, False)], raising(self.Failure("bad"))), 3)
        text = err.getvalue()
        self.assertIn("new-issue: slow down", text)
        self.assertIn("new-issue: bad", text)
        self.assertIn("unexpected gh output: KeyError('k')", text)
        self.assertIn("add the link with", text.splitlines()[-1])
