"""Tests for ../plan-status.sh. Each test runs the script with the fake `gh` (fake-gh/) first on PATH, through
run_set_status.run, so no test calls GitHub. The issues are synthetic: #1, #2 and #3. Tests that must see or replace
the set-status.sh calls run a copy of the scripts folder whose set-status.sh records its arguments
(run_start_task.run_recorded). Each TestCase class covers one rule of plan_status.py, named in its docstring.

Usage: python3 -I run_plan_status.py [path/to/plan-status.sh]   (default: ../plan-status.sh)
"""
import os
import sys
import unittest

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
sys.path.insert(0, os.path.abspath(os.path.join(here, "..", "..", "..", ".process", "scripts", "tests")))
sys.dont_write_bytecode = True  # no __pycache__ in the tree, as plan-status.sh's -B
import run_set_status as fake  # noqa: E402  (the fake-gh runner, project items and call filters)
import run_start_task as start  # noqa: E402  (run_recorded and the recording set-status.sh)

script = os.path.join(here, "..", "plan-status.sh")
USAGE = "usage: plan-status.sh <issue-number>..."
SKIPPED = ("In Progress", "Ready", "Not Ready", "Complete", "Needs Review", "Done")
MODULES = ("plan_status.py", *start.MODULES)


def issues(statuses, **flags):
    """A fake-gh state with an item for each issue ({number: status}; a status of None is unset)."""
    return fake.scenario([fake.item(n, s) for n, s in statuses.items()],
                         rest_issues={str(n): fake.sub(n, kind="Feature") for n in statuses}, **flags)


def run(args, state):
    return fake.run(args, state, command=script)


def run_recorded(args, state, command=start.PASS_THROUGH):
    return start.run_recorded(args, state, command, script=script, modules=MODULES)


def edited(result):
    """The item IDs edited, in order, after checking that every edit sets Planned."""
    for call in fake.edits(result.calls):
        if call != fake.edit_call(call[call.index("--id") + 1], "Planned"):
            raise AssertionError("an edit that doesn't set Planned: %r" % call)
    return [call[call.index("--id") + 1] for call in fake.edits(result.calls)]


class PlanStatusCase(unittest.TestCase):
    def assertUnchanged(self, result, code):
        self.assertEqual(code, result.code, result.err)
        self.assertNotIn("Traceback", result.err)
        self.assertEqual(1, len(result.err.splitlines()), result.err)
        self.assertEqual([], fake.writes(result.calls))


class PlanTests(PlanStatusCase):
    """plan_status: each listed issue is set Planned through set-status.sh, then read back."""

    def test_issues_1_and_2_are_set_planned_and_read_back(self):
        result = run(["1", "2"], issues({1: "Todo", 2: "Todo"}))
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(start.ids(1, 2), edited(result))
        for number in (1, 2):
            self.assertEqual("Planned", fake.status_of(result.final, number))
        self.assertEqual(["#1 Status: Planned", "#2 Status: Planned", "Read back #1: Planned",
                          "Read back #2: Planned"], result.out.splitlines())

    def test_an_issue_that_is_planned_unset_or_off_the_project_is_set_planned(self):
        rows = {"Planned": fake.scenario([fake.item(1, "Todo"), fake.item(2, "Planned")]),
                "no Status": fake.scenario([fake.item(1, "Todo"), fake.item(2)]),
                "off the project": fake.scenario([fake.item(1, "Todo")])}
        for name, state in rows.items():
            with self.subTest(issue_2=name):
                state["rest_issues"] = {str(n): fake.sub(n, kind="Feature") for n in (1, 2)}
                result = run(["1", "2"], state)
                self.assertEqual(0, result.code, result.err)
                self.assertEqual("Planned", fake.status_of(result.final, 2))
                self.assertIn("Read back #2: Planned", result.out.splitlines())


