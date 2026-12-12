"""Tests for ../start-task.sh. Each test runs the script with the fake `gh` (fake-gh/) first on PATH, through
run_set_status.run, so no test calls GitHub. The chain is synthetic: task #3, parent #2, grandparent #1. Tests that
must see or replace the set-status.sh calls run a copy of the scripts folder whose set-status.sh records its
arguments. Each TestCase class covers one rule of start_task.py, named in its docstring.

Usage: python3 -I run_start_task.py [path/to/start-task.sh]   (default: ../start-task.sh)
"""
import copy
import datetime
import json
import os
import re
import shutil
import sys
import tempfile
import unittest

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
sys.path.insert(0, os.path.abspath(os.path.join(here, "..", "..", "..", ".process", "scripts", "tests")))
sys.dont_write_bytecode = True  # no __pycache__ in the tree, as start-task.sh's -B
import run_plan_review as plans  # noqa: E402  (the plan fixtures: git, body, plan and forged_version)
import run_set_status as fake  # noqa: E402  (the fake-gh runner, project items and call filters)
import run_resume_check as resume  # noqa: E402  (the scenes of the resume check, #2304)

script = os.path.join(here, "..", "start-task.sh")
USAGE = "usage: start-task.sh <task-number>"
REPOSITORY_API = "https://api.github.com/repos/DiscipledChurch/multipli"
RECORDING = """#!/usr/bin/env bash
# Test copy of set-status.sh: records its arguments as one JSON line, then {action}.
python3 -I -c 'import json, sys; print(json.dumps(sys.argv[1:]))' "$@" >> "{log}"
{command}
"""
PASS_THROUGH = 'exec python3 -I "$(dirname "$0")/set_status.py" "$@"'
# What a copy of start_task.py needs beside it: the resume and Not Ready checks it imports. The latter loads
# new_issue.py (and so state.py and edit_issue.py, #2338) when it reads the current iteration. A runner must copy all
# of these.
MODULES = ("start_task.py", "resume_check.py", "select_next.py", "new_issue.py", "edit_issue.py", "state.py")


def rest_issue(number, parent=None, state="open", labels=(), kind="Task"):
    # Labels, as GitHub always sends them: set-status.sh reads them to tell a Question (#1693).
    return {"number": number, "state": state, "repository_url": REPOSITORY_API, "type": {"name": kind},
            "labels": [{"name": name} for name in labels],
            "parent_issue_url": None if parent is None else "%s/issues/%d" % (REPOSITORY_API, parent)}


def chain(statuses, states=None, select=(), task_labels=("stream:tools",), **flags):
    """A fake-gh state for task #3, parent #2 and grandparent #1 with the given Statuses ({number: status}) and
    issue states ({number: "closed"}; the rest are open). The task carries `task_labels`, and the project holds the
    `select` items (select_next.py's query): none by default, so no Not Ready issue exists."""
    states = states or {}
    flags.setdefault("blocked_by", {"3": [], "2": [], "1": []})  # no ancestor has a blocker unless a test adds one
    rest = {str(n): rest_issue(n, n - 1 if n > 1 else None, states.get(n, "open"),
                               task_labels if n == 3 else (), {1:"Feature", 2:"Requirement", 3:"Task"}[n]) for n in (3, 2, 1)}
    return fake.scenario([fake.item(n, statuses[n]) for n in (3, 2, 1)], rest_issues=rest, select_items=list(select),
                         **flags)


def issue_reads(result):
    """The calls that read one issue's REST record (`api repos/<repository>/issues/<n>`), in order."""
    return [c for c in result.calls if c[:1] == ["api"] and len(c) == 2
            and re.fullmatch(r"repos/[^/]+/[^/]+/issues/[0-9]+", c[1])]


PLAN_TEXT, TASK_BRANCH, TASK_CRITERIA = plans.TASK_PLAN, plans.TASK_BRANCH, plans.TASK_CRITERIA


def prepared(setup):
    """A run() `prepare`: the task's issue file and worktree (plans.Worktree) in the run's folder, then `setup(world)`."""
    def prepare(tmp):
        world = plans.Worktree.at(os.path.join(tmp, "work"))
        world.issue_file(os.path.join(tmp, "issue.json"))
        if setup:
            setup(world)
    return prepare


def entering(command):
    """A run() `command`: a script that enters the run's worktree (<folder>/work) and then runs `command`."""
    def make(tmp):
        wrapper = os.path.join(tmp, "enter.sh")
        with open(wrapper, "w") as f:
            f.write('#!/bin/sh\ncd "%s" || exit 97\nexec "%s" "$@"\n' % (os.path.join(tmp, "work"), command))
        os.chmod(wrapper, 0o755)
        return wrapper
    return make


def with_issue(env):
    """A run() `environment`: the dispatching gh first on PATH (the folder is HOME), and the files it reads."""
    dispatch = os.path.join(env["HOME"], "dispatch")
    plans.install_issue_gh(dispatch)
    return dict(env, PATH=dispatch + os.pathsep + env["PATH"], PLAN_ISSUE=os.path.join(env["HOME"], "issue.json"),
                FAKE_GH_REAL=os.path.join(fake.fake_dir, "gh"))


STUB_GATE = "#!/bin/sh\n# The plan-review of the tests that aren't about the plan gate: its gate passes.\nexit 0\n"


IMPORTER = "#!/usr/bin/env python3\nimport sys\nimport start_task\nsys.exit(start_task.main(sys.argv[1:]))\n"


def ready_tasks(env):
    """Answer only the native start-readiness query for a Task in this test's tracker."""
    client = os.path.join(env["HOME"], ".process", "bin", "process")
    os.makedirs(os.path.dirname(client), exist_ok=True)
    with open(client, "x", encoding="utf-8") as file:
        file.write("""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if len(args) != 6 or args[:2] != ["task-ready", "--issue"] or args[3:5] != ["--for-start", "--project"]:
    sys.exit(2)
if not (Path(args[5]) / ".process/project.json").is_file():
    sys.exit(2)
issue = json.loads(Path(os.environ["FAKE_GH_STATE"]).read_bytes())["rest_issues"].get(args[2], {})
if (issue.get("type") or {}).get("name") != "Task":
    sys.exit(2)
print(json.dumps({"issue": int(args[2]), "ready": True}))
""")
    os.chmod(client, 0o700)
    return env


def run(args, state, setup=None, gate="stub", importer=False):
    """Run start-task. Its plan-review is a stub whose gate passes, so each test of start-task's other rules runs as
    it did; with gate="real" it is the real plan-review, run in a worktree whose plan record is approved, changed by
    `setup(world)` (the tests of the plan gate). With `importer` start_task is imported and its main called, as
    state.py's agent-start does, instead of the script run."""
    return run_recorded(args, state, setup=setup, gate=gate, importer=importer)[0]


def run_recorded(args, state, command=PASS_THROUGH, script=None, modules=MODULES, project=None, setup=None, gate="stub",
                 importer=False):
    """Run a copy of the scripts folder (`script`, default this module's `script`, and `modules`) whose set-status.sh
    records its arguments and then runs `command`, and whose plan-review is the gate run() describes. Returns (result,
    recorded argument lists)."""
    script = os.path.abspath(script or globals()["script"])
    entry = os.path.basename(script)
    with tempfile.TemporaryDirectory(prefix="set-status-recorded-") as root:
        source = os.path.dirname(script)
        fake.copy_script(root, project)
        stub = os.path.join(root, ".process", "scripts", "plan-review")
        if gate == "real":
            for name in ("plan-review", "plan_review.py", "agent_logs.py"):
                shutil.copy2(os.path.join(fake.here, "..", name), os.path.join(root, ".process", "scripts"))
        else:
            with open(stub, "w") as f:
                f.write(STUB_GATE)
            os.chmod(stub, 0o755)
        tmp = os.path.join(root, ".claude", "scripts")
        os.mkdir(tmp)
        for name in (entry, *modules):
            shutil.copy2(os.path.join(source, name), tmp)
        log = os.path.join(tmp, "set-status-calls.jsonl")
        open(log, "w").close()
        wrapper = os.path.join(root, ".process", "scripts", "set-status.sh")
        with open(wrapper, "w") as f:
            f.write(RECORDING.format(action="runs a fixed command", log=log, command=command))
        os.chmod(wrapper, 0o755)
        if importer:
            entry = "import_main.py"
            with open(os.path.join(tmp, entry), "w") as f:
                f.write(IMPORTER)
            os.chmod(os.path.join(tmp, entry), 0o755)
        if gate == "real":
            result = fake.run(args, state, command=entering(os.path.join(tmp, entry)), prepare=prepared(setup),
                              environment=lambda env: ready_tasks(with_issue(env)))
        else:
            result = fake.run(args, state, command=os.path.join(tmp, entry), environment=ready_tasks)
        with open(log) as f:
            recorded = [json.loads(line) for line in f if line.strip()]
    return result, recorded


def walk(calls):
    """The calls without the resume check's In Progress query, which start-task.sh runs first (#2304)."""
    return [c for c in calls if not (c[:2] == ["api", "graphql"] and "InProgressTasks" in c[3])]


def edited(result):
    """The item IDs edited, in order, after checking that every edit sets In Progress."""
    for call in fake.edits(result.calls):
        if call != fake.edit_call(call[call.index("--id") + 1], "In Progress"):
            raise AssertionError("an edit that doesn't set In Progress: %r" % call)
    return [call[call.index("--id") + 1] for call in fake.edits(result.calls)]


def ids(*numbers):
    return ["PVTI_multipli_%d" % n for n in numbers]


class StartTaskCase(unittest.TestCase):
    def assertUnchanged(self, result, code):
        self.assertEqual(code, result.code, result.err)
        self.assertNotIn("Traceback", result.err)
        self.assertEqual(1, len(result.err.splitlines()), result.err)
        self.assertEqual([], fake.writes(result.calls))


class ChainTests(StartTaskCase):
    """start_task: the task and each open ancestor are set In Progress, then read back."""

    def test_the_task_parent_and_grandparent_are_set_in_progress_and_read_back(self):
        result = run(["3"], chain({3: "Planned", 2: "Todo", 1: "Planned"}))
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(ids(3, 2, 1), edited(result))
        for number in (3, 2, 1):
            self.assertEqual("In Progress", fake.status_of(result.final, number))
            self.assertIn("Read back #%d: In Progress" % number, result.out.splitlines())

    def test_a_parent_with_a_four_digit_number_is_set_in_progress(self):
        state = fake.scenario([fake.item(3, "Planned"), fake.item(1234, "Todo")],
                              rest_issues={"3": rest_issue(3, 1234), "1234": rest_issue(1234)})
        result = run(["3"], state)
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(ids(3, 1234), edited(result))


class NoParentTests(StartTaskCase):
    """ancestors: a record without parent_issue_url (GitHub omits it when an issue has no parent) ends the walk, as
    a null parent_issue_url does."""

    def test_an_issue_without_parent_issue_url_ends_the_walk_and_is_set_in_progress(self):
        rows = {"task without parent_issue_url": (3, (3,)),
                "parent without parent_issue_url": (2, (3, 2))}
        before = {3: "Planned", 2: "Todo", 1: "Todo"}
        for name, (keyless, walked) in rows.items():
            with self.subTest(row=name):
                state = chain(before)
                del state["rest_issues"][str(keyless)]["parent_issue_url"]
                result = run(["3"], state)
                self.assertEqual(0, result.code, result.err)
                # Read each ancestor while walking, then verify the type of each issue being set.
                self.assertEqual([["api", "repos/DiscipledChurch/multipli/issues/%d" % n] for n in (*walked, *walked)],
                                 issue_reads(result))
                self.assertEqual(ids(*walked), edited(result))
                self.assertEqual(["Read back #%d: In Progress" % n for n in walked],
                                 [line for line in result.out.splitlines() if line.startswith("Read back")])
                for number, status in before.items():
                    expected = "In Progress" if number in walked else status
                    self.assertEqual(expected, fake.status_of(result.final, number))

    def test_a_kept_parent_without_parent_issue_url_ends_the_walk(self):
        state = chain({3: "Planned", 2: "Not Ready", 1: "Todo"})
        del state["rest_issues"]["2"]["parent_issue_url"]
        result = run(["3"], state)
        self.assertEqual(0, result.code, result.err)
        # Only the task is set, so the final type read is for #3.
        self.assertEqual([["api", "repos/DiscipledChurch/multipli/issues/%d" % n] for n in (3, 2, 3)],
                         issue_reads(result))
        self.assertEqual(ids(3), edited(result))
        self.assertIn("Kept #2: Not Ready.", result.out.splitlines())
        self.assertEqual("Not Ready", fake.status_of(result.final, 2))
        self.assertEqual("Todo", fake.status_of(result.final, 1))


