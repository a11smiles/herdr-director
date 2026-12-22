"""The delivery check is measured for the head under review in a disposable checkout, read-only, and its result is
told as it is: passed only on its own pass line, failed with its problem lines, not measured when it could not run."""
import contextlib
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

HEAD = "a" * 40


def reply(code, out="", err=""):
    return subprocess.CompletedProcess([], code, stdout=out, stderr=err)


class ReviewDeliveryCheckTests(unittest.TestCase):
    def measure(self, answer):
        from kit.runtime.pull_review import review_delivery_check
        run = Mock(side_effect=answer if callable(answer) else (lambda *a, **k: answer))
        @contextlib.contextmanager
        def checkout(binding):
            yield dict(root="/scratch/clone")
        found = review_delivery_check(dict(slug="o/r"), 4, HEAD, run=run, checkout=checkout)
        return found, run

    def test_its_own_pass_line_for_this_head_is_passed_and_it_ran_in_the_scratch_checkout_with_no_status_writer(self):
        found, run = self.measure(lambda argv, **kw: reply(0, f"PR #4: no delivery problems found (head {HEAD})\n")
                                  if "delivery-check.sh" in " ".join(map(str, argv)) else reply(0, HEAD + "\n"))
        self.assertEqual(found["result"], "passed")
        commands = [" ".join(map(str, call.args[0])) for call in run.call_args_list]
        self.assertTrue(any("delivery-check.sh" in text and " 4" in text for text in commands))
        self.assertFalse(any("set_status" in text or "set-status" in text for text in commands))
        self.assertTrue(all(call.kwargs.get("cwd") in (None, "/scratch/clone") for call in run.call_args_list))

    def test_problem_lines_make_it_failed_and_an_exit_that_is_no_report_or_a_wrong_head_is_not_measured(self):
        def says(code, out, err=""):
            return lambda argv, **kw: reply(code, out, err) if "delivery-check.sh" in " ".join(map(str, argv)) else reply(0, HEAD + "\n")
        found, _ = self.measure(says(2, "PR #4: the body has no Lane line\n"))
        self.assertEqual(found["result"], "failed")
        self.assertIn("the body has no Lane line", found["evidence"])
        for code, out, err in ((3, "", "gh failed"), (0, "PR #4: no delivery problems found (head " + "b" * 40 + ")\n", ""),
                               (2, "", "Traceback"), (0, "", "")):
            with self.subTest(code=code, out=out):
                found, _ = self.measure(says(code, out, err))
                self.assertEqual(found["result"], "not measured")

    def test_a_command_that_cannot_run_is_not_measured_and_never_raises(self):
        def broken(argv, **kw):
            raise subprocess.TimeoutExpired(argv, 1)
        found, _ = self.measure(broken)
        self.assertEqual(found["result"], "not measured")