class SkipTests(PlanStatusCase):
    """plan_status: an issue that is In Progress, Ready, Not Ready, Complete, Needs Review or Done is skipped and
    named (exit 0); the issues after it are still set."""

    def test_an_issue_in_a_skipped_status_is_not_changed_and_is_named(self):
        for status in SKIPPED:
            with self.subTest(status=status):
                result = run(["1", "2"], issues({1: "Todo", 2: status}))
                self.assertEqual(0, result.code, result.err)
                self.assertEqual(start.ids(1), edited(result))
                self.assertEqual(status, fake.status_of(result.final, 2))
                self.assertEqual(["Skipped #2: %s." % status, "#1 Status: Planned", "Read back #1: Planned"],
                                 result.out.splitlines())

    def test_a_skipped_issue_in_the_middle_does_not_stop_the_issues_after_it(self):
        result = run(["1", "2", "3"], issues({1: "Todo", 2: "In Progress", 3: "Todo"}))
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(start.ids(1, 3), edited(result))
        self.assertEqual(["Skipped #2: In Progress.", "#1 Status: Planned", "#3 Status: Planned",
                          "Read back #1: Planned", "Read back #3: Planned"], result.out.splitlines())


class FailureTests(PlanStatusCase):
    """plan_status: a set-status.sh failure or a read-back that differs exits 3."""

    def test_a_set_status_failure_exits_3_and_sets_nothing_more(self):
        result = run(["1", "2"], issues({1: "Todo", 2: "Todo"}, raw_error={"item-edit": "HTTP 502"}))
        self.assertEqual(3, result.code, result.err)
        self.assertEqual(start.ids(1), edited(result))
        self.assertIn("plan-status: set-status.sh failed for #1 (exit 3)", result.err.splitlines())
        # A set-status.sh killed by a signal has a negative exit code; it is a failure too.
        result, recorded = run_recorded(["1", "2"], issues({1: "Todo", 2: "Todo"}), command="kill -KILL $$")
        self.assertEqual(3, result.code, result.err)
        self.assertEqual([["1", "Planned"]], recorded)
        self.assertEqual("plan-status: set-status.sh failed for #1 (exit -9)", result.err.strip())

    def test_a_read_back_that_differs_exits_3(self):
        result, recorded = run_recorded(["1", "2"], issues({1: "Todo", 2: "Todo"}), command="exit 0")
        self.assertEqual(3, result.code, result.err)
        self.assertEqual([["1", "Planned"], ["2", "Planned"]], recorded)
        self.assertEqual("plan-status: read back 'Todo' for #1, expected 'Planned'", result.err.strip())


class SetStatusCallTests(PlanStatusCase):
    """plan_status: every Status is set through set-status.sh, and only to Planned."""

    def test_every_set_status_call_is_planned(self):
        result, recorded = run_recorded(["1", "2", "3"], issues({1: "Todo", 2: "Ready", 3: None}))
        self.assertEqual(0, result.code, result.err)
        self.assertEqual([["1", "Planned"], ["3", "Planned"]], recorded)
        self.assertEqual(start.ids(1, 3), edited(result))


class ArgumentTests(PlanStatusCase):
    """main: argument checks before any gh call."""

    def test_bad_arguments_print_the_usage_and_exit_1(self):
        for args in ([], ["0"], ["-1"], ["#1"], ["1x"], ["1 "], ["１"], [""], ["1\r"], ["1", "x"], ["1", "0", "2"]):
            with self.subTest(args=args):
                result = run(args, issues({1: "Todo", 2: "Todo"}))
                self.assertEqual(1, result.code)
                self.assertEqual(USAGE, result.err.strip())
                self.assertEqual([], result.calls)


class GhOutputTests(PlanStatusCase):
    """status reads: a failed or unexpected Status read exits 3 without writes."""

    def test_a_failed_or_unexpected_status_read_exits_3_without_writes(self):
        rows = {"graphql fails": {"raw_error": {"graphql": "HTTP 502"}},
                "graphql returns null (TypeError)": {"raw_output": {"graphql": "null"}},
                "graphql returns {} (KeyError)": {"raw_output": {"graphql": "{}"}}}
        for name, flags in rows.items():
            with self.subTest(row=name):
                self.assertUnchanged(run(["1", "2"], issues({1: "Todo", 2: "Todo"}, **flags)), 3)


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        script = sys.argv.pop(1)
    script = os.path.abspath(script)
    print("script " + script, file=sys.stderr)
    unittest.main(verbosity=2)