class NoStatusTests(StartTaskCase):
    """start_task: a task or open ancestor with no Status, or not on the project, is set In Progress (an issue off the
    project is added first)."""

    def test_a_task_or_ancestor_without_a_status_is_set_in_progress(self):
        for number in (3, 2):
            with self.subTest(without_status=number):
                result = run(["3"], chain({**{3: "Planned", 2: "Todo", 1: "Planned"}, number: None}))
                self.assertEqual(0, result.code, result.err)
                self.assertEqual(ids(3, 2, 1), edited(result))
                self.assertEqual("In Progress", fake.status_of(result.final, number))
                self.assertIn("Read back #%d: In Progress" % number, result.out.splitlines())

    def test_a_task_or_ancestor_off_the_project_is_added_and_set_in_progress(self):
        statuses = {3: "Planned", 2: "Todo", 1: "Planned"}
        for number in (3, 2):
            with self.subTest(off_the_project=number):
                rest = {str(n): rest_issue(n, n - 1 if n > 1 else None) for n in (3, 2, 1)}
                state = fake.scenario([fake.item(n, statuses[n]) for n in (3, 2, 1) if n != number],
                                      rest_issues=rest)
                result = run(["3"], state)
                self.assertEqual(0, result.code, result.err)
                url = "https://github.com/DiscipledChurch/multipli/issues/%d" % number
                self.assertEqual([["project", "item-add", "2", "--owner", "DiscipledChurch", "--url", url, "--format",
                                   "json"]], [c for c in result.calls if c[:2] == ["project", "item-add"]])
                self.assertIn("PVTI_added_%d" % number, edited(result))
                self.assertEqual("In Progress", fake.status_of(result.final, number))
                self.assertIn("Read back #%d: In Progress" % number, result.out.splitlines())


class SkipTests(StartTaskCase):
    """start_task: a Done ancestor is skipped and named; a closed ancestor is skipped."""

    def test_a_done_parent_is_not_changed_and_is_named_as_skipped(self):
        result = run(["3"], chain({3: "Planned", 2: "Done", 1: "Planned"}))
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(ids(3, 1), edited(result))
        self.assertEqual("Done", fake.status_of(result.final, 2))
        self.assertEqual(["Skipped #2: Done.", "#3 Status: In Progress", "#1 Status: In Progress",
                          "Read back #3: In Progress", "Read back #1: In Progress"], result.out.splitlines())

    def test_a_closed_grandparent_is_not_changed(self):
        result = run(["3"], chain({3: "Planned", 2: "Todo", 1: "Planned"}, {1: "closed"}))
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(ids(3, 2), edited(result))
        self.assertEqual("Planned", fake.status_of(result.final, 1))

    def test_a_closed_parent_is_not_changed_and_its_open_parent_is_set(self):
        for status in ("Todo", "Not Ready"):
            with self.subTest(parent=status):
                result = run(["3"], chain({3: "Planned", 2: status, 1: "Planned"}, {2: "closed"}))
                self.assertEqual(0, result.code, result.err)
                self.assertEqual(ids(3, 1), edited(result))
                self.assertEqual(status, fake.status_of(result.final, 2))
                self.assertNotIn("#2", result.out)


class KeepTests(StartTaskCase):
    """start_task: an open task or ancestor whose Status isn't Todo, Planned or none (STARTABLE) is kept and named
    ("Kept #N: <Status>."), with no set-status.sh call, write or extra read."""

    OTHER_STATUSES = ("Not Ready", "Ready", "Complete", "Needs Review", "In Progress", "Backlog", "Plan", "todo")

    def test_a_task_with_any_other_status_is_kept_and_named(self):
        for status in self.OTHER_STATUSES:
            with self.subTest(task=status):
                result = run(["3"], chain({3: status, 2: "Todo", 1: "Planned"}))
                self.assertEqual(0, result.code, result.err)
                self.assertEqual(ids(2, 1), edited(result))
                self.assertEqual(status, fake.status_of(result.final, 3))
                self.assertEqual(["Kept #3: %s." % status, "#2 Status: In Progress", "#1 Status: In Progress",
                                  "Read back #2: In Progress", "Read back #1: In Progress"], result.out.splitlines())

    def test_an_open_ancestor_with_any_other_status_is_kept_and_named(self):
        for status in self.OTHER_STATUSES:
            with self.subTest(parent=status):
                result = run(["3"], chain({3: "Planned", 2: status, 1: "Todo"}))
                self.assertEqual(0, result.code, result.err)
                self.assertEqual(ids(3, 1), edited(result))
                self.assertEqual(status, fake.status_of(result.final, 2))
                self.assertIn("Kept #2: %s." % status, result.out.splitlines())
                self.assertNotIn("Read back #2", result.out)

    def test_kept_and_skipped_issues_get_no_set_status_call_and_one_status_read(self):
        result, recorded = run_recorded(["3"], chain({3: "Not Ready", 2: "Done", 1: "Ready"}))
        self.assertEqual(0, result.code, result.err)
        self.assertEqual([], recorded)
        self.assertEqual([], fake.writes(result.calls))
        self.assertEqual(["Kept #3: Not Ready.", "Skipped #2: Done.", "Kept #1: Ready."], result.out.splitlines())
        self.assertEqual(3, len([c for c in result.calls if fake.item_read(c)]))


class RefusalTests(StartTaskCase):
    """start_task: a task that is closed or Done is refused with exit 2 and nothing changes."""

    def test_a_closed_or_done_task_exits_2_without_writes(self):
        for name, state in (("closed", chain({3: "Complete", 2: "Todo", 1: "Todo"}, {3: "closed"})),
                            ("Done", chain({3: "Done", 2: "Todo", 1: "Todo"}))):
            with self.subTest(task=name):
                result = run(["3"], state)
                self.assertUnchanged(result, 2)
                self.assertIn("#3", result.err)

    def test_a_question_is_refused_before_any_status_read(self):
        # #1693 fix round 1 (F1): a Question, by type or label, open or closed, in each Question Status or none, is
        # never started; only its REST record is read.
        kinds = {"type Question": lambda r: typed(r, "Question"),
                 "label question": lambda r: dict(r, labels=[{"name": "question"}])}
        for kind, change in kinds.items():
            for status in ("Asked", "Answered", "Resolved", None):
                for state_name in ("open", "closed"):
                    with self.subTest(kind=kind, status=status, state=state_name):
                        state = chain({3: status, 2: "Todo", 1: "Todo"}, {3: state_name})
                        state["rest_issues"]["3"] = change(state["rest_issues"]["3"])
                        result = run(["3"], state)
                        self.assertEqual((2, "", "Refused: #3 is a Question; nothing was changed.\n"),
                                         (result.code, result.out, result.err))
                        self.assertEqual([["api", "repos/DiscipledChurch/multipli/issues/3"]], walk(result.calls))
                        self.assertEqual({3: status or "missing status", 2: "Todo", 1: "Todo"},
                                         {n: fake.status_of(result.final, n) or "missing status" for n in (3, 2, 1)})


def not_ready(number, labels=("stream:tools",), repository=fake.SLUG):
    """An open Not Ready issue of the current iteration, as select_next.py's query returns it."""
    return {"number": number, "title": "Not Ready %d" % number, "status": "Not Ready", "iteration": "MVP1",
            "labels": list(labels), "createdAt": "2026-11-01T10:00:00Z", "repository": repository}


class NotReadyTests(StartTaskCase):
    """start_task: a task is refused with exit 2, naming every Not Ready issue that shares a stream:* label with the
    task (every Not Ready issue when the task has none), and nothing changes; the Not Ready issue itself, and a task
    with no Not Ready issue of its stream, start as today."""
    TODO = {3: "Todo", 2: "Todo", 1: "Todo"}

    def test_a_start_is_refused_naming_every_not_ready_issue(self):
        result = run(["3"], chain(self.TODO, select=[not_ready(7), not_ready(8)]))
        self.assertUnchanged(result, 2)
        self.assertEqual("Refused: #3 can't start while Not Ready issues exist: #7 \"Not Ready 7\", "
                         "#8 \"Not Ready 8\"; nothing was changed.\n", result.err)

    def test_the_not_ready_issue_itself_may_be_started_for_its_fix(self):
        result = run(["3"], chain({3: "Not Ready", 2: "Todo", 1: "Todo"}, select=[not_ready(3)]))
        self.assertEqual(0, result.code, result.err)
        self.assertIn("Kept #3: Not Ready.", result.out.splitlines())

    def test_another_streams_not_ready_issue_does_not_refuse_the_start(self):
        result = run(["3"], chain(self.TODO, select=[not_ready(7, ("stream:web",))]))
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(ids(3, 2, 1), edited(result))

    def test_another_repositorys_not_ready_issue_neither_refuses_nor_exempts_the_start(self):
        other = "DiscipledChurch/other"
        with self.subTest(row="alone it refuses nothing"):
            result = run(["3"], chain(self.TODO, select=[not_ready(7, repository=other)]))
            self.assertEqual(0, result.code, result.err)
        with self.subTest(row="with the task's number it grants no exemption"):
            result = run(["3"], chain(self.TODO, select=[not_ready(7), not_ready(3, repository=other)]))
            self.assertUnchanged(result, 2)
            self.assertIn('#7 "Not Ready 7"', result.err)
            self.assertNotIn("#3 ", result.err.split("exist:")[1])

    def test_a_task_without_a_stream_label_is_refused_for_any_streams_not_ready_issue(self):
        result = run(["3"], chain(self.TODO, select=[not_ready(7, ("stream:web",))], task_labels=()))
        self.assertUnchanged(result, 2)
        self.assertIn('#7 "Not Ready 7"', result.err)


class NotReadyFailureTests(StartTaskCase):
    """start_task: a Not Ready query that fails fails closed (exit 3) and nothing changes."""

    def test_start_task_refuses_when_the_not_ready_query_fails(self):
        result = run(["3"], chain({3: "Todo", 2: "Todo", 1: "Todo"}, fail_select_items=True))
        self.assertUnchanged(result, 3)
        self.assertTrue(result.err.startswith("start-task: "), result.err)
        self.assertIn("HTTP 502: Bad Gateway", result.err)  # the injected failure of the items query, named

    def test_start_task_refuses_when_a_not_ready_issue_is_malformed(self):
        rows = {"a state that is null": ({"state": None}, "#7's state isn't OPEN or CLOSED"),
                "a Status object with no name": ({"status": {"name": None}}, "#7's Status has no name"),
                "an Iteration object with no title": ({"iteration": {"title": None}},
                                                      "#7's Iteration has no title"),
                "a label with no name": ({"labels": [None]}, "#7's label has no name"),
                "a nameWithOwner that is null": ({"repository": None}, "#7's repository has no nameWithOwner"),
                "a nameWithOwner that isn't text": ({"repository": 7}, "#7's repository has no nameWithOwner")}
        for name, (fields, phrase) in rows.items():
            with self.subTest(row=name):
                result = run(["3"], chain({3: "Todo", 2: "Todo", 1: "Todo"}, select=[dict(not_ready(7), **fields)]))
                self.assertUnchanged(result, 3)
                self.assertIn(phrase, result.err)

    def test_start_task_refuses_when_the_iteration_configuration_can_not_be_read(self):
        # The current iteration is the scope of the Not Ready check: with a title of null the blocker would drop out of
        # it and the start would go ahead.
        rows = {"a title that is null": ({"title": None}, "iteration title isn't a nonempty text"),
                "a startDate that isn't a date": ({"startDate": "soon"}, "iteration startDate isn't a date")}
        for name, (changes, phrase) in rows.items():
            with self.subTest(row=name):
                result = run(["3"], chain({3: "Todo", 2: "Todo", 1: "Todo"}, select=[not_ready(7)],
                                          iteration_changes=changes))
                self.assertUnchanged(result, 3)
                self.assertIn(phrase, result.err)

    def test_start_task_refuses_when_a_completed_iteration_can_not_be_read(self):
        # A completed iteration is read with the open ones, so one with a null title fails the start although the
        # current iteration is valid and holds the Not Ready blocker.
        today = datetime.date.today()
        current = {"id": "it_now", "title": "MVP1", "startDate": (today - datetime.timedelta(days=1)).isoformat(),
                   "duration": 14}
        done = {"id": "it_done", "title": None, "startDate": "2020-01-01", "duration": 7}
        field = {"id": "PVTIF_x", "configuration": {"iterations": [current], "completedIterations": [done]}}
        result = run(["3"], chain({3: "Todo", 2: "Todo", 1: "Todo"}, select=[not_ready(7)], iteration_field=field))
        self.assertUnchanged(result, 3)
        self.assertIn("iteration title isn't a nonempty text", result.err)


class FailureTests(StartTaskCase):
    """start_task: a set-status.sh failure or a read-back that differs exits 3."""

    def test_a_set_status_failure_exits_3_and_sets_nothing_more(self):
        for parent in ("Todo", "Not Ready"):
            with self.subTest(parent=parent):
                result = run(["3"], chain({3: "Planned", 2: parent, 1: "Todo"}, raw_error={"item-edit": "HTTP 502"}))
                self.assertEqual(3, result.code, result.err)
                self.assertEqual(ids(3), edited(result))
                self.assertIn("start-task: set-status.sh failed for #3 (exit 3)", result.err.splitlines())
        # A set-status.sh killed by a signal has a negative exit code; it is a failure too.
        result, recorded = run_recorded(["3"], chain({3: "Planned", 2: "Todo", 1: "Todo"}), command="kill -KILL $$")
        self.assertEqual(3, result.code, result.err)
        self.assertEqual([["3", "In Progress"]], recorded)
        self.assertEqual("start-task: set-status.sh failed for #3 (exit -9)", result.err.strip())

    def test_a_read_back_that_differs_exits_3(self):
        result, recorded = run_recorded(["3"], chain({3: "Planned", 2: "Todo", 1: "Todo"}), command="exit 0")
        self.assertEqual(3, result.code, result.err)
        self.assertEqual([["3", "In Progress"], ["2", "In Progress"], ["1", "In Progress"]], recorded)
        self.assertEqual("start-task: read back 'Planned' for #3, expected 'In Progress'", result.err.strip())


class SetStatusCallTests(StartTaskCase):
    """start_task: every Status is set through set-status.sh, and only to In Progress."""

    def test_every_set_status_call_is_in_progress(self):
        result, recorded = run_recorded(["3"], chain({3: "Todo", 2: "Done", 1: "Planned"}))
        self.assertEqual(0, result.code, result.err)
        self.assertEqual([["3", "In Progress"], ["1", "In Progress"]], recorded)
        self.assertEqual(ids(3, 1), edited(result))


class ArgumentTests(StartTaskCase):
    """main: argument checks before any gh call."""

    def test_bad_arguments_print_the_usage_and_exit_1(self):
        for args in ([], ["3", "3"], ["0"], ["-3"], ["#3"], ["3x"], ["3 "], ["３"], [""], ["3\r"]):
            with self.subTest(args=args):
                result = run(args, chain({3: "Todo", 2: "Todo", 1: "Todo"}))
                self.assertEqual(1, result.code)
                self.assertEqual(USAGE, result.err.strip())
                self.assertEqual([], result.calls)


class GhOutputTests(StartTaskCase):
    """chain reads: the whole chain is read before any write; a failed or unexpected read exits 3."""

    def test_a_failed_or_unexpected_chain_read_exits_3_without_writes(self):
        def parent_url(url):
            return dict(rest_issue(2), parent_issue_url=url)

        rows = {"grandparent not found": ({"1": None}, {}),
                "parent outside the repository": (
                    {"2": parent_url("https://api.github.com/repos/Partner/multipli/issues/1")}, {}),
                "parent URL with a trailing path": ({"2": parent_url(REPOSITORY_API + "/issues/1/comments")}, {}),
                "parent URL on another host": (
                    {"2": parent_url("https://api-github.com/repos/DiscipledChurch/multipli/issues/1")}, {}),
                "parent URL on another domain": (
                    {"2": parent_url("https://api.github-com/repos/DiscipledChurch/multipli/issues/1")}, {}),
                "parent URL with a leading zero": ({"2": parent_url(REPOSITORY_API + "/issues/01")}, {}),
                "parent record is not an object (TypeError)": ({"2": []}, {}),
                "issue lookup returns null (TypeError)": ({}, {"raw_output": {"api": "null"}})}
        for name, (replaced, flags) in rows.items():
            with self.subTest(row=name):
                state = chain({3: "Planned", 2: "Todo", 1: "Todo"}, **flags)
                for number, value in replaced.items():
                    if value is None:
                        del state["rest_issues"][number]
                    else:
                        state["rest_issues"][number] = value
                self.assertUnchanged(run(["3"], state), 3)


STARTED = ["#3 Status: In Progress", "#2 Status: In Progress", "#1 Status: In Progress",
           "Read back #3: In Progress", "Read back #2: In Progress", "Read back #1: In Progress"]
REFUSED = "Refused: #3 can't start while its parent #2 has unanswered Questions: %s; nothing was changed.\n"
TITLE = "Décider  le format  "  # two inner spaces, two trailing spaces and a non-ASCII letter, printed unchanged


def typed(record, kind):
    """The REST record with its GitHub issue type as GitHub sends it, an object with a name, or null for None."""
    return dict(record, type=None if kind is None else {"id": "IT_%s" % kind, "name": kind})


def task_sub():
    return fake.sub(3, labels=("enhancement", "tooling"), kind="Task", title="The task")


def gated(subs, parent="Requirement", comments=None, **flags):
    """chain() with parent #2 of type `parent`, whose sub-issues are task #3 and then `subs`, and each issue's comment
    bodies ({"<n>" | "<owner>/<repo>#<n>": [body, ...]})."""
    state = chain({3: "Planned", 2: "Todo", 1: "Planned"}, **flags)
    state["rest_issues"]["2"] = typed(state["rest_issues"]["2"], parent)
    state["sub_issues"]["2"] = [task_sub()] + subs
    state["comments"] = {key: [{"id": 7000 + i, "body": body} for i, body in enumerate(bodies)]
                         for key, bodies in (comments or {}).items()}
    return state


def named(*numbers):
    return REFUSED % ", ".join('#%d "%s"' % (n, TITLE) for n in numbers)


class QuestionCase(StartTaskCase):
    def assertStarted(self, result):
        """Started as today: the task, parent and grandparent set and read back, the same output."""
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("", result.err)
        self.assertEqual(ids(3, 2, 1), edited(result))
        self.assertEqual(STARTED, result.out.splitlines())

    def assertRefused(self, result, *numbers):
        self.assertUnchanged(result, 2)
        self.assertEqual(named(*numbers), result.err)
        self.assertEqual("", result.out)


class QuestionGateTests(QuestionCase):
    """start_task: a task whose parent Requirement or Bug has an open Question sub-issue without a last `Closed
    YYYY-MM-DD.` comment is refused with exit 2, naming each such Question by number and title, and nothing changes;
    the closed-or-Done refusal comes first."""

    def test_an_unanswered_question_under_a_requirement_or_bug_is_refused_and_named(self):
        for parent in ("Requirement", "Bug"):
            with self.subTest(parent=parent):
                question = fake.sub(10, title=TITLE, **fake.QUESTION_FORMS["type and label"])
                self.assertRefused(run(["3"], gated([question], parent)), 10)

    def test_each_unanswered_question_is_named_in_sub_issue_order(self):
        subs = [fake.sub(12, title=TITLE, **fake.QUESTION_FORMS["type and label"]),
                fake.sub(4, kind="Task", title="Another task"),
                fake.sub(10, title=TITLE, **fake.QUESTION_FORMS["type and label"]),
                fake.sub(11, title=TITLE, **fake.QUESTION_FORMS["type and label"])]
        result = run(["3"], gated(subs, comments={"11": ["Closed 2026-11-12."]}))
        self.assertRefused(result, 12, 10)

    def test_a_closed_or_done_task_under_an_unanswered_question_is_refused_as_closed_or_done(self):
        for name in ("closed", "Done"):
            with self.subTest(task=name):
                state = gated([fake.sub(10, title=TITLE, **fake.QUESTION_FORMS["type and label"])])
                if name == "closed":
                    state["rest_issues"]["3"]["state"] = "closed"
                else:
                    next(i for i in state["items"] if i["id"] == "PVTI_multipli_3")["status"] = "Done"
                result = run(["3"], state)
                self.assertUnchanged(result, 2)
                self.assertEqual("Refused: #3 is closed or Done; nothing was changed.\n", result.err)


class QuestionKindTests(QuestionCase):
    """set_status.is_question: a sub-issue is a Question when its issue type is Question or it has the question label,
    in that exact case (#1615); no other sub-issue, open or closed, refuses."""

    def test_a_question_by_type_label_or_both_is_refused(self):
        question = fake.sub(10, title=TITLE, **fake.QUESTION_FORMS["type and label"])
        rows = {"type only": fake.sub(10, labels=("tooling",), kind="Question", title=TITLE),
                "label only, type Task": fake.sub(10, labels=("question", "tooling"), kind="Task", title=TITLE),
                "label only, no type": fake.sub(10, labels=("question", "tooling"), title=TITLE),
                "label only, type key left out": {k: v for k, v in question.items() if k != "type"},
                "type and label": question}
        for name, sub in rows.items():
            with self.subTest(row=name):
                self.assertRefused(run(["3"], gated([sub])), 10)

    def test_other_sub_issues_open_or_closed_do_not_refuse(self):
        rows = {"an open task": fake.sub(4, kind="Task", labels=("enhancement",), title=TITLE),
                "a closed task": fake.sub(4, kind="Task", labels=("enhancement",), state="closed", title=TITLE),
                "an open bug": fake.sub(4, kind="Bug", labels=("bug",), title=TITLE),
                "an untyped issue without labels": fake.sub(4, kind=None, labels=(), title=TITLE),
                "a label that holds the word": fake.sub(4, kind="Task", labels=("questions", "a question"),
                                                        title=TITLE),
                "a type that holds the word": fake.sub(4, kind="Questionnaire", labels=(), title=TITLE),
                "the type in another case": fake.sub(4, kind="QUESTION", labels=(), title=TITLE),
                "the label in another case": fake.sub(4, kind="Task", labels=("bug", "Question"), title=TITLE)}
        for name, sub in rows.items():
            with self.subTest(row=name):
                self.assertStarted(run(["3"], gated([sub])))


class AnsweredTests(QuestionCase):
    """answered: an open Question whose last comment, every page read from its own repository, is `Closed
    YYYY-MM-DD.` (whitespace around it aside) is answered; a closed Question is never refused."""

    def test_an_answered_or_closed_question_does_not_refuse(self):
        later = ["Comment %d." % n for n in range(100)]
        question = fake.sub(10, title=TITLE, **fake.QUESTION_FORMS["type and label"])
        rows = {"Closed as the only comment": ([question], {"10": ["Closed 2026-11-12."]}),
                "on a leap day": ([question], {"10": ["Closed 2028-02-29."]}),
                "with a final newline": ([question], {"10": ["Closed 2026-11-12.\n"]}),
                "with whitespace around it": ([question], {"10": [" \tClosed 2026-11-12. \r\n"]}),
                "after other comments": ([question], {"10": ["Why?", "Because.", "Closed 2026-11-12."]}),
                "as the first comment of the second page": ([question], {"10": later + ["Closed 2026-11-12."]}),
                "a closed Question without comments": (
                    [fake.sub(10, "closed", title=TITLE, **fake.QUESTION_FORMS["type and label"])], {}),
                "a closed Question whose last comment isn't Closed": (
                    [fake.sub(10, "closed", title=TITLE, **fake.QUESTION_FORMS["type and label"])],
                    {"10": ["Reopen?"]}),
                "in another repository, read there": (
                    [fake.sub(10, repository="Partner/multipli", title=TITLE, **fake.QUESTION_FORMS["type and label"])],
                    {"Partner/multipli#10": ["Closed 2026-11-12."], "10": ["Not answered."]})}
        for name, (subs, comments) in rows.items():
            with self.subTest(row=name):
                self.assertStarted(run(["3"], gated(subs, comments=comments)))

    def test_a_question_whose_last_comment_is_not_closed_is_refused(self):
        page = ["Comment %d." % n for n in range(99)] + ["Closed 2026-11-12."]
        bodies = {"a later comment": ["Closed 2026-11-12.", "One more thing."],
                  "a later comment on the second page": page + ["One more thing."],
                  "lowercase": ["closed 2026-11-12."],
                  "no period": ["Closed 2026-11-12"],
                  "two periods": ["Closed 2026-11-12.."],
                  "a comma for the period": ["Closed 2026-11-12,"],
                  "text after it": ["Closed 2026-11-12. Thanks."],
                  "on the line after other text": ["Answered.\nClosed 2026-11-12."],
                  "text before it": ["Re: Closed 2026-11-12."],
                  "two spaces": ["Closed  2026-11-12."],
                  "a tab": ["Closed\t2026-11-12."],
                  "the placeholder": ["Closed YYYY-MM-DD."],
                  "a two-digit year": ["Closed 26-11-12."],
                  "a five-digit year": ["Closed 20261-11-12."],
                  "a one-digit month": ["Closed 2026-1-12."],
                  "a three-digit day": ["Closed 2026-11-120."],
                  "slashes": ["Closed 2026/11/12."],
                  "non-ASCII digits": ["Closed ２０２６-11-12."],
                  "an impossible date": ["Closed 2026-99-99."],
                  "month 13": ["Closed 2026-13-01."],
                  "month 00": ["Closed 2026-00-12."],
                  "day 00": ["Closed 2026-11-00."],
                  "February 29 outside a leap year": ["Closed 2026-02-29."],
                  "year 0000": ["Closed 0000-11-12."]}
        question = fake.sub(10, title=TITLE, **fake.QUESTION_FORMS["type and label"])
        rows = {name: (question, {"10": comments}) for name, comments in bodies.items()}
        rows["no comments"] = (question, {})
        rows["in another repository, answered only here"] = (
            fake.sub(10, repository="Partner/multipli", title=TITLE, **fake.QUESTION_FORMS["type and label"]),
            {"10": ["Closed 2026-11-12."]})
        for name, (sub, comments) in rows.items():
            with self.subTest(row=name):
                self.assertRefused(run(["3"], gated([sub], comments=comments)), 10)


class QuestionScopeTests(QuestionCase):
    """unanswered: only the task's direct parent is checked, and only when its issue type is Requirement or Bug, in
    that exact case; a Question above the parent or under the task doesn't refuse."""

    def test_a_parent_of_another_type_is_not_checked(self):
        # A Question parent is skipped instead (test_a_question_ancestor_is_skipped_and_the_walk_goes_on).
        for parent in ("Feature", "Task", None, "Req", "Requirements", "bu", "REQUIREMENT", "bug"):
            with self.subTest(parent=parent):
                result = run(["3"], gated([fake.sub(10, title=TITLE, **fake.QUESTION_FORMS["type and label"])], parent))
                if parent is None:
                    self.assertEqual(3, result.code, result.err)
                    self.assertIn("issue #2 needs a verified type", result.err)
                    self.assertNotIn(fake.item_id(2), edited(result))
                else:
                    self.assertStarted(result)
                self.assertEqual([], [c for c in result.calls if c[:1] == ["api"] and "sub_issues" in c[-1]])

    def test_a_question_ancestor_is_skipped_and_the_walk_goes_on(self):
        # #1693 ruling 1: a Question (type or label, open) gets no Status and isn't read on the project; the walk goes
        # on to the next ancestor. Each row: (the Question, the record change, the issues set).
        rows = {"parent of type Question": ("2", lambda r: typed(r, "Question"), (3, 1)),
                "parent with the question label": ("2", lambda r: dict(r, labels=[{"name": "question"}]), (3, 1)),
                "grandparent of type Question": ("1", lambda r: typed(r, "Question"), (3, 2))}
        for name, (holder, change, started) in rows.items():
            with self.subTest(row=name):
                state = gated([])
                state["rest_issues"][holder] = change(state["rest_issues"][holder])
                result = run(["3"], state)
                self.assertEqual((0, ""), (result.code, result.err))
                self.assertEqual(ids(*started), edited(result))
                self.assertEqual(["#%d Status: In Progress" % n for n in started]
                                 + ["Read back #%d: In Progress" % n for n in started], result.out.splitlines())
                self.assertEqual({"1": "Planned", "2": "Todo"}[holder], fake.status_of(result.final, int(holder)))
                # No project-item read of the Question holder (the Not Ready query also sends the project number, 2).
                self.assertEqual([], [c for c in result.calls
                                      if fake.item_read(c) and c[-2:] == ["-F", "number=%s" % holder]])

    def test_questions_above_the_parent_or_under_the_task_do_not_refuse(self):
        rows = {"under the grandparent Feature": ("1", "Feature"),
                "under the grandparent Requirement": ("1", "Requirement"),
                "under the task": ("3", "Task")}
        for name, (holder, kind) in rows.items():
            with self.subTest(row=name):
                state = gated([fake.sub(4, kind="Task", title="Another task")])
                state["rest_issues"][holder] = typed(state["rest_issues"][holder], kind)
                state["sub_issues"][holder] = [fake.sub(10, title=TITLE, **fake.QUESTION_FORMS["type and label"])]
                self.assertStarted(run(["3"], state))

    def test_a_requirement_with_no_question_starts_the_task_as_today(self):
        rows = {"only the task": [task_sub()], "no sub-issues": []}
        for name, subs in rows.items():
            with self.subTest(row=name):
                state = gated([])
                state["sub_issues"]["2"] = subs
                self.assertStarted(run(["3"], state))


class QuestionPagingTests(QuestionCase):
    """sub_issues and comments: the parent's sub-issues, and each open Question's comments, are read on every page,
    and no page after a short one."""

    def test_an_unanswered_question_past_the_first_page_is_refused(self):
        tasks = [fake.sub(100 + n, kind="Task", title="Task %d" % n) for n in range(99)]
        result = run(["3"], gated(tasks + [fake.sub(10, title=TITLE, **fake.QUESTION_FORMS["type and label"])]))
        self.assertRefused(result, 10)
        self.assertIn(["api", "repos/DiscipledChurch/multipli/issues/2/sub_issues?per_page=100&page=2"], result.calls)

    def test_comments_are_read_page_by_page_until_a_short_page(self):
        path = "repos/DiscipledChurch/multipli/issues/10/comments?per_page=100&page=%d"
        for count, pages in ((99, 1), (100, 2), (101, 2), (200, 3)):
            with self.subTest(comments=count):
                bodies = ["Comment %d." % n for n in range(count - 1)] + ["Closed 2026-11-12."]
                question = fake.sub(10, title=TITLE, **fake.QUESTION_FORMS["type and label"])
                result = run(["3"], gated([question], comments={"10": bodies}))
                self.assertStarted(result)
                self.assertEqual([["api", path % page] for page in range(1, pages + 1)],
                                 [c for c in result.calls if c[:1] == ["api"] and "/comments" in c[-1]])


class QuestionReadFailureTests(QuestionCase):
    """start_task: a failed or unexpected sub-issue or comment read exits 3 and sets nothing."""

    def test_a_failed_or_unexpected_question_read_exits_3_without_writes(self):
        def replaced(**fields):
            """A Task sub-issue, so its labels are read, with the fields replaced."""
            return [dict(fake.sub(10, labels=("question", "tooling"), kind="Task", title=TITLE), **fields)]

        question = fake.sub(10, title=TITLE, **fake.QUESTION_FORMS["type and label"])
        rows = {"sub-issue read fails": ([question], {"fail_sub_issues": True}),
                "comment read fails": ([question], {"fail_comments": True}),
                "a sub-issue without a state": ([{k: v for k, v in question.items() if k != "state"}], {}),
                "a sub-issue without labels": (
                    [{k: v for k, v in fake.sub(10, labels=("question", "tooling"), kind="Task", title=TITLE).items()
                      if k != "labels"}], {}),
                "a sub-issue that isn't an object": (["#10"], {}),
                "a type that isn't an object": (replaced(type="Question"), {}),
                "a type name that isn't a string": (replaced(type={"name": 7}), {}),
                "labels that aren't a list of objects": (replaced(labels="question"), {}),
                "a label name that isn't a string": (replaced(labels=[{"name": None}]), {}),
                "a sub-issue without a repository URL": (
                    [{k: v for k, v in question.items() if k != "repository_url"}], {}),
                "a repository URL that isn't a string": (replaced(type={"name": "Question"}, repository_url=7), {}),
                "a repository URL without a repository": (
                    replaced(type={"name": "Question"}, repository_url=REPOSITORY_API.rsplit("/", 1)[0]), {}),
                "a repository URL on another host": (
                    replaced(type={"name": "Question"},
                             repository_url="https://api-github.com/repos/DiscipledChurch/multipli"), {}),
                "a repository URL with a trailing path": (
                    replaced(type={"name": "Question"}, repository_url=REPOSITORY_API + "/issues"), {}),
                "a repository URL whose trailing path names an answered Question": (
                    replaced(type={"name": "Question"}, repository_url=REPOSITORY_API + "/issues/10/comments?x="),
                    {"comments_value": [{"id": 1, "body": "Closed 2026-11-12."}]}),
                "a comment page that isn't a list": ([question], {"comments_value": None}),
                "a comment page that is an empty object": ([question], {"comments_value": {}}),
                "a comment page that is an empty string": ([question], {"comments_value": ""}),
                "a comment that isn't an object": ([question], {"comments_value": ["Closed 2026-11-12."]}),
                "a null body": ([question], {"comments_value": [{"id": 1, "body": None}]}),
                "a body that is a number": ([question], {"comments_value": [{"id": 1, "body": 7}]}),
                "a sub-issue page that is an empty object": ([question], {"sub_issues_value": {}}),
                "a sub-issue page that is an empty string": ([question], {"sub_issues_value": ""}),
                # Page 1 is full (task #3 and 99 tasks), so page 2 is read.
                "a second sub-issue page that is an empty object": (
                    [fake.sub(100 + n, kind="Task", title="Task %d" % n) for n in range(99)],
                    {"raw_pages": {"repos/DiscipledChurch/multipli/issues/2/sub_issues?per_page=100&page=2": {}}}),
                # Page 1 is full and ends with the stamp, so the Question would count as answered without page 2.
                "a second comment page that is an empty object": (
                    [question], {"comments_value": [{"id": n, "body": "Comment %d." % n} for n in range(99)]
                                 + [{"id": 99, "body": "Closed 2026-11-12."}],
                                 "raw_pages": {
                                     "repos/DiscipledChurch/multipli/issues/10/comments?per_page=100&page=2": {}}})}
        for name, (subs, flags) in rows.items():
            with self.subTest(row=name):
                value = flags.pop("comments_value", "unset")
                page = flags.pop("sub_issues_value", "unset")
                state = gated(subs, **flags)
                if value != "unset":
                    state["comments"] = {"10": value}
                if page != "unset":
                    state["sub_issues"]["2"] = page
                result = run(["3"], state)
                self.assertUnchanged(result, 3)
                self.assertTrue(result.err.startswith("start-task: "), result.err)


RECORD ="<work>/.process-records/plans/" + TASK_BRANCH + ".json"


class PlanGateCase(StartTaskCase):
    def assertPlanRefused(self, result, line):
        """Exit 2, the gate's line printed unchanged inside the refusal, nothing written, no Status touched."""
        self.assertUnchanged(result, 2)
        self.assertEqual("", result.out)
        self.assertEqual("Refused: %s; nothing was changed.\n" % line.replace("<record>", RECORD),
                         re.sub(r"\S*/work/", "<work>/", result.err))
        self.assertEqual([], edited(result))

    def assertRefusedBy(self, setup, line):
        self.assertPlanRefused(run(["3"], chain({3: "Planned", 2: "Todo", 1: "Planned"}), setup, "real"), line)

    def assertStartsWith(self, setup):
        result = run(["3"], chain({3: "Planned", 2: "Todo", 1: "Planned"}), setup, "real")
        self.assertEqual((0, ""), (result.code, result.err))
        self.assertEqual(STARTED, result.out.splitlines())

    def assertCriterionRefused(self, criterion):
        for name, (setup, line) in plans.REFUSED[criterion].items():
            with self.subTest(name):
                self.assertRefusedBy(setup, line)


class PlanApprovalTests(PlanGateCase):
    """start_task (#2321 criteria 1 and 2): the task needs a Codex-approved plan record, checked by plan-review's gate in
    the current worktree before any Status is set; a refusal names the missing step and changes nothing."""

    def test_an_approved_plan_lets_the_task_start_as_before(self):
        result = run(["3"], chain({3: "Planned", 2: "Todo", 1: "Planned"}), lambda world: None, "real")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("", result.err)
        self.assertEqual(ids(3, 2, 1), edited(result))
        self.assertEqual(STARTED, result.out.splitlines())

    def test_each_missing_step_is_named_and_nothing_is_set(self):
        self.assertCriterionRefused(1)

    def test_a_gate_that_fails_exits_3_and_sets_nothing(self):
        result = run(["3"], chain({3: "Planned", 2: "Todo", 1: "Planned"}),
                     plans.switched("update-ref", "-d", "refs/remotes/origin/main"), "real")
        # git's own message may follow on more lines, so the single-line check of assertUnchanged is left out.
        self.assertEqual(3, result.code, result.err)
        self.assertEqual([], fake.writes(result.calls))
        self.assertTrue(result.err.startswith("start-task: plan-review gate for #3 failed (exit 3): plan-review: "
                                              "git merge-base HEAD failed"), result.err)

    def test_main_called_by_an_importer_such_as_state_py_is_gated_too(self):
        # No caller can start a task without the approved plan: there is no flag that turns the gate off.
        setup = plans.edits(lambda record: record["versions"][0].update(text="a plan nobody approved\n"))
        result = run(["3"], chain({3: "Planned", 2: "Todo", 1: "Planned"}), setup, "real", importer=True)
        self.assertUnchanged(result, 2)
        self.assertTrue(result.err.startswith("Refused: plan-review: "), result.err)
        self.assertEqual([], edited(result))
        approved = run(["3"], chain({3: "Planned", 2: "Todo", 1: "Planned"}), lambda world: None, "real",
                       importer=True)
        self.assertEqual((0, ids(3, 2, 1)), (approved.code, edited(approved)))
        with open(os.path.join(here, "..", "start_task.py"), encoding="utf-8") as f:
            self.assertNotIn("gated", f.read())

    def test_the_earlier_refusals_come_first(self):
        result = run(["3"], chain({3: "Complete", 2: "Todo", 1: "Todo"}, {3: "closed"}), lambda world: world.drop(),
                     "real")
        self.assertUnchanged(result, 2)
        self.assertEqual("Refused: #3 is closed or Done; nothing was changed.\n", result.err)
        question = fake.sub(10, title=TITLE, **fake.QUESTION_FORMS["type and label"])
        result = run(["3"], gated([question]), lambda world: world.drop(), "real")
        self.assertUnchanged(result, 2)
        self.assertEqual(named(10), result.err)


class PlanChangeTests(PlanGateCase):
    """Check changed-plan recovery and preserve approval when QA records a later finding."""

    def test_an_unreviewed_rejected_or_unavailable_new_version_is_refused(self):
        self.assertCriterionRefused(3)

    def test_the_approved_new_version_starts_the_task(self):
        self.assertStartsWith(plans.edits(plans.next_version("approved")))

    def test_a_later_finding_preserves_the_approved_start(self):
        for kind in plans.KINDS:
            with self.subTest(kind=kind):
                self.assertStartsWith(plans.edits(plans.with_finding(kind)))

    def test_a_finding_planned_in_the_approved_version_starts_the_task(self):
        text = plans.plan(TASK_CRITERIA, findings=[("F1", plans.FINDING_TEXT)])
        self.assertStartsWith(plans.edits(lambda record: (plans.with_finding("qa")(record),
                                                          plans.forged_version(record, text, "approved"))))


class PlanDiffTests(PlanGateCase):
    """start_task (#2321 criterion 5): a diff outside the approved scope, or inside it without a conformance review of
    exactly that diff, is refused."""

    def test_a_path_outside_the_scope_or_work_with_no_conformance_review_is_refused(self):
        self.assertCriterionRefused(5)


class PlanMatchTests(PlanGateCase):
    """start_task (#2321 criterion 6): the record's issue and branch must be the task's and the checked-out branch."""

    def test_another_branch_the_base_branch_a_detached_head_and_another_issue_are_refused_as_not_matching(self):
        self.assertCriterionRefused(6)


class PlanMalformedTests(PlanGateCase):
    """start_task (#2321 criterion 7): a record that is unreadable or malformed is refused, naming its path and the
    problem."""

    def test_each_malformed_record_is_refused_naming_the_path_and_the_problem(self):
        self.assertCriterionRefused(7)

    def test_an_unreadable_record_is_refused_naming_the_path(self):
        for name, setup in plans.UNREADABLE.items():
            with self.subTest(name):
                result = run(["3"], chain({3: "Planned", 2: "Todo", 1: "Planned"}), setup, "real")
                self.assertUnchanged(result, 2)
                self.assertTrue(re.sub(r"\S*/work/", "<work>/", result.err).startswith(
                    "Refused: " + plans.UNREADABLE_PREFIX.replace("<record>", RECORD)), result.err)


REPOSITORY ="DiscipledChurch/multipli"
TRAIN = "train/2026-11-21-0130"
TRAIN_SHA = "7" * 40
OLDER_TRAIN = "train/2026-11-20-1330"
BLOCKER_REFUSAL = "Refused: #3 can't start until every blocker is merged into %s: %s; nothing was changed.\n"
NO_TRAIN_REFUSAL = ("Refused: #3 can't start: no train branch (%s) to check its blockers %s against; "
                    "nothing was changed.\n")


def merge_oid(number):
    """The merge commit of blocker #number's merged PR, a full SHA of its own."""
    return "%040x" % (0xabc000 + number)


def train_ref(name=TRAIN, sha=TRAIN_SHA):
    return {"ref": "refs/heads/" + name, "object": {"sha": sha, "type": "commit"}}


def blocker_record(number, state="open", repository=REPOSITORY):
    """A blocker, in the shape the REST blocked_by listing returns."""
    return {"number": number, "title": "Blocker %d" % number, "state": state,
            "repository_url": "https://api.github.com/repos/" + repository}


def merged_pr(number, merged=True):
    """A closing PR node of blocker #number: merged into main with a merge commit, or closed without one."""
    node = {"number": 900 + number, "state": "MERGED" if merged else "CLOSED"}
    return dict(node, mergeCommit={"oid": merge_oid(number)} if merged else None)


def blocked(blockers, merges=None, compare=None, refs=None, **flags):
    """chain() for task #3 whose blockers are the records `blockers`, with the train branches `refs` (default the
    newest train branch and an older one, the older listed last), each blocker's closing PRs `merges`
    ({number: [nodes]}) and each compare answer `compare` ({number: status}, of the train head against that
    blocker's merge commit)."""
    state = chain({3: "Planned", 2: "Todo", 1: "Planned"}, **flags)
    state["blocked_by"] = {"3": blockers}
    state["train_ref_records"] = [train_ref(), train_ref(OLDER_TRAIN, "8" * 40)] if refs is None else refs
    state["closing_merges"] = {str(n): nodes for n, nodes in (merges or {}).items()}
    state["compare"] = {"%s...%s" % (TRAIN_SHA, merge_oid(n)): found for n, found in (compare or {}).items()}
    return state


def reads_of(result, *parts):
    """The gh calls whose arguments, joined, hold every one of `parts`."""
    return [c for c in result.calls if all(part in " ".join(c) for part in parts)]


class BlockerCase(StartTaskCase):
    def assertRefusedWith(self, result, recorded, text, code=2):
        """Refused as one line, with nothing set: no write, no set-status.sh call."""
        self.assertUnchanged(result, code)
        self.assertEqual(text, result.err)
        self.assertEqual("", result.out)
        self.assertEqual([], recorded)


class BlockerRefusalTests(BlockerCase):
    """start_task: a task with a blocker that isn't merged into the newest train branch is refused with exit 2, naming
    the train branch and only the blockers not in it, each with its reason, and nothing changes (#2308)."""

    def test_an_open_blocker_is_refused_and_named(self):
        state = blocked([blocker_record(5)])
        result, recorded = run_recorded(["3"], state)
        self.assertRefusedWith(result, recorded, BLOCKER_REFUSAL % (TRAIN, '#5 "Blocker 5" is open'))

    def test_a_blocker_merged_to_main_but_not_into_the_train_is_refused_with_the_train_named(self):
        state = blocked([blocker_record(5, "closed")], {5: [merged_pr(5)]}, {5: "ahead"})
        result, recorded = run_recorded(["3"], state)
        self.assertRefusedWith(result, recorded,
                               BLOCKER_REFUSAL % (TRAIN, '#5 "Blocker 5" is merged but not into ' + TRAIN))
        self.assertEqual([["api", "repos/%s/compare/%s...%s" % (REPOSITORY, TRAIN_SHA, merge_oid(5))]],
                         reads_of(result, "/compare/"))

    def test_a_blocker_closed_without_a_merged_pr_is_refused_as_not_merged(self):
        rows = {"its closing PR was closed": {5: [merged_pr(5, merged=False)]},
                "it has no closing PR": {5: []},
                "its closing PRs are open or closed": {5: [dict(merged_pr(5, merged=False), state="OPEN"),
                                                           merged_pr(5, merged=False)]}}
        for name, merges in rows.items():
            with self.subTest(row=name):
                result, recorded = run_recorded(["3"], blocked([blocker_record(5, "closed")], merges))
                self.assertRefusedWith(result, recorded, BLOCKER_REFUSAL % (
                    TRAIN, '#5 "Blocker 5" was closed without a merged PR'))
                self.assertEqual([], reads_of(result, "/compare/"))

    def test_only_the_blocker_not_in_the_train_is_named(self):
        state = blocked([blocker_record(5, "closed"), blocker_record(6, "closed")],
                        {5: [merged_pr(5)], 6: [merged_pr(6)]}, {5: "behind", 6: "ahead"})
        result, recorded = run_recorded(["3"], state)
        self.assertRefusedWith(result, recorded,
                               BLOCKER_REFUSAL % (TRAIN, '#6 "Blocker 6" is merged but not into ' + TRAIN))
        self.assertNotIn("#5", result.err)

    def test_each_blocker_not_in_the_train_is_named_in_blocked_by_order_with_its_reason(self):
        state = blocked([blocker_record(5), blocker_record(6, "closed"), blocker_record(7, "closed")],
                        {6: [merged_pr(6)], 7: []}, {6: "diverged"})
        result, recorded = run_recorded(["3"], state)
        self.assertRefusedWith(result, recorded, BLOCKER_REFUSAL % (
            TRAIN, '#5 "Blocker 5" is open; #6 "Blocker 6" is merged but not into %s; '
                   '#7 "Blocker 7" was closed without a merged PR' % TRAIN))


class BlockerCrossRepositoryTests(BlockerCase):
    """start_task: a blocker in another repository is never merged into this repository's train."""

    def test_a_blocker_in_another_repository_is_refused_without_a_merge_or_compare_read(self):
        state = blocked([blocker_record(7, "closed", "Partner/multipli")], {7: [merged_pr(7)]}, {7: "behind"})
        result, recorded = run_recorded(["3"], state)
        self.assertRefusedWith(result, recorded, BLOCKER_REFUSAL % (
            TRAIN, '#7 "Blocker 7" is in Partner/multipli, not this repository'))
        self.assertEqual([], reads_of(result, "mergeCommit"))
        self.assertEqual([], reads_of(result, "/compare/"))


class NoTrainBranchTests(BlockerCase):
    """start_task: with blockers and no train branch to check them against, the task is refused with exit 2, naming
    the missing train branch and the blockers, and nothing changes."""

    def test_no_branch_with_the_train_prefix_is_refused_and_names_the_blockers(self):
        state = blocked([blocker_record(5, "closed"), blocker_record(6)], refs=[])
        result, recorded = run_recorded(["3"], state)
        self.assertRefusedWith(result, recorded, NO_TRAIN_REFUSAL % ("no branch starting train/ on " + REPOSITORY,
                                                                      "#5, #6"))

    def test_a_project_without_a_train_prefix_is_refused_and_names_the_blockers(self):
        project = copy.deepcopy(fake.PROJECT_DATA)
        del project["train"]
        result, recorded = run_recorded(["3"], blocked([blocker_record(5)]), project=project)
        self.assertRefusedWith(result, recorded, NO_TRAIN_REFUSAL % ("project.json has no train.branchPrefix", "#5"))
        self.assertEqual([], reads_of(result, "matching-refs"))


class BlockersMergedTests(BlockerCase):
    """start_task: a task whose blockers are all merged into the newest train branch, or that has none, starts as
    today."""

    def assertStartedAfter(self, result, recorded):
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("", result.err)
        self.assertEqual(STARTED, result.out.splitlines())
        self.assertEqual([["3", "In Progress"], ["2", "In Progress"], ["1", "In Progress"]], recorded)

    def test_every_blocker_merged_into_the_train_starts_the_task_after_the_reads(self):
        state = blocked([blocker_record(5, "closed"), blocker_record(6, "closed")],
                        {5: [merged_pr(5)], 6: [merged_pr(6)]}, {5: "behind", 6: "identical"})
        result, recorded = run_recorded(["3"], state)
        self.assertStartedAfter(result, recorded)
        base = "repos/%s/" % REPOSITORY
        self.assertEqual([["api", base + "issues/3/dependencies/blocked_by?per_page=100&page=1"]],
                         reads_of(result, "issues/3/dependencies/blocked_by"))
        self.assertEqual([["api", base + "git/matching-refs/heads/train/"]], reads_of(result, "matching-refs"))
        self.assertEqual([5, 6], [int(c[-1].partition("=")[2]) for c in reads_of(result, "mergeCommit")])
        self.assertEqual([["api", "%scompare/%s...%s" % (base, TRAIN_SHA, merge_oid(n))] for n in (5, 6)],
                         reads_of(result, "/compare/"))

    def test_a_blocker_with_one_merged_pr_among_closed_ones_is_merged_when_that_pr_is_in_the_train(self):
        nodes = [merged_pr(5, merged=False), dict(merged_pr(5), number=950)]
        result, recorded = run_recorded(["3"], blocked([blocker_record(5, "closed")], {5: nodes}, {5: "behind"}))
        self.assertStartedAfter(result, recorded)
        self.assertEqual([["api", "repos/%s/compare/%s...%s" % (REPOSITORY, TRAIN_SHA, merge_oid(5))]],
                         reads_of(result, "/compare/"))

    def test_a_task_without_blockers_starts_with_the_blocker_read_and_no_train_read(self):
        state = blocked([], refs=[])
        result, recorded = run_recorded(["3"], state)
        self.assertStartedAfter(result, recorded)
        self.assertEqual(1, len(reads_of(result, "issues/3/dependencies/blocked_by")))
        self.assertEqual([], reads_of(result, "matching-refs"))

    def test_101_train_refs_are_read_in_one_call_and_the_newest_ones_head_is_compared(self):
        older = [train_ref("train/2026-10-01-%04d" % n, "9" * 40) for n in range(100)]
        state = blocked([blocker_record(5, "closed")], {5: [merged_pr(5)]}, {5: "behind"}, refs=older + [train_ref()])
        result, recorded = run_recorded(["3"], state)
        self.assertStartedAfter(result, recorded)
        self.assertEqual([["api", "repos/%s/git/matching-refs/heads/train/" % REPOSITORY]],
                         reads_of(result, "matching-refs"))
        self.assertEqual([["api", "repos/%s/compare/%s...%s" % (REPOSITORY, TRAIN_SHA, merge_oid(5))]],
                         reads_of(result, "/compare/"))


class BlockerReadFailureTests(BlockerCase):
    """start_task: a failed or unexpected blocker, train branch, merge or compare read exits 3 and sets nothing."""

    def test_a_failed_or_unexpected_blocker_read_exits_3_without_writes(self):
        closed = [blocker_record(5, "closed")]
        merges = {5: [merged_pr(5)]}
        rows = {"a ref without an object": blocked(closed, merges, {5: "behind"}, refs=[{"ref": "refs/heads/" + TRAIN}]),
                "a ref whose sha isn't a string": blocked(closed, merges, {5: "behind"},
                                                          refs=[train_ref(sha=7)]),
                "refs that aren't a list": blocked(closed, merges, {5: "behind"}, refs={}),
                "a compare status GitHub doesn't send": blocked(closed, merges, {5: "sideways"}),
                "a compare that fails": blocked(closed, merges, {5: "behind"}, fail_compare=True),
                "more closing PRs than the nodes read": blocked(closed, merges, {5: "behind"}, closing_merges_extra=1),
                "a blocker without a state": blocked([{k: v for k, v in blocker_record(5).items() if k != "state"}])}
        for name, state in rows.items():
            with self.subTest(row=name):
                result, recorded = run_recorded(["3"], state)
                self.assertUnchanged(result, 3)
                self.assertTrue(result.err.startswith("start-task: "), result.err)
                self.assertEqual([], recorded)


def in_progress(number, kind="Task", status="In Progress", repository=fake.SLUG):
    """A project item for issue #number of `repository` with the issue type `kind` (None: no type) and the title "Work
    <number>"."""
    value = fake.item(number, status, repository=repository)
    value["type"] = kind
    value["content"]["title"] = "Work %d" % number
    return value


def tasks(numbers, kind="Task"):
    return [in_progress(number, kind) for number in numbers]


def cap_state(others, **flags):
    """A fake-gh state for task #3, a Todo issue of type Task with no parent, and the other project items."""
    rest = {"3": {**rest_issue(3), "type": {"name": "Task"}}}
    return fake.scenario([fake.item(3, "Todo")] + others, rest_issues=rest, **flags)


LISTED = re.compile(r'#([0-9]+) "(Work [0-9]+)"')


class TaskCapTests(StartTaskCase):
    """start_task: a Task isn't started while 10 other Tasks are In Progress (#2307); only issues of type Task count,
    the count is read on every start, and a count that can't be read refuses the start."""

    def assertStarted(self, result):
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(ids(3), edited(result))
        self.assertEqual("In Progress", fake.status_of(result.final, 3))
        self.assertIn("Read back #3: In Progress", result.out.splitlines())

    def test_an_eleventh_task_is_refused_naming_the_ten(self):
        result = run(["3"], cap_state(tasks(range(11, 21))))
        self.assertUnchanged(result, 2)
        for number in range(11, 21):
            self.assertIn('#%d "Work %d"' % (number, number), result.err)
        self.assertEqual("Todo", fake.status_of(result.final, 3))

    def test_nine_in_progress_tasks_allow_the_start_and_ten_refuse_it(self):
        self.assertStarted(run(["3"], cap_state(tasks(range(11, 20)))))
        result = run(["3"], cap_state(tasks(range(11, 21))))
        self.assertUnchanged(result, 2)
        self.assertEqual("Todo", fake.status_of(result.final, 3))

    def test_in_progress_features_bugs_and_requirements_are_not_counted(self):
        others = [in_progress(21, "Feature"), in_progress(22, "Bug"), in_progress(23, "Requirement")]
        result = run(["3"], cap_state(tasks(range(11, 21)) + others))
        self.assertUnchanged(result, 2)
        self.assertIn("10 Tasks are In Progress", result.err)
        self.assertEqual(10, len(LISTED.findall(result.err)))
        self.assertNotRegex(result.err, r"#2[123]\b")
        self.assertStarted(run(["3"], cap_state(tasks(range(11, 20)) + others)))

    def test_a_task_leaving_in_progress_lets_the_next_start_through(self):
        refused = run(["3"], cap_state(tasks(range(11, 21))))
        self.assertUnchanged(refused, 2)
        state = refused.final
        for found in state["items"]:
            if found["content"].get("number") == 11 and found.get("status") == "In Progress":
                found["status"] = "Complete"
        self.assertStarted(run(["3"], state))

    def test_the_refusal_lists_exactly_ten_numbers_and_titles_at_each_boundary(self):
        nine = run(["3"], cap_state(tasks(range(11, 20))))
        self.assertStarted(nine)
        self.assertNotIn("Refused", nine.err)
        rows = {"ten": (range(11, 21), 10), "eleven, in reverse order": (range(31, 20, -1), 11)}
        for name, (numbers, count) in rows.items():
            with self.subTest(row=name):
                result = run(["3"], cap_state(tasks(numbers)))
                self.assertUnchanged(result, 2)
                self.assertIn("%d Tasks are In Progress" % count, result.err)
                listed = LISTED.findall(result.err)
                self.assertEqual(10, len(listed), result.err)
                self.assertEqual([(str(n), "Work %d" % n) for n in sorted(numbers)[:10]], listed)

    def test_an_unreadable_count_refuses_the_start_and_names_the_failure(self):
        rows = {"the query fails": ({"fail_task_cap": True}, "HTTP 502"),
                "GraphQL errors": ({"in_progress_errors": True}, "returned errors"),
                "a next page with no cursor": ({"in_progress_stuck": True}, "no cursor")}
        for name, (flags, named) in rows.items():
            with self.subTest(row=name):
                result = run(["3"], cap_state(tasks(range(11, 16)), **flags))
                self.assertUnchanged(result, 3)
                self.assertTrue(result.err.startswith("start-task: "), result.err)
                self.assertIn(named, result.err)
                self.assertEqual("Todo", fake.status_of(result.final, 3))

    def test_a_task_in_another_repository_with_the_same_number_is_counted(self):
        others = tasks(range(11, 20)) + [in_progress(3, repository=fake.OTHER_SLUG)]
        result = run(["3"], cap_state(others))
        self.assertUnchanged(result, 2)
        self.assertIn("10 Tasks are In Progress", result.err)
        self.assertEqual(10, len(LISTED.findall(result.err)), result.err)
        self.assertEqual("Todo", fake.status_of(result.final, 3))

    def test_only_issues_of_type_task_are_counted(self):
        for kind in ("Question", "Feature", None):
            with self.subTest(other=kind):
                self.assertStarted(run(["3"], cap_state(tasks(range(11, 20)) + [in_progress(21, kind)])))
        result = run(["3"], cap_state(tasks(range(11, 21)) + [in_progress(21, "Question")]))
        self.assertUnchanged(result, 2)
        self.assertIn("10 Tasks are In Progress", result.err)
        self.assertEqual(10, len(LISTED.findall(result.err)))
        self.assertNotRegex(result.err, r"#21\b")


def blocker(number, title=TITLE, state="open"):
    """A record of an ancestor's blocked-by list, as the REST listing returns it."""
    return {"number": number, "title": title, "state": state, "repository_url": REPOSITORY_API, "labels": []}


def ancestors_blocked(state, **by):
    """The fake-gh state with the ancestors' blocked-by lists replaced: ancestors_blocked(state, _2=[blocker(9)])."""
    state["blocked_by"].update({key[1:]: records for key, records in by.items()})
    return state


def clause(role, ancestor, *numbers):
    return "; ".join('its %s #%d is blocked by #%d "%s"' % (role, ancestor, n, TITLE) for n in numbers)


def refusal(*clauses):
    return "Refused: #3 can't start while %s; nothing was changed.\n" % "; ".join(clauses)


class BlockedCase(StartTaskCase):
    STATUSES = {3: "Planned", 2: "Todo", 1: "Planned"}

    def assertBlocked(self, state, message):
        """Refused with exit 2 and exactly `message` on stderr: nothing on stdout, no set-status.sh call, no write, no
        Status changed."""
        result, recorded = run_recorded(["3"], state)
        self.assertUnchanged(result, 2)
        self.assertEqual(message, result.err)
        self.assertEqual("", result.out)
        self.assertEqual([], recorded)
        for number, status in self.STATUSES.items():
            self.assertEqual(status, fake.status_of(result.final, number))
        return result

    def chain(self, **by):
        return ancestors_blocked(chain(self.STATUSES), **by)


class BlockedParentTests(BlockedCase):
    """start_task: a task whose parent has an open blocker is refused with exit 2, naming the parent and the blocker."""

    def test_a_parent_with_an_open_blocker_refuses_the_child(self):
        pr = {"number": 70, "baseRefName": "main", "headRefOid": "a" * 40}
        rows = {"no closing PR": [],
                "an open closing PR in no train branch": [dict(pr, state="OPEN")],
                "a closed unmerged closing PR": [dict(pr, state="CLOSED")],
                "a closing PR merged into another branch": [dict(pr, state="MERGED", baseRefName="feature/x")]}
        for name, closing in rows.items():
            with self.subTest(row=name):
                state = self.chain(_2=[blocker(9)])
                state["closing_prs"] = {"9": closing}
                self.assertBlocked(state, refusal(clause("parent", 2, 9)))
        with self.subTest(row="no train branches"):
            state = self.chain(_2=[blocker(9)])
            state["train_ref_heads"] = {}
            self.assertBlocked(state, refusal(clause("parent", 2, 9)))

    def test_every_blocker_of_the_parent_is_named_in_list_order(self):
        state = self.chain(_2=[blocker(12), blocker(9)])
        self.assertBlocked(state, refusal(clause("parent", 2, 12, 9)))

    def test_a_blocked_by_list_on_a_second_page_is_read(self):
        state = self.chain(_2=[blocker(100 + n) for n in range(100)] + [blocker(9)])
        result = self.assertBlocked(state, refusal(clause("parent", 2, *range(100, 200), 9)))
        self.assertIn(["api", "repos/DiscipledChurch/multipli/issues/2/dependencies/blocked_by?per_page=100&page=2"],
                      result.calls)


class BlockedGrandparentTests(BlockedCase):
    """start_task: a task whose grandparent has an open blocker is refused with exit 2, naming the grandparent and the
    blocker; a blocked parent and grandparent are named in one line, the parent first."""

    def test_a_grandparent_with_an_open_blocker_refuses_the_child(self):
        self.assertBlocked(self.chain(_1=[blocker(9)]), refusal(clause("grandparent", 1, 9)))

    def test_a_blocked_parent_and_grandparent_are_named_in_one_line_parent_first(self):
        state = self.chain(_2=[blocker(8)], _1=[blocker(9)])
        self.assertBlocked(state, refusal(clause("parent", 2, 8), clause("grandparent", 1, 9)))


class NoParentCheckTests(BlockedCase):
    """start_task: a task without a parent has no ancestor to check, so no ancestor's blocked-by list is read (only
    the task's own, #2308) and it starts."""

    def test_a_child_without_a_parent_has_no_ancestor_check_and_starts(self):
        for name, remove in (("a null parent_issue_url", False), ("no parent_issue_url key", True)):
            with self.subTest(row=name):
                state = self.chain(_2=[blocker(9)], _1=[blocker(8)])
                state["rest_issues"]["3"]["parent_issue_url"] = None
                if remove:
                    del state["rest_issues"]["3"]["parent_issue_url"]
                result = run(["3"], state)
                self.assertEqual((0, ""), (result.code, result.err))
                self.assertEqual(ids(3), edited(result))
                self.assertEqual("In Progress", fake.status_of(result.final, 3))
                self.assertEqual([["api", "repos/DiscipledChurch/multipli/issues/3/dependencies/blocked_by"
                                          + "?per_page=100&page=1"]],
                                 [c for c in result.calls if any("dependencies" in part for part in c)])


class UnreadableCase(BlockedCase):
    """A refusal with exit 3: one `Refused: #3 can't start:` line naming the role, the number and the failure, and
    nothing changed."""

    ROLES = (("parent", 2), ("grandparent", 1))

    def assertUnreadable(self, state, role, number):
        result, recorded = run_recorded(["3"], state)
        self.assertUnchanged(result, 3)
        self.assertTrue(result.err.startswith("Refused: #3 can't start: can't read "), result.err)
        self.assertIn(" of its %s #%d: " % (role, number), result.err)
        self.assertTrue(result.err.endswith("; nothing was changed.\n"), result.err)
        self.assertEqual("", result.out)
        self.assertEqual([], recorded)
        for target, status in self.STATUSES.items():
            self.assertEqual(status, fake.status_of(result.final, target))
        return result


class UnreadableAncestorTests(UnreadableCase):
    """start_task: a parent or grandparent whose record or blocked-by list can't be read is refused with exit 3."""

    def test_an_ancestor_record_that_cant_be_read_is_refused(self):
        for role, number in self.ROLES:
            for name, record in (("not found", None), ("not an object", [])):
                with self.subTest(role=role, record=name):
                    state = self.chain()
                    if record is None:
                        del state["rest_issues"][str(number)]
                    else:
                        state["rest_issues"][str(number)] = record
                    self.assertUnreadable(state, role, number)

    def test_an_ancestor_blocked_by_list_that_cant_be_read_is_refused(self):
        for role, number in self.ROLES:
            rows = {"the listing fails": {"fail_blocked_by": [number]},
                    "a page that isn't a list": {"blocked_by": {"3": [], "2": [], "1": [], str(number): {}}},
                    "an entry without a title": {"blocked_by": {"3": [], "2": [], "1": [],
                                                                str(number): [{"number": 9, "state": "open"}]}}}
            for name, flags in rows.items():
                with self.subTest(role=role, row=name):
                    self.assertUnreadable(chain(self.STATUSES, **flags), role, number)

    def test_a_blocked_by_entry_whose_state_is_neither_open_nor_closed_is_refused(self):
        for role, number in self.ROLES:
            for name, value in {"null": None, "OPEN": "OPEN"}.items():
                with self.subTest(role=role, state=name):
                    entry = blocker(9, state=value)
                    result = self.assertUnreadable(self.chain(**{"_%d" % number: [entry]}), role, number)
                    self.assertIn("can't read the blocked-by list of its %s #%d: " % (role, number), result.err)



ANCESTOR_TRAIN, ANCESTOR_TRAIN_SHA, HEAD = "train/2026-11-24-0900", "b" * 40, "a" * 40


def closing_pr(state="OPEN", base="main", head=HEAD):
    return {"number": 70, "state": state, "baseRefName": base, "headRefOid": head}


def in_train(state, status):
    """The train branch ANCESTOR_TRAIN at ANCESTOR_TRAIN_SHA, and the compare of HEAD against it answering `status`."""
    state["train_ref_heads"] = {ANCESTOR_TRAIN: ANCESTOR_TRAIN_SHA}
    state["compare"] = {"%s...%s" % (ANCESTOR_TRAIN_SHA, HEAD): status}
    return state


class ReleasedBlockerTests(BlockedCase):
    """start_task: a closed blocker, or an open one whose closing PR is in the merge train, no longer holds the child
    back."""

    def assertStartsAs(self, state, numbers=(3, 2, 1)):
        result = run(["3"], state)
        self.assertEqual((0, ""), (result.code, result.err))
        self.assertEqual(ids(*numbers), edited(result))
        self.assertEqual(["#%d Status: In Progress" % n for n in numbers]
                         + ["Read back #%d: In Progress" % n for n in numbers], result.out.splitlines())
        return result

    def test_unblocked_parent_and_grandparent_let_the_child_start(self):
        rows = {"no blockers": self.chain(),
                "closed blockers": self.chain(_2=[blocker(9, state="closed")], _1=[blocker(8, state="closed")])}
        for name, state in rows.items():
            with self.subTest(row=name):
                self.assertStartsAs(state)

    def test_a_parent_blocker_merged_into_the_train_no_longer_blocks(self):
        rows = {"head behind a train branch": in_train(self.chain(_2=[blocker(9)]), "behind"),
                "head identical to a train branch": in_train(self.chain(_2=[blocker(9)]), "identical"),
                "merged into the default branch": self.chain(_2=[blocker(9)])}
        for name, state in rows.items():
            state["closing_prs"] = {"9": [closing_pr("MERGED" if name.startswith("merged") else "OPEN")]}
            with self.subTest(row=name):
                self.assertStartsAs(state)

    def test_a_grandparent_blocker_merged_into_the_train_no_longer_blocks(self):
        state = in_train(self.chain(_1=[blocker(9)]), "behind")
        state["closing_prs"] = {"9": [closing_pr()]}
        self.assertStartsAs(state)

    def test_a_blocker_whose_pr_is_not_in_the_train_still_blocks(self):
        rows = {"head ahead of the train branch": (in_train, "ahead", closing_pr()),
                "head diverged from the train branch": (in_train, "diverged", closing_pr()),
                "merged into another branch": (in_train, "ahead", closing_pr("MERGED", base="feature/x"))}
        for name, (prepare, status, pr) in rows.items():
            with self.subTest(row=name):
                state = prepare(self.chain(_2=[blocker(9)]), status)
                state["closing_prs"] = {"9": [pr]}
                self.assertBlocked(state, refusal(clause("parent", 2, 9)))

    def test_the_train_branches_are_read_once_however_many_there_are(self):
        refs = {"train/2026-11-24-%04d" % n: "%040x" % (n + 1) for n in range(100)}
        refs[ANCESTOR_TRAIN] = ANCESTOR_TRAIN_SHA
        state = in_train(self.chain(_2=[blocker(9)]), "behind")
        state["train_ref_heads"] = refs
        state["closing_prs"] = {"9": [closing_pr()]}
        result = self.assertStartsAs(state)
        self.assertEqual([["api", "repos/DiscipledChurch/multipli/git/matching-refs/heads/train/"]],
                         [c for c in result.calls if len(c) == 2 and "matching-refs" in c[1]])


class GreatGrandparentTests(BlockedCase):
    """start_task: only the parent and grandparent are checked; a blocker of a great-grandparent doesn't refuse."""

    def test_a_blocked_great_grandparent_does_not_hold_the_child_back(self):
        rest = {str(n): rest_issue(n, n - 1 if n > 1 else None) for n in (4, 3, 2, 1)}
        state = fake.scenario([fake.item(n, "Planned") for n in (4, 3, 2, 1)], rest_issues=rest,
                              blocked_by={"4": [], "3": [], "2": [], "1": [blocker(8)]})
        result = run(["4"], state)
        self.assertEqual((0, ""), (result.code, result.err))
        self.assertEqual(ids(4, 3, 2, 1), edited(result))
        self.assertEqual(["#%d Status: In Progress" % n for n in (4, 3, 2, 1)]
                         + ["Read back #%d: In Progress" % n for n in (4, 3, 2, 1)], result.out.splitlines())
        self.assertEqual([], [c for c in result.calls if any("issues/1/dependencies" in part for part in c)])


class UnreadableBlockerTests(UnreadableCase):
    """start_task: a blocker whose closing PRs, or the train branches, a compare or the default branch can't be read
    refuses the task with exit 3, naming the failed read."""

    def test_a_blocker_read_that_cant_be_made_is_refused(self):
        outside = dict(blocker(9), repository_url="https://api.github.com/repos/Partner/multipli")
        rows = {"the closing-PR query fails": ({"fail_closing_prs": [9]}, blocker(9)),
                "the closing PRs aren't a list": ({"closing_prs": {"9": "none"}}, blocker(9)),
                "a closing PR without a head": ({"closing_prs": {"9": [{"number": 70, "state": "OPEN",
                                                                       "baseRefName": "feature/x"}]}}, blocker(9)),
                "the blocker is in another repository": ({}, outside)}
        for role, number in self.ROLES:
            for name, (flags, entry) in rows.items():
                with self.subTest(role=role, row=name):
                    state = self.chain(**{"_%d" % number: [entry]})
                    state.update(flags)
                    self.assertUnreadable(state, role, number)

    def test_a_train_read_that_cant_be_made_is_refused(self):
        rows = {"the train-branch listing fails": {"fail_train_refs": True},
                "a compare fails": {"fail_compare": True},
                "the default-branch read fails": {"fail_default_branch": True}}
        for role, number in self.ROLES:
            for name, flags in rows.items():
                with self.subTest(role=role, row=name):
                    state = in_train(self.chain(**{"_%d" % number: [blocker(9)]}), "ahead")
                    state["closing_prs"] = {"9": [closing_pr()]}
                    state.update(flags)
                    self.assertUnreadable(state, role, number)


def with_resume(state, items, blockers, comments=None):
    """The chain `state` with the resume check's scene (run_resume_check.world): the In Progress `items`, their
    `blockers` and `comments`; each item is also an In Progress issue of the project with a REST record, so it can
    be started."""
    part = resume.world(items, blockers, comments)
    for key in ("in_progress_items", "blocked_by", "closing_prs", "compare", "train_refs"):
        state[key] = part[key]
    state.setdefault("comments", {}).update(part["comments"])
    for item in items:
        state["items"].append(fake.item(item["number"], "In Progress"))
        state["rest_issues"].setdefault(str(item["number"]), rest_issue(item["number"]))
    return state


def comments_posted(result):
    return [c for c in result.calls if c[:2] == ["issue", "comment"]]


class ResumeFirstTests(StartTaskCase):
    """start_task: the resume check runs first, before any other read, and prints its listing before start-task's
    own lines."""

    def test_the_check_runs_before_any_other_read(self):
        state = with_resume(chain({3: "Planned", 2: "Todo", 1: "Todo"}), [resume.task(20, "Twenty")],
                            {20: [resume.open_in_train(8), resume.open_without_pr(9)]})
        result = run(["3"], state)
        self.assertEqual(0, result.code, result.err)
        self.assertIn("InProgressTasks", result.calls[0][3])
        self.assertEqual('#20 "Twenty": waiting; blockers: #8 merged, #9 not merged (open)', result.out.splitlines()[0])
        self.assertEqual(ids(3, 2, 1), edited(result))


class ResumeRefusalTests(StartTaskCase):
    """start_task: while an In Progress item is resumable, any other task is refused (exit 2) naming each resumable
    item and the command to run, and nothing changes; the resumable item itself is continued, and the Resumed:
    comment is posted once the rest of start_task has succeeded."""

    def test_other_work_is_refused_naming_each_item_and_nothing_is_set(self):
        state = with_resume(chain({3: "Planned", 2: "Todo", 1: "Todo"}), [resume.task(20, "Twenty"),
                            resume.task(21, "Twenty-one")], {20: [resume.merged_in_closed(4)],
                                                             21: [resume.merged_in_closed(5)]})
        result = run(["3"], state)
        self.assertUnchanged(result, 2)
        for name in ('#20 "Twenty"', '#21 "Twenty-one"', "start-task.sh"):
            self.assertIn(name, result.err)
        self.assertNotIn(["api", "repos/DiscipledChurch/multipli/issues/3"], result.calls)
        self.assertEqual("Planned", fake.status_of(result.final, 3))

    def test_the_refusal_names_only_the_resumable_item(self):
        state = with_resume(chain({3: "Planned", 2: "Todo", 1: "Todo"}), [resume.task(20, "Twenty"),
                            resume.task(22, "Twenty-two")], {20: [resume.merged_in_closed(4)],
                                                             22: [resume.open_in_train(5, "ahead")]})
        result = run(["3"], state)
        self.assertUnchanged(result, 2)
        self.assertIn('#20 "Twenty"', result.err)
        self.assertNotIn("#22", result.err)
        self.assertEqual(['#20 "Twenty": resumable; blockers: #4 merged',
                          '#22 "Twenty-two": waiting; blockers: #5 not merged (open)'], result.out.splitlines())

    def test_an_issue_already_in_progress_is_not_new_work(self):
        state = with_resume(chain({3: "In Progress", 2: "Todo", 1: "Todo"}), [resume.task(20, "Twenty")],
                            {20: [resume.merged_in_closed(4)]})
        result = run(["3"], state)
        self.assertEqual(0, result.code, result.err)
        self.assertEqual('#20 "Twenty": resumable; blockers: #4 merged', result.out.splitlines()[0])
        self.assertIn("Kept #3: In Progress.", result.out.splitlines())
        self.assertEqual([], comments_posted(result))

    def test_a_task_in_a_status_start_task_does_not_start_from_is_not_new_work(self):
        # Existing work (a fix of a Not Ready task, a Complete one under review): the check lists, and start-task goes on.
        for status in ("Not Ready", "Complete", "Needs Review", "Ready"):
            with self.subTest(status=status):
                state = with_resume(chain({3: status, 2: "Todo", 1: "Todo"}), [resume.task(20, "Twenty")],
                                    {20: [resume.merged_in_closed(4)]})
                result = run(["3"], state)
                self.assertEqual(0, result.code, result.err)
                self.assertEqual('#20 "Twenty": resumable; blockers: #4 merged', result.out.splitlines()[0])
                self.assertIn("Kept #3: %s." % status, result.out.splitlines())
                self.assertEqual([], comments_posted(result))

    def test_a_task_start_task_would_set_in_progress_is_new_work(self):
        for status in ("Todo", "Planned", None):
            with self.subTest(status=status):
                state = with_resume(chain({3: status, 2: "Todo", 1: "Todo"}), [resume.task(20, "Twenty")],
                                    {20: [resume.merged_in_closed(4)]})
                self.assertUnchanged(run(["3"], state), 2)

    def test_continuing_the_item_posts_the_resumed_comment_with_the_blockers_ascending(self):
        state = with_resume(chain({3: "Planned", 2: "Todo", 1: "Todo"}), [resume.task(20, "Twenty")],
                            {20: [resume.merged_in_closed(9), resume.merged_in_closed(4)]})
        # #20's own blockers are its resume blockers, so they must also be merged into the newest train (#2308).
        state["train_ref_records"] = [train_ref()]
        state["closing_merges"] = {str(n): [merged_pr(n)] for n in (4, 9)}
        state["compare"].update({"%s...%s" % (TRAIN_SHA, merge_oid(n)): "behind" for n in (4, 9)})
        result = run(["20"], state)
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(1, len(comments_posted(result)), result.calls)
        self.assertEqual([{"body": "Resumed: every blocker (#4, #9) is merged into the train."}],
                         result.final["comments"]["20"])
        self.assertEqual([], edited(result))
        self.assertIn("Kept #20: In Progress.", result.out.splitlines())

    def test_no_comment_when_the_rest_of_start_task_refuses_or_fails(self):
        state = with_resume(chain({3: "Planned", 2: "Todo", 1: "Todo"}), [resume.task(20, "Twenty")],
                            {20: [resume.merged_in_closed(4)]})
        state["rest_issues"]["20"] = rest_issue(20, parent=19)
        state["rest_issues"]["19"] = typed(rest_issue(19), "Requirement")
        state["items"].append(fake.item(19, "Todo"))
        state["sub_issues"]["19"] = [fake.sub(20, kind="Task", title="Twenty"),
                                     fake.sub(10, title=TITLE, **fake.QUESTION_FORMS["type and label"])]
        result = run(["20"], state)
        self.assertEqual(2, result.code, result.err)
        self.assertEqual([], comments_posted(result))
        state["rest_issues"]["19"] = rest_issue(19)
        result, _ = run_recorded(["20"], state, command="exit 1")
        self.assertEqual(3, result.code, result.err)
        self.assertEqual([], comments_posted(result))


class WaitingTests(StartTaskCase):
    """start_task: an item with an unmerged blocker is listed as waiting and new work goes on as today."""

    def test_new_work_is_allowed_while_an_item_waits(self):
        state = with_resume(chain({3: "Planned", 2: "Todo", 1: "Todo"}), [resume.task(20, "Twenty")],
                            {20: [resume.open_without_pr(9)]})
        result = run(["3"], state)
        self.assertEqual(0, result.code, result.err)
        self.assertEqual('#20 "Twenty": waiting; blockers: #9 not merged (open)', result.out.splitlines()[0])
        self.assertEqual(ids(3, 2, 1), edited(result))
        self.assertEqual([], comments_posted(result))


class EmptyTests(StartTaskCase):
    """start_task: with no open In Progress Task that has a blocker, the check prints nothing and new work goes on."""

    def test_new_work_proceeds_with_no_output_from_the_check(self):
        items = [resume.task(20, type="Bug"), resume.task(21, state="CLOSED"), resume.task(22)]
        blockers = {n: [resume.open_without_pr(9)] for n in (20, 21)}
        result = run(["3"], with_resume(chain({3: "Planned", 2: "Todo", 1: "Todo"}), items, blockers))
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(STARTED, result.out.splitlines())
        self.assertEqual(ids(3, 2, 1), edited(result))


class FailClosedTests(StartTaskCase):
    """start_task: a failed read of the resume check refuses the task (exit 3), names the item, and writes and
    reads nothing more."""

    def test_a_failed_read_refuses_and_writes_nothing(self):
        rows = {"an item's blockers": ({"fail_blocked_by": ["20"]}, "#20"),
                "the In Progress listing": ({"fail_in_progress": True}, "In Progress")}
        for name, (flags, named_in_error) in rows.items():
            with self.subTest(row=name):
                state = with_resume(chain({3: "Planned", 2: "Todo", 1: "Todo"}), [resume.task(20, "Twenty")],
                                    {20: [resume.open_without_pr(9)]})
                state.update(flags)
                result = run(["3"], state)
                self.assertUnchanged(result, 3)
                self.assertIn(named_in_error, result.err)
                self.assertEqual("", result.out)
                self.assertNotIn(["api", "repos/DiscipledChurch/multipli/issues/3"], result.calls)


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        script = sys.argv.pop(1)
    script = os.path.abspath(script)
    print("script " + script, file=sys.stderr)
    unittest.main(verbosity=2)
