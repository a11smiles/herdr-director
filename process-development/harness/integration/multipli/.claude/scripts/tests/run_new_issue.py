"""Tests for ../new-issue.sh. Each test runs the script with the fake `gh` (fake-gh/) first on PATH, through
run_set_status.run, so no test calls GitHub and no real issue is created. The issues are synthetic: the new issue is
#901, its parent #500 (on the project, in the iteration MVP1) and its blockers #600 and #601. The body is written to a
file in a temporary folder for each run. Each TestCase class covers one rule of new_issue.py, named in its docstring.

Usage: python3 -I -B run_new_issue.py [path/to/new-issue.sh]   (default: ../new-issue.sh)
"""
import contextlib
import datetime
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest.mock

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
sys.path.insert(0, os.path.abspath(os.path.join(here, "..", "..", "..", ".process", "scripts", "tests")))
sys.dont_write_bytecode = True  # no __pycache__ in the tree, as new-issue.sh's -B
import run_set_status as fake  # noqa: E402  (the fake-gh runner, items, fields and scenarios)

script = os.path.join(here, "..", "new-issue.sh")
ROOT = os.path.abspath(os.path.join(here, "..", "..", ".."))
USAGE =("usage: new-issue.sh <title> <body-file> <Todo|Planned|Asked> --kind <Feature|Requirement|Task|Bug|Question>"
         " --milestone <title> --label <name> [--label <name>]... [--parent <n>] [--blocked-by <n>]..."
         " [--tasks <n>] (the iteration is computed, never supplied; a parent and each blocker is a plain issue number"
         " of DiscipledChurch/multipli; --tasks is the number of Tasks the new issue will hold, default 1)")
TITLE = "[tooling] Synthetic issue"
BODY = ("### Outcome\n\nSynthetic body, café.  \n\n### Acceptance criteria\n\n"
        "- [ ] 1. Given a state, when an action, then a result.\n\nRefs #471")
URL = "https://github.com/DiscipledChurch/multipli/issues/901"
CREATED_LINE = "Created #901: https://github.com/DiscipledChurch/multipli/issues/901"


def plan_line(iteration, rule):
    """The line printed before the create: the computed iteration (or none (backlog)) and the rule that produced it."""
    return "Iteration: %s (rule: %s)\n" % (iteration or "none (backlog)", rule)


def rule(prefix, shown, outcome, tasks=1):
    """A placement rule as printed: `<prefix> (<each iteration considered>; <n> Task[s]): <the iteration or backlog>`."""
    return "%s (%s; %d Task%s): %s" % (prefix, shown, tasks, "" if tasks == 1 else "s", outcome)


NO_ROOM = "backlog, no iteration at or after it has room"
FEATURE_RULE = "Feature: backlog; only the product owner assigns a Feature an iteration"
TASK_RULE = "Task of #500: the parent's iteration MVP1; never refused for capacity"
QUESTION_RULE = "Question of #500: the parent's iteration MVP2; never refused for capacity"
# The refusal of anything but a Task of a Requirement whose parent is in the current iteration (#2337).
CURRENT_ONLY = ("%s of #%d: the parent's iteration %s is the current iteration; nothing but a Task of a Requirement "
                "under work is placed in it, only the product owner adds anything else (#2337)")
# What a Feature (the default kind of a run), a Task under #500 (in MVP1) and a Question under #500 (in MVP2, asked())
# print before the Created line.
CREATED = plan_line(None, FEATURE_RULE) + CREATED_LINE
CREATED_TASK = plan_line("MVP1", TASK_RULE) + CREATED_LINE
CREATED_QUESTION = plan_line("MVP2", QUESTION_RULE) + CREATED_LINE
LEFT_OPEN = ("new-issue: %s; #901 (https://github.com/DiscipledChurch/multipli/issues/901) was created and left "
             "open; finish it with .claude/scripts/set-status.sh 901 %s")
REPOSITORY = "DiscipledChurch/multipli"
# After a failed create (or output that isn't one issue URL) an issue may exist with no number to read back.
MAY_EXIST = "; an issue titled %r may exist: check the repository before retrying, and do not rerun until you have"
# After a read-back that differs: each wrong field has its own line, then this one naming them.
DIFFERS = ("new-issue: #901 (https://github.com/DiscipledChurch/multipli/issues/901) was created and left open; edit "
           "%s on the issue (set-status.sh finishes only the Status) and never rerun new-issue.sh after a Created line")
UNCHECKED = ("%s; #901 (https://github.com/DiscipledChurch/multipli/issues/901) was created and left open; check %s on "
             "the issue (set-status.sh finishes only the Status) and never rerun new-issue.sh after a Created line")
ADD = ["project", "item-add", "2", "--owner", "DiscipledChurch", "--url", URL, "--format", "json"]
ITEM_READ = ["api", "graphql", "<the project-item query about #901>"]
VALIDATE = ["VALIDATE"]  # the one batched query: labels, milestones, parent and blockers
PROJECT_READ = ["PROJECT"]  # the one project query: project ID, Status field ID and its options
ITERATION_FIELD = ["ITERATION_FIELD"]
PRE = [VALIDATE, PROJECT_READ, ITERATION_FIELD]  # a Feature with no parent: every read before the create
# The options of a Feature, of a Task or Requirement, and of a Question, each with every required input.
FEATURE = ["--kind", "Feature", "--milestone", "MVP", "--label", "enhancement"]
TASK = ["--kind", "Task", "--milestone", "MVP", "--label", "tooling", "--parent", "500"]
QUESTION = ["--kind", "Question", "--milestone", "MVP", "--label", "tooling", "--parent", "500"]


def question_read(number, after=None):
    """The GraphQL read of the issue's number, type and one page of labels (set_status.question_record), shortened."""
    return ["QUESTION", number, after]


def milestones_page(after):
    """The milestone-only query that reads the page after the cursor, shortened."""
    return ["MILESTONES", after]


def fields_read(number):
    """The one GraphQL read of every field of the issue (read_back), shortened."""
    return ["FIELDS", number]


def mutation(item, iteration):
    """The GraphQL mutation that sets the item's Iteration, shortened."""
    return ["MUTATION", fake.PROJECT_ID, item, "PVTIF_test_iteration", iteration]


def known(*numbers, **records):
    """A rest_issues state in which the parent #500 and the blockers #600 and #601 (and `numbers`) are open issues."""
    found = {str(n): fake.sub(n) for n in (500, 600, 601) + numbers}
    found.update(records)
    return found


def typed(number, kind, parent=None, blocked_by=()):
    """An open issue of the REST state with its type, parent and blockers (read_back's) and a database id."""
    return dict(fake.sub(number, kind=kind), id=10000 + number, parent=parent, blocked_by=list(blocked_by))


def world(*places, **flags):
    """A fake-gh state of typed issues, each place (number, kind, parent, iteration[, blocked_by]) being a REST record
    and a project item in that iteration (None: the backlog); `gh issue create` makes #901."""
    items = [dict(fake.item(place[0], "Planned"), iteration=place[3]) for place in places]
    records = {str(place[0]): typed(place[0], place[1], place[2], *place[4:]) for place in places}
    return fake.scenario(items, new_issue={"number": 901, "url": URL}, rest_issues=records, **flags)


def under_requirement(**flags):
    """#500 is a Requirement in MVP1 and its Tasks #600 and #601 are under it."""
    return world((500, "Requirement", None, "MVP1"), (600, "Task", 500, "MVP1"), (601, "Task", 500, "MVP1"), **flags)


def new(**flags):
    """A fake-gh state in which `gh issue create` makes #901, which isn't on the project, and #500 is on it in the
    iteration MVP1."""
    return fake.scenario([dict(fake.item(500, "Planned"), iteration="MVP1")], new_issue={"number": 901, "url": URL},
                         **flags)


def asked(**flags):
    """new() with #500 in MVP2, after the current iteration: a Question under #500 is placed (one under a parent in the
    current iteration is refused, #2337)."""
    return fake.scenario([dict(fake.item(500, "Planned"), iteration="MVP2")], new_issue={"number": 901, "url": URL},
                         **flags)


def requirement(**records):
    """known() with #500 a Requirement: a Task under it is placed in the current iteration (the exception, #2337)."""
    return known(**dict({"500": fake.sub(500, kind="Requirement")}, **records))


def create_call(path, title=TITLE, kind="Feature", milestone="MVP", labels=("enhancement",), parent=None, blockers=()):
    """The one `gh issue create` call new-issue.sh makes."""
    call = ["issue", "create", "--repo", REPOSITORY, "--title", title, "--body-file", path, "--type", kind,
            "--milestone", milestone]
    for label in labels:
        call += ["--label", label]
    if parent is not None:
        call += ["--parent", str(parent)]
    for blocker in blockers:
        call += ["--blocked-by", str(blocker)]
    return call


def shorten(call):
    """One gh call, with each GraphQL query of the script shortened: the read-back about #n to ["FIELDS", n], the
    Iteration field read to ITERATION_FIELD, each page of the Task-count read to ["TASK_COUNTS", the cursor or None],
    each page of a Feature's sub-issue read to ["SUB_ISSUES", the Feature's number, the cursor or None], the Iteration
    mutation to ["MUTATION", project, item, field, iteration] and the project-item query about #901
    (board.project_item's) to ITEM_READ."""
    if call[:3] == ["api", "graphql", "-f"] and len(call) > 3 and call[3].startswith("query="):
        query = call[3]
        variables = dict(pair.split("=", 1) for pair in call[4:] if "=" in pair and not pair.startswith("query="))
        if "updateProjectV2ItemFieldValue" in query:
            return ["MUTATION", variables["project"], variables["item"], variables["field"], variables["iteration"]]
        if "ProjectV2IterationField" in query:
            return ITERATION_FIELD
        if "ProjectV2SingleSelectField" in query:
            return PROJECT_READ
        if "m: milestones(" in query:
            return milestones_page(variables["after"]) if "after" in variables else VALIDATE
        if "items(first: 100, after: $after)" in query:
            return ["TASK_COUNTS", variables.get("after")]
        if "subIssues(first: 100, after: $after)" in query:
            return ["SUB_ISSUES", int(variables["number"]), variables.get("after")]
        if "issueType" in query and "projectItems" in query:
            return fields_read(int(variables["number"]))
        if "issueType" in query:
            return question_read(int(variables["number"]), variables.get("after"))
        if "projectItems" in query:  # board.project_item's query: no issueType, the Status field a variable
            return item_read(int(variables["number"]))
    return call


def item_read(number):
    """The project-item query about issue #number (board.project_item's), shortened."""
    return ["api", "graphql", "<the project-item query about #%d>" % number]


def feature_line(feature, title, unchanged=False):
    """The line the Feature step prints after the Requirement's read-back."""
    return ("#%d Iteration: %s (rule: a Feature's iteration is its furthest Requirement's, %s%s)\n"
            % (feature, title, title, "; unchanged" if unchanged else ""))


def question_line(question, feature, title, unchanged=False):
    """The line the Feature step prints for a Question of the Feature."""
    return ("%s Iteration: %s (rule: a Question's iteration is its parent's, #%d%s)\n"
            % (question if isinstance(question, str) else "#%d" % question, title, feature,
               "; unchanged" if unchanged else ""))


def feature_calls(feature, iteration=None):
    """The gh calls of the Feature step for #feature: the sub-issue read, then, when the Feature's Iteration is set to
    `iteration`, its project-item read, the mutation and the sub-issue read that checks it."""
    calls = [["SUB_ISSUES", feature, None]]
    if iteration:
        calls += [item_read(feature), mutation(fake.item(feature)["id"], "it_" + iteration.lower()),
                  ["SUB_ISSUES", feature, None]]
    return calls


def issue_calls(calls):
    """Every gh call, shortened."""
    return [shorten(c) for c in calls]


def counted(calls, state):
    """`calls` (shortened) with the Task-count read, one call per 100 items of the state's project, after the Iteration
    field read."""
    at = calls.index(ITERATION_FIELD) + 1
    pages = [["TASK_COUNTS", None if n == 0 else "cursor-%d" % (100 * n)]
             for n in range(-(-len(state["items"]) // 100))]
    return calls[:at] + pages + calls[at:]


def readback_lines(kind="Feature", labels=("enhancement",), parent=None, blockers=(), iteration=None, milestone="MVP",
                   project="2", body="matches the body file"):
    """The eight read-back lines new-issue.sh prints after set_status's Status line."""
    return ("#901 Type: %s\n#901 Labels: %s\n#901 Parent: %s\n#901 Blocked-by: %s\n#901 Project: %s\n"
            "#901 Iteration: %s\n#901 Milestone: %s\n#901 Body: %s\n"
            % (kind or "none", ", ".join(sorted(labels)) or "none", "none" if parent is None else "#%d" % parent,
               ", ".join("#%d" % n for n in sorted(blockers)) or "none", project or "none", iteration or "none (backlog)",
               milestone or "none", body))


def default_body(args):
    """The body a run gets when it isn't given one: BODY for a Feature, else a complete body of the kind."""
    kind = args[args.index("--kind") + 1] if args and "--kind" in args else "Feature"
    return body_for(kind) if kind in REQUIRED and kind != "Feature" else BODY


def prepare_process(home):
    cli = os.path.join(home, ".process", "bin", "process")
    os.makedirs(os.path.dirname(cli), exist_ok=True)
    shutil.copyfile(os.path.join(here, "fake-gh", "process-fixture.txt"), cli)
    os.chmod(cli, 0o700)


def run(state, args=None, body=None, mode=None, command=None):
    """Run the script (or `command`) on a body file holding `body` (bytes or text; default_body when None), made
    unreadable when `mode` is given; `{body}` in `args` is the file's path (default args: TITLE, the file, Todo and a
    Feature's options). Returns (result, the path)."""
    body = default_body(args) if body is None else body
    with tempfile.TemporaryDirectory(prefix="new-issue-body-") as tmp:
        path = os.path.join(tmp, "body.md")
        with open(path, "wb") as f:
            f.write(body if isinstance(body, bytes) else body.encode("utf-8"))
        if mode is not None:
            os.chmod(path, mode)
        result = fake.run([TITLE, path, "Todo"] + FEATURE if args is None else [a.format(body=path) for a in args],
                          state, command=command or script, prepare=prepare_process)
        os.chmod(path, 0o600)
    return result, path


def with_cap(*cap):
    """The real project.json as a dictionary with tracker.iterationTaskCap set to `cap`, or, given no cap, without
    the key."""
    with open(os.path.join(ROOT, ".process", "project.json"), encoding="utf-8") as f:
        project = json.load(f)
    project["tracker"].pop("iterationTaskCap", None)
    if cap:
        project["tracker"]["iterationTaskCap"] = cap[0]
    return project


def run_wrapped(state, args, line, copied=False, project=None):
    """Run the script through a /bin/sh wrapper whose exec line is `line` % the script's quoted path, on a copy of the
    scripts it loads (and ../hooks/lib) when `copied`, with `project` (a dictionary, default the real project.json)
    and the real project.schema.json beside it. Returns (result, the body path, every __pycache__ folder the run left
    in the copy)."""
    source = os.path.dirname(os.path.abspath(script))
    with tempfile.TemporaryDirectory(prefix="new-issue-copy-") as root:
        target = os.path.abspath(script)
        if copied:
            fake.copy_script(root, project)
            shutil.copy2(os.path.join(ROOT, ".process", "project.schema.json"), os.path.join(root, ".process"))
            scripts = os.path.join(root, ".claude", "scripts")
            os.mkdir(scripts)
            for name in [os.path.basename(script)] + sorted(n for n in os.listdir(source) if n.endswith(".py")):
                shutil.copy2(os.path.join(source, name), scripts)
            shutil.copytree(os.path.join(ROOT, ".process", "templates"),
                            os.path.join(root, ".process", "templates"), dirs_exist_ok=True)
            target = os.path.join(scripts, os.path.basename(script))
        os.mkdir(os.path.join(root, "planted"))
        with open(os.path.join(root, "planted", "json.py"), "w", encoding="utf-8") as f:
            f.write("import sys\nsys.exit(7)\n")
        wrapper = os.path.join(root, "wrapper.sh")
        with open(wrapper, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\n" + line.format(planted=shlex.quote(os.path.join(root, "planted")),
                                                script=shlex.quote(target)) + "\n")
        os.chmod(wrapper, 0o755)
        result, path = run(state, args, command=wrapper)
        cached = [folder for folder, names, _ in os.walk(root) if "__pycache__" in names]
    return result, path, cached


def in_process(body=BODY, status="Todo", options=FEATURE, **patches):
    """new_issue.main([TITLE, a file holding `body`, `status`] and `options`) run in this process with set_status's
    members patched (and gh patched to fail the test, so nothing reaches the network); validate_remote, the reads
    before the create, is patched to do nothing. create_issue, validate_remote, refusing, check_body and TEMPLATES are
    patched on new_issue (TEMPLATES created if the module has none), every other name on set_status. Returns (exit code,
    stdout, stderr)."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(script)))
    import new_issue
    out, err = io.StringIO(), io.StringIO()
    patches = dict({"validate_remote": unittest.mock.Mock(), "iteration_field": unittest.mock.Mock(return_value=None)},
                   **patches)
    with tempfile.TemporaryDirectory(prefix="new-issue-body-") as tmp:
        path = os.path.join(tmp, "body.md")
        with open(path, "w", encoding="utf-8") as f:
            f.write(body)
        with contextlib.ExitStack() as stack:
            stack.enter_context(unittest.mock.patch.object(new_issue.set_status, "gh",
                                                           side_effect=AssertionError("a gh call")))
            for name, value in patches.items():
                own = name in ("create_issue", "validate_remote", "iteration_field", "refusing", "check_body",
                               "TEMPLATES")
                stack.enter_context(unittest.mock.patch.object(new_issue if own else new_issue.set_status, name,
                                                               value, create=name == "TEMPLATES"))
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            code = new_issue.main([TITLE, path, status] + options)
    return code, out.getvalue(), err.getvalue()


class NewIssueCase(unittest.TestCase):
    def run_body(self, kind, body):
        """(exit code, stderr, the create step's Mock) of an in-process run of the body as a new issue of the kind."""
        status, options = KIND_ARGS[kind]
        refusing = unittest.mock.Mock(return_value=0)
        code, _, err = in_process(body=body, status=status, options=options, refusing=refusing)
        return code, err, refusing

    def assertRefused(self, result, message, calls=()):
        """Exit 2, nothing on stdout, the stderr lines `new-issue: <message>` and the usage, exactly `calls` (every
        one a read: no create, no write) and no issue created."""
        self.assertEqual(2, result.code, result.err)
        self.assertEqual("", result.out)
        self.assertEqual("new-issue: %s\n%s\n" % (message, USAGE), result.err)
        self.assertEqual(list(calls), issue_calls(result.calls))
        self.assertEqual({"number": 901, "url": URL}, result.final["new_issue"])
        self.assertNotIn("901", result.final.get("rest_issues", {}))

    def assertStopped(self, result, code, err):
        """Exit `code`, nothing on stdout, exactly the stderr line `err`, and no gh call."""
        self.assertEqual(code, result.code, result.err)
        self.assertEqual("", result.out)
        self.assertEqual(err + "\n", result.err)
        self.assertEqual([], result.calls)

    def assertLeftOpen(self, result, reason, status, calls):
        """Exit 3 after creating #901: the Created line alone on stdout, one stderr line naming the issue, its URL and
        the set-status.sh command, no traceback, and exactly `calls` (so no issue close, delete or edit)."""
        self.assertEqual(3, result.code, result.err)
        self.assertEqual(CREATED + "\n", result.out)
        self.assertEqual(LEFT_OPEN % (reason, status) + "\n", result.err)
        self.assertEqual(calls, issue_calls(result.calls))


class ArgumentTests(NewIssueCase):
    """main: argument and body-file checks before any gh call."""

    def test_done_ready_and_not_ready_are_refused_in_any_case_without_gh_calls(self):
        rows = [(word, "Only the user sets Done.") for word in ("Done", "done", "DONE", "dOnE")]
        rows += [(word, "Only Codex sets Ready.") for word in ("Ready", "ready", "READY", "rEaDy")]
        rows += [(word, "Only Codex sets Not Ready.") for word in ("Not Ready", "not ready", "NOT READY", "nOt rEaDy")]
        for word, refusal in rows:
            with self.subTest(word=word):
                result, _ = run(new(), args=[TITLE, "{body}", word])
                self.assertStopped(result, 2, refusal)

    def test_answered_is_refused_in_any_case_without_gh_calls(self):
        for word in ("Answered", "answered", "ANSWERED", "aNsWeReD"):
            with self.subTest(word=word):
                result, _ = run(new(), args=[TITLE, "{body}", word])
                self.assertStopped(result, 2, "Only the product owner sets Answered.")

    def test_the_status_refusals_hold_with_the_full_option_set(self):
        # AC4: a refused Status is refused with every other input present, as it is with none, and no gh call is made.
        rows = [("Done", "Only the user sets Done."), ("done", "Only the user sets Done."),
                ("Ready", "Only Codex sets Ready."), ("READY", "Only Codex sets Ready."),
                ("Not Ready", "Only Codex sets Not Ready."), ("nOt rEaDy", "Only Codex sets Not Ready."),
                ("Answered", "Only the product owner sets Answered."),
                ("ANSWERED", "Only the product owner sets Answered.")]
        for word, refusal in rows:
            for options in (FEATURE, TASK, QUESTION):
                with self.subTest(word=word, kind=options[1]):
                    result, _ = run(new(), args=[TITLE, "{body}", word] + options)
                    self.assertStopped(result, 2, refusal)

    def test_bad_arguments_print_the_usage_and_exit_1(self):
        # One row per character class of each rule: the count, a blank title (empty, ASCII and Unicode whitespace),
        # the body file "-", and every Status but Todo and Planned (other Statuses, case, spaces, a newline, a
        # full-width letter, a refusal word with a space added).
        rows = [[], [TITLE], [TITLE, "{body}"], [TITLE, "{body}", "Todo", "extra"], [TITLE, "{body}", "Done", "x"],
                [TITLE, "Done"], [TITLE, "{body}", "Todo", "Done"],
                ["", "{body}", "Todo"], [" ", "{body}", "Todo"], ["\t", "{body}", "Todo"], ["\n", "{body}", "Todo"],
                ["\r\n", "{body}", "Planned"], [" ", "{body}", "Todo"], ["　", "{body}", "Todo"],
                [TITLE, "-", "Todo"], [TITLE, "-", "Planned"]]
        rows += [[TITLE, "{body}", status] for status in (
            "In Progress", "Complete", "Needs Review", "Blocked", "", "todo", "TODO", "planned", "Todo ", " Todo",
            "Todo\n", "Ｔodo", "Done ", "Not  Ready", "Resolved", "asked", "ASKED", "Asked ", " Asked",
            "Answered ")]
        for args in rows:
            with self.subTest(args=args):
                result, _ = run(new(), args=args)
                self.assertStopped(result, 1, USAGE)

    def test_a_missing_unreadable_directory_or_non_utf8_body_file_exits_1(self):
        missing = os.path.join(tempfile.gettempdir(), "new-issue-no-such-folder", "body.md")
        rows = {"missing": (BODY, missing, None, missing),
                "unreadable": (BODY, "{body}", 0o000, "body.md"),
                "directory": (BODY, here, None, here),
                "not UTF-8": (b"Synthetic body.\n\xff\n", "{body}", None, "body.md")}
        for name, (body, source, mode, named) in rows.items():
            with self.subTest(row=name):
                result, _ = run(new(), args=[TITLE, source, "Todo"], body=body, mode=mode)
                self.assertEqual(1, result.code, result.err)
                self.assertEqual("", result.out)
                self.assertEqual(1, len(result.err.splitlines()), result.err)
                self.assertTrue(result.err.startswith("new-issue: can't read "), result.err)
                self.assertIn(named, result.err)
                self.assertEqual([], result.calls)


class CreateTests(NewIssueCase):
    """status_ids, create_issue and the Created line: the board is read before the issue is created, and the number
    comes only from a full match of the printed URL."""

    def test_an_issue_is_created_added_set_and_read_back(self):
        # Run from a copy, with PYTHONPATH holding a json.py that exits 7 (without -I it is imported) and no
        # __pycache__ allowed afterward (without -B, the imported scripts' bytecode is written beside them). The
        # runner's folder is a temporary one, which isn't a git repository: --repo picks the repository.
        rows = [("Todo", TITLE), ("Planned", TITLE), ("Todo", "--body-file -x --repo other/x"),
                ("Todo", "  [tooling] A title with spaces around it\t")]
        for status, title in rows:
            with self.subTest(status=status, title=title):
                result, path, cached = run_wrapped(new(), [title, "{body}", status] + FEATURE,
                                                   "PYTHONPATH={planted} exec {script} \"$@\"", copied=True)
                self.assertEqual(0, result.code, result.err)
                self.assertEqual("", result.err)
                self.assertEqual(CREATED + "\n#901 Status: %s\n" % status + readback_lines(), result.out)
                type_read = [["api", "repos/"+REPOSITORY+"/issues/901"]] if status == "Planned" else []
                self.assertEqual(PRE + [create_call(path, title), question_read(901)] + type_read + [ITEM_READ, ADD,
                                        fake.edit_call("PVTI_added_901", status), ITEM_READ, fields_read(901)],
                                 issue_calls(result.calls))
                self.assertEqual((title, BODY), (result.final["new_issue"]["title"], result.final["new_issue"]["body"]))
                self.assertEqual(status, fake.status_of(result.final, 901))
                self.assertEqual([], cached)
        with self.subTest(row="a body path relative to the caller's folder"):
            result, path, _ = run_wrapped(new(), None, 't=$1; p=$2; s=$3; shift 3; cd "$(dirname "$p")" && '
                                                       'exec {script} "$t" body.md "$s" "$@"')
            self.assertEqual((0, ""), (result.code, result.err))
            self.assertEqual(create_call("body.md"), issue_calls(result.calls)[len(PRE)])
            self.assertEqual(BODY, result.final["new_issue"]["body"])

    def test_a_failed_create_or_an_unexpected_url_exits_3_with_no_other_call(self):
        # Each printed text, and how the error line shows it (stripped, read as UTF-8 with replacement characters).
        prefix = "https://github.com/DiscipledChurch/multipli/issues/"
        rows = {"another repository": ("https://github.com/DiscipledChurch/other/issues/901", None),
                "a look-alike repository": ("https://github.com/DiscipledChurchXmultipli/issues/901", None),
                "a look-alike host": ("https://githubXcom/DiscipledChurch/multipli/issues/901", None),
                "a trailing path": (URL + "/x", None),
                "a trailing slash": (URL + "/", None),
                "a leading word": ("see " + URL, None),
                "a pull URL": ("https://github.com/DiscipledChurch/multipli/pull/901", None),
                "a PR-shaped path": ("https://github.com/DiscipledChurch/multipli/901", None),
                "number 0": (prefix + "0", None),
                "a leading zero": (prefix + "0901", None),
                "full-width digits": (prefix + "９０１", None),
                "no number": (prefix, None),
                "http": ("http://github.com/DiscipledChurch/multipli/issues/901", None),
                "www": ("https://www.github.com/DiscipledChurch/multipli/issues/901", None),
                "two URLs": (URL + "\n" + URL, None),
                "text": ("Creating issue in DiscipledChurch/multipli", None),
                "nothing": ("", None),
                "not UTF-8": (URL + "\udcff", URL + "�")}
        for name, (text, shown) in rows.items():
            with self.subTest(row=name):
                result, path = run(new(raw_output={"create": text}))
                self.assertEqual(3, result.code, result.err)
                self.assertEqual(plan_line(None, FEATURE_RULE), result.out)  # what was computed, before the create
                self.assertEqual("new-issue: gh issue create printed %r, not an issue URL in DiscipledChurch/multipli%s\n"
                                 % (text if shown is None else shown, MAY_EXIST % TITLE), result.err)
                self.assertEqual(PRE + [create_call(path)], issue_calls(result.calls))
        with self.subTest(row="a failed create"):
            result, path = run(new(fail_issue_create=True))
            self.assertEqual(3, result.code, result.err)
            self.assertEqual(plan_line(None, FEATURE_RULE), result.out)
            self.assertEqual("new-issue: gh issue create failed (exit 1): fake gh: HTTP 422: Validation Failed%s\n"
                             % (MAY_EXIST % TITLE), result.err)
            self.assertEqual(PRE + [create_call(path)], issue_calls(result.calls))
            self.assertEqual({"number": 901, "url": URL}, result.final["new_issue"])

    def test_a_missing_status_option_or_failed_project_read_exits_3_before_create(self):
        without = {status: [f for f in new()["fields"] if f["name"] != "Status"]
                   + [fake.status_field([n for n in fake.OPTION_IDS if n != status])] for status in ("Todo", "Planned")}
        reads = [VALIDATE, PROJECT_READ]
        # The failed project view and failed field listing rows are one row now, the failed project query; the
        # incomplete field listing row is removed (one GraphQL field lookup has no listing to be incomplete).
        rows = {"no Todo option": ("Todo", dict(fields=without["Todo"]), "unexpected gh output: StopIteration()",
                                   reads),
                "no Planned option": ("Planned", dict(fields=without["Planned"]),
                                      "unexpected gh output: StopIteration()", reads),
                "no Status field": ("Todo", dict(fields=[f for f in new()["fields"] if f["name"] != "Status"]),
                                    "unexpected gh output: StopIteration()", reads),
                "a failed project query": ("Todo", dict(query_failures={"project": {"error": "HTTP 502: Bad Gateway"}}),
                                           "gh api graphql failed (exit 1): HTTP 502: Bad Gateway", reads),
                "a project without an id": ("Todo", dict(project_value={}), "unexpected gh output: KeyError('id')",
                                            reads),
                "a project that is a list": ("Todo", dict(project_value=[]),
                                             "unexpected gh output: TypeError('list indices must be integers or "
                                             "slices, not str')", reads)}
        for name, (status, flags, reason, calls) in rows.items():
            with self.subTest(row=name):
                result, _ = run(new(**flags), args=[TITLE, "{body}", status] + FEATURE)
                self.assertEqual(3, result.code, result.err)
                self.assertEqual("", result.out)
                self.assertEqual("new-issue: %s\n" % reason, result.err)
                self.assertEqual(calls, issue_calls(result.calls))
        # Every error main reports as unexpected gh output, IndexError included, which no fake-gh answer raises here.
        for error in (KeyError("id"), IndexError("list index out of range"), TypeError("t"), StopIteration()):
            with self.subTest(row="in process", error=error):
                self.assertEqual((3, "", "new-issue: unexpected gh output: %r\n" % (error,)),
                                 in_process(status_ids=unittest.mock.Mock(side_effect=error)))


class FieldTests(NewIssueCase):
    """new_issue, iteration_for and read_back: for each kind, the create sets the type, labels, milestone, parent and
    blockers, the script computes the iteration (a Task's or Question's is its parent's; the others have none), and
    every field is read back and printed (criterion 1)."""

    ROWS = {"Feature": ("Todo", ["--kind", "Feature", "--milestone", "MVP", "--label", "enhancement",
                                 "--blocked-by", "600"],
                        dict(kind="Feature", labels=("enhancement",), blockers=(600,))),
            "Requirement": ("Planned", ["--kind", "Requirement", "--milestone", "Preview", "--label", "enhancement",
                                        "--parent", "500"],
                            dict(kind="Requirement", milestone="Preview", labels=("enhancement",), parent=500,
                                 iteration="MVP3")),
            "Task": ("Todo", ["--kind", "Task", "--milestone", "MVP", "--label", "tooling", "--label", "stream:tools",
                              "--parent", "500", "--blocked-by", "600", "--blocked-by", "601"],
                     dict(kind="Task", labels=("tooling", "stream:tools"), parent=500, blockers=(600, 601),
                          iteration="MVP1")),
            "Bug": ("Todo", ["--kind", "Bug", "--milestone", "MVP", "--label", "debt"],
                    dict(kind="Bug", labels=("debt", "bug"), iteration="MVP3")),
            "Question": ("Asked", ["--kind", "Question", "--milestone", "MVP", "--label", "tooling", "--parent", "500"],
                         dict(kind="Question", labels=("tooling", "question"), parent=500, iteration="MVP2"))}

    @staticmethod
    def state(name):
        """The fake-gh state for a kind's row: a Task's parent is a Requirement in MVP1, a Question's #500 is in MVP2
        (never the current iteration, #2337), every other kind's #500 is in MVP1."""
        return {"Task": under_requirement, "Feature": lambda: new(rest_issues=known(**{"600": typed(600, "Feature")})),
                "Question": lambda: asked(rest_issues=known())}.get(
            name, lambda: new(rest_issues=known()))()

    # The rule each kind's row is placed by (#500, the parent, has no type, so a Requirement is a general one).
    RULES = {"Feature": FEATURE_RULE,
             "Requirement": rule("general application Requirement: current (MVP1) + 2", "MVP3 0/150", "MVP3"),
             "Task": TASK_RULE, "Bug": rule("Bug: current (MVP1) + 2", "MVP3 0/150", "MVP3"),
             "Question": QUESTION_RULE}

    @staticmethod
    def expected_calls(path, status, row, state=None):
        """Every gh call for a row: the reads before the create, the create, set_status's calls, the Iteration set when
        one is expected, and the read-back; with the `state` given, the Task-count read after the Iteration field."""
        parent, blockers, iteration = row.get("parent"), row.get("blockers", ()), row.get("iteration")
        calls = [VALIDATE, PROJECT_READ]
        calls += [fields_read(parent)] if parent else []
        calls += [fields_read(b) for b in blockers]
        calls += [ITERATION_FIELD]  # read once per run, whatever the kind
        fields = {k: v for k, v in row.items() if k != "iteration"}
        if row["kind"] == "Task":
            fields.pop("blockers", None)
            calls.append(create_call("receipt.md", **fields))
            if blockers:
                calls.append(listing(901))
            for blocker in blockers:
                calls.extend([["api", "repos/"+REPOSITORY+"/issues/901"], ["api", "repos/"+REPOSITORY+"/issues/"+str(blocker)],
                              fields_read(901), fields_read(parent), fields_read(blocker), post(901, blocker), listing(901)])
        else:
            calls.append(create_call(path, **fields))
        placement = [ITEM_READ, mutation("PVTI_added_901", "it_"+iteration.lower())] if iteration else []
        if row["kind"] == "Requirement" and status == "Planned" and iteration:
            calls.extend([ITEM_READ, ADD, placement[1], question_read(901), ["api", "repos/"+REPOSITORY+"/issues/901"],
                          ITEM_READ, fake.edit_call("PVTI_added_901", status), ITEM_READ])
        else:
            calls.extend([question_read(901), ITEM_READ, ADD, fake.edit_call("PVTI_added_901", status), ITEM_READ])
            calls.extend(placement)
        calls += [fields_read(901)]
        return calls if state is None else counted(calls, state)

    def test_each_kind_gets_every_field_and_reads_each_back(self):
        for name, (status, options, row) in self.ROWS.items():
            with self.subTest(kind=name):
                state = self.state(name)
                result, path = run(state, args=[TITLE, "{body}", status] + options)
                self.assertEqual((0, ""), (result.code, result.err))
                linked = "".join("#901 is blocked by #%d\n" % n for n in row.get("blockers", ()) if name == "Task")
                planned =plan_line(row.get("iteration"), self.RULES[name]) + linked + CREATED_LINE
                self.assertEqual(planned + "\n#901 Status: %s\n" % status + readback_lines(**row), result.out)
                self.assertEqual(self.expected_calls(path, status, row, state if name in ("Requirement", "Bug") else None),
                                 issue_calls(result.calls))
                record = result.final["rest_issues"]["901"]
                self.assertEqual(name, record["type"]["name"])
                self.assertEqual(set(row["labels"]), {label["name"] for label in record["labels"]})
                self.assertEqual((row["milestone"] if "milestone" in row else "MVP"), record["milestone"]["title"])
                self.assertEqual((row.get("parent"), list(row.get("blockers", ()))),
                                 (record["parent"], record["blocked_by"]))
                item = next(i for i in result.final["items"] if i["content"].get("number") == 901)
                self.assertEqual(row.get("iteration"), item.get("iteration"))
                self.assertEqual(status, item["status"])

    def test_a_requirement_with_the_debt_label_is_set_to_current_plus_three(self):
        # AC5 end to end: MVP1 holds today in the fake field, so debt goes to MVP4.
        status, options = "Todo", ["--kind", "Requirement", "--milestone", "MVP", "--label", "debt", "--parent", "500"]
        row = dict(kind="Requirement", labels=("debt",), parent=500, iteration="MVP4")
        state = new(rest_issues=known())
        result, path = run(state, args=[TITLE, "{body}", status] + options)
        self.assertEqual((0, ""), (result.code, result.err))
        self.assertEqual(plan_line("MVP4", rule("Requirement labeled debt: current (MVP1) + 3", "MVP4 0/150", "MVP4"))
                         + CREATED_LINE + "\n#901 Status: Todo\n" + readback_lines(**row), result.out)
        self.assertEqual(self.expected_calls(path, status, row, state), issue_calls(result.calls))

    def test_a_requirement_with_the_security_label_is_set_to_the_next_iteration(self):
        # AC7 end to end against the fake gh only: the repository has no `stream:security` label (reported, not
        # created), so no live run is claimed. MVP1 holds today in the fake field, so the next iteration is MVP2.
        options = ["--kind", "Requirement", "--milestone", "MVP", "--label", "stream:security", "--parent", "500"]
        row = dict(kind="Requirement", labels=("stream:security",), parent=500, iteration="MVP2")
        state = new(rest_issues=known(), repo_labels=["tooling", "stream:security"])
        result, path = run(state, args=[TITLE, "{body}", "Todo"] + options)
        self.assertEqual((0, ""), (result.code, result.err))
        self.assertEqual(plan_line("MVP2", rule("Requirement labeled stream:security: current (MVP1) + 1", "MVP2 0/150",
                                                "MVP2")) + CREATED_LINE + "\n#901 Status: Todo\n"
                         + readback_lines(**row), result.out)
        self.assertEqual(self.expected_calls(path, "Todo", row, state), issue_calls(result.calls))

    def test_an_issue_placed_past_the_last_iteration_goes_to_the_backlog_with_no_iteration_set(self):
        # AC9 end to end: the project defines only MVP1 (holding today) and MVP2, so current + 2 is past the last.
        short = {"id": "PVTIF_test_iteration", "configuration": {"completedIterations": [], "iterations": [
            window("MVP1", (datetime.date.today() - datetime.timedelta(days=7)).isoformat()) | {"id": "it_mvp1"},
            window("MVP2", (datetime.date.today() + datetime.timedelta(days=7)).isoformat()) | {"id": "it_mvp2"}]}}
        status, options = "Todo", ["--kind", "Bug", "--milestone", "MVP", "--label", "debt"]
        row = dict(kind="Bug", labels=("debt", "bug"), iteration=None)
        result, path = run(new(iteration_field=short), args=[TITLE, "{body}", status] + options)
        self.assertEqual((0, ""), (result.code, result.err))
        past = "current (MVP1) + 2 is past the last defined iteration (MVP2): backlog"
        self.assertEqual(plan_line(None, past) + CREATED_LINE + "\n#901 Status: Todo\n" + readback_lines(**row),
                         result.out)
        self.assertEqual(self.expected_calls(path, status, row), issue_calls(result.calls))
        self.assertIsNone(next(i for i in result.final["items"] if i["content"].get("number") == 901).get("iteration"))

    def test_the_parents_labels_never_decide_where_the_issue_goes(self):
        # AC8 end to end (fake gh only, as the repository has no `stream:security` label): #500 carries both labels, its
        # Requirement carries neither and goes to the general current + 2; a Task with other labels takes #500's MVP1.
        parent = fake.sub(500, kind="Requirement", labels=("stream:security", "debt"))
        state = new(rest_issues=known(**{"500": parent}), repo_labels=["tooling", "enhancement", "debt",
                                                                       "stream:security"])
        rows = {"Requirement": (["--kind", "Requirement", "--milestone", "MVP", "--label", "enhancement"], "MVP3"),
                "Task": (["--kind", "Task", "--milestone", "MVP", "--label", "tooling"], "MVP1")}
        for kind, (options, expected) in rows.items():
            with self.subTest(kind=kind):
                row = dict(kind=kind, labels=(options[-1],), parent=500, iteration=expected)
                result, path = run(state, args=[TITLE, "{body}", "Todo"] + options + ["--parent", "500"])
                self.assertEqual((0, ""), (result.code, result.err))
                self.assertEqual(plan_line(expected, FieldTests.RULES[kind]) + CREATED_LINE
                                 + "\n#901 Status: Todo\n" + readback_lines(**row), result.out)
                self.assertEqual(self.expected_calls(path, "Todo", row, state if kind == "Requirement" else None),
                                 issue_calls(result.calls))

    def test_a_requirement_of_a_feature_follows_the_features_iteration_or_goes_to_the_backlog(self):
        # AC6 end to end: #500 is a Feature in the iteration given; MVP1 holds today, so MVP4 is after it, MVP1 is the
        # current one (current + 1: nothing but a Task is added to it) and none is the product owner's not having placed
        # it. The Feature step reads the sub-issues and, when the Feature's Iteration isn't its furthest Requirement's,
        # sets it (#500 in MVP1 moves to MVP2).
        options = ["--kind", "Requirement", "--milestone", "MVP", "--label", "enhancement", "--parent", "500"]
        rules = {"MVP4": fit("MVP4", "MVP4 0/150", "MVP4"),
                 "MVP2": fit("MVP2", "MVP2 0/150", "MVP2"),
                 "MVP1": rule("Requirement of Feature #500: the Feature's iteration MVP1 is not after the current one: "
                              "current (MVP1) + 1", "MVP2 0/150", "MVP2"),
                 None: "Requirement of Feature #500, which has no iteration: backlog"}
        for feature, expected in (("MVP4", "MVP4"), ("MVP2", "MVP2"), ("MVP1", "MVP2"), (None, None)):
            with self.subTest(feature=feature):
                state = fake.scenario([dict(fake.item(500, "Planned"), iteration=feature)],
                                      new_issue={"number": 901, "url": URL},
                                      rest_issues=known(**{"500": fake.sub(500, kind="Feature")}))
                row = dict(kind="Requirement", labels=("enhancement",), parent=500, iteration=expected)
                result, path = run(state, args=[TITLE, "{body}", "Todo"] + options)
                self.assertEqual((0, ""), (result.code, result.err))
                self.assertEqual(plan_line(expected, rules[feature]) + CREATED_LINE + "\n#901 Status: Todo\n"
                                 + readback_lines(**row)
                                 + (feature_line(500, expected, feature == expected) if expected else ""), result.out)
                calls = self.expected_calls(path, "Todo", row)
                self.assertEqual(counted(calls, state) + feature_calls(500, None if feature == expected else expected)
                                 if expected else calls, issue_calls(result.calls))
                self.assertEqual(expected or feature, next(i for i in result.final["items"]
                                                           if i["content"].get("number") == 500).get("iteration"))

    def test_the_computed_iteration_and_its_rule_are_printed_before_the_create(self):
        # AC11: the line is on stdout before gh issue create runs, so a failed create still shows what was computed.
        def failing(spec):
            raise loaded().set_status.Failure("the create failed")
        code, out, err = in_process(status_ids=unittest.mock.Mock(), create_issue=failing)
        self.assertEqual((3, plan_line(None, FEATURE_RULE), "new-issue: the create failed\n"), (code, out, err))

    def test_a_question_gets_the_question_label_and_asked_status_from_the_script(self):
        # AC9 (existing rule #1693): the caller supplies no `question` label and the script adds it; a caller who
        # supplies it too gets it once.
        for supplied in (["--label", "tooling"], ["--label", "tooling", "--label", "question"],
                         ["--label", "question", "--label", "tooling"]):
            with self.subTest(supplied=supplied):
                options = ["--kind", "Question", "--milestone", "MVP", "--parent", "500"] + supplied
                result, path = run(asked(rest_issues=known()), args=[TITLE, "{body}", "Asked"] + options)
                self.assertEqual((0, ""), (result.code, result.err))
                self.assertEqual("Asked", fake.status_of(result.final, 901))
                create = next(c for c in result.calls if c[:2] == ["issue", "create"])
                self.assertEqual(1, create.count("question"), create)
                self.assertIn("tooling", create)
                self.assertIn("#901 Labels: question, tooling\n", result.out)
                self.assertEqual({"question", "tooling"},
                                 {label["name"] for label in result.final["rest_issues"]["901"]["labels"]})


class QuestionTests(NewIssueCase):
    """create_issue and set_status.question_refusal for a Question (#1693): Asked files the issue with the `question`
    label, and set-status's Question rule is applied to the issue as GitHub shows it."""

    BEFORE = [VALIDATE, PROJECT_READ, fields_read(500), ITERATION_FIELD]

    def test_asked_files_a_question_with_the_question_label(self):
        result, path = run(asked(rest_issues=known()), args=[TITLE, "{body}", "Asked"] + QUESTION)
        self.assertEqual((0, ""), (result.code, result.err))
        self.assertEqual(CREATED_QUESTION + "\n#901 Status: Asked\n"
                         + readback_lines("Question", ("tooling", "question"), 500, (), "MVP2"), result.out)
        self.assertEqual(self.BEFORE + [create_call(path, kind="Question", labels=("tooling", "question"), parent=500),
                                        question_read(901), ITEM_READ, ADD,
                                        fake.edit_call("PVTI_added_901", "Asked"), ITEM_READ, ITEM_READ,
                                        mutation("PVTI_added_901", "it_mvp2"), fields_read(901)],
                         issue_calls(result.calls))
        self.assertEqual([{"name": "tooling"}, {"name": "question"}], result.final["rest_issues"]["901"]["labels"])
        self.assertEqual("Asked", fake.status_of(result.final, 901))

    def test_asked_is_refused_when_github_shows_the_new_issue_without_the_label(self):
        result, path = run(asked(rest_issues=known(**{"901": fake.sub(901)})),
                           args=[TITLE, "{body}", "Asked"] + QUESTION)
        self.assertEqual(2, result.code, result.err)
        self.assertEqual(CREATED_QUESTION + "\n", result.out)
        self.assertEqual("Refused: #901 isn't a Question; Asked and Resolved are for Questions.\n", result.err)
        self.assertEqual(self.BEFORE + [create_call(path, kind="Question", labels=("tooling", "question"), parent=500),
                                        question_read(901)], issue_calls(result.calls))
        self.assertEqual("missing", fake.status_of(result.final, 901))

    def test_another_status_is_refused_when_github_shows_the_new_issue_as_a_question(self):
        for status in ("Todo", "Planned"):
            with self.subTest(status=status):
                result, path = run(new(rest_issues={"901": fake.sub(901, kind="Question")}),
                                   args=[TITLE, "{body}", status] + FEATURE)
                self.assertEqual(2, result.code, result.err)
                self.assertEqual(CREATED + "\n", result.out)
                self.assertEqual("Refused: #901 is a Question; set Asked or Resolved.\n", result.err)
                self.assertEqual(PRE + [create_call(path), question_read(901)], issue_calls(result.calls))
                self.assertEqual("missing", fake.status_of(result.final, 901))


KINDS = "Feature, Requirement, Task, Bug, Question"
NEEDS_PARENT = "--parent is required for a %s (hierarchy rule: a Task, Requirement or Question has a parent)"
NO_PARENT = "--parent is refused for a %s (hierarchy rule: a Feature or Bug has no parent)"
NOT_PLAIN = ("%s %s is not a plain issue number of DiscipledChurch/multipli (a URL, another repository or any other "
             "form is refused)")
ITERATION = ("%s: the iteration is computed from the kind, labels and parent, never supplied; only the product owner "
             "sets one by hand on the project (#2312, #2335); nothing but a Task of a Requirement under work is "
             "placed in the current iteration (#2337)")


class RefusalTests(NewIssueCase):
    """main and validate_remote: a missing or invalid input is refused naming it, before anything is created (criteria
    2, 6, 7 and 8); the order of the checks is the iteration option, the Status refusals, malformed arguments, then
    kind, the kind and Status rule, milestone, label, parent and blockers."""

    def test_a_supplied_iteration_is_refused_in_any_spelling_before_anything_else(self):
        # #2337 criterion 1: MVP1, the current iteration (it holds today in the fake field), requested in either form.
        for option in ("--iteration", "--Iteration", "--ITERATION", "--iterations", "--iteration=5", "--Iteration=MVP1",
                       "--iteration=MVP1", "--iteration-id"):
            iteration_args = [option] if "=" in option else [option, "MVP1"]
            for before in ([], ["--kind", "Task"]):
                with self.subTest(option=option, before=before):
                    result, _ = run(new(), args=[TITLE, "{body}", "Todo"] + before + iteration_args + TASK[:2])
                    self.assertRefused(result, ITERATION % option)
        with self.subTest(row="before the Status refusals"):
            result, _ = run(new(), args=[TITLE, "{body}", "Done", "--iteration", "1"])
            self.assertRefused(result, ITERATION % "--iteration")

    def test_a_question_or_a_task_of_a_bug_whose_parent_is_in_the_current_iteration_is_refused_creating_nothing(self):
        # #2337 criterion 1 end to end: #500 reads back in MVP1, which holds today in the fake field.
        rows = [("a Question", "Asked", QUESTION, new(rest_issues=known()), "Question"),
                ("a Task of a Bug", "Todo", TASK, world((500, "Bug", None, "MVP1")), "Task")]
        for name, status, options, state, kind in rows:
            with self.subTest(row=name):
                result, _ = run(state, args=[TITLE, "{body}", status] + options)
                self.assertRefused(result, CURRENT_ONLY % (kind, 500, "MVP1"),
                                   [VALIDATE, PROJECT_READ, fields_read(500), ITERATION_FIELD])

    def test_the_first_three_arguments_are_positionals_whatever_they_start_with(self):
        for title in ("--iteration", "--", "--kind"):
            with self.subTest(title=title):
                result, path = run(new(), args=[title, "{body}", "Todo"] + FEATURE)
                self.assertEqual((0, ""), (result.code, result.err))
                self.assertEqual(create_call(path, title), issue_calls(result.calls)[len(PRE)])

    def test_malformed_options_print_the_usage_and_exit_1(self):
        rows = [FEATURE + ["--kind"], FEATURE + ["--label"], FEATURE + ["--milestone"], FEATURE + ["--parent"],
                FEATURE + ["--blocked-by"], FEATURE + ["--unknown", "x"], FEATURE + ["-k", "Task"],
                FEATURE + ["--parentx", "1"], FEATURE + ["extra"], FEATURE + ["--blocked-by", "600", "stray"],
                ["stray"] + FEATURE]
        for options in rows:
            with self.subTest(options=options):
                result, _ = run(new(), args=[TITLE, "{body}", "Todo"] + options)
                self.assertStopped(result, 1, USAGE)

    def test_a_missing_or_invalid_input_is_refused_naming_it_with_no_gh_call(self):
        rows = [("no options", "Todo", [], "--kind is required"),
                ("no kind", "Todo", ["--milestone", "MVP", "--label", "tooling"], "--kind is required"),
                ("an unknown kind", "Todo", ["--kind", "Epic", "--milestone", "MVP", "--label", "x"],
                 "--kind Epic is not one of " + KINDS),
                ("a kind in lower case", "Todo", ["--kind", "task"] + TASK[2:], "--kind task is not one of " + KINDS),
                ("an empty kind", "Todo", ["--kind", ""] + TASK[2:], "--kind  is not one of " + KINDS),
                ("no milestone", "Todo", ["--kind", "Task", "--label", "tooling", "--parent", "500"],
                 "--milestone is required"),
                ("no label", "Todo", ["--kind", "Task", "--milestone", "MVP", "--parent", "500"],
                 "--label is required (at least one)"),
                ("a Bug's own label is not enough", "Todo", ["--kind", "Bug", "--milestone", "MVP"],
                 "--label is required (at least one)"),
                ("a Question's own label is not enough", "Asked",
                 ["--kind", "Question", "--milestone", "MVP", "--parent", "500"], "--label is required (at least one)"),
                ("kind twice", "Todo", TASK + ["--kind", "Bug"], "--kind is given more than once"),
                ("milestone twice", "Todo", TASK + ["--milestone", "Preview"], "--milestone is given more than once"),
                ("parent twice", "Todo", TASK + ["--parent", "501"], "--parent is given more than once"),
                ("a Question with Todo", "Todo", QUESTION, "--kind Question is filed only with the status Asked"),
                ("a Question with Planned", "Planned", QUESTION, "--kind Question is filed only with the status Asked"),
                ("Asked for a Task", "Asked", TASK, "the status Asked is for --kind Question only"),
                ("Asked for a Feature", "Asked", FEATURE, "the status Asked is for --kind Question only")]
        for name, status, options, message in rows:
            with self.subTest(row=name):
                result, _ = run(new(), args=[TITLE, "{body}", status] + options)
                self.assertRefused(result, message)

    def test_the_hierarchy_rule_is_refused_naming_the_kind(self):
        no_parent = ["--milestone", "MVP", "--label", "tooling"]
        rows = [("Task", "Todo", no_parent, NEEDS_PARENT % "Task"),
                ("Requirement", "Todo", no_parent, NEEDS_PARENT % "Requirement"),
                ("Question", "Asked", no_parent, NEEDS_PARENT % "Question"),
                ("Feature", "Todo", no_parent + ["--parent", "500"], NO_PARENT % "Feature"),
                ("Bug", "Todo", no_parent + ["--parent", "500"], NO_PARENT % "Bug")]
        for kind, status, rest_of, message in rows:
            with self.subTest(kind=kind):
                result, _ = run(new(), args=[TITLE, "{body}", status, "--kind", kind] + rest_of)
                self.assertRefused(result, message)

    def test_a_parent_or_blocker_that_is_not_a_plain_issue_number_is_refused_naming_it(self):
        # Other repository, a URL (this repository's too), zero, negative, leading zero, plus sign, space, non-ASCII
        # digits, a comma list and an empty value.
        values = ["0", "-3", "01", "+3", " 3", "３", "٣", "3,4", "", "3.0", "0x3", "other/repo#5",
                  "DiscipledChurch/other#5", "DiscipledChurch/multipli#5", "#5",
                  "https://github.com/DiscipledChurch/other/issues/5",
                  "https://github.com/DiscipledChurch/multipli/issues/5"]
        for value in values:
            with self.subTest(parent=value):
                result, _ = run(new(), args=[TITLE, "{body}", "Todo", "--kind", "Task", "--milestone", "MVP",
                                             "--label", "tooling", "--parent", value])
                self.assertRefused(result, NOT_PLAIN % ("--parent", value))
            with self.subTest(blocker=value):
                result, _ = run(new(), args=[TITLE, "{body}", "Todo"] + FEATURE + ["--blocked-by", value])
                self.assertRefused(result, NOT_PLAIN % ("--blocked-by", value))

    def test_a_repeated_blocker_or_a_blocker_equal_to_the_parent_is_refused_as_a_duplicate(self):
        rows = [(TASK + ["--blocked-by", "600", "--blocked-by", "600"], "--blocked-by 600 is a duplicate"),
                (TASK + ["--blocked-by", "500"], "--blocked-by 500 is a duplicate (of --parent)")]
        for options, message in rows:
            with self.subTest(message=message):
                result, _ = run(new(), args=[TITLE, "{body}", "Todo"] + options)
                self.assertRefused(result, message)

    def test_the_first_wrong_input_in_the_order_is_named(self):
        everything = ["--kind", "Epic", "--milestone", "nope", "--label", "nosuch", "--parent", "x"]
        result, _ = run(new(), args=[TITLE, "{body}", "Todo"] + everything)
        self.assertRefused(result, "--kind Epic is not one of " + KINDS)
        # Kind valid, no milestone: the milestone before the label, the label before the parent (no gh call yet).
        result, _ = run(new(), args=[TITLE, "{body}", "Todo", "--kind", "Task", "--parent", "x"])
        self.assertRefused(result, "--milestone is required")
        result, _ = run(new(), args=[TITLE, "{body}", "Todo", "--kind", "Task", "--milestone", "MVP", "--parent", "x"])
        self.assertRefused(result, "--label is required (at least one)")
        result, _ = run(new(), args=[TITLE, "{body}", "Todo", "--kind", "Task", "--milestone", "MVP", "--label", "t",
                                     "--parent", "x", "--blocked-by", "y"])
        self.assertRefused(result, NOT_PLAIN % ("--parent", "x"))
        # With gh, one batched query answers every read; the label, then the milestone, then the parent, then each
        # blocker in order is named.
        wrong = dict(repo_labels=["tooling"], milestones=[{"title": "MVP", "state": "open"}],
                     rest_issues=known(**{"600": dict(fake.sub(600), state="closed"),
                                          "601": dict(fake.sub(601), state="closed")}))
        for options, calls, message in [
                (["--label", "nosuch", "--milestone", "nope", "--parent", "404"], [VALIDATE],
                 "label nosuch does not exist in DiscipledChurch/multipli"),
                (["--label", "tooling", "--milestone", "nope", "--parent", "404"], [VALIDATE],
                 "--milestone nope is not an open milestone of DiscipledChurch/multipli"),
                (["--label", "tooling", "--milestone", "MVP", "--parent", "404", "--blocked-by", "600"],
                 [VALIDATE], "--parent 404 does not exist in DiscipledChurch/multipli"),
                (["--label", "tooling", "--milestone", "MVP", "--parent", "500", "--blocked-by", "601",
                  "--blocked-by", "600"], [VALIDATE], "--blocked-by 601 is closed")]:
            with self.subTest(message=message):
                result, _ = run(new(**wrong), args=[TITLE, "{body}", "Todo", "--kind", "Task"] + options)
                self.assertRefused(result, message, calls)

    def test_a_label_that_does_not_exist_is_refused_before_anything_is_created(self):
        missing = "label %s does not exist in DiscipledChurch/multipli"
        rows = [("a supplied label", TASK[:5] + ["nosuch"] + TASK[6:], {}, missing % "nosuch"),
                ("one of two", TASK[:5] + ["tooling", "--label", "nosuch"] + TASK[6:], {}, missing % "nosuch"),
                ("a label in another case", TASK[:5] + ["Tooling"] + TASK[6:], {}, missing % "Tooling"),
                ("a Bug's own label", ["--kind", "Bug", "--milestone", "MVP", "--label", "debt"],
                 dict(repo_labels=["debt", "tooling"]), missing % "bug"),
                ("a Question's own label", QUESTION, dict(repo_labels=["tooling"]), missing % "question")]
        for name, options, flags, message in rows:
            with self.subTest(row=name):
                status = "Asked" if options[1] == "Question" else "Todo"
                result, _ = run(new(**flags), args=[TITLE, "{body}", status] + options)
                self.assertRefused(result, message, [VALIDATE])
        with self.subTest(row="a label past the first hundred is found by name, with no listing"):
            labels = ["label-%03d" % n for n in range(150)] + ["tooling"]
            result, path = run(new(repo_labels=labels, rest_issues=requirement()),
                               args=[TITLE, "{body}", "Todo"] + TASK)
            self.assertEqual((0, ""), (result.code, result.err))
            self.assertEqual(VALIDATE, issue_calls(result.calls)[0])
            self.assertEqual([], [c for c in result.calls if c[:1] == ["api"] and not c[1:2] == ["graphql"]])

    def test_a_milestone_that_is_not_open_is_refused_before_anything_is_created(self):
        closed = [{"title": "MVP", "state": "closed"}, {"title": "Preview", "state": "open"}]
        rows = [("an unknown title", "MVP2", {}), ("another case", "mvp", {}), ("a closed milestone", "MVP",
                                                                              dict(milestones=closed)),
                ("an empty title", "", {})]
        for name, title, flags in rows:
            with self.subTest(row=name):
                result, _ = run(new(**flags), args=[TITLE, "{body}", "Todo", "--kind", "Task", "--milestone", title,
                                                    "--label", "tooling", "--parent", "500"])
                self.assertRefused(result, "--milestone %s is not an open milestone of DiscipledChurch/multipli" % title,
                                   [VALIDATE])
        with self.subTest(row="an open milestone on the second page"):
            titles = [{"title": "M%03d" % n, "state": "open"} for n in range(100)] + [{"title": "MVP", "state": "open"}]
            result, _ = run(new(milestones=titles, rest_issues=requirement()), args=[TITLE, "{body}", "Todo"] + TASK)
            self.assertEqual((0, ""), (result.code, result.err))
            self.assertEqual([VALIDATE, milestones_page("cursor-100")], issue_calls(result.calls)[:2])
        with self.subTest(row="a two-page search that finds no exact title"):
            titles = [{"title": "M%03d" % n, "state": "open"} for n in range(150)]
            result, _ = run(new(milestones=titles), args=[TITLE, "{body}", "Todo", "--kind", "Task", "--milestone",
                                                          "MVP", "--label", "tooling", "--parent", "500"])
            self.assertRefused(result, "--milestone MVP is not an open milestone of DiscipledChurch/multipli",
                               [VALIDATE, milestones_page("cursor-100")])
        with self.subTest(row="a page with a next page and no cursor"):
            result, _ = run(new(milestones=[{"title": "M%03d" % n, "state": "open"} for n in range(101)],
                                query_failures={"milestones": {"output": '{"data": {"repository": {"m": {"nodes": '
                                                                         '[], "pageInfo": {"hasNextPage": true, '
                                                                         '"endCursor": null}}}}}', "code": 0}}),
                            args=[TITLE, "{body}", "Todo", "--kind", "Task", "--milestone", "MVP", "--label",
                                  "tooling", "--parent", "500"])
            self.assertEqual(3, result.code, result.err)
            self.assertEqual("new-issue: the milestones have another page but no cursor to read it with\n",
                             result.err)

    def test_a_parent_or_blocker_that_is_missing_a_pull_request_or_closed_is_refused_naming_it(self):
        pull = dict(fake.sub(500), pull_request={"url": "x"})
        shut = dict(fake.sub(500), state="closed")
        base = []
        rows = [("a missing parent", TASK, known(**{}), "500", "--parent 500 does not exist in DiscipledChurch/multipli"),
                ("a parent that is a pull request", TASK, known(**{"500": pull}), None,
                 "--parent 500 is a pull request, not an issue"),
                ("a closed parent", TASK, known(**{"500": shut}), None, "--parent 500 is closed")]
        for name, options, issues, drop, message in rows:
            with self.subTest(row=name):
                if drop:
                    del issues[drop]
                result, _ = run(new(rest_issues=issues), args=[TITLE, "{body}", "Todo"] + options)
                self.assertRefused(result, message, base + [VALIDATE])
        for name, kind, record, message in [
                ("a missing blocker", None, None, "--blocked-by 600 does not exist in DiscipledChurch/multipli"),
                ("a blocker that is a pull request", "pr", dict(fake.sub(600), pull_request={"url": "x"}),
                 "--blocked-by 600 is a pull request, not an issue"),
                ("a closed blocker", "closed", dict(fake.sub(600), state="closed"), "--blocked-by 600 is closed")]:
            with self.subTest(row=name):
                issues = known()
                del issues["600"]
                if record:
                    issues["600"] = record
                result, _ = run(new(rest_issues=issues), args=[TITLE, "{body}", "Todo"] + FEATURE
                                + ["--blocked-by", "600"])
                self.assertRefused(result, message, base + [VALIDATE])

    def test_a_failed_or_unexpected_read_before_the_create_exits_3_with_nothing_created(self):
        # The labels row expects the GraphQL line (criterion 8's exception: it replaces the labels page's line); the
        # "labels page that is not a list" row is removed, as one query has no page.
        parent = dict(query_failures={"issue_fields": {"error": "HTTP 502: Bad Gateway"}})
        shape = dict(query_failures={"issue_fields": {"output": "{}", "code": 0}})
        rows = [("labels", dict(raw_error={"graphql": "HTTP 502: Bad Gateway"}),
                 "gh api graphql failed (exit 1): HTTP 502: Bad Gateway", [VALIDATE]),
                ("the parent's iteration", parent, "gh api graphql failed (exit 1): HTTP 502: Bad Gateway",
                 [VALIDATE, PROJECT_READ, fields_read(500)]),
                ("output of the wrong shape for the parent's iteration", shape,
                 "unexpected gh output: KeyError('data')", [VALIDATE, PROJECT_READ, fields_read(500)])]
        for name, flags, message, calls in rows:
            with self.subTest(row=name):
                result, _ = run(new(**flags), args=[TITLE, "{body}", "Todo"] + TASK)
                self.assertEqual(3, result.code, result.err)
                self.assertEqual("", result.out)
                self.assertEqual(1, len(result.err.splitlines()), result.err)
                self.assertTrue(result.err.startswith("new-issue: "), result.err)
                if message:
                    self.assertEqual("new-issue: %s\n" % message, result.err)
                self.assertEqual(calls, issue_calls(result.calls))
        with self.subTest(row="an iteration the project's field doesn't have"):
            gone = [dict(fake.item(500, "Planned"), iteration="Gone")]
            result, _ = run(dict(new(rest_issues=requirement()), items=new()["items"][:-1] + gone),
                            args=[TITLE, "{body}", "Todo"] + TASK)
            self.assertEqual(3, result.code, result.err)
            self.assertEqual("new-issue: the Iteration field has no iteration 'Gone' (the parent's)\n", result.err)
            self.assertEqual([VALIDATE, PROJECT_READ, fields_read(500), ITERATION_FIELD], issue_calls(result.calls))


    def test_a_date_in_no_iteration_is_refused_naming_it_before_anything_is_created(self):
        # AC1 end to end: every iteration of the project's field is over, so today is in none (a Bug needs the current
        # iteration); the refusal names the date, makes no create call and leaves nothing on the project.
        ago = [(datetime.date.today() - datetime.timedelta(days=days)).isoformat() for days in (60, 90)]
        past = {"id": "PVTIF_test_iteration", "configuration": {"iterations": [], "completedIterations": [
            window("MVP0", ago[0]), window("MVP00", ago[1])]}}
        bug = ["--kind", "Bug", "--milestone", "MVP", "--label", "debt"]
        before = datetime.date.today()
        result, _ = run(new(iteration_field=past), args=[TITLE, "{body}", "Todo"] + bug)
        after = datetime.date.today()
        message = result.err.split("\n")[0]
        self.assertIn(message, ["new-issue: %s is in no iteration of the project's Iteration field" % day
                                for day in (before, after)])
        self.assertRefused(result, message[len("new-issue: "):], PRE)


class ReadBackTests(NewIssueCase):
    """set_status.set_status after the Created line: any failure exits 3 with the line that names the created issue
    and the set-status.sh command that finishes it; the issue is left open."""

    def test_a_failed_add_or_edit_names_the_created_issue_and_exits_3(self):
        rows = [("item-add", "Todo", [ITEM_READ, ADD]),
                ("item-edit", "Planned", [["api", "repos/"+REPOSITORY+"/issues/901"], ITEM_READ, ADD,
                                          fake.edit_call("PVTI_added_901", "Planned")])]
        for call, status, after in rows:
            with self.subTest(call=call):
                result, path = run(new(raw_error={call: "HTTP 502: Bad Gateway"}),
                                   args=[TITLE, "{body}", status] + FEATURE)
                self.assertLeftOpen(result, "gh project %s failed (exit 1): HTTP 502: Bad Gateway" % call, status,
                                    PRE + [create_call(path), question_read(901)] + after)
        with self.subTest(row="the Created line is flushed before the error line, on one merged stream"):
            result, _, _ = run_wrapped(new(raw_error={"item-add": "HTTP 502: Bad Gateway"}), None,
                                       "exec {script} \"$@\" 2>&1")
            self.assertEqual(3, result.code, result.out)
            self.assertEqual(CREATED + "\n" + LEFT_OPEN % ("gh project item-add failed (exit 1): HTTP 502: Bad Gateway",
                                                           "Todo") + "\n", result.out)
            self.assertEqual("", result.err)

    def test_a_read_back_that_differs_or_finds_the_issue_off_the_project_exits_3(self):
        for flag in ("edit_noop", "edit_removes"):
            with self.subTest(flag=flag):
                result, path = run(new(**{flag: True}))
                self.assertLeftOpen(result, "read back None for #901, expected 'Todo'", "Todo",
                                    PRE + [create_call(path), question_read(901), ITEM_READ, ADD,
                                           fake.edit_call("PVTI_added_901", "Todo"), ITEM_READ])

    def test_a_failed_question_read_after_the_create_names_the_created_issue_and_exits_3(self):
        # The Question record is read by GraphQL now; its failure line is gh's existing one for that call.
        result, path = run(new(query_failures={"question": {"error": "HTTP 502: Bad Gateway"}}))
        self.assertLeftOpen(result, "gh api graphql failed (exit 1): HTTP 502: Bad Gateway", "Todo",
                            PRE + [create_call(path), question_read(901)])

    def test_unexpected_graphql_output_after_create_exits_3_on_one_line(self):
        rows = {"issue null": ('{"data": {"repository": {"issue": null}}}',
                               "TypeError(\"'NoneType' object is not subscriptable\")"),
                "no data": ("{}", "KeyError('data')")}
        for name, (text, error) in rows.items():
            with self.subTest(row=name):
                result, path = run(new(query_failures={"question": {"output": text, "code": 0}}))
                self.assertLeftOpen(result, "unexpected gh output: " + error, "Todo",
                                    PRE + [create_call(path), question_read(901)])
        # Every error set_status.main reports as unexpected gh output, IndexError and StopIteration included, which
        # no fake-gh answer raises after the create.
        for error in (KeyError("id"), IndexError("list index out of range"), TypeError("t"), StopIteration()):
            with self.subTest(row="in process", error=error):
                self.assertEqual((3, CREATED + "\n",
                                  LEFT_OPEN % ("unexpected gh output: %r" % (error,), "Todo") + "\n"),
                                 in_process(status_ids=unittest.mock.Mock(), create_issue=lambda *_: (901, URL),
                                            set_status=unittest.mock.Mock(side_effect=error)))


def issue_record(**changes):
    """The REST record GitHub shows for a Feature made with FEATURE's options, with `changes` made to it."""
    record = {"number": 901, "state": "open", "type": {"name": "Feature"}, "labels": [{"name": "enhancement"}],
              "milestone": {"title": "MVP"}, "parent": None, "blocked_by": []}
    record.update(changes)
    return record


def differing(*rows):
    """The stderr text for read-back differences, rows of (Field, actual, expected): a line for each, then the
    line that names the fields."""
    lines = ["new-issue: #901 (%s) %s is %s, expected %s" % (URL, field, actual, expected)
             for field, actual, expected in rows]
    return "\n".join(lines + [DIFFERS % ", ".join(row[0] for row in rows)]) + "\n"


class ComparisonTests(NewIssueCase):
    """read_back and compare (criterion 3): a read-back that shows any field empty or different exits 3 naming the
    field and the issue; read_back and compare are the reusable parts and print nothing."""

    FEATURE_CALLS = PRE + [None, question_read(901), ITEM_READ, ADD, None, ITEM_READ, fields_read(901)]

    def calls(self, path, status="Todo"):
        calls = list(self.FEATURE_CALLS)
        calls[3], calls[7] = create_call(path), fake.edit_call("PVTI_added_901", status)
        return calls

    def test_each_field_that_differs_or_is_empty_exits_3_naming_the_field_and_the_issue(self):
        rows = [("a different type", dict(type={"name": "Bug"}), {}, dict(kind="Bug"), [("Type", "Bug", "Feature")]),
                ("no type", dict(type=None), {}, dict(kind=None), [("Type", "none", "Feature")]),
                ("no labels", dict(labels=[]), {}, dict(labels=()), [("Labels", "none", "enhancement")]),
                ("an extra label", dict(labels=[{"name": "enhancement"}, {"name": "extra"}]), {},
                 dict(labels=("enhancement", "extra")), [("Labels", "enhancement, extra", "enhancement")]),
                ("a parent that was not asked for", dict(parent=500), {}, dict(parent=500),
                 [("Parent", "#500", "none")]),
                ("a blocker that was not asked for", dict(blocked_by=[600]), {}, dict(blockers=(600,)),
                 [("Blocked-by", "#600", "none")]),
                ("no milestone", dict(milestone=None), {}, dict(milestone=None), [("Milestone", "none", "MVP")]),
                ("another milestone", dict(milestone={"title": "Preview"}), {}, dict(milestone="Preview"),
                 [("Milestone", "Preview", "MVP")]),
                ("an iteration where none was expected", {}, dict(new_item_iteration="MVP1"), dict(iteration="MVP1"),
                 [("Iteration", "MVP1", "none (backlog)")]),
                ("several fields, in the order printed", dict(type={"name": "Bug"}, parent=500, milestone=None), {},
                 dict(kind="Bug", parent=500, milestone=None),
                 [("Type", "Bug", "Feature"), ("Parent", "#500", "none"), ("Milestone", "none", "MVP")])]
        for name, changes, flags, shown, diffs in rows:
            with self.subTest(row=name):
                result, path = run(new(rest_issues=known(**{"901": issue_record(**changes)}), **flags))
                self.assertEqual(3, result.code, result.err)
                self.assertEqual(CREATED + "\n#901 Status: Todo\n" + readback_lines(**shown), result.out)
                self.assertEqual(differing(*diffs), result.err)
                self.assertEqual(self.calls(path), issue_calls(result.calls))

    def test_an_iteration_that_was_expected_but_is_not_set_exits_3(self):
        status, options, row = FieldTests.ROWS["Task"]
        result, path = run(under_requirement(iteration_noop=True), args=[TITLE, "{body}", status] + options)
        self.assertEqual(3, result.code, result.err)
        created = plan_line("MVP1", TASK_RULE) + "#901 is blocked by #600\n#901 is blocked by #601\n" + CREATED_LINE
        self.assertEqual(created + "\n#901 Status: Todo\n" + readback_lines(**dict(row, iteration=None)),
                         result.out)
        self.assertEqual(differing(("Iteration", "none (backlog)", "MVP1")), result.err)
        self.assertEqual(FieldTests.expected_calls(path, status, row), issue_calls(result.calls))

    def test_compare_names_each_empty_or_different_field(self):
        sys.path.insert(0, os.path.dirname(os.path.abspath(script)))
        import new_issue
        expected = {"Type": "Task", "Labels": ["a", "b"], "Parent": 500, "Blocked-by": [600], "Project": "2",
                    "Iteration": "MVP1", "Milestone": "MVP", "Body": "A body.", "Status": "Todo"}
        other = {"Type": "Bug", "Labels": ["a"], "Parent": None, "Blocked-by": [], "Project": None, "Iteration": None,
                 "Milestone": None, "Body": "Another body.", "Status": "Planned"}
        self.assertEqual([], new_issue.compare(expected, dict(expected)))
        self.assertEqual([], new_issue.compare(expected, dict(expected, Labels=["b", "a"], **{"Blocked-by": [600]})))
        for field, value in other.items():
            with self.subTest(field=field):
                self.assertEqual([(field, expected[field], value)], new_issue.compare(expected, dict(expected, **{field: value})))
        with self.subTest(row="no iteration expected"):
            none = dict(expected, Iteration=None)
            self.assertEqual([], new_issue.compare(none, dict(none)))
            self.assertEqual([("Iteration", None, "MVP1")], new_issue.compare(none, dict(none, Iteration="MVP1")))
        with self.subTest(row="several, in the order of the fields"):
            self.assertEqual([("Type", "Task", "Bug"), ("Milestone", "MVP", None)],
                             new_issue.compare(expected, dict(expected, Type="Bug", Milestone=None)))

    def test_read_back_returns_every_field_as_data_and_prints_nothing(self):
        sys.path.insert(0, os.path.dirname(os.path.abspath(script)))
        import new_issue
        project = {"number": 2, "owner": {"login": "DiscipledChurch"}}
        issue = {"issueType": {"name": "Task"}, "labels": {"nodes": [{"name": "b"}, {"name": "a"}]},
                 "milestone": {"title": "MVP"}, "body": "A body.\r\n\r\n", "parent": {"number": 500},
                 "blockedBy": {"nodes": [{"number": 601}, {"number": 600}]},
                 "projectItems": {"nodes": [
                     {"project": dict(project, owner={"login": "Other"}), "status": {"name": "Done"},
                      "iteration": {"title": "Decoy"}},
                     {"project": dict(project, number=3), "status": {"name": "Done"}, "iteration": {"title": "Decoy"}},
                     {"project": project, "status": {"name": "Todo"}, "iteration": {"title": "MVP1"}}]}}
        out = io.StringIO()
        with unittest.mock.patch.object(new_issue.set_status, "gh",
                                        return_value={"data": {"repository": {"issue": issue}}}), \
                contextlib.redirect_stdout(out):
            found = new_issue.read_back(901)
        self.assertEqual("", out.getvalue())
        self.assertEqual({"Type": "Task", "Labels": ["a", "b"], "Parent": 500, "Blocked-by": [600, 601],
                          "Project": "2", "Iteration": "MVP1", "Milestone": "MVP", "Body": "A body.",
                          "Status": "Todo"}, found)
        issue.update(issueType=None, milestone=None, body=None, parent=None, projectItems={"nodes": []})
        issue.update(labels={"nodes": []}, blockedBy={"nodes": []})
        with unittest.mock.patch.object(new_issue.set_status, "gh",
                                        return_value={"data": {"repository": {"issue": issue}}}):
            self.assertEqual({"Type": None, "Labels": [], "Parent": None, "Blocked-by": [], "Project": None,
                              "Iteration": None, "Milestone": None, "Body": None, "Status": None},
                             new_issue.read_back(901))


class PartialCreateTests(NewIssueCase):
    """create_issue when gh's own parent, type or blocker step fails after the issue exists (gh applies them after the
    create, and prints the URL only afterward: cli/cli pkg/cmd/issue/create/create.go, createRun)."""

    # A directly filed Requirement uses gh's partial-create contract. Task creation under a
    # Requirement uses the broker, whose recovery protocol is tested separately.
    OPTIONS = ["--kind","Requirement","--parent","500","--milestone","MVP","--label","tooling","--blocked-by","600"]
    BEFORE = [VALIDATE, PROJECT_READ, fields_read(500), fields_read(600), ITERATION_FIELD]
    RULE = rule("Requirement of Feature #500: the Feature's iteration MVP1 is not after the current one: current (MVP1) + 1",
                "MVP2 0/150", "MVP2")

    def state(self, **flags):
        return world((500, "Feature", None, "MVP1"), (600, "Requirement", 500, "MVP1"), **flags)

    def create(self, path):
        return create_call(path, kind="Requirement", labels=("tooling",), parent=500, blockers=(600,))

    def test_a_create_that_fails_without_a_url_says_an_issue_may_exist_and_exits_3(self):
        state = self.state(fail_issue_create_no_url=True)
        result, path = run(state,
                           args=[TITLE, "{body}", "Todo"] + self.OPTIONS)
        self.assertEqual(3, result.code, result.err)
        self.assertEqual(plan_line("MVP2", self.RULE), result.out)
        self.assertEqual("new-issue: gh issue create failed (exit 1): fake gh: resolving --parent reference: HTTP 502: "
                         "Bad Gateway%s\n" % (MAY_EXIST % TITLE), result.err)
        self.assertEqual(counted(self.BEFORE + [self.create(path)], state), issue_calls(result.calls))

    def test_a_create_that_prints_the_url_and_exits_1_is_read_back_and_names_every_missing_field(self):
        state = self.state(fail_issue_create_after_url=True)
        result, path = run(state,
                           args=[TITLE, "{body}", "Todo"] + self.OPTIONS)
        self.assertEqual(3, result.code, result.err)
        self.assertEqual(plan_line("MVP2", self.RULE) + CREATED_LINE + "\n" + readback_lines(kind=None, labels=("tooling",), project=None)
                         + "#901 Status: none\n", result.out)
        self.assertEqual(differing(("Type", "none", "Requirement"), ("Parent", "none", "#500"),
                                   ("Blocked-by", "none", "#600"), ("Project", "none", "2"),
                                   ("Iteration", "none (backlog)", "MVP2"), ("Status", "none", "Todo")), result.err)
        self.assertEqual(counted(self.BEFORE + [self.create(path), fields_read(901)], state), issue_calls(result.calls))
        self.assertEqual("missing", fake.status_of(result.final, 901))


class AfterStatusTests(NewIssueCase):
    """A failure after set_status set the Status (the Iteration mutation, the read-back) exits 3 naming the issue, what
    to check on it, and that set-status.sh finishes only the Status."""

    def test_a_failed_iteration_mutation_or_read_back_names_the_issue_and_what_to_check(self):
        status, options = "Todo", TASK
        row = dict(kind="Task", labels=("tooling",), parent=500, iteration="MVP1")
        reason = "new-issue: gh api graphql failed (exit 1): fake gh: HTTP 502: Bad Gateway"
        rows = [("the Iteration mutation", dict(fail_iteration_mutation=True), "Iteration", 0),
                ("the read-back", dict(fail_issue_fields=901), "every field", 1)]
        for name, flags, checked, kept in rows:
            with self.subTest(row=name):
                result, path = run(under_requirement(**flags), args=[TITLE, "{body}", status] + options)
                calls = FieldTests.expected_calls(path, status, row)
                self.assertEqual(3, result.code, result.err)
                self.assertEqual(CREATED_TASK + "\n#901 Status: Todo\n", result.out)
                self.assertEqual(UNCHECKED % (reason, checked) + "\n", result.err)
                # The mutation is the call before the read-back, which is the last: the read-back is never made
                # after a failed mutation.
                self.assertEqual(calls if kept else calls[:-1], issue_calls(result.calls))


def is_mutation(call):
    """A call that writes: the create (with its links), the project item and its Status, or a GraphQL mutation."""
    return (call[:2] in (["issue", "create"], ["project", "item-add"], ["project", "item-edit"])
            or (call[:3] == ["api", "graphql", "-f"] and call[3].startswith("query=mutation")))


class GraphqlReadTests(NewIssueCase):
    """Criteria 1, 2, 3, 5 and 7 of #2486: every read is a GraphQL query through set_status's call path, each ID is
    looked up once, and the create goes through set_status.run."""

    def test_no_project_cli_read_is_made_and_the_ids_come_from_one_project_query(self):
        result, path = run(new())
        self.assertEqual((0, ""), (result.code, result.err))
        self.assertEqual([], [c for c in result.calls if c[:2] in (["project", "view"], ["project", "field-list"],
                                                                   ["project", "item-list"])])
        queries = [c for c in result.calls if any("ProjectV2SingleSelectField" in a for a in c)]
        self.assertEqual(1, len(queries))
        self.assertEqual(["-f", "owner=DiscipledChurch", "-F", "number=2", "-f", "statusField=Status"],
                         [a for a in queries[0][4:]])
        self.assertIn(fake.edit_call("PVTI_added_901", "Todo"), result.calls)

    def test_the_create_goes_through_set_status_run(self):
        new_issue = loaded()
        spec = new_issue.Spec(TITLE, "body.md", "Todo", "Feature", "MVP", ["enhancement"], None, [], BODY, None, None)
        done = subprocess.CompletedProcess([], 0, (URL + "\n").encode(), b"")
        with unittest.mock.patch.object(new_issue.set_status, "run", return_value=done) as called:
            self.assertEqual((901, URL), new_issue.create_issue(spec))
        called.assert_called_once_with(create_call("body.md"))
        self.assertFalse(hasattr(new_issue, "run_create"))

    def test_a_create_that_exits_nonzero_after_the_url_is_a_partial_create_through_set_status_run(self):
        new_issue = loaded()
        spec = new_issue.Spec(TITLE, "body.md", "Todo", "Feature", "MVP", ["enhancement"], None, [], BODY, None, None)
        printed = subprocess.CompletedProcess([], 1, (URL + "\n").encode(), "boom é".encode())
        with unittest.mock.patch.object(new_issue.set_status, "run", return_value=printed):
            with self.assertRaises(new_issue.PartialCreate) as caught:
                new_issue.create_issue(spec)
        self.assertEqual((901, URL, "gh issue create failed (exit 1): boom é"),
                         (caught.exception.number, caught.exception.url, str(caught.exception)))
        silent = subprocess.CompletedProcess([], 1, b"", b"boom")
        with unittest.mock.patch.object(new_issue.set_status, "run", return_value=silent):
            with self.assertRaises(new_issue.set_status.Failure) as caught:
                new_issue.create_issue(spec)
        self.assertEqual("gh issue create failed (exit 1): boom" + MAY_EXIST % TITLE, str(caught.exception))

    def test_no_rest_read_of_labels_milestones_or_issues_is_made(self):
        status, options, _ = FieldTests.ROWS["Task"]
        result, _ = run(under_requirement(), args=[TITLE, "{body}", status] + options)
        self.assertEqual((0, ""), (result.code, result.err))
        before_create = result.calls[:result.calls.index(creates(result)[0])]
        self.assertEqual([], [c for c in before_create if c[:1] == ["api"] and c[1:2] != ["graphql"]])

    def test_each_project_and_iteration_lookup_is_made_once_for_every_kind(self):
        for name, (status, options, _) in FieldTests.ROWS.items():
            with self.subTest(kind=name):
                result, _ = run(FieldTests.state(name),
                                args=[TITLE, "{body}", status] + options)
                self.assertEqual((0, ""), (result.code, result.err))
                trace = issue_calls(result.calls)
                self.assertEqual(1, trace.count(PROJECT_READ))
                self.assertEqual(1, trace.count(ITERATION_FIELD))

    def test_the_complete_ordered_trace_of_one_create_is_graphql_reads_and_mutations(self):
        options = TASK + ["--blocked-by", "600"]
        result, path = run(under_requirement(), args=[TITLE, "{body}", "Todo"] + options)
        self.assertEqual((0, ""), (result.code, result.err))
        row = dict(kind="Task", labels=("tooling",), parent=500, blockers=(600,), iteration="MVP1")
        self.assertEqual(FieldTests.expected_calls(path, "Todo", row), issue_calls(result.calls))
        self.assertEqual(["issue", "project", "project", "api"], [c[0] for c in result.calls if is_mutation(c)])
        self.assertEqual([post(901, 600)], [c for c in result.calls if c[:3] == ["api", "-X", "POST"]])
        for call in result.calls[:result.calls.index(creates(result)[0])]:
            if not is_mutation(call):
                with self.subTest(call=call[:4]):
                    self.assertEqual(["api", "graphql", "-f"], call[:3])
                    self.assertTrue(call[3].startswith("query=query"), call[3])


class BatchedReadTests(NewIssueCase):
    """set_status.graphql's classification through the batched validate query: only NOT_FOUND on the parent's or a
    blocker's alias is accepted as partial data; every other failure is gh's own line, exit 3, nothing created. A rate
    limit is exit 75 (#2362), with the RateLimited class kept; every other Failure is exit 3 (set_status.reported)."""

    DATA = {"repository": {"l0": {"name": "enhancement"}, "m": {"nodes": [{"title": "MVP"}], "pageInfo": {
        "hasNextPage": False, "endCursor": None}}, "b0": None}}
    OPTIONS = FEATURE + ["--blocked-by", "600"]

    def not_found(self, alias="b0"):
        return {"type": "NOT_FOUND", "path": ["repository", alias], "message": "Could not resolve"}

    def failing(self, errors, code=1, error="gh: boom", data=None):
        output = json.dumps({"data": self.DATA if data is None else data, "errors": errors})
        return dict(query_failures={"validate": {"output": output, "error": error, "code": code}})

    def assertFailed(self, result, line, code=3):
        self.assertEqual(code, result.code, result.err)
        self.assertEqual("", result.out)
        self.assertEqual("new-issue: %s\n" % line, result.err)
        self.assertEqual([VALIDATE], issue_calls(result.calls))

    def test_a_failed_validate_query_is_gh_apis_line(self):
        result, _ = run(new(query_failures={"validate": {"error": "HTTP 502: Bad Gateway"}}), args=[
            TITLE, "{body}", "Todo"] + self.OPTIONS)
        self.assertFailed(result, "gh api graphql failed (exit 1): HTTP 502: Bad Gateway")

    def test_a_validate_answer_of_the_wrong_shape_is_unexpected_output(self):
        result, _ = run(new(query_failures={"validate": {"output": "{}", "code": 0}}),
                        args=[TITLE, "{body}", "Todo"] + self.OPTIONS)
        self.assertFailed(result, "unexpected gh output: KeyError('data')")

    def test_an_error_beside_a_not_found_is_a_failure_not_a_refusal(self):
        forbidden = {"type": "FORBIDDEN", "path": ["repository", "b0"], "message": "no"}
        result, _ = run(new(**self.failing([self.not_found(), forbidden])), args=[TITLE, "{body}", "Todo"]
                        + self.OPTIONS)
        self.assertFailed(result, "gh api graphql failed (exit 1): gh: boom")

    def test_an_empty_errors_list_or_a_not_found_on_another_alias_is_a_failure(self):
        for name, flags in {"empty errors": self.failing([]), "a label alias": self.failing([self.not_found("l0")]),
                            "no path": self.failing([{"type": "NOT_FOUND"}])}.items():
            with self.subTest(row=name):
                result, _ = run(new(**flags), args=[TITLE, "{body}", "Todo"] + self.OPTIONS)
                self.assertFailed(result, "gh api graphql failed (exit 1): gh: boom")

    def test_a_rate_limit_is_exit_75_with_gh_apis_line_whatever_stdout_holds(self):
        rows = {"the gate's exit 75 with partial JSON": self.failing([self.not_found()], 75, "gh-gate: wait"),
                "GitHub's rate limit text": self.failing([self.not_found()], 1, "gh: API rate limit exceeded for user")}
        for name, flags in rows.items():
            with self.subTest(row=name):
                result, _ = run(new(**flags), args=[TITLE, "{body}", "Todo"] + self.OPTIONS)
                self.assertFailed(result, "gh api graphql failed (exit %d): %s" % (
                    75 if "gate" in name else 1, flags["query_failures"]["validate"]["error"]), code=75)

    def test_a_missing_blocker_alone_is_a_refusal_with_todays_message(self):
        issues = known()
        del issues["600"]
        result, _ = run(new(rest_issues=issues), args=[TITLE, "{body}", "Todo"] + self.OPTIONS)
        self.assertEqual(2, result.code, result.err)
        self.assertEqual("new-issue: --blocked-by 600 does not exist in DiscipledChurch/multipli\n" + USAGE + "\n",
                         result.err)


def url_of(number):
    return "https://github.com/DiscipledChurch/multipli/issues/%d" % number


def single_output(number, iteration, rule, kind, labels, parent=None):
    """What one single run prints for issue #number when it files a Todo `kind` and succeeds."""
    created = "Created #%d: %s\n#%d Status: Todo\n" % (number, url_of(number), number)
    lines = readback_lines(kind=kind, labels=labels, parent=parent, iteration=iteration).replace("#901 ", "#%d " % number)
    return plan_line(iteration, rule) + created + lines


BUG = [TITLE, "{body}", "Todo", "--kind", "Bug", "--milestone", "MVP", "--label", "debt"]
CHILD = [TITLE, "{body}", "Todo", "--kind", "Task", "--milestone", "MVP", "--label", "tooling", "--parent", "@1"]


def many_state(**flags):
    """A fake-gh state in which three creates make #901, #902 and #903."""
    return new(rest_issues=known(), new_issues=[{"number": n, "url": url_of(n)} for n in (901, 902, 903)], **flags)


def run_many(state, entries, text=None, texts=None, lookups=None):
    """Run `new-issue.sh --many <file>` on a file holding `entries` (lists of arguments, `{body}` the body file's path)
    as JSON, or `text` as given; each entry's body file holds a complete body of its kind (default_body). Returns
    (result, the first body path). `texts` maps an entry's index (from 0) to the body its file holds instead; `lookups`,
    when given, makes the file the object form {"lookups": lookups, "entries": entries}."""
    with tempfile.TemporaryDirectory(prefix="new-issue-many-") as tmp:
        listing, bodies = os.path.join(tmp, "many.json"), []
        for number, entry in enumerate(entries or [], 1):
            bodies.append(os.path.join(tmp, "body-%d.md" % number))
            with open(bodies[-1], "w", encoding="utf-8") as f:
                f.write((texts or {}).get(number - 1, default_body(entry)))
        with open(listing, "w", encoding="utf-8") as f:
            listed = None if entries is None else [[a.format(body=bodies[number]) for a in entry]
                                                   for number, entry in enumerate(entries)]
            f.write(text if text is not None else json.dumps(listed if lookups is None else {
                "lookups": lookups, "entries": listed}))
        return fake.run(["--many", listing], state, command=script, prepare=prepare_process), (bodies or [None])[0]


MANY_USAGE = ("usage: new-issue.sh --many <file> (a JSON file holding a non-empty array of argument lists, each the "
              "arguments of one single run; a --parent value @k names the issue the k-th entry filed earlier in the "
              "run)")


class ManyTests(NewIssueCase):
    """new-issue.sh --many <file> (criterion 6): several issues in one run, each ID looked up once for the run."""

    def test_a_bug_and_two_tasks_look_each_id_up_once_and_each_issue_is_set_and_read_back(self):
        result, path = run_many(many_state(), [BUG, CHILD, CHILD])
        self.assertEqual((0, ""), (result.code, result.err))
        self.assertEqual(single_output(901, "MVP3", rule("Bug: current (MVP1) + 2", "MVP3 0/150", "MVP3"), "Bug",
                                       ("debt", "bug"))
                         + single_output(902, "MVP3", "Task of #901: the parent's iteration MVP3; never refused for "
                                         "capacity", "Task", ("tooling",), 901)
                         + single_output(903, "MVP3", "Task of #901: the parent's iteration MVP3; never refused for "
                                         "capacity", "Task",
                                         ("tooling",), 901), result.out)
        trace = issue_calls(result.calls)
        self.assertEqual(1, trace.count(PROJECT_READ))
        self.assertEqual(1, trace.count(ITERATION_FIELD))
        self.assertEqual(3, len([c for c in result.calls if c[:2] == ["issue", "create"]]))
        for number in (901, 902, 903):
            with self.subTest(issue=number):
                self.assertIn(fake.edit_call("PVTI_added_%d" % number, "Todo"), result.calls)
                self.assertIn(mutation("PVTI_added_%d" % number, "it_mvp3"), trace)
                self.assertIn(fields_read(number), trace)
                self.assertEqual(("Todo", "MVP3"), tuple(next(i for i in result.final["items"] if i["content"].get(
                    "number") == number)[key] for key in ("status", "iteration")))
        creates = [c for c in result.calls if c[:2] == ["issue", "create"]]
        self.assertEqual(["--parent", "901"], creates[1][creates[1].index("--parent"):][:2])
        self.assertEqual(VALIDATE, trace[0])

    def test_a_forward_or_self_reference_or_another_at_form_is_refused_before_any_gh_call(self):
        refusal = ("--parent %s is not an earlier entry of this run (@k names the k-th issue filed before this one)")
        for value in ("@2", "@1", "@0", "@x", "@", "@01", "@-1"):
            with self.subTest(value=value):
                child = CHILD[:-1] + [value]
                result, _ = run_many(many_state(), [child, BUG])
                self.assertEqual(2, result.code, result.err)
                self.assertEqual("", result.out)
                self.assertEqual("entry 1: new-issue: " + refusal % value + "\n" + USAGE + "\n", result.err)
                self.assertEqual([], result.calls)

    def test_every_entry_is_checked_locally_before_any_gh_call_and_a_refusal_names_the_entry(self):
        result, _ = run_many(many_state(), [BUG, CHILD[:3]])
        self.assertEqual(2, result.code, result.err)
        self.assertEqual("", result.out)
        self.assertEqual("entry 2: new-issue: --kind is required\n" + USAGE + "\n", result.err)
        self.assertEqual([], result.calls)
        result, _ = run_many(many_state(), [BUG, [TITLE, "{body}", "Done"]])
        self.assertEqual((2, "", "entry 2: Only the user sets Done.\n"), (result.code, result.out, result.err))
        self.assertEqual([], result.calls)

    def test_a_parent_the_earlier_entry_filed_is_validated_like_a_plain_parent(self):
        # The fake closes each issue as it is created: entry 2's own validate query refuses #901, today's message.
        result, _ = run_many(many_state(close_after_create=True), [BUG, CHILD, CHILD])
        self.assertEqual(2, result.code, result.err)
        self.assertEqual(single_output(901, "MVP3", rule("Bug: current (MVP1) + 2", "MVP3 0/150", "MVP3"), "Bug",
                                       ("debt", "bug")), result.out)
        self.assertEqual("new-issue: --parent 901 is closed\n" + USAGE + "\n", result.err)
        trace = issue_calls(result.calls)
        self.assertEqual(1, len([c for c in result.calls if c[:2] == ["issue", "create"]]))
        self.assertEqual(1, trace.count(PROJECT_READ))
        self.assertEqual(1, trace.count(ITERATION_FIELD))
        self.assertEqual(VALIDATE, trace[-1])

    def test_a_task_that_needs_the_train_merge_after_a_valid_bug_is_refused_before_any_gh_call(self):
        # The preflight runs every refusal of a single run that makes no gh call, the train-merge rule included, so the
        # Bug is not created before the Task is refused.
        criterion = "- [ ] 1. Given a, when b, then the commit is merged to the train.\n\n" + TICK
        task = body_for("Task", fill={"Acceptance criteria": criterion})
        result, _ = run_many(many_state(), [BUG, CHILD], texts={1: task})
        self.assertEqual(2, result.code, result.err)
        self.assertEqual("", result.out)
        self.assertEqual("entry 2: new-issue: " + loaded().TRAIN_MERGE % "1" + "\n" + USAGE + "\n", result.err)
        self.assertEqual([], result.calls)

    def test_a_blocker_of_non_ascii_digits_is_the_plain_number_refusal_with_no_traceback(self):
        entry = [TITLE, "{body}", "Todo"] + FEATURE + ["--blocked-by", "²"]
        result, _ = run_many(many_state(), [entry])
        self.assertEqual(2, result.code, result.err)
        self.assertEqual("", result.out)
        self.assertEqual("entry 1: new-issue: " + NOT_PLAIN % ("--blocked-by", "²") + "\n" + USAGE + "\n", result.err)
        self.assertEqual([], result.calls)

    def test_a_malformed_many_prints_the_many_usage_and_exits_1_with_no_gh_call(self):
        rows = {"not JSON": "not json", "an empty array": "[]", "an object": "{}", "an entry that is not a list": "[1]",
                "an entry that holds a number": '[["a", 1]]', "an empty entry": "[[]]"}
        for name, text in rows.items():
            with self.subTest(row=name):
                result, _ = run_many(many_state(), None, text=text)
                self.assertEqual((1, "", MANY_USAGE + "\n"), (result.code, result.out, result.err))
                self.assertEqual([], result.calls)
        with self.subTest(row="a missing file"):
            result = fake.run(["--many", os.path.join(tempfile.gettempdir(), "no-such-many.json")], many_state(),
                              command=script)
            self.assertEqual((1, "", MANY_USAGE + "\n"), (result.code, result.out, result.err))

    def test_the_many_form_is_documented(self):
        new_issue = loaded()
        with open(script, encoding="utf-8") as f:
            header = f.read().split("exec ")[0]
        for name, text in {"new_issue.py's docstring": new_issue.__doc__, "new-issue.sh's header": header}.items():
            with self.subTest(document=name):
                self.assertIn("--many", text)
        self.assertEqual(MANY_USAGE, new_issue.MANY_USAGE)


def run_copied(state, args, project):
    """Run a copy of new-issue.sh and the scripts it loads beside `project` (a dictionary, its project.json), with the
    fake gh reading that project.json too. Returns (result, the body path in the copy)."""
    source = os.path.dirname(os.path.abspath(script))
    with tempfile.TemporaryDirectory(prefix="new-issue-sprint-") as root:
        fake.copy_script(root, project)
        scripts = os.path.join(root, ".claude", "scripts")
        os.mkdir(scripts)
        for name in sorted(os.listdir(source)):  # a Task's Lane check loads delivery_check and what it imports
            if name.endswith((".py", ".sh")) and os.path.isfile(os.path.join(source, name)):
                shutil.copy2(os.path.join(source, name), scripts)
        shutil.copytree(os.path.join(ROOT, ".process", "templates"), os.path.join(root, ".process", "templates"),
                        dirs_exist_ok=True)
        body = os.path.join(root, "body.md")
        with open(body, "w", encoding="utf-8") as f:
            f.write(default_body(args))
        result = fake.run([a.format(body=body) for a in args], state, command=os.path.join(scripts, "new-issue.sh"), prepare=prepare_process,
                          environment=lambda env: {**env, "FAKE_GH_PROJECT": os.path.join(root, ".process",
                                                                                          "project.json")})
    return result, body


def given_lookups():
    """(a --many state whose project and Iteration field are these, the lookups object that carries them): what
    baseline-bugs hands the child (#2362)."""
    today = datetime.date.today()

    def entry(identifier, title, first):
        return {"id": identifier, "title": title, "startDate": (today + datetime.timedelta(days=first)).isoformat(),
                "duration": 14}
    field = {"id": "PVTIF_test_iteration", "configuration": {
        "iterations": [entry("it_mvp%d" % n, "MVP%d" % n, -7 + 14 * (n - 1)) for n in range(1, 7)],
        "completedIterations": [entry("it_done", "Done0", -21)]}}
    project = {"id": fake.PROJECT_ID, "field": {"id": fake.STATUS_FIELD_ID, "options": [
        {"id": identifier, "name": name} for name, identifier in fake.OPTION_IDS.items()]}}
    return many_state(iteration_field=field), {"project": project, "iterationField": field}


class ManyLookupTests(NewIssueCase):
    """--many with lookups reuses the project answer and verifies the Iteration field (#2362, #2337)."""

    def test_a_run_with_matching_lookups_reads_the_iteration_field_once_and_skips_the_project_read(self):
        state, lookups = given_lookups()
        with_lookups, _ = run_many(state, [BUG, CHILD, CHILD], lookups=lookups)
        plain, _ = run_many(state, [BUG, CHILD, CHILD])
        self.assertEqual((0, ""), (with_lookups.code, with_lookups.err))
        self.assertEqual(plain.out, with_lookups.out)
        trace = issue_calls(with_lookups.calls)
        self.assertEqual(0, trace.count(PROJECT_READ))
        self.assertEqual(1, trace.count(ITERATION_FIELD))
        self.assertEqual(1, issue_calls(plain.calls).count(PROJECT_READ))
        self.assertEqual(len(plain.calls) - 1, len(with_lookups.calls))
        self.assertEqual(3, len([c for c in with_lookups.calls if c[:2] == ["issue", "create"]]))

    def assertShiftedLookupRefused(self, parent_kind, status, options):
        _, lookups = given_lookups()
        field = lookups["iterationField"]
        state = world((500, parent_kind, None, "MVP1"), iteration_field=field)
        supplied = json.loads(json.dumps(lookups))
        supplied["iterationField"]["configuration"]["iterations"][0]["startDate"] = (
            datetime.date.today() - datetime.timedelta(days=35)).isoformat()

        result, _ = run_many(state, [[TITLE, "{body}", status] + options], lookups=supplied)

        self.assertEqual(2, result.code, result.err or result.out)
        self.assertEqual("", result.out)
        self.assertEqual("new-issue: --many lookups.iterationField does not match the project's Iteration field (MVP1); "
                         "the current iteration comes from the project, and nothing but a Task of a Requirement "
                         "under work is placed in it (#2337)\n",
                         result.err)
        self.assertEqual([ITERATION_FIELD], issue_calls(result.calls))
        self.assertNotIn("901", result.final["rest_issues"])

    def test_shifted_lookup_dates_cannot_place_a_question_of_a_requirement_in_the_current_iteration(self):
        self.assertShiftedLookupRefused("Requirement", "Asked", QUESTION)

    def test_shifted_lookup_dates_cannot_place_a_task_of_a_bug_in_the_current_iteration(self):
        self.assertShiftedLookupRefused("Bug", "Todo", TASK)

    def test_each_malformed_lookup_is_exit_1_with_the_many_usage_and_no_gh_call(self):
        _, good = given_lookups()
        wrong_project = lambda change: dict(good, project=change(json.loads(json.dumps(good["project"]))))
        wrong_field = lambda change: dict(good, iterationField=change(json.loads(json.dumps(good["iterationField"]))))
        rows = {"project missing": ({"iterationField": good["iterationField"]}, "project"),
                "iterationField missing": ({"project": good["project"]}, "iterationField"),
                "project not an object": (dict(good, project=5), "project"),
                "project without an id": (wrong_project(lambda p: {"field": p["field"]}), "project"),
                "project field without options": (wrong_project(lambda p: {"id": "x", "field": {"id": "f"}}), "project"),
                "an option without a name": (wrong_project(lambda p: p["field"]["options"].append({"id": "o"}) or p),
                                             "project"),
                "iteration field without an id": (wrong_field(lambda f: {"configuration": f["configuration"]}),
                                                  "iterationField"),
                "a start date that is no date": (wrong_field(lambda f: f["configuration"]["iterations"][0].update(
                    startDate="soon") or f), "iterationField"),
                "a duration that is text": (wrong_field(lambda f: f["configuration"]["iterations"][0].update(
                    duration="14") or f), "iterationField"),
                "completed iterations missing": (wrong_field(lambda f: f["configuration"].pop("completedIterations")
                                                             and f), "iterationField"),
                "an extra lookup": (dict(good, extra=1), "extra")}
        for name, (lookups, key) in rows.items():
            with self.subTest(row=name):
                result, _ = run_many(many_state(), [BUG], lookups=lookups)
                self.assertEqual((1, "", []), (result.code, result.out, result.calls))
                self.assertTrue(result.err.startswith(MANY_USAGE + "\nnew-issue: --many lookups.%s " % key), result.err)

    def test_an_object_with_other_keys_is_the_many_usage(self):
        result, _ = run_many(many_state(), None, text=json.dumps({"entries": [["a"]], "other": 1}))
        self.assertEqual((1, "", MANY_USAGE + "\n"), (result.code, result.out, result.err))


class RateLimitExitTests(NewIssueCase):
    """A rate limit (gh's exit 75 or its text) ends a single or --many run with exit 75 and no later gh call (#2362)."""

    TEXT = "gh: API rate limit exceeded for user"

    def limits(self):
        return {"a text-free exit 75": dict(code=75, text=""), "the rate-limit text": dict(code=1, text=self.TEXT)}

    def test_a_single_run_ends_with_75_on_the_create_and_on_the_status_edit(self):
        for name, limit in self.limits().items():
            for call, last, created in (("create", ["issue", "create"], False), ("item-edit", ["project", "item-edit"], True)):
                with self.subTest(row=name, call=call):
                    state = new(raw_error={call: limit["text"]}, raw_error_code=limit["code"])
                    result, _ = run(state)
                    self.assertEqual(75, result.code, result.err)
                    self.assertEqual(last, result.calls[-1][:2])  # the trace ends there
                    self.assertEqual(created, "Created #901" in result.out)
                    self.assertTrue(result.err.startswith("new-issue: gh "), result.err)
                    self.assertEqual(1, len(result.err.splitlines()))
                    if created:
                        self.assertIn("#901 (%s) was created and left open" % URL, result.err)

    def test_a_many_run_ends_at_the_entry_and_files_no_later_one(self):
        for name, limit in self.limits().items():
            with self.subTest(row=name):
                state = many_state(raw_error={"item-edit": limit["text"]}, raw_error_code=limit["code"])
                result, _ = run_many(state, [BUG, CHILD, CHILD])
                self.assertEqual(75, result.code, result.err)
                self.assertEqual(1, len([c for c in result.calls if c[:2] == ["issue", "create"]]))
                self.assertEqual(["project", "item-edit"], result.calls[-1][:2])

    def test_a_create_that_prints_its_url_and_is_rate_limited_prints_the_created_line_and_ends_75(self):
        for name, limit in self.limits().items():
            for mode in ("single", "--many"):
                with self.subTest(row=name, mode=mode):
                    after = {"code": limit["code"], "text": limit["text"]}
                    if mode == "single":
                        result, _ = run(new(fail_issue_create_after_url=after))
                    else:
                        result, _ = run_many(many_state(fail_issue_create_after_url=after), [BUG, CHILD, CHILD])
                    self.assertEqual(75, result.code, result.err)
                    self.assertEqual(1, len([c for c in result.calls if c[:2] == ["issue", "create"]]))
                    self.assertEqual(["issue", "create"], result.calls[-1][:2])  # no gh call after the create
                    self.assertIn(CREATED_LINE + "\n", result.out)
                    self.assertTrue(result.out.endswith(CREATED_LINE + "\n"), result.out)
                    self.assertEqual(1, len(result.err.splitlines()), result.err)
                    self.assertTrue(result.err.startswith("new-issue: gh issue create failed (exit %d)" % limit["code"]),
                                    result.err)
                    self.assertIn("#901 (%s) was created and left open" % URL, result.err)

    def test_other_failures_stay_exit_3(self):
        result, _ = run(new(raw_error={"create": "HTTP 502"}, raw_error_code=1))
        self.assertEqual(3, result.code, result.err)


class StatusFieldTests(NewIssueCase):
    """The Status field's name is tracker.statusField in project.json, never a literal in a query (#2362)."""

    def test_every_query_names_the_configured_field(self):
        with open(os.path.join(fake.repo_root, ".process", "project.json"), encoding="utf-8") as f:
            project = json.load(f)
        project["tracker"]["statusField"] = "Stage"
        fields = [{"id": "PVTF_title", "name": "Title", "type": "ProjectV2Field"}, dict(fake.status_field(), name="Stage")]
        result, _ = run_copied(under_requirement(fields=fields), [TITLE, "{body}", "Todo"] + TASK, project)
        self.assertEqual((0, ""), (result.code, result.err))
        named = [c for c in result.calls if c[:2] == ["api", "graphql"] and any(a.startswith("statusField=")
                                                                                for a in c)]
        self.assertGreaterEqual(len(named), 4)  # the project lookup, the parent, the item reads and the read-back
        for call in named:
            self.assertIn("statusField=Stage", call)
            self.assertNotIn('"Status"', call[3])
        self.assertIn("#901 Status: Todo\n", result.out)

    def test_no_query_of_new_issue_writes_the_field_name_and_the_queries_are_built_from_the_selections(self):
        new_issue = loaded()
        self.assertNotIn('"Status"', new_issue.ISSUE_QUERY)
        self.assertIn("$statusField", new_issue.ISSUE_QUERY)
        self.assertIn(new_issue.ISSUE_SELECTION, new_issue.ISSUE_QUERY)
        self.assertIn(new_issue.ITERATION_SELECTION, new_issue.ITERATION_QUERY)
        self.assertNotIn('"Iteration"', new_issue.ITERATION_SELECTION)

    def test_read_back_sends_the_status_field_of_set_status(self):
        new_issue = loaded()
        sent = []
        answer = {"data": {"repository": {"issue": {"issueType": None, "labels": {"nodes": []}, "milestone": None,
                                                    "body": None, "parent": None, "blockedBy": {"nodes": []},
                                                    "projectItems": {"nodes": []}}}}}
        with unittest.mock.patch.object(new_issue.set_status, "gh", side_effect=lambda *a, **k: sent.append(a) or answer):
            with unittest.mock.patch.object(new_issue.set_status, "STATUS_FIELD", "Stage"):
                new_issue.read_back(901)
        self.assertIn("statusField=Stage", sent[0])
        self.assertEqual("iterationField=" + new_issue.set_status.ITERATION_FIELD, sent[0][-1])


class IterationFieldTests(NewIssueCase):
    """The Iteration field's name is tracker.iterationField in project.json, never a literal in a query (criterion 4)."""

    def test_every_query_names_the_configured_field(self):
        with open(os.path.join(fake.repo_root, ".process", "project.json"), encoding="utf-8") as f:
            project = json.load(f)
        project["tracker"]["iterationField"] = "Sprint"
        result, _ = run_copied(under_requirement(), [TITLE, "{body}", "Todo"] + TASK, project)
        self.assertEqual((0, ""), (result.code, result.err))
        named = [c for c in result.calls if c[:2] == ["api", "graphql"] and any(a.startswith("iterationField=")
                                                                                for a in c)]
        self.assertEqual(3, len(named))  # the parent's read-back, the Iteration field and the final read-back
        for call in named:
            self.assertIn("iterationField=Sprint", call)
            self.assertNotIn('"Iteration"', call[3])
        self.assertIn("#901 Iteration: MVP1\n", result.out)

    def test_no_query_of_new_issue_writes_the_field_name(self):
        new_issue = loaded()
        for name in ("ISSUE_QUERY", "ITERATION_QUERY", "TASK_COUNT_QUERY"):
            with self.subTest(query=name):
                self.assertNotIn('"Iteration"', getattr(new_issue, name))
                self.assertIn("$iterationField", getattr(new_issue, name))


def window(title, start, days=14):
    """An iteration of the project's Iteration field as the GraphQL query returns it."""
    return {"id": "id_" + title, "title": title, "startDate": start, "duration": days}


def loaded():
    sys.path.insert(0, os.path.dirname(os.path.abspath(script)))
    import new_issue
    return new_issue


class CurrentIterationTests(unittest.TestCase):
    """current_iteration and iterations (criterion 1): the current iteration is the one whose dates contain today."""

    # MVP1 runs 17 days from 2026-11-09 (to 11-25), MVP2 and MVP3 14 days each, with a gap before MVP4.
    FIELD = [window("MVP1", "2026-11-09", 17), window("MVP2", "2026-11-26"), window("MVP3", "2026-12-10"),
             window("MVP4", "2027-01-01")]

    def test_the_current_iteration_is_the_one_whose_dates_contain_today(self):
        new_issue = loaded()
        rows = [("2026-11-09", 0, "the start day is inside"), ("2026-11-19", 0, "the middle"),
                ("2026-11-25", 0, "the last day is inside"), ("2026-11-26", 1, "the end day belongs to the next"),
                ("2026-12-09", 1, "the last day of MVP2"), ("2026-12-10", 2, "the start of MVP3"),
                ("2027-01-14", 3, "the last day of MVP4")]
        for day, index, why in rows:
            with self.subTest(day=day, why=why):
                self.assertEqual(index, new_issue.current_iteration(self.FIELD, datetime.date.fromisoformat(day)))

    def test_a_date_in_no_iteration_is_refused_naming_the_date(self):
        new_issue = loaded()
        for day, why in [("2026-11-08", "before the first"), ("2027-01-15", "after the last"),
                         ("2026-12-24", "in the gap between two")]:
            with self.subTest(day=day, why=why):
                with self.assertRaises(new_issue.Refusal) as caught:
                    new_issue.current_iteration(self.FIELD, datetime.date.fromisoformat(day))
                self.assertEqual("%s is in no iteration of the project's Iteration field" % day, str(caught.exception))
        with self.subTest(why="a project with no iterations"):
            with self.assertRaises(new_issue.Refusal) as caught:
                new_issue.current_iteration([], datetime.date(2026, 11, 19))
            self.assertEqual("2026-11-19 is in no iteration of the project's Iteration field", str(caught.exception))

    def test_iterations_are_every_iteration_completed_ones_included_ordered_by_start_date(self):
        field = {"configuration": {"iterations": [window("MVP2", "2026-11-26"), window("MVP1", "2026-11-09")],
                                   "completedIterations": [window("Done0", "2026-10-26")]}}
        self.assertEqual(["Done0", "MVP1", "MVP2"], [i["title"] for i in loaded().iterations(field)])

    def test_today_is_the_machines_local_calendar_date(self):
        self.assertEqual(datetime.date.today(), loaded().today())


# Six iterations of 14 days from 2026-11-09 (MVP1 to MVP6, the last defined), and a day in the first.
ORDERED = [window("MVP%d" % n, (datetime.date(2026, 11, 9) + datetime.timedelta(days=14 * (n - 1))).isoformat())
           for n in range(1, 7)]
TODAY = datetime.date(2026, 11, 21)


def place(kind, labels=("tooling",), parent=None, ordered=ORDERED, day=TODAY, counts=None, cap=150, tasks=1):
    """new_issue.iteration_for for the kind, the issue's own labels and the parent as (number, kind, iteration) or None:
    the pair (iteration title or None, the rule that gave it). `counts` is the Tasks each iteration holds (a dict; a
    title it lacks holds none) or the function that reads them; `cap` is the per-iteration Task cap and `tasks` the
    Tasks the Requirement or Bug holds. It reads nothing else: gh fails the test."""
    new_issue = loaded()
    read = counts if callable(counts) else (lambda: dict(counts or {}))
    with unittest.mock.patch.object(new_issue.set_status, "gh", side_effect=AssertionError("a gh call")):
        return new_issue.iteration_for(kind, list(labels), None if parent is None else new_issue.Parent(*parent),
                                       ordered, day, read, cap, tasks)


def fit(start, shown, outcome=NO_ROOM, feature=500, tasks=1):
    """The rule of a Requirement of Feature #feature whose iteration is `start`, listing each iteration considered (a
    string such as "MVP3 150/150 full, MVP4 12/150") and the outcome (the iteration title it got, or the backlog)."""
    return rule("Requirement of Feature #%d: the Feature's iteration %s" % (feature, start), shown, outcome, tasks)


class IterationForTests(unittest.TestCase):
    """iteration_for, the one function that places an issue (criteria 2 to 9): a pure function of the kind, the issue's
    own labels, its parent and the project's iterations, returning the iteration (or None, the backlog) and the rule."""

    def test_a_bug_goes_to_current_plus_two(self):
        self.assertEqual("MVP3", place("Bug")[0])
        for day, title in [("2026-11-09", "MVP3"), ("2026-11-23", "MVP4"), ("2026-12-21", "MVP6")]:
            with self.subTest(day=day):
                self.assertEqual(title, place("Bug", day=datetime.date.fromisoformat(day))[0])

    def test_each_placement_rule_names_its_target_each_iteration_considered_and_the_task_count(self):
        # Criterion 10 (#2336): <what>: <target> (<each iteration considered with its count and cap>; <n> Task[s]): <title>.
        parent = (500, "Bug", None)
        rows = [("Bug", ("bug",), None, "Bug: current (MVP1) + 2", "MVP3"),
                ("Requirement", ("tooling",), parent, "general application Requirement: current (MVP1) + 2", "MVP3"),
                ("Requirement", ("debt",), parent, "Requirement labeled debt: current (MVP1) + 3", "MVP4"),
                ("Requirement", ("stream:security",), parent, "Requirement labeled stream:security: current (MVP1) + 1",
                 "MVP2")]
        for kind, labels, parent_row, prefix, title in rows:
            with self.subTest(kind=kind, labels=labels):
                self.assertEqual(rule(prefix, "%s 0/150" % title, title), place(kind, labels, parent_row)[1])
        with self.subTest(row="a fit after a skip, several Tasks"):
            self.assertEqual(rule("Bug: current (MVP1) + 2", "MVP3 146/150 full, MVP4 140/150", "MVP4", 5),
                             place("Bug", counts={"MVP3": 146, "MVP4": 140}, tasks=5)[1])
        with self.subTest(row="the backlog"):
            full = {"MVP3": 150, "MVP4": 150, "MVP5": 150, "MVP6": 150}
            self.assertEqual(rule("Bug: current (MVP1) + 2", "MVP3 150/150 full, MVP4 150/150 full, MVP5 150/150 full, "
                                  "MVP6 150/150 full", NO_ROOM), place("Bug", counts=full)[1])

    def test_a_bug_ignores_its_labels(self):
        for labels in (("debt", "bug"), ("stream:security", "bug"), ("debt", "stream:security", "bug")):
            with self.subTest(labels=labels):
                self.assertEqual("MVP3", place("Bug", labels)[0])

    def test_a_date_in_no_iteration_refuses_a_bug(self):
        with self.assertRaises(loaded().Refusal):
            place("Bug", day=datetime.date(2027, 6, 1))

    def test_a_task_or_question_takes_its_parents_iteration_after_the_current_one_whatever_the_parents_kind(self):
        # AC3: a Question inherits its parent's iteration as a Task does, when it isn't the current one (#2337).
        for kind in ("Task", "Question"):
            for parent_kind in ("Requirement", "Bug", "Feature", "Task", "Question"):
                for title in ("MVP2", "MVP4"):
                    with self.subTest(kind=kind, parent=parent_kind, iteration=title):
                        self.assertEqual(title, place(kind, parent=(500, parent_kind, title))[0])

    def test_a_task_of_a_requirement_in_the_current_iteration_is_placed_in_it(self):
        # #2337 criterion 2: the one exception, a Task of a requirement under work, with the existing rule text.
        self.assertEqual(("MVP1", "Task of #500: the parent's iteration MVP1; never refused for capacity"),
                         place("Task", parent=(500, "Requirement", "MVP1")))

    def test_anything_but_a_task_of_a_requirement_under_a_parent_in_the_current_iteration_is_refused(self):
        # #2337 criteria 1 and 3: a Question under any parent, and a Task under anything but a Requirement.
        rows = [("Question", parent_kind) for parent_kind in ("Requirement", "Bug", "Feature", "Task", "Question")]
        rows += [("Task", parent_kind) for parent_kind in ("Bug", "Feature", "Task", "Question", None)]
        for kind, parent_kind in rows:
            with self.subTest(kind=kind, parent=parent_kind):
                with self.assertRaises(loaded().Refusal) as caught:
                    place(kind, parent=(500, parent_kind, "MVP1"))
                self.assertEqual(CURRENT_ONLY % (kind, 500, "MVP1"), str(caught.exception))

    def test_the_refusal_follows_the_current_iteration_across_the_day_it_rolls_over(self):
        # #2337 criterion 6: MVP1's last day is 2026-11-22 and MVP2's first 2026-11-23.
        rows = [("2026-11-22", "MVP1", None), ("2026-11-22", "MVP2", "MVP2"), ("2026-11-23", "MVP2", None),
                ("2026-11-23", "MVP1", "MVP1")]
        for day, title, placed in rows:
            for kind, parent_kind in (("Question", "Requirement"), ("Task", "Bug")):
                with self.subTest(day=day, kind=kind, iteration=title):
                    when = datetime.date.fromisoformat(day)
                    self.assertEqual(title, place("Task", parent=(500, "Requirement", title), day=when)[0])
                    if placed is not None:
                        self.assertEqual(placed, place(kind, parent=(500, parent_kind, title), day=when)[0])
                        continue
                    with self.assertRaises(loaded().Refusal) as caught:
                        place(kind, parent=(500, parent_kind, title), day=when)
                    self.assertEqual(CURRENT_ONLY % (kind, 500, title), str(caught.exception))

    def test_a_bug_requirement_or_feature_is_never_placed_in_the_current_iteration(self):
        # #2337 criterion 3, on MVP1's last day and MVP2's first: each kind and label set, a Feature parent in the
        # current, an earlier and a later iteration (MVP0 is a completed one before MVP1).
        ordered = [window("MVP0", "2026-10-26")] + ORDERED
        for day in ("2026-11-21", "2026-11-22", "2026-11-23"):
            when = datetime.date.fromisoformat(day)
            current = loaded().current_iteration(ordered, when)
            features = {"current": ordered[current]["title"], "earlier": ordered[current - 1]["title"],
                        "later": ordered[current + 2]["title"]}
            rows = [("Bug", ("bug",), None), ("Bug", ("debt", "bug"), None), ("Feature", ("enhancement",), None),
                    ("Requirement", ("tooling",), (500, "Bug", None)),
                    ("Requirement", ("debt",), (500, "Bug", None)),
                    ("Requirement", ("stream:security",), (500, "Bug", None))]
            rows += [("Requirement", ("tooling",), (500, "Feature", title)) for title in features.values()]
            for kind, labels, parent in rows:
                with self.subTest(day=day, kind=kind, labels=labels, parent=parent):
                    self.assertNotEqual(ordered[current]["title"],
                                        place(kind, labels, parent, ordered=ordered, day=when)[0])

    def test_a_task_or_question_rule_says_it_is_never_refused_for_capacity(self):
        # Criterion 6 (#2336): the rule names the parent's iteration and that capacity never refuses the issue.
        for kind in ("Task", "Question"):
            with self.subTest(kind=kind):
                self.assertEqual("%s of #500: the parent's iteration MVP4; never refused for capacity" % kind,
                                 place(kind, parent=(500, "Requirement", "MVP4"), cap=None, tasks=None)[1])

    def test_a_task_or_question_whose_parent_has_no_iteration_goes_to_the_backlog(self):
        for kind in ("Task", "Question"):
            with self.subTest(kind=kind):
                self.assertEqual((None, "%s of #500, which has no iteration: backlog" % kind),
                                 place(kind, parent=(500, "Requirement", None)))

    def test_a_task_or_question_needs_no_current_iteration(self):
        # The inherited iteration is not computed from today, so a day in no iteration refuses neither.
        for kind in ("Task", "Question"):
            with self.subTest(kind=kind):
                self.assertEqual("MVP2", place(kind, parent=(500, "Requirement", "MVP2"),
                                               day=datetime.date(2027, 6, 1))[0])

    def test_a_tasks_own_labels_never_change_where_it_goes(self):
        # A requirement cannot span iterations: its Tasks go to its one iteration, security or debt label or not.
        for labels in (("tooling",), ("stream:security",), ("debt",), ("stream:security", "debt")):
            with self.subTest(labels=labels):
                self.assertEqual("MVP4", place("Task", labels, parent=(500, "Requirement", "MVP4"))[0])

    def test_a_general_application_requirement_goes_to_current_plus_two(self):
        # AC4: "general application" is a Requirement whose parent is not a Feature; the parent's own iteration (even
        # the current one) never moves it.
        for parent_kind in (None, "Requirement", "Bug", "Task"):
            for parent_iteration in (None, "MVP1", "MVP5"):
                with self.subTest(parent=parent_kind, iteration=parent_iteration):
                    self.assertEqual("MVP3", place("Requirement", parent=(500, parent_kind, parent_iteration))[0])
        with self.subTest(day="a later day"):
            self.assertEqual("MVP5", place("Requirement", parent=(500, "Bug", None), day=datetime.date(2026, 12, 10))[0])

    def test_a_requirement_with_the_debt_label_goes_to_current_plus_three(self):
        # AC5: its own label decides, whatever its parent (a Feature included) or the parent's iteration.
        for parent_kind in (None, "Requirement", "Feature"):
            for parent_iteration in (None, "MVP1", "MVP5"):
                for labels in (("debt",), ("tooling", "debt"), ("debt", "enhancement", "stream:tools")):
                    with self.subTest(parent=parent_kind, iteration=parent_iteration, labels=labels):
                        self.assertEqual("MVP4", place("Requirement", labels,
                                                       parent=(500, parent_kind, parent_iteration))[0])
        with self.subTest(day="a later day"):
            self.assertEqual("MVP6", place("Requirement", ("debt",), parent=(500, "Bug", None),
                                           day=datetime.date(2026, 12, 10))[0])

    def test_a_requirement_with_the_security_label_goes_to_the_next_iteration(self):
        # AC7: current + 1, whatever its parent's iteration (precedence over debt and a Feature parent is AC8's).
        for parent_kind in (None, "Requirement", "Bug"):
            for parent_iteration in (None, "MVP1", "MVP5"):
                for labels in (("stream:security",), ("tooling", "stream:security")):
                    with self.subTest(parent=parent_kind, iteration=parent_iteration, labels=labels):
                        self.assertEqual("MVP2", place("Requirement", labels,
                                                       parent=(500, parent_kind, parent_iteration))[0])
        with self.subTest(day="a later day"):
            self.assertEqual("MVP4", place("Requirement", ("stream:security",), parent=(500, "Bug", None),
                                           day=datetime.date(2026, 12, 10))[0])

    def test_an_offset_equal_to_the_last_iteration_is_placed_and_one_past_it_goes_to_the_backlog(self):
        # AC9: MVP6 is the last defined iteration. Each row is (kind, labels, the current iteration's day, expected).
        day = {"MVP3": datetime.date(2026, 12, 10), "MVP4": datetime.date(2026, 12, 21),
               "MVP5": datetime.date(2027, 1, 4), "MVP6": datetime.date(2027, 1, 18)}
        parent = (500, "Bug", None)
        placed = lambda what, current, n: ("MVP6", rule("%s: current (%s) + %d" % (what, current, n), "MVP6 0/150",
                                                        "MVP6"))
        past = lambda current, n: (None, "current (%s) + %d is past the last defined iteration (MVP6): backlog"
                                         % (current, n))
        rows = [("Bug", ("bug",), "MVP4", placed("Bug", "MVP4", 2)), ("Bug", ("bug",), "MVP5", past("MVP5", 2)),
                ("Bug", ("bug",), "MVP6", past("MVP6", 2)),
                ("Requirement", ("tooling",), "MVP4", placed("general application Requirement", "MVP4", 2)),
                ("Requirement", ("tooling",), "MVP5", past("MVP5", 2)),
                ("Requirement", ("debt",), "MVP3", placed("Requirement labeled debt", "MVP3", 3)),
                ("Requirement", ("debt",), "MVP4", past("MVP4", 3)),
                ("Requirement", ("stream:security",), "MVP5",
                 placed("Requirement labeled stream:security", "MVP5", 1)),
                ("Requirement", ("stream:security",), "MVP6", past("MVP6", 1))]
        for kind, labels, current, expected in rows:
            with self.subTest(kind=kind, labels=labels, current=current):
                self.assertEqual(expected, place(kind, labels, parent=parent, day=day[current]))

    def test_the_last_defined_iteration_is_the_end_of_the_list_it_is_given(self):
        shorter = ORDERED[:4]  # MVP1 to MVP4; MVP2 is current, so + 2 is MVP4 (placed) and + 3 is past it
        day = datetime.date(2026, 11, 23)
        self.assertEqual(("MVP4", rule("Bug: current (MVP2) + 2", "MVP4 0/150", "MVP4")),
                         place("Bug", ordered=shorter, day=day))
        self.assertEqual((None, "current (MVP2) + 3 is past the last defined iteration (MVP4): backlog"),
                         place("Requirement", ("debt",), parent=(500, "Bug", None), ordered=shorter, day=day))

    def test_stream_security_takes_precedence_over_debt(self):
        # AC8: mixed labels, in either order and with others, go to current + 1.
        for labels in (("stream:security", "debt"), ("debt", "stream:security"), ("debt", "tooling", "stream:security")):
            for parent in (None, (500, "Requirement", "MVP1"), (500, "Feature", "MVP5"), (500, "Feature", None)):
                with self.subTest(labels=labels, parent=parent):
                    self.assertEqual(("MVP2", rule("Requirement labeled stream:security: current (MVP1) + 1",
                                                   "MVP2 0/150", "MVP2")),
                                     place("Requirement", labels, parent=parent or (500, None, None)))

    def test_a_requirements_own_labels_govern_before_its_features_iteration(self):
        # AC8: placement follows the issue's own labels, never forced to match its parent's.
        for title in (None, "MVP1", "MVP5"):
            with self.subTest(feature=title):
                self.assertEqual("MVP2", place("Requirement", ("stream:security",), parent=(500, "Feature", title))[0])
                self.assertEqual("MVP4", place("Requirement", ("debt",), parent=(500, "Feature", title))[0])

    def test_a_feature_goes_to_the_backlog_whatever_its_labels(self):
        # AC6: only the product owner assigns a Feature an iteration.
        for labels in (("enhancement",), ("debt",), ("stream:security",), ("debt", "stream:security")):
            with self.subTest(labels=labels):
                self.assertEqual((None, "Feature: backlog; only the product owner assigns a Feature an iteration"),
                                 place("Feature", labels))
        with self.subTest(day="a day in no iteration refuses nothing"):
            self.assertEqual(None, place("Feature", day=datetime.date(2027, 6, 1))[0])

    def test_a_requirement_of_a_feature_follows_the_features_iteration_when_it_is_after_the_current_one(self):
        later = datetime.date(2026, 12, 10)  # MVP3 holds this day
        for title in ("MVP4", "MVP6"):
            with self.subTest(feature=title):
                self.assertEqual((title, fit(title, "%s 0/150" % title, title)),
                                 place("Requirement", parent=(500, "Feature", title), day=later))
        with self.subTest(feature="the next iteration"):
            self.assertEqual("MVP2", place("Requirement", parent=(500, "Feature", "MVP2"))[0])

    def test_a_requirement_of_a_feature_with_no_iteration_goes_to_the_backlog(self):
        self.assertEqual((None, "Requirement of Feature #500, which has no iteration: backlog"),
                         place("Requirement", parent=(500, "Feature", None)))
        with self.subTest(day="needs no current iteration"):
            self.assertEqual(None, place("Requirement", parent=(500, "Feature", None), day=datetime.date(2027, 6, 1))[0])

    def test_a_requirement_of_a_feature_in_the_current_or_an_earlier_iteration_goes_to_current_plus_one(self):
        # #2336 (revising #2335's backlog default): nothing but a Task is ever added to the current iteration, and every
        # Requirement of a scheduled Feature gets a target.
        day = datetime.date(2026, 12, 10)  # MVP3 is current
        for title in ("MVP3", "MVP2", "MVP1"):
            with self.subTest(feature=title):
                self.assertEqual("MVP4", place("Requirement", parent=(500, "Feature", title), day=day)[0])

    def test_that_target_is_named_in_the_rule_with_the_iterations_considered(self):
        day = datetime.date(2026, 12, 10)  # MVP3 is current
        self.assertEqual(rule("Requirement of Feature #500: the Feature's iteration MVP2 is not after the current one: "
                              "current (MVP3) + 1", "MVP4 150/150 full, MVP5 0/150", "MVP5"),
                         place("Requirement", parent=(500, "Feature", "MVP2"), day=day, counts={"MVP4": 150})[1])

    def test_a_requirement_of_a_feature_in_the_last_iteration_has_no_current_plus_one(self):
        # The current iteration is the last defined one: current + 1 is past it, so the backlog, and no count is read.
        boom = unittest.mock.Mock(side_effect=AssertionError("the counts were read"))
        self.assertEqual((None, "current (MVP6) + 1 is past the last defined iteration (MVP6): backlog"),
                         place("Requirement", parent=(500, "Feature", "MVP6"), day=datetime.date(2027, 1, 18),
                               counts=boom))

    def test_a_requirement_of_a_feature_in_an_iteration_the_project_does_not_have_is_a_failure(self):
        new_issue = loaded()
        with self.assertRaises(new_issue.set_status.Failure) as caught:
            place("Requirement", parent=(500, "Feature", "Gone"))
        self.assertEqual("the Iteration field has no iteration 'Gone' (the parent's)", str(caught.exception))

    def test_a_date_in_no_iteration_refuses_a_requirement_of_a_feature_with_an_iteration(self):
        with self.assertRaises(loaded().Refusal):
            place("Requirement", parent=(500, "Feature", "MVP4"), day=datetime.date(2027, 6, 1))

    def test_a_date_in_no_iteration_refuses_a_requirement(self):
        with self.assertRaises(loaded().Refusal):
            place("Requirement", parent=(500, "Bug", None), day=datetime.date(2027, 6, 1))

    def test_the_other_kinds_keep_their_placement(self):
        rows = [("Task", (500, "Requirement", "MVP1"), "MVP1"), ("Question", (500, "Requirement", "MVP2"), "MVP2"),
                ("Task", (500, "Requirement", None), None), ("Question", (500, "Bug", None), None),
                ("Feature", None, None)]
        for kind, parent, expected in rows:
            with self.subTest(kind=kind, parent=parent):
                self.assertEqual(expected, place(kind, parent=parent)[0])


class CapacityTests(unittest.TestCase):
    """The capacity rule (criterion 6) in iteration_for: a Requirement of a Feature whose iteration is after the current
    one (MVP1 holds today) goes to the first iteration at or after the Feature's with room for one Task (fewer than 150
    Tasks), never the current one, or to the backlog when none has room; the rule lists each iteration considered with
    its count and the cap. Nothing else is checked, and no count is read for anything else."""

    FEATURE = (500, "Feature", "MVP4")

    def requirement(self, counts, feature=FEATURE):
        return place("Requirement", parent=feature, counts=counts)

    def test_the_target_with_149_tasks_has_room_for_one_more(self):
        self.assertEqual(("MVP4", fit("MVP4", "MVP4 149/150", "MVP4")), self.requirement({"MVP4": 149}))

    def test_the_target_with_150_tasks_is_full_and_the_next_iteration_is_used(self):
        self.assertEqual(("MVP5", fit("MVP4", "MVP4 150/150 full, MVP5 0/150", "MVP5")),
                         self.requirement({"MVP4": 150}))

    def test_the_target_with_151_tasks_is_full_and_the_next_iteration_is_used(self):
        # Over the cap (the product owner may add Tasks by hand): full, not an error.
        self.assertEqual(("MVP5", fit("MVP4", "MVP4 151/150 full, MVP5 0/150", "MVP5")),
                         self.requirement({"MVP4": 151}))

    def test_the_target_full_and_the_next_with_room_prints_each_count_and_the_cap(self):
        self.assertEqual(("MVP4", "Requirement of Feature #500: the Feature's iteration MVP3 (MVP3 150/150 full, "
                                  "MVP4 12/150; 1 Task): MVP4"),
                         self.requirement({"MVP3": 150, "MVP4": 12}, (500, "Feature", "MVP3")))

    def test_full_iterations_are_skipped_to_the_first_with_room(self):
        self.assertEqual(("MVP6", fit("MVP4", "MVP4 150/150 full, MVP5 160/150 full, MVP6 3/150", "MVP6")),
                         self.requirement({"MVP4": 150, "MVP5": 160, "MVP6": 3}))

    def test_a_later_iteration_with_room_is_not_listed_once_one_is_found(self):
        self.assertEqual(("MVP5", fit("MVP4", "MVP4 150/150 full, MVP5 7/150", "MVP5")),
                         self.requirement({"MVP4": 150, "MVP5": 7, "MVP6": 0}))

    def test_every_remaining_iteration_full_goes_to_the_backlog_and_the_rule_says_so(self):
        self.assertEqual((None, fit("MVP4", "MVP4 150/150 full, MVP5 150/150 full, MVP6 150/150 full")),
                         self.requirement({"MVP4": 150, "MVP5": 150, "MVP6": 150}))

    def test_the_last_iteration_full_goes_to_the_backlog(self):
        self.assertEqual((None, fit("MVP6", "MVP6 150/150 full")),
                         self.requirement({"MVP6": 150}, (500, "Feature", "MVP6")))

    def test_an_iteration_before_the_features_is_never_chosen(self):
        # The current one (MVP1) and MVP2, MVP3 have room, but the search starts at the Feature's iteration.
        counts = {"MVP4": 150, "MVP5": 150, "MVP6": 150}
        self.assertEqual((None, fit("MVP4", "MVP4 150/150 full, MVP5 150/150 full, MVP6 150/150 full")),
                         self.requirement(counts))
        self.assertEqual(("MVP5", fit("MVP4", "MVP4 150/150 full, MVP5 0/150", "MVP5")),
                         self.requirement({"MVP1": 0, "MVP2": 0, "MVP3": 0, "MVP4": 150}))

    def test_the_current_iteration_is_never_chosen(self):
        # The Feature is in the iteration after the current one and everything after is full: backlog, never MVP1.
        counts = {"MVP2": 150, "MVP3": 150, "MVP4": 150, "MVP5": 150, "MVP6": 150}
        self.assertEqual((None, fit("MVP2", "MVP2 150/150 full, MVP3 150/150 full, MVP4 150/150 full, MVP5 150/150 "
                                            "full, MVP6 150/150 full")),
                         self.requirement(counts, (500, "Feature", "MVP2")))

    # Each kind of Requirement or Bug, with its target and the iteration after it (MVP1 holds today): (name, kind, labels,
    # parent, the target's title, the next title).
    KINDS = [("a Bug", "Bug", ("bug",), None, "MVP3", "MVP4"),
             ("a general Requirement", "Requirement", ("tooling",), (500, "Bug", None), "MVP3", "MVP4"),
             ("a debt Requirement", "Requirement", ("debt",), (500, "Bug", None), "MVP4", "MVP5"),
             ("a stream:security Requirement", "Requirement", ("stream:security",), (500, "Bug", None), "MVP2", "MVP3"),
             ("a Requirement of a Feature after the current iteration", "Requirement", ("tooling",),
              (500, "Feature", "MVP4"), "MVP4", "MVP5"),
             ("a Requirement of a Feature in the current iteration", "Requirement", ("tooling",),
              (500, "Feature", "MVP1"), "MVP2", "MVP3")]

    def test_the_boundary_for_a_bug_and_a_general_requirement_is_149_150_and_151(self):
        # Criterion 3: 149 Tasks leave room for one more; 150 and 151 do not, and the next iteration is used.
        for name, kind, labels, parent, target, after in self.KINDS[:2]:
            for count, chosen in ((149, target), (150, after), (151, after)):
                with self.subTest(kind=name, tasks=count):
                    self.assertEqual(chosen, place(kind, labels, parent, counts={target: count})[0])

    def test_every_kind_goes_to_the_first_later_iteration_with_room_when_its_target_is_full(self):
        # Criterion 5: the same capacity rule for Bugs, general, debt, security and Feature Requirements.
        for name, kind, labels, parent, target, after in self.KINDS:
            with self.subTest(kind=name, row="full"):
                self.assertEqual(after, place(kind, labels, parent, counts={target: 150})[0])
            with self.subTest(kind=name, row="room"):
                self.assertEqual(target, place(kind, labels, parent, counts={target: 149})[0])

    def test_a_requirement_whose_tasks_do_not_fit_goes_to_the_first_iteration_at_or_after_its_target_with_room(self):
        # Criterion 4: 5 Tasks need 145 or fewer in the iteration; never an iteration before the target.
        counts = {"MVP2": 0, "MVP3": 146, "MVP4": 140}
        self.assertEqual("MVP4", place("Bug", counts=counts, tasks=5)[0])
        self.assertEqual("MVP3", place("Bug", counts={"MVP3": 145}, tasks=5)[0])
        self.assertEqual("MVP5", place("Bug", counts={"MVP3": 146, "MVP4": 146}, tasks=5)[0])

    def test_the_cap_is_the_one_given_not_a_constant(self):
        # Criterion 2: the same counts place differently under a cap of 3 and 7.
        counts = {"MVP3": 3, "MVP4": 5}
        self.assertEqual(("MVP4", rule("Bug: current (MVP1) + 2", "MVP3 3/3 full, MVP4 0/3", "MVP4")),
                         place("Bug", counts={"MVP3": 3}, cap=3))
        self.assertEqual("MVP3", place("Bug", counts=counts, cap=7)[0])
        self.assertEqual(("MVP5", rule("Bug: current (MVP1) + 2", "MVP3 3/3 full, MVP4 5/3 full, MVP5 0/3", "MVP5")),
                         place("Bug", counts=counts, cap=3))

    def test_the_counts_are_read_once_for_each_kind_that_considers_an_iteration(self):
        for name, kind, labels, parent, target, after in self.KINDS:
            with self.subTest(kind=name):
                read = unittest.mock.Mock(return_value={})
                place(kind, labels, parent, counts=read)
                self.assertEqual(1, read.call_count)

    def test_no_counts_are_read_when_no_iteration_is_considered(self):
        boom = unittest.mock.Mock(side_effect=AssertionError("the counts were read"))
        rows = [("Feature", None), ("Requirement", (500, "Feature", None)),
                ("Task", (500, "Requirement", "MVP4")), ("Question", (500, "Requirement", "MVP4")),
                ("Task", (500, "Requirement", None))]
        for kind, parent in rows:
            with self.subTest(kind=kind, parent=parent):
                place(kind, parent=parent, counts=boom)
        with self.subTest(row="a target past the last iteration"):
            place("Bug", counts=boom, day=datetime.date(2027, 1, 4))

    def test_a_task_or_question_is_never_refused_for_capacity(self):
        # Criterion 6: a Task of a requirement already in an iteration goes there, full (or the current one) or not, with
        # the counts full, the cap small and no Task count; a Question never goes to the current one (#2337).
        full = {"MVP1": 200, "MVP4": 150, "MVP5": 151}
        for kind, titles in (("Task", ("MVP1", "MVP4", "MVP5")), ("Question", ("MVP4", "MVP5"))):
            for title in titles:
                with self.subTest(kind=kind, iteration=title):
                    self.assertEqual(title, place(kind, parent=(500, "Requirement", title), counts=full, cap=3,
                                                  tasks=None)[0])

    def test_a_requirements_tasks_inherit_its_iteration(self):
        # Criterion 4: the Requirement's one iteration is the iteration of every Task filed under it.
        requirement = place("Bug", counts={"MVP3": 146}, tasks=5)[0]
        self.assertEqual("MVP4", requirement)
        for kind in ("Task", "Question"):
            self.assertEqual("MVP4", place(kind, parent=(901, "Requirement", requirement), cap=3)[0])


def count_page(nodes, after=None):
    """One page of the Task-count query's answer: the nodes, and the cursor of the next page (none: the last)."""
    return {"data": {"organization": {"projectV2": {"items": {
        "pageInfo": {"hasNextPage": after is not None, "endCursor": after}, "nodes": nodes}}}}}


def count_node(iteration, kind="Task", state="OPEN"):
    """A project item as the Task-count query shapes it: an issue of the type (None: no type) in the iteration (None:
    none), or with kind "draft" a draft issue."""
    content = {} if kind == "draft" else {"issueType": None if kind is None else {"name": kind}, "state": state}
    return {"iteration": None if iteration is None else {"title": iteration}, "content": content}


class TaskCountTests(unittest.TestCase):
    """task_counts(): one paged GraphQL read of project 2's items (never gh project item-list) that counts, for each
    iteration title, the items that are issues of type Task, open and closed."""

    def counts(self, *pages):
        new_issue = loaded()
        with unittest.mock.patch.object(new_issue.set_status, "gh", side_effect=list(pages)) as gh:
            return new_issue.task_counts(), gh.call_args_list

    def test_counts_the_tasks_of_each_iteration_open_and_closed(self):
        found, _ = self.counts(count_page([count_node("MVP4"), count_node("MVP4", state="CLOSED"),
                                           count_node("MVP5"), count_node("MVP4")]))
        self.assertEqual({"MVP4": 3, "MVP5": 1}, found)

    def test_counts_no_other_type_no_draft_and_no_item_without_an_iteration(self):
        found, _ = self.counts(count_page([count_node("MVP4", "Requirement"), count_node("MVP4", "Bug"),
                                           count_node("MVP4", "Feature"), count_node("MVP4", "Question"),
                                           count_node("MVP4", None), count_node("MVP4", "draft"),
                                           count_node(None), count_node("MVP4")]))
        self.assertEqual({"MVP4": 1}, found)

    def test_reads_every_page_through_the_cursor_and_never_gh_project_item_list(self):
        found, calls = self.counts(count_page([count_node("MVP4")], "c1"), count_page([count_node("MVP4")], "c2"),
                                   count_page([count_node("MVP6")]))
        self.assertEqual({"MVP4": 2, "MVP6": 1}, found)
        self.assertEqual(3, len(calls))
        for number, call in enumerate(calls):
            args = call.args
            with self.subTest(page=number):
                self.assertEqual(["api", "graphql"], list(args[:2]))
                self.assertIn("items(first: 100, after: $after)", " ".join(args))
                self.assertEqual(number > 0, any(a.startswith("after=") for a in args))
        self.assertIn("after=c1", calls[1].args)
        self.assertIn("after=c2", calls[2].args)

    def test_a_failed_read_is_a_failure(self):
        new_issue = loaded()
        with unittest.mock.patch.object(new_issue.set_status, "gh",
                                        side_effect=new_issue.set_status.Failure("gh api graphql failed")):
            with self.assertRaises(new_issue.set_status.Failure):
                new_issue.task_counts()


def tasks(title, opened, closed=0, kind="Task", start=2000):
    """`opened` open and `closed` closed issues of the type (None: untyped) in the iteration, as project items numbered
    from `start`."""
    found = []
    for n in range(opened + closed):
        value = dict(fake.item(start + n, "Todo" if n < opened else "Done"), iteration=title)
        if kind is not None:
            value["type"] = kind
        found.append(value)
    return found


class CapacityEndToEndTests(NewIssueCase):
    """The capacity rule through new-issue.sh and the fake gh: the Task-count read, the placement and the printed counts
    (criterion 6). #500 is a Feature in MVP4 unless a test says otherwise; MVP1 holds today."""

    OPTIONS = ["--kind", "Requirement", "--milestone", "MVP", "--label", "enhancement", "--parent", "500"]

    def state(self, feature, items, **flags):
        return fake.scenario([dict(fake.item(500, "Planned"), iteration=feature)] + items,
                             new_issue={"number": 901, "url": URL},
                             rest_issues=known(**{"500": fake.sub(500, kind="Feature")}), **flags)

    def check(self, state, rule, iteration):
        """Run a Requirement of #500: it exits 0, prints the rule and the iteration, reads the counts page by page and
        sets the iteration (none: sets nothing)."""
        result, path = run(state, args=[TITLE, "{body}", "Todo"] + self.OPTIONS)
        self.assertEqual((0, ""), (result.code, result.err))
        row = dict(kind="Requirement", labels=("enhancement",), parent=500, iteration=iteration)
        # The Feature follows its furthest Requirement: with the new one placed, #500 is set to it unless it is there.
        start = next(i for i in state["items"] if i["content"].get("number") == 500).get("iteration")
        step = feature_line(500, iteration, iteration == start) if iteration else ""
        self.assertEqual(plan_line(iteration, rule) + CREATED_LINE + "\n#901 Status: Todo\n" + readback_lines(**row)
                         + step, result.out)
        self.assertEqual(counted(FieldTests.expected_calls(path, "Todo", row), state)
                         + (feature_calls(500, None if iteration == start else iteration) if iteration else []),
                         issue_calls(result.calls))
        self.assertEqual(iteration, next(i for i in result.final["items"]
                                         if i["content"].get("number") == 901).get("iteration"))

    def test_a_target_with_149_150_and_151_tasks(self):
        rows = [(149, "MVP4", "MVP4 149/150"), (150, "MVP5", "MVP4 150/150 full, MVP5 0/150"),
                (151, "MVP5", "MVP4 151/150 full, MVP5 0/150")]
        for count, chosen, shown in rows:
            with self.subTest(tasks=count):
                self.check(self.state("MVP4", tasks("MVP4", count)), fit("MVP4", shown, chosen), chosen)

    def test_the_target_full_and_the_next_with_room(self):
        state = self.state("MVP3", tasks("MVP3", 150) + tasks("MVP4", 12, start=5000))
        self.check(state, fit("MVP3", "MVP3 150/150 full, MVP4 12/150", "MVP4"), "MVP4")

    def test_every_remaining_iteration_full_is_the_backlog(self):
        state = self.state("MVP5", tasks("MVP5", 150) + tasks("MVP6", 150, start=5000))
        self.check(state, fit("MVP5", "MVP5 150/150 full, MVP6 150/150 full"), None)

    def test_closed_tasks_count_toward_the_cap(self):
        # 100 open and 50 closed: only the open ones would leave room.
        self.check(self.state("MVP4", tasks("MVP4", 100, 50)), fit("MVP4", "MVP4 150/150 full, MVP5 0/150", "MVP5"),
                   "MVP5")

    def test_other_types_drafts_and_other_iterations_do_not_count(self):
        draft = {"id": "PVTI_draft_counted", "content": {"title": "Draft", "type": "DraftIssue"}, "status": "Todo",
                 "iteration": "MVP4"}
        others = (tasks("MVP4", 20, kind="Requirement", start=5000) + tasks("MVP4", 5, kind="Bug", start=5100)
                  + tasks("MVP4", 3, kind="Feature", start=5200) + tasks("MVP4", 3, kind=None, start=5300)
                  + tasks("MVP3", 40, start=5400) + tasks("MVP5", 40, start=5500) + [draft])
        self.check(self.state("MVP4", tasks("MVP4", 99, 50) + others), fit("MVP4", "MVP4 149/150", "MVP4"), "MVP4")

    def test_a_task_or_question_in_a_full_iteration_is_placed_and_reads_no_count(self):
        # A Question's parent is never in the current iteration (MVP1): that is refused (#2337).
        for kind, status, options, titles in (("Task", "Todo", TASK, ("MVP1", "MVP4")),
                                              ("Question", "Asked", QUESTION, ("MVP2", "MVP4"))):
            for title in titles:
                with self.subTest(kind=kind, iteration=title):
                    state = fake.scenario([dict(fake.item(500, "Planned"), iteration=title)] + tasks(title, 200),
                                          new_issue={"number": 901, "url": URL},
                                          rest_issues=known(**{"500": fake.sub(500, kind="Requirement")}))
                    result, path = run(state, args=[TITLE, "{body}", status] + options)
                    self.assertEqual((0, ""), (result.code, result.err))
                    rule = "%s of #500: the parent's iteration %s; never refused for capacity" % (kind, title)
                    self.assertTrue(result.out.startswith(plan_line(title, rule) + CREATED_LINE), result.out)
                    self.assertNotIn("TASK_COUNTS", [call[0] for call in issue_calls(result.calls)])
                    self.assertEqual(title, next(i for i in result.final["items"]
                                                 if i["content"].get("number") == 901).get("iteration"))

    def test_a_failed_count_read_is_exit_3_before_the_create(self):
        result, _ = run(self.state("MVP4", [], fail_task_counts=True), args=[TITLE, "{body}", "Todo"] + self.OPTIONS)
        self.assertEqual((3, "", "new-issue: gh api graphql failed (exit 1): fake gh: HTTP 502: Bad Gateway\n"),
                         (result.code, result.out, result.err))
        self.assertNotIn("create", [call[1] for call in result.calls if call[0] == "issue"])


class WithRoomTests(unittest.TestCase):
    """with_room (criteria 3, 4, 8, 10): from the target's position, the first iteration whose count plus the Tasks is
    within the cap; the rule lists each iteration considered and names the Task count; none is the backlog."""

    def room(self, start, counts, tasks=1, cap=150, what="Bug: current (MVP1) + 2"):
        return loaded().with_room(what, start, ORDERED, tasks, cap, lambda: dict(counts))

    def test_count_plus_tasks_equal_to_the_cap_has_room_and_one_more_does_not(self):
        self.assertEqual("MVP3", self.room(2, {"MVP3": 145}, tasks=5)[0])
        self.assertEqual("MVP4", self.room(2, {"MVP3": 146}, tasks=5)[0])

    def test_the_rule_lists_each_iteration_considered_with_its_count_the_cap_and_the_task_count(self):
        self.assertEqual(rule("Bug: current (MVP1) + 2", "MVP3 146/150 full, MVP4 140/150", "MVP4", 5),
                         self.room(2, {"MVP3": 146, "MVP4": 140}, tasks=5)[1])

    def test_no_iteration_with_room_and_a_target_past_the_last_iteration_are_the_backlog(self):
        full = {title: 150 for title in ("MVP5", "MVP6")}
        self.assertEqual((None, rule("Bug: current (MVP1) + 2", "MVP5 150/150 full, MVP6 150/150 full", NO_ROOM)),
                         self.room(4, full))
        boom = unittest.mock.Mock(side_effect=AssertionError("the counts were read"))
        self.assertEqual((None, "Bug: current (MVP1) + 2: no iteration is left to consider: backlog"),
                         loaded().with_room("Bug: current (MVP1) + 2", 6, ORDERED, 1, 150, boom))


class FurthestIterationTests(unittest.TestCase):
    """furthest_iteration (criterion 7): the latest, by position in the project's ordered iterations, of the
    Requirements' iterations."""

    def test_the_furthest_of_several_is_the_latest_whatever_the_order_given(self):
        furthest = loaded().furthest_iteration
        self.assertEqual("MVP5", furthest(["MVP3", "MVP5"], ORDERED))
        self.assertEqual("MVP5", furthest(["MVP5", "MVP3", "MVP4"], ORDERED))
        self.assertEqual("MVP3", furthest(["MVP3"], ORDERED))

    def test_position_decides_not_the_title(self):
        ordered = [window("Z early", "2026-11-09"), window("A late", "2026-11-23")]
        self.assertEqual("A late", loaded().furthest_iteration(["Z early", "A late"], ordered))

    def test_a_requirement_with_no_iteration_is_ignored_and_none_have_none(self):
        furthest = loaded().furthest_iteration
        self.assertEqual("MVP3", furthest([None, "MVP3", None], ORDERED))
        self.assertEqual((None, None), (furthest([None], ORDERED), furthest([], ORDERED)))


def own_item(iteration, project=2, login="DiscipledChurch", item="PVTI_own"):
    """One project item of an issue as the sub-issue query shapes it: its ID and its Iteration (None: none)."""
    return {"id": item, "project": {"number": project, "owner": {"login": login}},
            "iteration": None if iteration is None else {"title": iteration}}


def sub_node(number, kind, iteration, project=2, login="DiscipledChurch", repository=REPOSITORY, labels=()):
    """A sub-issue as the sub-issue query shapes it: its repository, type (None: none), labels and one project item
    (PVTI_<number>) with an Iteration."""
    return {"number": number, "repository": {"nameWithOwner": repository},
            "issueType": None if kind is None else {"name": kind},
            "labels": {"nodes": [{"name": name} for name in labels]},
            "projectItems": {"nodes": [own_item(iteration, project, login, "PVTI_%d" % number)]}}


def sub_page(nodes, after=None, own=()):
    """One page of the sub-issue query's answer: the Feature's own project items `own`, the sub-issue nodes, and the
    cursor of the next page (none: the last)."""
    return {"data": {"repository": {"issue": {"projectItems": {"nodes": list(own)}, "subIssues": {
        "pageInfo": {"hasNextPage": after is not None, "endCursor": after}, "nodes": nodes}}}}}


class FeatureChildrenTests(unittest.TestCase):
    """feature_children (criterion 7 and Copilot review 1): one paged GraphQL read of a Feature: its own Iteration on
    project 2, and each Requirement and each Question among its sub-issues with its iteration there (none when it has no
    item there)."""

    def read(self, *pages):
        new_issue = loaded()
        with unittest.mock.patch.object(new_issue.set_status, "gh", side_effect=list(pages)) as gh:
            return new_issue.feature_children(500), gh.call_args_list

    def test_each_requirement_and_question_with_its_iteration_on_the_project_and_no_other_type(self):
        found, _ = self.read(
            sub_page([sub_node(601, "Requirement", "MVP3"), sub_node(602, "Task", "MVP9"),
                      sub_node(603, "Requirement", None), sub_node(607, None, "MVP2"),
                      sub_node(608, "Question", "MVP2")], "c1"),
            sub_page([sub_node(604, "Requirement", "MVP5"), sub_node(605, "Requirement", "Decoy", project=3),
                      sub_node(606, "Requirement", "Decoy", login="Other"), sub_node(609, "Question", None)]))
        # Each child is (repository, number, its Iteration on the project, its project item's ID).
        self.assertEqual([(REPOSITORY, 601, "MVP3", "PVTI_601"), (REPOSITORY, 603, None, "PVTI_603"),
                          (REPOSITORY, 604, "MVP5", "PVTI_604"), (REPOSITORY, 605, None, None),
                          (REPOSITORY, 606, None, None)], found.requirements)
        self.assertEqual([(REPOSITORY, 608, "MVP2", "PVTI_608"), (REPOSITORY, 609, None, "PVTI_609")], found.questions)

    def test_a_child_keeps_its_repository_and_one_with_no_project_item_has_no_item_id(self):
        # Copilot review 2: a child of another repository is told apart from a local one of the same number.
        found, _ = self.read(sub_page([sub_node(700, "Question", "MVP3", repository="other/repo"),
                                       sub_node(700, "Question", "MVP2"), sub_node(901, "Requirement", "MVP5",
                                                                                   repository="other/repo"),
                                       sub_node(701, "Question", "MVP3", project=3)]))
        self.assertEqual([("other/repo", 700, "MVP3", "PVTI_700"), (REPOSITORY, 700, "MVP2", "PVTI_700"),
                          (REPOSITORY, 701, None, None)], found.questions)
        self.assertEqual([("other/repo", 901, "MVP5", "PVTI_901")], found.requirements)

    def test_a_question_is_one_by_its_type_or_its_label_and_nothing_else_is(self):
        # Copilot review 2: set_status.is_question's rule (the configured type, or the configured label).
        found, _ = self.read(sub_page([
            sub_node(710, "Question", "MVP3"), sub_node(711, None, "MVP3", labels=["question"]),
            sub_node(712, None, "MVP3", labels=["enhancement"]), sub_node(713, None, "MVP3"),
            sub_node(714, "Task", "MVP3", labels=["enhancement"]), sub_node(715, "Requirement", "MVP3")]))
        self.assertEqual([710, 711], [child[1] for child in found.questions])
        self.assertEqual([715], [child[1] for child in found.requirements])

    def test_the_features_own_iteration_is_its_item_on_the_project_and_none_without_one(self):
        rows = [("an item among decoys", [own_item("Decoy", project=3), own_item("Decoy", login="Other"),
                                          own_item("MVP4")], "MVP4"),
                ("an item with no Iteration", [own_item(None)], None), ("no item on the project", [], None)]
        for name, own, expected in rows:
            with self.subTest(row=name):
                found, _ = self.read(sub_page([], own=own))
                self.assertEqual(expected, found.iteration)

    def test_the_features_own_item_is_its_id_on_the_project_and_none_without_one(self):
        # Copilot review 3: a Feature with no item on the project is told apart from one whose item has no Iteration.
        rows = [("an item among decoys", [own_item("Decoy", project=3, item="PVTI_x"),
                                          own_item("Decoy", login="Other", item="PVTI_y"),
                                          own_item("MVP4", item="PVTI_feature")], "PVTI_feature"),
                ("an item with no Iteration", [own_item(None, item="PVTI_bare")], "PVTI_bare"),
                ("no item on the project", [own_item("MVP4", project=3, item="PVTI_z")], None)]
        for name, own, expected in rows:
            with self.subTest(row=name):
                found, _ = self.read(sub_page([], own=own))
                self.assertEqual(expected, found.item)

    def test_every_page_is_read_through_the_cursor_for_the_feature(self):
        _, calls = self.read(sub_page([], "c1"), sub_page([]))
        self.assertEqual(2, len(calls))
        for number, call in enumerate(calls):
            with self.subTest(page=number):
                self.assertEqual(["api", "graphql"], list(call.args[:2]))
                self.assertIn("subIssues(first: 100, after: $after)", " ".join(call.args))
                self.assertIn("number=500", call.args)
                self.assertEqual(number > 0, any(a.startswith("after=") for a in call.args))
        self.assertIn("after=c1", calls[1].args)

    def test_a_failed_read_is_a_failure(self):
        new_issue = loaded()
        with unittest.mock.patch.object(new_issue.set_status, "gh",
                                        side_effect=new_issue.set_status.Failure("gh api graphql failed")):
            with self.assertRaises(new_issue.set_status.Failure):
                new_issue.feature_children(500)


class FeatureStepTests(NewIssueCase):
    """The Feature step through new-issue.sh and the fake gh (criterion 7): after a Requirement of a Feature is placed in
    an iteration, the Feature's Iteration becomes its furthest Requirement's, set with one mutation, and printed."""

    OPTIONS = ["--kind", "Requirement", "--milestone", "MVP", "--label", "enhancement"]
    LABELS = ["tooling", "enhancement", "debt", "stream:security"]

    def state(self, iteration, requirements=(), items=(), feature=500, number=901, questions=(), others=(),
              on_project=True, **flags):
        """Feature #feature in `iteration` (None: none; with no item on the project when `on_project` is False) with
        the Requirements and the Questions [(number, iteration)] filed under it, and the children `others`:
        dictionaries with a number, a type (None: none), an iteration, and optionally labels, a repository (default
        this one) and on_project (default True); the next issue is #number."""
        found = [dict(fake.item(feature, "Planned"), iteration=iteration)] if on_project else []
        records = {str(feature): fake.sub(feature, kind="Feature")}
        for kind, filed in (("Requirement", requirements), ("Question", questions)):
            for n, title in filed:
                found.append(dict(fake.item(n, "Todo"), iteration=title))
                records[str(n)] = dict(fake.sub(n, kind=kind), parent=feature)
        for other in others:
            repository = other.get("repository", REPOSITORY)
            key = str(other["number"]) if repository == REPOSITORY else "%s#%d" % (repository, other["number"])
            records[key] = dict(fake.sub(other["number"], kind=other.get("type"), labels=other.get("labels", ()),
                                         repository=repository), parent=feature)
            if other.get("on_project", True):
                found.append(dict(fake.item(other["number"], "Todo", repository), iteration=other.get("iteration")))
        return fake.scenario(found + list(items), rest_issues=known(**records), repo_labels=self.LABELS,
                             new_issue={"number": number, "url": URL.replace("901", str(number))}, **flags)

    def file(self, state, *extra, feature=500):
        """Run a Requirement of the Feature (more options in `extra`); (result, the Feature's iteration, the new
        Requirement's, the Iteration mutations as (item, iteration ID))."""
        result, _ = run(state, args=[TITLE, "{body}", "Todo"] + self.OPTIONS + list(extra) + ["--parent", str(feature)])
        found = lambda n: next((i for i in result.final["items"] if i["content"].get("number") == n), {}).get("iteration")
        number = state["new_issue"]["number"]
        mutations = [(call[2], call[4]) for call in issue_calls(result.calls) if call[0] == "MUTATION"]
        return result, found(feature), found(number), mutations

    def test_each_requirement_in_turn_leaves_the_feature_at_its_furthest_requirement(self):
        # #500 is in MVP3, which is full: the first Requirement lands in MVP4 and the Feature follows; the second finds
        # room in MVP4 and the Feature stays (no mutation); the third, with MVP4 and MVP5 full, lands in MVP6.
        item = fake.item(500)["id"]
        first, feature, own, mutations = self.file(self.state("MVP3", items=tasks("MVP3", 150, start=3000)))
        self.assertEqual((0, "MVP4", "MVP4", [("PVTI_added_901", "it_mvp4"), (item, "it_mvp4")]),
                         (first.code, feature, own, mutations))
        second_state = dict(first.final, new_issue={"number": 902, "url": URL.replace("901", "902")})
        second, feature, own, mutations = self.file(second_state)
        self.assertEqual((0, "MVP4", "MVP4", [("PVTI_added_902", "it_mvp4")]), (second.code, feature, own, mutations))
        self.assertTrue(second.out.endswith(feature_line(500, "MVP4", True)), second.out)
        third_state = dict(second.final, new_issue={"number": 903, "url": URL.replace("901", "903")},
                           items=second.final["items"] + tasks("MVP4", 150, start=6000)
                           + tasks("MVP5", 150, start=7000))
        third, feature, own, mutations = self.file(third_state)
        self.assertEqual((0, "MVP6", "MVP6", [("PVTI_added_903", "it_mvp6"), (item, "it_mvp6")]),
                         (third.code, feature, own, mutations))
        iterations = [i.get("iteration") for i in third.final["items"] if i["content"].get("number") in (901, 902, 903)]
        self.assertEqual(["MVP4", "MVP4", "MVP6"], iterations)

    def test_the_feature_is_set_to_its_furthest_requirement_even_when_the_new_one_is_earlier_or_the_feature_has_none(self):
        rows = [("a Feature later than every Requirement", ["--label", "stream:security"], "MVP6", [(503, "MVP3")],
                 "MVP2", "MVP3", 502),
                ("a Feature with no iteration", ["--label", "stream:security"], None, [], "MVP2", "MVP2", 501),
                ("a Feature in the current iteration", [], "MVP1", [], "MVP2", "MVP2", 500),
                ("a debt Requirement past its Feature", ["--label", "debt"], "MVP2", [], "MVP4", "MVP4", 500)]
        for name, labels, feature_iteration, requirements, own, expected, feature in rows:
            with self.subTest(row=name):
                state = self.state(feature_iteration, requirements, feature=feature)
                result, found, placed, mutations = self.file(state, *labels, feature=feature)
                self.assertEqual((0, expected, own), (result.code, found, placed))
                self.assertEqual([("PVTI_added_901", "it_" + own.lower()), (fake.item(feature)["id"],
                                                                           "it_" + expected.lower())], mutations)
                self.assertTrue(result.out.endswith(feature_line(feature, expected)), result.out)

    def test_a_requirement_placed_in_the_backlog_runs_no_feature_step(self):
        full = tasks("MVP5", 150, start=3000) + tasks("MVP6", 150, start=4000)
        for name, state in [("no iteration has room", self.state("MVP5", items=full)),
                            ("the Feature has no iteration", self.state(None))]:
            with self.subTest(row=name):
                result, found, placed, mutations = self.file(state)
                self.assertEqual((0, None, []), (result.code, placed, mutations))
                self.assertNotIn("SUB_ISSUES", [call[0] for call in issue_calls(result.calls)])
                self.assertNotIn("furthest Requirement", result.out)

    def test_a_failure_of_the_feature_step_names_the_feature_the_requirement_and_what_to_do(self):
        item = fake.item(500)["id"]
        reason = "gh api graphql failed (exit 1): fake gh: HTTP 502: Bad Gateway"
        rows = [("the sub-issue read", dict(fail_sub_issue_read=True), reason),
                ("the Feature's mutation", dict(fail_iteration_item=item), reason),
                ("a mutation that changes nothing", dict(noop_iteration_item=item),
                 "Feature #500's Iteration is MVP1, its furthest Requirement's is MVP2 after 3 attempts")]
        for name, flags, why in rows:
            with self.subTest(row=name):
                result, _ = run(self.state("MVP1", **flags), args=[TITLE, "{body}", "Todo"] + self.OPTIONS
                                + ["--parent", "500"])
                self.assertEqual((3, "new-issue: %s; #901 (%s) was created and left open; Feature #500 follows its "
                                     "furthest Requirement: set its Iteration by hand on the project\n" % (why, URL)),
                                 (result.code, result.err))

    # Copilot review 1 on PR #2515, thread 1: the Feature's Questions follow its Iteration.

    FULL = tasks("MVP3", 150, start=3000)  # MVP3 is full, so a Requirement of a Feature in it lands in MVP4

    def question_run(self, questions, **flags):
        """A Requirement of Feature #500 (in the full MVP3, with the Questions [(number, iteration)] filed under it);
        (result, the Iteration mutations as (item, iteration ID), the iteration of each of #500 and the Questions)."""
        result, _, _, mutations = self.file(self.state("MVP3", items=self.FULL, questions=questions, **flags))
        held = {i["content"]["number"]: i.get("iteration") for i in result.final["items"]
                if i["content"].get("number") in [500] + [n for n, _ in questions]}
        return result, mutations, held

    def test_a_question_of_the_feature_is_set_to_the_features_new_iteration(self):
        question = fake.item(700)["id"]
        result, mutations, held = self.question_run([(700, "MVP3")])
        self.assertEqual((0, {500: "MVP4", 700: "MVP4"}), (result.code, held))
        self.assertEqual([("PVTI_added_901", "it_mvp4"), (fake.item(500)["id"], "it_mvp4"), (question, "it_mvp4")],
                         mutations)

    def test_a_question_is_read_back_after_it_is_set(self):
        question = fake.item(700)["id"]
        result, _, _ = self.question_run([(700, "MVP3")])
        calls = issue_calls(result.calls)
        self.assertIn(mutation(question, "it_mvp4"), calls)
        at = calls.index(mutation(question, "it_mvp4"))
        self.assertEqual(fields_read(700), calls[at + 1])

    def test_every_question_that_differs_is_set_and_one_already_there_is_not(self):
        result, mutations, held = self.question_run([(700, "MVP3"), (701, "MVP4"), (702, None)])
        self.assertEqual((0, {500: "MVP4", 700: "MVP4", 701: "MVP4", 702: "MVP4"}), (result.code, held))
        self.assertEqual([("PVTI_added_901", "it_mvp4"), (fake.item(500)["id"], "it_mvp4"),
                          (fake.item(700)["id"], "it_mvp4"), (fake.item(702)["id"], "it_mvp4")], mutations)

    def test_each_question_has_a_line_ending_unchanged_only_when_it_needed_no_set(self):
        result, _, _ = self.question_run([(700, "MVP3"), (701, "MVP4")])
        self.assertTrue(result.out.endswith(feature_line(500, "MVP4") + question_line(700, 500, "MVP4")
                                            + question_line(701, 500, "MVP4", True)), result.out)

    def test_a_question_that_cannot_be_set_names_the_question_the_feature_and_the_requirement(self):
        question = fake.item(700)["id"]
        reason = "gh api graphql failed (exit 1): fake gh: HTTP 502: Bad Gateway"
        rows = [("the Question's mutation", dict(fail_iteration_item=question), reason),
                ("a mutation that changes nothing", dict(noop_iteration_item=question),
                 "Question #700's Iteration reads back as MVP3, expected MVP4")]
        for name, flags, why in rows:
            with self.subTest(row=name):
                result, _, _ = self.question_run([(700, "MVP3")], **flags)
                self.assertEqual((3, "new-issue: %s; #901 (%s) was created and left open; Question #700 follows Feature "
                                     "#500: set its Iteration by hand on the project\n" % (why, URL)),
                                 (result.code, result.err))

    # Copilot review 1 on PR #2515, thread 2: the Feature is decided from a fresh read and settled.

    def test_the_feature_is_set_when_the_fresh_read_differs_though_it_matched_before_the_create(self):
        # #500 is in MVP4 when the Requirement is placed (so MVP4) but another run moved it to MVP5 before the read.
        moved = {"1": {"feature_iteration": "MVP5"}}
        result, found, placed, mutations = self.file(self.state("MVP4", sub_read_changes=moved))
        self.assertEqual((0, "MVP4", "MVP4", [("PVTI_added_901", "it_mvp4"), (fake.item(500)["id"], "it_mvp4")]),
                         (result.code, found, placed, mutations))

    def test_the_feature_is_left_alone_when_the_fresh_read_already_shows_the_furthest_iteration(self):
        # #500 is in the full MVP3 when the Requirement is placed (so MVP4) but another run already moved it to MVP4.
        result, found, placed, mutations = self.file(self.state("MVP3", items=self.FULL,
                                                                sub_read_changes={"1": {"feature_iteration": "MVP4"}}))
        self.assertEqual((0, "MVP4", "MVP4", [("PVTI_added_901", "it_mvp4")]), (result.code, found, placed, mutations))

    def test_the_unchanged_line_follows_the_fresh_read_not_the_read_before_the_create(self):
        moved_on = {"1": {"feature_iteration": "MVP5"}}
        moved_up = {"1": {"feature_iteration": "MVP4"}}
        rows = [("set though it matched before the create", self.state("MVP4", sub_read_changes=moved_on), False),
                ("matching though it differed before the create",
                 self.state("MVP3", items=self.FULL, sub_read_changes=moved_up), True)]
        for name, state, unchanged in rows:
            with self.subTest(row=name):
                result, _, _, _ = self.file(state)
                self.assertTrue(result.out.endswith(feature_line(500, "MVP4", unchanged)), result.out)

    def test_a_furthest_requirement_that_moves_while_the_feature_is_set_is_followed(self):
        # Read 2 shows a new MVP5 Requirement after the Feature was set to MVP4: the step repeats and leaves it in MVP5.
        state = self.state("MVP3", items=self.FULL, sub_read_changes={"2": {"requirement": [950, "MVP5"]}})
        result, found, placed, mutations = self.file(state)
        self.assertEqual((0, "MVP5", "MVP4", 3), (result.code, found, placed, result.final["sub_reads"]))
        self.assertEqual([("PVTI_added_901", "it_mvp4"), (fake.item(500)["id"], "it_mvp4"),
                          (fake.item(500)["id"], "it_mvp5")], mutations)
        self.assertTrue(result.out.endswith(feature_line(500, "MVP5")), result.out)

    def test_a_furthest_requirement_that_keeps_moving_stops_after_three_attempts_naming_both_iterations(self):
        changes = {"2": {"requirement": [950, "MVP5"]}, "3": {"requirement": [951, "MVP6"]}}
        result, found, placed, mutations = self.file(self.state("MVP3", items=self.FULL, sub_read_changes=changes))
        self.assertEqual((3, "MVP5", 3), (result.code, found, result.final["sub_reads"]))
        self.assertEqual("new-issue: Feature #500's Iteration is MVP5, its furthest Requirement's is MVP6 after 3 attempts; "
                         "#901 (%s) was created and left open; Feature #500 follows its furthest Requirement: set its "
                         "Iteration by hand on the project\n" % URL, result.err)

    # Copilot review 2 on PR #2515: children of another repository, label-only Questions, Questions off the project.

    def other_run(self, others, items=()):
        """A Requirement of Feature #500 (in the full MVP3) with the children `others` filed under it; (result, the
        Iteration mutations as (item, iteration ID), the iteration of each project item by its ID)."""
        result, _, _, mutations = self.file(self.state("MVP3", items=self.FULL + list(items), others=others))
        return result, mutations, {i["id"]: i.get("iteration") for i in result.final["items"]}

    FOREIGN_QUESTION = {"number": 700, "type": "Question", "repository": "other/repo", "iteration": "MVP3"}
    LOCAL_700 = dict(fake.item(700, "Todo"), iteration="MVP1")  # an unrelated local issue with the Question's number

    def test_a_question_of_another_repository_is_set_there_and_the_local_issue_of_its_number_is_not_touched(self):
        result, mutations, held = self.other_run([self.FOREIGN_QUESTION], [self.LOCAL_700])
        self.assertEqual((0, ["PVTI_added_901", fake.item(500)["id"], "PVTI_repo_700"]),
                         (result.code, [item for item, _ in mutations]))
        self.assertEqual(("MVP4", "MVP1"), (held["PVTI_repo_700"], held[self.LOCAL_700["id"]]))

    def test_a_question_of_another_repository_is_read_back_from_that_repository(self):
        result, _, _ = self.other_run([self.FOREIGN_QUESTION], [self.LOCAL_700])
        reads = [call for call in result.calls if "number=700" in call]
        self.assertEqual([True], [("owner=other" in call and "name=repo" in call) for call in reads])

    def test_a_question_of_another_repository_is_printed_with_its_repository(self):
        result, _, _ = self.other_run([self.FOREIGN_QUESTION], [self.LOCAL_700])
        self.assertTrue(result.out.endswith(feature_line(500, "MVP4") + question_line("other/repo#700", 500, "MVP4")),
                        result.out)

    def test_a_requirement_of_another_repository_with_the_new_ones_number_still_counts_toward_the_furthest(self):
        others = [{"number": 901, "type": "Requirement", "repository": "other/repo", "iteration": "MVP5"}]
        result, mutations, held = self.other_run(others)
        self.assertEqual((0, [("PVTI_added_901", "it_mvp4"), (fake.item(500)["id"], "it_mvp5")]),
                         (result.code, mutations))
        self.assertEqual("MVP5", held[fake.item(500)["id"]])

    def test_a_question_with_no_type_and_the_question_label_is_moved_and_read_back(self):
        result, mutations, held = self.other_run([{"number": 720, "type": None, "labels": ["question"],
                                                   "iteration": "MVP3"}])
        item = fake.item(720)["id"]
        self.assertEqual((0, "MVP4", (item, "it_mvp4")), (result.code, held[item], mutations[-1]))
        calls = issue_calls(result.calls)
        self.assertEqual(fields_read(720), calls[calls.index(mutation(item, "it_mvp4")) + 1])

    OFF_PROJECT = [{"number": 700, "type": "Question", "iteration": "MVP3"},
                   {"number": 701, "type": "Question", "on_project": False}]

    def test_a_question_off_the_project_is_never_added_and_the_other_questions_are_still_settled(self):
        result, mutations, held = self.other_run(self.OFF_PROJECT)
        self.assertEqual((3, ["PVTI_added_901", fake.item(500)["id"], fake.item(700)["id"]], "MVP4"),
                         (result.code, [item for item, _ in mutations], held[fake.item(700)["id"]]))
        self.assertEqual([], [call for call in result.calls if "item-add" in call and call[-3].endswith("/issues/701")])
        self.assertNotIn(fake.item(701)["id"], held)

    def test_a_question_off_the_project_names_the_question_the_feature_the_requirement_and_the_statuses(self):
        result, _, _ = self.other_run(self.OFF_PROJECT)
        self.assertEqual("new-issue: Question #701 is not on project 2; #901 (%s) was created and left open; add #701 to "
                         "the project, set its Status to Asked, Answered or Resolved (.process/workflows/questions.md) "
                         "and its Iteration to MVP4 (Feature #500's), then read both back\n" % URL, result.err)

    # Copilot review 3 on PR #2515: a Feature off the project, and the new Requirement as the fresh read shows it.

    OFF_FEATURES = [("stream:security", "MVP2"), ("debt", "MVP4")]  # the label, the Requirement's iteration

    def test_a_feature_off_the_project_is_neither_set_nor_added_and_its_questions_are_left_alone(self):
        for label, _ in self.OFF_FEATURES:
            with self.subTest(label=label):
                state = self.state(None, on_project=False, questions=[(700, "MVP1")])
                result, _, _, mutations = self.file(state, "--label", label)
                held = {i["id"]: i.get("iteration") for i in result.final["items"]}
                self.assertEqual((3, ["PVTI_added_901"], "MVP1"),
                                 (result.code, [item for item, _ in mutations], held[fake.item(700)["id"]]))
                self.assertEqual([], [call for call in result.calls
                                      if "item-add" in call and call[-3].endswith("/issues/500")])
                self.assertNotIn(fake.item(500)["id"], held)

    def test_a_feature_off_the_project_names_the_feature_the_requirement_the_furthest_iteration_and_what_to_do(self):
        for label, furthest in self.OFF_FEATURES:
            with self.subTest(label=label):
                result, _, _, _ = self.file(self.state(None, on_project=False), "--label", label)
                self.assertEqual("new-issue: Feature #500 is not on project 2; #901 (%s) was created and left open; add "
                                 "Feature #500 to the project, set its Status, set its Iteration to %s, move its "
                                 "Questions with it, then read each back\n" % (URL, furthest), result.err)

    def test_the_new_requirement_counts_at_the_iteration_the_fresh_read_shows_for_it(self):
        # #901 was placed in MVP4 (the full MVP3's next) but another run moved it to MVP5 before the Feature step's read.
        state = self.state("MVP3", items=self.FULL, sub_read_changes={"1": {"requirement": [901, "MVP5"]}})
        result, found, _, mutations = self.file(state)
        self.assertEqual((0, "MVP5", [("PVTI_added_901", "it_mvp4"), (fake.item(500)["id"], "it_mvp5")]),
                         (result.code, found, mutations))

    def test_the_feature_cannot_follow_its_requirement_into_the_current_iteration(self):
        state = self.state("MVP2", sub_read_changes={"1": {"requirement": [901, "MVP1"]}})
        result, _, _, mutations = self.file(state)

        self.assertEqual([("PVTI_added_901", "it_mvp2")], mutations)
        self.assertEqual(3, result.code)
        self.assertEqual("new-issue: Feature #500's furthest Requirement's iteration MVP1 is the current iteration; "
                         "new-issue.sh never writes it (nothing but a Task of a Requirement under work is placed in "
                         "the current iteration, #2337); #901 (%s) was created and left open; Feature #500 follows "
                         "its furthest Requirement: set its Iteration by hand on the project\n" % URL, result.err)

    def test_the_question_cannot_follow_its_feature_into_the_current_iteration(self):
        state = self.state("MVP1", questions=[(700, "MVP3")],
                           sub_read_changes={"1": {"requirement": [901, "MVP1"]}})
        result, _, _, mutations = self.file(state)

        self.assertEqual([("PVTI_added_901", "it_mvp2")], mutations)
        self.assertEqual(3, result.code)
        self.assertEqual("new-issue: Question #700's furthest Requirement's iteration MVP1 is the current iteration; "
                         "new-issue.sh never writes it (nothing but a Task of a Requirement under work is placed in "
                         "the current iteration, #2337); #901 (%s) was created and left open; Question #700 follows "
                         "Feature #500: set its Iteration by hand on the project\n" % URL, result.err)

    def test_the_computed_placement_counts_when_the_read_lacks_the_new_requirement_or_shows_it_with_no_iteration(self):
        rows = [("absent from the read", {"hide_from_sub_read": [901]}),
                ("shown with no iteration", {"sub_read_changes": {"1": {"requirement": [901, None]}}})]
        for name, flags in rows:
            with self.subTest(row=name):
                state = self.state("MVP3", items=self.FULL, **flags)
                result, found, _, mutations = self.file(state)
                self.assertEqual((0, "MVP4", [("PVTI_added_901", "it_mvp4"), (fake.item(500)["id"], "it_mvp4")]),
                                 (result.code, found, mutations))


class ConfiguredCapTests(NewIssueCase):
    """The cap through new-issue.sh on a copy of the scripts whose project.json holds it (criteria 1, 2, 4, 6 and 9):
    placement reads it, a bad one is refused before anything is created, and --tasks is checked against it."""

    BUG = ["--kind", "Bug", "--milestone", "MVP", "--label", "debt"]
    WRAPPER = "exec {script} \"$@\""
    TOO_MANY = "--tasks %d is more than the cap of %d Tasks an iteration holds (tracker.iterationTaskCap)"

    def bug(self, state, project, *extra, options=None):
        result, path, _ = run_wrapped(state, [TITLE, "{body}", "Todo"] + (options or self.BUG) + list(extra),
                                      self.WRAPPER, copied=True, project=project)
        return result, path

    def with_tasks(self, title, count):
        state = new(rest_issues=known())
        state["items"] += tasks(title, count)
        return state

    def test_the_cap_in_project_json_decides_where_a_bug_goes(self):
        # Criterion 2: a cap of 3, then 7, with the target holding that many Tasks (full), then one fewer (room).
        rows = [(3, 3, "MVP4", "MVP3 3/3 full, MVP4 0/3"), (7, 7, "MVP4", "MVP3 7/7 full, MVP4 0/7"),
                (7, 6, "MVP3", "MVP3 6/7")]
        for cap, count, chosen, shown in rows:
            with self.subTest(cap=cap, tasks=count):
                result, _ = self.bug(self.with_tasks("MVP3", count), with_cap(cap))
                self.assertEqual((0, ""), (result.code, result.err))
                self.assertTrue(result.out.startswith(
                    plan_line(chosen, rule("Bug: current (MVP1) + 2", shown, chosen)) + CREATED_LINE), result.out)
                self.assertEqual(chosen, next(i for i in result.final["items"]
                                              if i["content"].get("number") == 901).get("iteration"))

    def test_tasks_counts_toward_the_room_and_the_rule_names_the_count(self):
        # Criterion 4: 5 Tasks need 145 or fewer in the iteration.
        result, _ = run(self.with_tasks("MVP3", 146), args=[TITLE, "{body}", "Todo"] + self.BUG + ["--tasks", "5"])
        self.assertEqual((0, ""), (result.code, result.err))
        rule_line = rule("Bug: current (MVP1) + 2", "MVP3 146/150 full, MVP4 0/150", "MVP4", 5)
        self.assertTrue(result.out.startswith(plan_line("MVP4", rule_line) + CREATED_LINE), result.out)

    def test_more_tasks_than_the_cap_is_refused_naming_both_numbers_before_any_gh_call(self):
        # Criterion 9: refused at one more than the cap, accepted at the cap.
        for cap, tasks_given in ((150, 151), (3, 4), (7, 8)):
            with self.subTest(cap=cap, tasks=tasks_given):
                result, _ = self.bug(new(rest_issues=known()), with_cap(cap), "--tasks", str(tasks_given))
                self.assertEqual((2, "", "new-issue: %s\n%s\n" % (self.TOO_MANY % (tasks_given, cap), USAGE), []),
                                 (result.code, result.out, result.err, result.calls))
        with self.subTest(row="equal to the cap"):
            result, _ = self.bug(new(rest_issues=known()), with_cap(3), "--tasks", "3")
            self.assertEqual((0, ""), (result.code, result.err))

    def test_a_missing_or_invalid_cap_is_refused_naming_the_key_before_any_gh_call(self):
        # Criterion 1 end to end, for a Requirement and a Bug.
        requirement = ["--kind", "Requirement", "--milestone", "MVP", "--label", "enhancement", "--parent", "500"]
        for options in (self.BUG, requirement):
            for name, project in (("missing", with_cap()), ("zero", with_cap(0)), ("a string", with_cap("150"))):
                with self.subTest(kind=options[1], cap=name):
                    result, _ = self.bug(new(rest_issues=known()), project, options=options)
                    self.assertEqual((2, "", []), (result.code, result.out, result.calls))
                    self.assertTrue(result.err.startswith("new-issue: tracker.iterationTaskCap "), result.err)
                    self.assertTrue(result.err.endswith(USAGE + "\n"), result.err)

    def test_a_task_or_question_reads_no_cap_and_no_count_with_every_iteration_full(self):
        # Criterion 6: the key is missing, every iteration is full and the parent is in the current iteration for a
        # Task, the next one for a Question (never placed in the current one, #2337).
        for kind, status, options, title in (("Task", "Todo", TASK, "MVP1"), ("Question", "Asked", QUESTION, "MVP2")):
            with self.subTest(kind=kind):
                full = sum((tasks("MVP%d" % n, 200, start=2000 * n) for n in range(1, 7)), [])
                state = fake.scenario([dict(fake.item(500, "Planned"), iteration=title)] + full,
                                      new_issue={"number": 901, "url": URL},
                                      rest_issues=known(**{"500": fake.sub(500, kind="Requirement")}))
                result, _, _ = run_wrapped(state, [TITLE, "{body}", status] + options, self.WRAPPER, copied=True,
                                           project=with_cap())
                rule_line = "%s of #500: the parent's iteration %s; never refused for capacity" % (kind, title)
                self.assertEqual((0, ""), (result.code, result.err))
                self.assertTrue(result.out.startswith(plan_line(title, rule_line) + CREATED_LINE), result.out)
                self.assertNotIn("TASK_COUNTS", [call[0] for call in issue_calls(result.calls)])

    def test_tasks_is_refused_for_a_feature_task_or_question_naming_the_option_and_kind(self):
        for kind, status, options in (("Feature", "Todo", FEATURE), ("Task", "Todo", TASK),
                                      ("Question", "Asked", QUESTION)):
            with self.subTest(kind=kind):
                result, _ = run(new(), args=[TITLE, "{body}", status] + options + ["--tasks", "2"])
                self.assertStopped(result, 2, "new-issue: --tasks is refused for a %s (only a Requirement or Bug holds "
                                   "Tasks the cap counts)\n%s" % (kind, USAGE))

    def test_a_tasks_value_that_is_not_a_positive_whole_number_is_refused_and_two_are_too_many(self):
        for value in ("0", "-1", "1.5", "abc", "", "007", " 5", "1,2", "1000000000"):
            with self.subTest(value=value):
                result, _ = run(new(), args=[TITLE, "{body}", "Todo"] + self.BUG + ["--tasks", value])
                self.assertStopped(result, 2, "new-issue: --tasks %s is not a positive whole number (digits only, at "
                                   "least 1)\n%s" % (value, USAGE))
        with self.subTest(row="twice"):
            result, _ = run(new(), args=[TITLE, "{body}", "Todo"] + self.BUG + ["--tasks", "2", "--tasks", "3"])
            self.assertStopped(result, 2, "new-issue: --tasks is given more than once\n" + USAGE)

    def test_each_kind_reads_the_task_counts_once_and_the_backlog_cases_read_none(self):
        # Criterion 5: the same one read for every kind with an iteration to consider; none for a Feature with no iteration
        # or a target past the last iteration.
        requirement = ["--kind", "Requirement", "--milestone", "MVP", "--label"]
        rows = [("Bug", self.BUG, None, None, 1), ("general", requirement + ["tooling", "--parent", "500"], None, None, 1),
                ("debt", requirement + ["debt", "--parent", "500"], None, None, 1),
                ("security", requirement + ["stream:security", "--parent", "500"], None, None, 1),
                ("Feature after the current", requirement + ["tooling", "--parent", "500"], "Feature", "MVP4", 1),
                ("Feature in the current", requirement + ["tooling", "--parent", "500"], "Feature", "MVP1", 1),
                ("Feature with none", requirement + ["tooling", "--parent", "500"], "Feature", None, 0)]
        for name, options, kind, iteration, reads in rows:
            with self.subTest(kind=name):
                state = fake.scenario([dict(fake.item(500, "Planned"), iteration=iteration or "MVP1")],
                                      new_issue={"number": 901, "url": URL},
                                      repo_labels=["bug", "tooling", "debt", "stream:security"],
                                      rest_issues=known(**{"500": fake.sub(500, kind=kind)}))
                if kind == "Feature" and iteration is None:
                    state["items"][-1].pop("iteration")
                result, _ = run(state, args=[TITLE, "{body}", "Todo"] + options)
                self.assertEqual((0, ""), (result.code, result.err))
                self.assertEqual(reads, [call[0] for call in issue_calls(result.calls)].count("TASK_COUNTS"))
        with self.subTest(kind="a target past the last iteration"):
            short = {"id": "PVTIF_test_iteration", "configuration": {"completedIterations": [], "iterations": [
                window("MVP1", (datetime.date.today() - datetime.timedelta(days=7)).isoformat()) | {"id": "it_mvp1"},
                window("MVP2", (datetime.date.today() + datetime.timedelta(days=7)).isoformat()) | {"id": "it_mvp2"}]}}
            result, _ = run(new(iteration_field=short), args=[TITLE, "{body}", "Todo"] + self.BUG)
            self.assertEqual((0, 0), (result.code, [call[0] for call in issue_calls(result.calls)].count("TASK_COUNTS")))


class TaskCapTests(unittest.TestCase):
    """task_cap (criterion 1): the schema check of tracker.iterationTaskCap, driven by project.schema.json: required, the
    schema's type (integer, so 150.0 is accepted and 150.5 is not) and minimum; a violation is a Refusal naming the key
    and the rule."""

    KEY = "tracker.iterationTaskCap"

    @staticmethod
    def real_schema():
        with open(os.path.join(ROOT, ".process", "project.schema.json"), encoding="utf-8") as f:
            return json.load(f)

    def cap(self, project, schema=None, project_text=None, schema_text=None):
        """task_cap on files in a temporary folder: the project (a dictionary, or `project_text` as given; None writes
        no file), the schema (default the real one, or `schema_text`). Returns (result, the project's path, the schema's)."""
        with tempfile.TemporaryDirectory(prefix="task-cap-") as tmp:
            project_path, schema_path = os.path.join(tmp, "project.json"), os.path.join(tmp, "project.schema.json")
            if project is not None or project_text is not None:
                with open(project_path, "w", encoding="utf-8") as f:
                    f.write(json.dumps(project) if project_text is None else project_text)
            if schema_text is not False:
                with open(schema_path, "w", encoding="utf-8") as f:
                    f.write(json.dumps(schema or self.real_schema()) if schema_text is None else schema_text)
            return loaded().task_cap(project_path, schema_path), project_path, schema_path

    def refusal(self, rule_word, *args, **kwargs):
        """The message of the Refusal task_cap raises: it names the key and the rule broken."""
        with self.assertRaises(loaded().Refusal) as caught:
            self.cap(*args, **kwargs)
        self.assertIn(self.KEY, str(caught.exception))
        self.assertIn(rule_word, str(caught.exception))
        return str(caught.exception)

    def test_a_missing_key_or_tracker_is_refused_naming_the_required_rule(self):
        self.refusal("required", {"tracker": {"owner": "x"}})
        self.refusal("required", {"name": "sample"})

    def test_a_value_that_is_not_an_integer_is_refused_naming_the_type_rule(self):
        for value in (150.5, "150", True, False, None, [150], {"cap": 150}):
            with self.subTest(value=value):
                self.refusal("type", {"tracker": {"iterationTaskCap": value}})

    def test_a_value_below_one_is_refused_naming_the_minimum_rule(self):
        for value in (0, 0.0, -1, -150):
            with self.subTest(value=value):
                self.refusal("minimum", {"tracker": {"iterationTaskCap": value}})

    def test_a_positive_integer_is_accepted_and_150_point_0_is_the_integer_150(self):
        for value, expected in ((1, 1), (3, 3), (7, 7), (150, 150), (150.0, 150)):
            with self.subTest(value=value):
                found = self.cap({"tracker": {"iterationTaskCap": value}})[0]
                self.assertEqual(expected, found)
                self.assertIs(int, type(found))

    def test_the_real_project_with_the_real_schema_gives_150(self):
        paths = [os.path.join(ROOT, ".process", name) for name in ("project.json", "project.schema.json")]
        self.assertEqual(150, loaded().task_cap(*paths))

    def schema_declaring(self, **declared):
        """The real schema with tracker.iterationTaskCap declared as `declared` says (the whole declaration)."""
        schema = self.real_schema()
        schema["properties"]["tracker"]["properties"]["iterationTaskCap"] = declared
        return schema

    def test_the_schema_is_read_not_mirrored(self):
        schema = self.schema_declaring(type="integer", minimum=5)
        self.refusal("minimum", {"tracker": {"iterationTaskCap": 3}}, schema)
        self.assertEqual(5, self.cap({"tracker": {"iterationTaskCap": 5}}, schema)[0])
        self.refusal("type", {"tracker": {"iterationTaskCap": 150}}, self.schema_declaring(type="string"))

    def test_a_project_without_the_key_is_refused_under_a_schema_that_does_not_require_it_or_define_it(self):
        schema = self.schema_declaring(type="integer", minimum=1)
        schema["properties"]["tracker"]["required"] = ["owner"]
        self.refusal("required", {"tracker": {"owner": "x"}}, schema)
        del schema["properties"]["tracker"]["properties"]["iterationTaskCap"]
        self.refusal("schema", {"tracker": {"iterationTaskCap": 150}}, schema)

    def test_an_unreadable_project_or_schema_is_refused_naming_the_file_and_the_key(self):
        rows = [("no project file", dict(project=None), 1), ("project that isn't JSON", dict(project=None,
                project_text="{"), 1), ("no schema file", dict(project={"tracker": {"iterationTaskCap": 3}},
                schema_text=False), 2), ("schema that isn't JSON", dict(project={"tracker": {"iterationTaskCap": 3}},
                schema_text="["), 2)]
        for name, kwargs, which in rows:
            with self.subTest(row=name):
                with self.assertRaises(loaded().Refusal) as caught:
                    self.cap(**kwargs)
                message = str(caught.exception)
                self.assertIn(self.KEY, message)
                self.assertIn("project.json" if which == 1 else "project.schema.json", message)

    def test_the_real_schema_declares_the_cap_an_integer_of_at_least_one_with_a_description_and_requires_it(self):
        tracker = self.real_schema()["properties"]["tracker"]
        declared = tracker["properties"].get("iterationTaskCap", {})
        self.assertEqual(("integer", 1), (declared.get("type"), declared.get("minimum")))
        self.assertTrue(declared.get("description", "").strip())
        self.assertIn("iterationTaskCap", tracker["required"])


class NoHardCodedCapTests(unittest.TestCase):
    """Criterion 2: the code holds no 150 and no capacity constant: the cap is read from project.json."""

    def test_no_150_outside_the_docstrings_and_no_capacity_name(self):
        import ast
        with open(os.path.join(os.path.dirname(os.path.abspath(script)), "new_issue.py"), encoding="utf-8") as f:
            tree = ast.parse(f.read())
        docstrings = {id(node.body[0].value) for node in ast.walk(tree)
                      if isinstance(node, (ast.Module, ast.FunctionDef, ast.ClassDef)) and node.body
                      and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)}
        numbers = [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant)
                   and id(node) not in docstrings and type(node.value) in (int, float) and node.value == 150]
        names = [node.id for node in ast.walk(tree) if isinstance(node, ast.Name) and "CAPACITY" in node.id.upper()]
        names += [node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute) and "CAPACITY" in node.attr.upper()]
        self.assertEqual(([], []), (numbers, names))


REQUIREMENT =["--kind", "Requirement", "--milestone", "MVP", "--label", "enhancement", "--parent", "500"]
NO_BLOCKERS = "The new Requirement is created with no blockers\n"
MOVE = "Needed move (product owner, by hand on the project): "
LINK_ADVICE = "add the link with .claude/scripts/edit-issue.sh blocked-by %d %d"


def blocked(*numbers):
    return [part for number in numbers for part in ("--blocked-by", str(number))]


def post(feature, other):
    """The POST that blocks `feature` by `other` (database ids are 10000 + the number in world)."""
    return ["api", "-X", "POST", "repos/DiscipledChurch/multipli/issues/%d/dependencies/blocked_by" % feature, "-F",
            "issue_id=%d" % (10000 + other)]


def listing(feature):
    return ["api", "repos/DiscipledChurch/multipli/issues/%d/dependencies/blocked_by?per_page=100&page=1" % feature]


def creates(result):
    return [call for call in result.calls if call[:2] == ["issue", "create"]]


def posts(result):
    return [call for call in issue_calls(result.calls) if call[:3] == ["api", "-X", "POST"]]


def mutations(result):
    return [call for call in issue_calls(result.calls) if call[0] == "MUTATION"]


def cross(blocker, own, other):
    return ("Blocker #%d is a Requirement of Feature #%d, not of Feature #%d: --blocked-by %d is removed; Feature #%d "
            "is to be blocked by Feature #%d\n" % (blocker, other, own, blocker, own, other))


def same(blocker, own):
    return ("Blocker #%d is a Requirement of Feature #%d: --blocked-by %d is removed, because a Requirement that "
            "depends on another Feature has no blockers\n" % (blocker, own, blocker))


def refusal(blocker, kind, under, rule):
    return "--blocked-by %d is a %s under %s; %s: remove --blocked-by %d" % (blocker, kind, under, rule, blocker)


class BoundaryCase(NewIssueCase):
    def assertRefusedBefore(self, state, options, message):
        """Exit 2 with the one refusal line and the usage, nothing on stdout, and no create call or write."""
        result, _ = run(state, args=[TITLE, "{body}", "Todo"] + options)
        self.assertEqual(2, result.code, result.err)
        self.assertEqual("", result.out)
        self.assertEqual("new-issue: %s\n%s\n" % (message, USAGE), result.err)
        self.assertEqual([], creates(result))
        self.assertEqual([], posts(result) + mutations(result))
        self.assertNotIn("901", result.final["rest_issues"])


class TaskBoundaryTests(BoundaryCase):
    """boundary for a Task (criterion 1): a blocker is a Task under the same Requirement, else the refusal line."""

    FORM = "a Task is blocked only by a Task under the same Requirement (#500)"

    def world(self):
        return world((500, "Requirement", None, "MVP1"), (510, "Bug", None, None), (700, "Requirement", None, None),
                     (800, "Feature", None, None), (600, "Task", 500, "MVP1"), (601, "Task", 700, "MVP1"),
                     (610, "Requirement", 800, None), (620, "Bug", None, None), (630, "Task", None, None),
                     (631, "Task", 510, None), (632, "Question", 500, None), (633, "Bug", 500, None))

    def test_a_question_or_a_bug_under_the_same_requirement_is_not_a_task_blocker(self):
        for message in (refusal(632, "Question", "#500 (Requirement)", self.FORM),
                        refusal(633, "Bug", "#500 (Requirement)", self.FORM)):
            with self.subTest(message=message):
                self.assertRefusedBefore(self.world(), TASK + blocked(int(message.split()[1])), message)

    def test_a_task_is_blocked_by_a_task_under_the_same_requirement(self):
        result, path = run(self.world(), args=[TITLE, "{body}", "Todo"] + TASK + blocked(600))
        self.assertEqual((0, ""), (result.code, result.err))
        self.assertEqual([create_call("receipt.md", kind="Task", labels=("tooling",), parent=500)],
                         creates(result))
        self.assertIn(fields_read(600), issue_calls(result.calls))
        self.assertEqual([600], result.final["rest_issues"]["901"]["blocked_by"])

    def test_a_task_blocker_that_is_not_a_task_under_the_same_requirement_is_refused(self):
        rows = [refusal(601, "Task", "#700 (Requirement)", self.FORM), refusal(610, "Requirement", "#800 (Feature)", self.FORM),
                refusal(800, "Feature", "no parent", self.FORM), refusal(620, "Bug", "no parent", self.FORM),
                refusal(630, "Task", "no parent", self.FORM)]
        for message in rows:
            with self.subTest(message=message):
                self.assertRefusedBefore(self.world(), TASK + blocked(int(message.split()[1])), message)

    def test_a_task_whose_parent_is_not_a_requirement_takes_no_blocker(self):
        message = ("--blocked-by 631 is a Task under #510 (Bug); the Task's parent #510 is a Bug, not a Requirement, so "
                   "it takes no blocker: remove --blocked-by 631")
        self.assertRefusedBefore(self.world(), TASK[:-1] + ["510"] + blocked(631), message)


class RequirementBoundaryTests(BoundaryCase):
    """boundary for a Requirement (criterion 2): a blocker is a Requirement under the same Feature, else the refusal."""

    FORM = "a Requirement is blocked only by a Requirement under the same Feature (#500)"

    def world(self):
        return world((500, "Feature", None, None), (510, "Bug", None, None), (610, "Requirement", 500, None),
                     (611, "Task", 500, None), (801, "Feature", None, None), (620, "Bug", None, None),
                     (621, "Question", 500, None), (640, "Requirement", None, None), (802, "Requirement", None, None),
                     (641, "Requirement", 802, None), (642, "Requirement", 510, None))

    def test_a_requirement_is_blocked_by_a_requirement_under_the_same_feature(self):
        result, path = run(self.world(), args=[TITLE, "{body}", "Todo"] + REQUIREMENT + blocked(610))
        self.assertEqual((0, ""), (result.code, result.err))
        self.assertEqual([create_call(path, kind="Requirement", parent=500, blockers=(610,))], creates(result))
        self.assertEqual([610], result.final["rest_issues"]["901"]["blocked_by"])

    def test_a_requirement_blocker_that_is_not_a_requirement_under_the_same_feature_is_refused(self):
        rows = [refusal(611, "Task", "#500 (Feature)", self.FORM), refusal(801, "Feature", "no parent", self.FORM),
                refusal(620, "Bug", "no parent", self.FORM), refusal(621, "Question", "#500 (Feature)", self.FORM),
                refusal(640, "Requirement", "no parent", self.FORM),
                refusal(641, "Requirement", "#802 (Requirement)", self.FORM)]
        for message in rows:
            with self.subTest(message=message):
                self.assertRefusedBefore(self.world(), REQUIREMENT + blocked(int(message.split()[1])), message)

    def test_a_requirement_whose_parent_is_not_a_feature_takes_no_blocker(self):
        message = ("--blocked-by 642 is a Requirement under #510 (Bug); the Requirement's parent #510 is a Bug, not a "
                   "Feature, so it takes no blocker: remove --blocked-by 642")
        self.assertRefusedBefore(self.world(), REQUIREMENT[:-1] + ["510"] + blocked(642), message)


class FeatureLinkTests(BoundaryCase):
    """A Requirement of Feature A that depends on Requirements of another Feature (criterion 3): no blockers on the
    create, and Feature A is blocked by each other Feature."""

    RULE = "Requirement of Feature #500, which has no iteration: backlog"

    def world(self, blocked_by=(), **flags):
        return world((500, "Feature", None, None, blocked_by), (600, "Feature", None, None),
                     (601, "Feature", None, None), (510, "Requirement", 500, None), (620, "Requirement", 600, None),
                     (621, "Requirement", 600, None), (622, "Requirement", 601, None), **flags)

    def shown(self, intent, links=""):
        return (plan_line(None, self.RULE) + intent + CREATED_LINE + "\n#901 Status: Todo\n"
                + readback_lines(kind="Requirement", parent=500) + links)

    def test_blockers_under_other_features_are_left_off_and_each_feature_is_linked_once(self):
        result, path = run(self.world(), args=[TITLE, "{body}", "Todo"] + REQUIREMENT + blocked(620, 621, 622))
        self.assertEqual((0, ""), (result.code, result.err))
        intent = cross(620, 500, 600) + cross(621, 500, 600) + cross(622, 500, 601) + NO_BLOCKERS
        self.assertEqual(self.shown(intent, "#500 is blocked by #600\n#500 is blocked by #601\n"), result.out)
        self.assertEqual([create_call(path, kind="Requirement", parent=500)], creates(result))
        self.assertEqual([post(500, 600), post(500, 601)], posts(result))
        self.assertEqual([], result.final["rest_issues"]["901"]["blocked_by"])

    def test_a_same_feature_blocker_given_with_one_under_another_feature_is_removed_too(self):
        result, path = run(self.world(), args=[TITLE, "{body}", "Todo"] + REQUIREMENT + blocked(510, 620))
        self.assertEqual((0, ""), (result.code, result.err))
        self.assertEqual(self.shown(same(510, 500) + cross(620, 500, 600) + NO_BLOCKERS, "#500 is blocked by #600\n"),
                         result.out)
        self.assertEqual([create_call(path, kind="Requirement", parent=500)], creates(result))
        self.assertEqual([post(500, 600)], posts(result))

    def test_a_feature_already_blocked_by_the_other_gets_no_link(self):
        result, _ = run(self.world(blocked_by=(600,)), args=[TITLE, "{body}", "Todo"] + REQUIREMENT + blocked(620))
        self.assertEqual((0, ""), (result.code, result.err))
        self.assertEqual(self.shown(cross(620, 500, 600) + NO_BLOCKERS, "#500 is already blocked by #600\n"),
                         result.out)
        self.assertEqual([], posts(result))

    def test_a_failed_link_names_the_new_issue_and_every_link_still_to_add(self):
        result, _ = run(self.world(fail_issue_write=True), args=[TITLE, "{body}", "Todo"] + REQUIREMENT + blocked(620, 622))
        self.assertEqual(3, result.code, result.err)
        self.assertEqual(self.shown(cross(620, 500, 600) + cross(622, 500, 601) + NO_BLOCKERS), result.out)
        self.assertEqual("new-issue: gh api -X failed (exit 1): fake gh: HTTP 502: Bad Gateway; #901 (%s) was created "
                         "and left open; %s\nnew-issue: %s\n" % (URL, LINK_ADVICE % (500, 600), LINK_ADVICE % (500, 601)),
                         result.err)

    def test_no_link_is_made_when_the_read_back_differs_and_each_one_still_to_add_is_named(self):
        record = issue_record(type={"name": "Requirement"}, parent=500, milestone=None)
        state = self.world()
        state["rest_issues"]["901"] = record
        result, _ = run(state, args=[TITLE, "{body}", "Todo"] + REQUIREMENT + blocked(620, 622))
        self.assertEqual(3, result.code, result.err)
        self.assertEqual(plan_line(None, self.RULE) + cross(620, 500, 600) + cross(622, 500, 601) + NO_BLOCKERS
                         + CREATED_LINE + "\n#901 Status: Todo\n"
                         + readback_lines(kind="Requirement", parent=500, milestone=None), result.out)
        self.assertEqual(differing(("Milestone", "none", "MVP")) + "new-issue: %s\nnew-issue: %s\n"
                         % (LINK_ADVICE % (500, 600), LINK_ADVICE % (500, 601)), result.err)
        self.assertEqual([], posts(result))

    def test_a_failed_read_of_a_blocker_or_of_its_parent_is_exit_3_before_the_create(self):
        for failing in (620, 600):
            with self.subTest(failing=failing):
                result, _ = run(self.world(fail_issue_fields=failing),
                                args=[TITLE, "{body}", "Todo"] + REQUIREMENT + blocked(620))
                self.assertEqual((3, "", "new-issue: gh api graphql failed (exit 1): fake gh: HTTP 502: Bad Gateway\n"),
                                 (result.code, result.out, result.err))
                self.assertEqual([], creates(result))


class LinkNamingTests(BoundaryCase):
    """Every exit after the Created line that makes no Feature link names each link still to add (criteria 3 and 5)."""

    LINKS = "".join("new-issue: %s\n" % (LINK_ADVICE % pair) for pair in ((500, 600), (500, 602)))
    ARGS = [TITLE, "{body}", "Todo"] + REQUIREMENT + blocked(620, 622)

    def world(self, **flags):
        return world((500, "Feature", None, "MVP2"), (600, "Feature", None, "MVP4"), (602, "Feature", None, "MVP2"),
                     (620, "Requirement", 600, "MVP4"), (622, "Requirement", 602, "MVP2"), **flags)

    def assertNamed(self, result, code, err):
        """Exit `code` and exactly `err` on stderr, the links named last, and no link made."""
        self.assertEqual(code, result.code, result.err)
        self.assertEqual(err + self.LINKS, result.err)
        self.assertEqual([], posts(result))

    def test_a_partial_create_names_every_link_still_to_add(self):
        result, _ = run(self.world(fail_issue_create_after_url=True), args=self.ARGS)
        self.assertNamed(result, 3, differing(("Type", "none", "Requirement"), ("Parent", "none", "#500"),
                                              ("Project", "none", "2"), ("Iteration", "none (backlog)", "MVP2"),
                                              ("Status", "none", "Todo")))

    def test_a_partial_create_whose_read_back_matches_still_names_every_link_and_exits_3(self):
        state = self.world(fail_issue_create_after_url=True)
        state["items"].append(dict(fake.item(901, "Todo"), iteration="MVP2"))
        state["rest_issues"]["901"] = issue_record(type={"name": "Requirement"}, parent=500)
        result, _ = run(state, args=self.ARGS)
        self.assertEqual((3, self.LINKS), (result.code, result.err))
        self.assertEqual([], posts(result))

    def test_a_status_refusal_names_every_link_still_to_add(self):
        state = self.world()
        state["rest_issues"]["901"] = typed(901, "Question")
        result, _ = run(state, args=self.ARGS)
        self.assertNamed(result, 2, "Refused: #901 is a Question; set Asked or Resolved.\n")

    def test_a_failed_status_step_names_every_link_still_to_add(self):
        result, _ = run(self.world(raw_error={"item-add": "HTTP 502: Bad Gateway"}), args=self.ARGS)
        self.assertNamed(result, 3, LEFT_OPEN % ("gh project item-add failed (exit 1): HTTP 502: Bad Gateway", "Todo")
                         + "\n")

    def test_a_failed_iteration_set_or_read_back_names_every_link_still_to_add(self):
        reason = "new-issue: gh api graphql failed (exit 1): fake gh: HTTP 502: Bad Gateway"
        for name, flags, checked in (("the Iteration mutation", dict(fail_iteration_mutation=True), "Iteration"),
                                     ("the read-back", dict(fail_issue_fields=901), "every field")):
            with self.subTest(row=name):
                result, _ = run(self.world(**flags), args=self.ARGS)
                self.assertNamed(result, 3, UNCHECKED % (reason, checked) + "\n")


class IterationMoveTests(BoundaryCase):
    """A dependent on a later iteration (criterion 4): nothing is moved, and the move is printed for the product owner."""

    def requirement_world(self):
        return world((500, "Feature", None, "MVP2"), (510, "Requirement", 500, "MVP4"), (511, "Requirement", 500, None),
                     (512, "Requirement", 500, "MVP2"), (513, "Requirement", 500, "MVP1"))

    def test_a_requirement_blocked_by_a_later_requirement_of_its_feature_prints_the_move(self):
        rule = fit("MVP2", "MVP2 0/150", "MVP2")
        rows = [(510, MOVE + "#901 (Requirement, MVP2) is blocked by #510 (Requirement, MVP4): move #901 to MVP4 or "
                            "later, or #510 to MVP2 or earlier\n"),
                (511, MOVE + "#901 (Requirement, MVP2) is blocked by #511 (Requirement, backlog): move #511 to MVP2 "
                            "or earlier, or #901 to the backlog\n"),
                (512, ""), (513, "")]
        for blocker, move in rows:
            with self.subTest(blocker=blocker):
                result, path = run(self.requirement_world(), args=[TITLE, "{body}", "Todo"] + REQUIREMENT
                                   + blocked(blocker))
                self.assertEqual((0, ""), (result.code, result.err))
                # The Feature step moves #500 (in MVP2) to its furthest Requirement's iteration, MVP4 (#510's), first.
                self.assertEqual(plan_line("MVP2", rule) + CREATED_LINE + "\n#901 Status: Todo\n"
                                 + readback_lines(kind="Requirement", parent=500, blockers=(blocker,), iteration="MVP2")
                                 + feature_line(500, "MVP4") + move, result.out)
                self.assertEqual([create_call(path, kind="Requirement", parent=500, blockers=(blocker,))],
                                 creates(result))
                self.assertEqual([mutation("PVTI_added_901", "it_mvp2"),
                                  mutation(fake.item(500)["id"], "it_mvp4")], mutations(result))

    def test_a_requirement_in_the_backlog_blocked_by_a_requirement_in_an_iteration_prints_no_move(self):
        state = world((500, "Feature", None, None), (511, "Requirement", 500, "MVP1"))
        result, _ = run(state, args=[TITLE, "{body}", "Todo"] + REQUIREMENT + blocked(511))
        self.assertEqual((0, ""), (result.code, result.err))
        self.assertEqual(plan_line(None, "Requirement of Feature #500, which has no iteration: backlog") + CREATED_LINE
                         + "\n#901 Status: Todo\n" + readback_lines(kind="Requirement", parent=500, blockers=(511,)),
                         result.out)
        self.assertEqual([], mutations(result))

    def feature_world(self, feature="MVP2", **flags):
        return world((500, "Feature", None, feature), (600, "Feature", None, "MVP4"), (601, "Feature", None, None),
                     (602, "Feature", None, "MVP2"), (620, "Requirement", 600, "MVP4"),
                     (621, "Requirement", 601, None), (622, "Requirement", 602, "MVP2"), **flags)

    def test_a_feature_blocked_by_a_later_feature_prints_the_move_and_moves_nothing(self):
        rule = fit("MVP2", "MVP2 0/150", "MVP2")
        rows = [(620, 600, MOVE + "#500 (Feature, MVP2) is blocked by #600 (Feature, MVP4): move #500 to MVP4 or later, "
                                  "or #600 to MVP2 or earlier\n"),
                (621, 601, MOVE + "#500 (Feature, MVP2) is blocked by #601 (Feature, backlog): move #601 to MVP2 or "
                                  "earlier, or #500 to the backlog\n"),
                (622, 602, "")]
        for blocker, other, move in rows:
            with self.subTest(blocker=blocker):
                result, _ = run(self.feature_world(), args=[TITLE, "{body}", "Todo"] + REQUIREMENT
                                + blocked(blocker))
                self.assertEqual((0, ""), (result.code, result.err))
                # #500 is already in MVP2, its furthest Requirement's, so the Feature step leaves it (unchanged).
                self.assertEqual(plan_line("MVP2", rule) + cross(blocker, 500, other) + NO_BLOCKERS + CREATED_LINE
                                 + "\n#901 Status: Todo\n" + readback_lines(kind="Requirement", parent=500,
                                                                             iteration="MVP2")
                                 + feature_line(500, "MVP2", True) + "#500 is blocked by #%d\n" % other + move,
                                 result.out)
                self.assertEqual([mutation("PVTI_added_901", "it_mvp2")], mutations(result))

    def test_a_feature_in_the_current_iteration_blocked_by_a_later_feature_prints_the_move(self):
        # The Requirement goes to current + 1 (MVP2), the Feature step moves #500 there, and the move line shows #500 as
        # read before the create (MVP1).
        placed = rule("Requirement of Feature #500: the Feature's iteration MVP1 is not after the current one: current "
                      "(MVP1) + 1", "MVP2 0/150", "MVP2")
        result, _ = run(self.feature_world("MVP1"), args=[TITLE, "{body}", "Todo"] + REQUIREMENT + blocked(620))
        self.assertEqual((0, ""), (result.code, result.err))
        self.assertEqual(plan_line("MVP2", placed) + cross(620, 500, 600) + NO_BLOCKERS + CREATED_LINE
                         + "\n#901 Status: Todo\n" + readback_lines(kind="Requirement", parent=500, iteration="MVP2")
                         + feature_line(500, "MVP2") + "#500 is blocked by #600\n" + MOVE
                         + "#500 (Feature, MVP1) is blocked by #600 (Feature, MVP4): move #500 to MVP4 or later, or "
                         "#600 to MVP1 or earlier\n", result.out)
        self.assertEqual([mutation("PVTI_added_901", "it_mvp2"), mutation(fake.item(500)["id"], "it_mvp2")],
                         mutations(result))

    def test_a_feature_already_blocked_by_a_later_feature_prints_the_move_again(self):
        state = world((500, "Feature", None, "MVP1", (600,)), (600, "Feature", None, "MVP4"),
                      (620, "Requirement", 600, "MVP4"))
        result, _ = run(state, args=[TITLE, "{body}", "Todo"] + REQUIREMENT + blocked(620))
        self.assertEqual((0, ""), (result.code, result.err))
        self.assertIn("#500 is already blocked by #600\n" + MOVE + "#500 (Feature, MVP1) is blocked by #600 (Feature, "
                      "MVP4): move #500 to MVP4 or later, or #600 to MVP1 or earlier\n", result.out)
        self.assertEqual([], posts(result))

    def test_a_link_made_or_already_there_prints_its_move_before_a_later_link_fails(self):
        move = (MOVE + "#500 (Feature, MVP1) is blocked by #600 (Feature, MVP4): move #500 to MVP4 or later, or #600 to "
                "MVP1 or earlier\n")
        failure = ("new-issue: gh api -X failed (exit 1): fake gh: HTTP 502: Bad Gateway; #901 (%s) was created and "
                   "left open; %s\nnew-issue: %s\n" % (URL, LINK_ADVICE % (500, 602), LINK_ADVICE % (500, 603)))
        for name, linked, line, made in (("made", (), "#500 is blocked by #600\n", [post(500, 600)]),
                                         ("already there", (600,), "#500 is already blocked by #600\n", [])):
            with self.subTest(link=name):
                state = world((500, "Feature", None, "MVP1", linked), (600, "Feature", None, "MVP4"),
                              (602, "Feature", None, "MVP4"), (603, "Feature", None, "MVP4"),
                              (620, "Requirement", 600, "MVP4"), (622, "Requirement", 602, "MVP4"),
                              (623, "Requirement", 603, "MVP4"), fail_link_when_linked=True)
                result, _ = run(state, args=[TITLE, "{body}", "Todo"] + REQUIREMENT + blocked(620, 622, 623))
                self.assertEqual((3, failure), (result.code, result.err))
                self.assertTrue(result.out.endswith(line + move), result.out)
                self.assertEqual(made + [post(500, 602)], posts(result))

    def test_a_new_feature_blocked_by_a_later_feature_prints_no_move(self):
        # A guard, not red evidence: a new Feature is always in the backlog, so it never depends on a later one.
        result, _ = run(world((600, "Feature", None, "MVP4")), args=[TITLE, "{body}", "Todo"] + FEATURE + blocked(600))
        self.assertEqual((0, ""), (result.code, result.err))
        self.assertEqual(CREATED + "\n#901 Status: Todo\n" + readback_lines(blockers=(600,)), result.out)


class GoingForwardTests(BoundaryCase):
    """No audit or fix of existing cross-boundary blockers (criterion 6): the calls are exactly the reads, the create,
    the new issue's own writes and the one link."""

    def test_only_the_new_issue_and_the_one_link_are_read_or_written(self):
        state = world((500, "Feature", None, None), (510, "Requirement", 500, None, (620,)),
                      (600, "Feature", None, None), (620, "Requirement", 600, None))
        result, path = run(state, args=[TITLE, "{body}", "Todo"] + REQUIREMENT + blocked(620))
        self.assertEqual((0, ""), (result.code, result.err))
        # #2314: edit_issue.link reads both issues before its write and confirms the link afterward.
        self.assertEqual([VALIDATE, PROJECT_READ, fields_read(500), fields_read(620), fields_read(600),
                          ITERATION_FIELD, create_call(path, kind="Requirement", parent=500), question_read(901),
                          ITEM_READ, ADD, fake.edit_call("PVTI_added_901", "Todo"), ITEM_READ, fields_read(901),
                          ["api", "repos/DiscipledChurch/multipli/issues/500"],
                          ["api", "repos/DiscipledChurch/multipli/issues/600"], fields_read(500), fields_read(600),
                          post(500, 600), listing(500)],
                         issue_calls(result.calls))
        self.assertEqual([620], result.final["rest_issues"]["510"]["blocked_by"])
        self.assertFalse([call for call in issue_calls(result.calls) if "510" in json.dumps(call)])


class DocumentationTests(unittest.TestCase):
    """The usage and issue-tracker docs describe the new arguments (criterion 5): new-issue.sh's header, new_issue.py's
    docstring and USAGE, and the Commands section of .process/project/issue-tracker.md."""

    ARGUMENTS = ("--kind", "--milestone", "--label", "--parent", "--blocked-by", "--tasks")

    def test_each_document_names_every_new_argument(self):
        sys.path.insert(0, os.path.dirname(os.path.abspath(script)))
        import new_issue
        root = os.path.abspath(os.path.join(here, "..", "..", ".."))
        with open(script, encoding="utf-8") as f:
            header = f.read().split("exec ")[0]
        with open(os.path.join(root, ".process", "project", "issue-tracker.md"), encoding="utf-8") as f:
            tracker = f.read().split("## Status")[0]
        documents = {"new-issue.sh's header": header, "new_issue.py's docstring": new_issue.__doc__,
                     "new_issue.py's usage": new_issue.usage(), "issue-tracker.md's Commands": tracker}
        for name, text in documents.items():
            for argument in self.ARGUMENTS:
                with self.subTest(document=name, argument=argument):
                    self.assertIn(argument, text)

    RULES = ("stream:security", "debt", "current + 1", "current + 2", "current + 3", "past the last", "never supplied",
             "Feature")

    def test_each_document_states_the_placement_rules(self):
        # #2335: the iteration is computed from the kind, labels and parent; the docs name every rule and the limit.
        new_issue = loaded()
        root = os.path.abspath(os.path.join(here, "..", "..", ".."))
        with open(script, encoding="utf-8") as f:
            header = f.read().split("exec ")[0]
        with open(os.path.join(root, ".process", "project", "issue-tracker.md"), encoding="utf-8") as f:
            tracker = f.read().split("## Status")[0]
        documents = {"new-issue.sh's header": header, "new_issue.py's docstring": new_issue.__doc__,
                     "issue-tracker.md's Commands": tracker}
        for name, text in documents.items():
            for rule in self.RULES:
                with self.subTest(document=name, rule=rule):
                    self.assertIn(rule, " ".join(text.split()))

    CAPACITY_WORDS = ("capacity", "tracker.iterationTaskCap", "open and closed", "at or after", "room", "full",
                      "never refused", "furthest Requirement")

    BOUNDARY_WORDS = ("same Requirement", "same Feature", "remove --blocked-by", "blocks Feature", "Needed move",
                      "by hand on the project")

    def test_the_header_and_docstring_state_the_boundary_rule_and_the_needed_move(self):
        # #2338: a Task is blocked only by a Task under the same Requirement, a Requirement by one under the same
        # Feature (else its Feature is blocked), and a later-iteration dependency prints the move.
        new_issue = loaded()
        with open(script, encoding="utf-8") as f:
            header = f.read().split("exec ")[0]
        for name, text in {"new-issue.sh's header": header, "new_issue.py's docstring": new_issue.__doc__}.items():
            for word in self.BOUNDARY_WORDS:
                with self.subTest(document=name, word=word):
                    self.assertIn(word, " ".join(text.split()))

    def test_each_document_states_the_capacity_rule(self):
        # #2335 criterion 6: the per-iteration Task cap, how it is counted, where a Requirement goes and what is exempt.
        new_issue = loaded()
        root = os.path.abspath(os.path.join(here, "..", "..", ".."))
        with open(script, encoding="utf-8") as f:
            header = f.read().split("exec ")[0]
        with open(os.path.join(root, ".process", "project", "issue-tracker.md"), encoding="utf-8") as f:
            tracker = f.read().split("## Status")[0]
        documents = {"new-issue.sh's header": header, "new_issue.py's docstring": new_issue.__doc__,
                     "issue-tracker.md's Commands": tracker}
        for name, text in documents.items():
            for word in self.CAPACITY_WORDS:
                with self.subTest(document=name, word=word):
                    self.assertIn(word, " ".join(text.split()))
        for name, text in documents.items():
            with self.subTest(document=name, word="no 150"):
                self.assertNotIn("150", text)

    def test_the_issue_tracker_says_to_create_issues_only_with_the_script(self):
        root = os.path.abspath(os.path.join(here, "..", "..", ".."))
        with open(os.path.join(root, ".process", "project", "issue-tracker.md"), encoding="utf-8") as f:
            tracker = f.read().split("## Status")[0]
        self.assertIn("Create issues only with `.claude/scripts/new-issue.sh`", " ".join(tracker.split()))

    def test_the_architect_coaching_gives_the_new_usage(self):
        root = os.path.abspath(os.path.join(here, "..", "..", ".."))
        with open(os.path.join(root, ".coaching", "application-architect.md"), encoding="utf-8") as f:
            coaching = " ".join(f.read().split())
        self.assertNotIn("<title> <body-file> <Todo|Planned>` in that order", coaching)
        self.assertTrue("--kind" in coaching or ".process/project/issue-tracker.md" in coaching)


ROOT = os.path.abspath(os.path.join(here, "..", "..", ".."))
# The required sections of each kind (#2313): Feature and Requirement as feature.yml, Bug as bug.yml's required fields.
REQUIRED = {
    "Feature": ["Outcome", "Acceptance criteria"],
    "Requirement": ["Outcome", "Acceptance criteria"],
    "Task": ["Outcome", "Acceptance criteria", "Area", "Context"],
    "Bug": ["What happened", "Steps to reproduce", "Expected behavior", "Actual behavior"],
    "Question": ["Question", "Why it matters", "Options", "Synthetic example", "What it blocks",
                 "Earlier product-owner words", "Context"],
}


def template_path(kind):
    return os.path.join(ROOT, ".process", "templates", kind.lower() + "-issue.md")


def template_text(kind):
    with open(template_path(kind), encoding="utf-8") as f:
        return f.read()


def fenced_headings(text):
    """The `### ` headings inside the template's first ```markdown block, in order."""
    block = text.split("```markdown\n", 1)[1].split("\n```", 1)[0]
    return [line[4:].strip() for line in block.splitlines() if line.startswith("### ")]


# Each kind's Status and options for a run under the parent #500 (a Feature and a Bug have none).
KIND_ARGS = {"Feature": ("Todo", FEATURE),
             "Requirement": ("Todo", ["--kind", "Requirement", "--milestone", "MVP", "--label", "enhancement",
                                      "--parent", "500"]),
             "Task": ("Todo", TASK),
             "Bug": ("Todo", ["--kind", "Bug", "--milestone", "MVP", "--label", "debt"]),
             "Question": ("Asked", QUESTION)}


def body_for(kind, drop=(), fill=None):
    """A complete body of the kind in its template's section order, without the sections in `drop`, with the content
    `fill` gives for a section instead of its own (a blank content leaves just the heading); a Question's answer is
    blank, as the template says."""
    fill = fill or {}
    text = {"Acceptance criteria": GOOD_CRITERION + "\n\n" + TICK, "Context": "- Parent: #500\n- Lane: Standard",
            "Product owner's answer": ""}
    parts = []
    for name in fenced_headings(template_text(kind)):
        if name not in drop:
            content = fill.get(name, text.get(name, "Synthetic %s text." % name.lower()))
            parts.append("### %s\n\n%s\n" % (name, content) if content else "### %s\n" % name)
    return "\n".join(parts)


class TemplateTests(NewIssueCase):
    """The per-kind templates under .process/templates/ (#2313 criterion 1): one file per kind, each naming its
    required sections."""

    def test_each_kind_has_a_template_that_names_its_required_sections(self):
        for kind, required in REQUIRED.items():
            with self.subTest(kind=kind):
                self.assertTrue(os.path.isfile(template_path(kind)), "no file " + template_path(kind))
                text = template_text(kind)
                line = next((l for l in text.splitlines() if l.startswith("Required sections:")), None)
                self.assertIsNotNone(line, "no `Required sections:` line")
                named = [name.strip() for name in line[len("Required sections:"):].split(";")]
                self.assertEqual(required, named)
                headings = iter(fenced_headings(text))
                self.assertTrue(all(name in headings for name in named),
                                "the required sections are not an ordered subsequence of the fenced headings")

    def test_no_template_has_a_may_be_empty_line(self):
        for kind in REQUIRED:
            with self.subTest(kind=kind):
                self.assertFalse([l for l in template_text(kind).splitlines() if l.startswith("May be empty:")])

    def test_a_question_is_checked_against_question_issue_md(self):
        with tempfile.TemporaryDirectory(prefix="new-issue-templates-") as folder:
            for kind in REQUIRED:
                shutil.copy(template_path(kind), folder)
            path = os.path.join(folder, "question-issue.md")
            with open(path, encoding="utf-8") as f:
                original = f.read()
            text = original.replace("Earlier product-owner words; Context", "Earlier product-owner words; Extra; Context")
            text = text.replace("### Context", "### Extra\n\n<Extra.>\n\n### Context")
            self.assertNotEqual(original, text)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            question = body_for("Question")
            extra = question.replace("### Context", "### Extra\n\nSynthetic extra text.\n\n### Context")
            rows = {"a Question without the added section": (question, "Asked", QUESTION, False),
                    "a Question with it": (extra, "Asked", QUESTION, True),
                    "a Feature, whose template is unchanged": (body_for("Feature"), "Todo", FEATURE, True)}
            for name, (body, status, options, created) in rows.items():
                with self.subTest(body=name):
                    refusing = unittest.mock.Mock(return_value=0)
                    code, out, err = in_process(body=body, status=status, options=options, refusing=refusing,
                                                TEMPLATES=folder)
                    if created:
                        self.assertEqual((0, ""), (code, err))
                        refusing.assert_called_once()
                    else:
                        self.assertEqual(2, code, err)
                        self.assertIn('body is missing section "### Extra"', err)
                        refusing.assert_not_called()

    def test_a_body_missing_a_required_section_is_refused_before_any_gh_call(self):
        for kind, required in REQUIRED.items():
            status, options = KIND_ARGS[kind]
            for name in required:
                with self.subTest(kind=kind, missing=name):
                    result, _ = run(new(rest_issues=known()), args=[TITLE, "{body}", status] + options,
                                    body=body_for(kind, drop=(name,)))
                    self.assertRefused(result, 'body is missing section "### %s"' % name)
            with self.subTest(kind=kind, body="a complete body"):
                text = body_for(kind)
                state = (asked if kind == "Question" else new)(rest_issues=requirement())
                result, _ = run(state, args=[TITLE, "{body}", status] + options, body=text)
                self.assertEqual((0, ""), (result.code, result.err))
                prefix = "<!-- process-task:"+"a"*48+" -->\n\n" if kind == "Task" else ""
                self.assertEqual(prefix+text, result.final["new_issue"]["body"])


# The paragraph that follows a Task's criteria, word for word (#2313 criterion 2).
TICK = ("The developer implements these criteria and does not tick them. QA ticks a box only after "
        "independently validating that criterion; an unticked box means not validated.")
GOOD_CRITERION = "- [ ] 1. Given a state, when an action, then a result."


def task_body(criteria=(GOOD_CRITERION,), tick=TICK, section=True):
    """A complete Task body whose Acceptance criteria section holds `criteria` (one per line) and then `tick`."""
    criteria_section = ""
    if section:
        criteria_section = ("### Acceptance criteria\n\n" + "\n".join(criteria) + ("\n\n" + tick if tick else "")
                            + "\n\n")
    return ("### Outcome\n\nAs a developer, I want a thing, so that it works.\n\n" + criteria_section
            + "### Area\n\ntooling\n\n### Context\n\n- Parent: #500\n- Lane: Standard\n")


class TaskCriteriaTests(NewIssueCase):
    """A Task's Acceptance criteria are numbered unticked `- [ ] n. Given ..., when ..., then ...` checkboxes followed
    by the ticking paragraph word for word (#2313 criterion 2); a refusal makes no gh call."""

    RULE = '"- [ ] %d. Given ..., when ..., then ..."'
    TICKING = ("body must end the acceptance criteria with the ticking paragraph of .process/templates/task-issue.md, "
               "word for word")

    def test_a_task_body_needs_numbered_given_when_then_checkboxes_and_the_ticking_paragraph(self):
        wrong = {
            "a ticked box": ((["- [x] 1. Given a, when b, then c."],), "body criterion 1 must be " + self.RULE % 1),
            "a bullet with no box": ((["- 1. Given a, when b, then c."],), "body criterion 1 must be " + self.RULE % 1),
            "a number out of order": ((["- [ ] 1. Given a, when b, then c.", "- [ ] 3. Given a, when b, then c."],),
                                      "body criterion 2 must be " + self.RULE % 2),
            "no then": ((["- [ ] 1. Given a, when b."],), "body criterion 1 must be " + self.RULE % 1),
            "no when": ((["- [ ] 1. Given a, then c."],), "body criterion 1 must be " + self.RULE % 1),
            "no given": ((["- [ ] 1. It works."],), "body criterion 1 must be " + self.RULE % 1),
            "no criteria": (([],), "body criterion 1 must be " + self.RULE % 1),
            "no ticking paragraph": (((GOOD_CRITERION,), ""), self.TICKING),
            "a ticking paragraph changed by a word": (((GOOD_CRITERION,), TICK.replace("only after", "after")),
                                                      self.TICKING),
            "no criteria section": (((), TICK, False), 'body is missing section "### Acceptance criteria"')}
        for name, (arguments, message) in wrong.items():
            with self.subTest(body=name):
                result, _ = run(new(rest_issues=known()), args=[TITLE, "{body}", "Todo"] + TASK,
                                body=task_body(*arguments))
                self.assertRefused(result, message)
        with self.subTest(body="a complete body"):
            text = task_body((GOOD_CRITERION, "- [ ] 2. Given a state, when an action, then another result."))
            result, _ = run(new(rest_issues=requirement()), args=[TITLE, "{body}", "Todo"] + TASK, body=text)
            self.assertEqual((0, ""), (result.code, result.err))
            self.assertEqual("<!-- process-task:"+"a"*48+" -->\n\n"+text, result.final["new_issue"]["body"])

    def test_prose_and_criterion_lines_without_the_checkbox_prefix_are_refused_naming_the_criterion(self):
        prose = "Given a state, when an action, then a result."
        wrong = {
            "a section of one paragraph and no ticking paragraph": (((prose,), ""), 1),
            "a paragraph where the checkboxes belong": (((prose,),), 1),
            "a numbered line with no bullet and no box": ((["1. Given a, when b, then c."],), 1),
            "a star bullet": ((["* [ ] 1. Given a, when b, then c."],), 1),
            "no space after the box": ((["- [ ]1. Given a, when b, then c."],), 1),
            "a parenthesis for the dot": ((["- [ ] 1) Given a, when b, then c."],), 1),
            "a box with no bullet": ((["[ ] 1. Given a, when b, then c."],), 1),
            "a number with a leading zero": ((["- [ ] 01. Given a, when b, then c."],), 1),
            "a line without the prefix after a valid criterion": ((["- [ ] 1. Given a, when b, then c.",
                                                                    "2. Given a, when b, then c."],), 2),
            "prose in a paragraph of its own after a valid criterion": ((["- [ ] 1. Given a, when b, then c.", "",
                                                                          "Some prose."],), 2)}
        for name, (arguments, number) in wrong.items():
            with self.subTest(body=name):
                result, _ = run(new(rest_issues=known()), args=[TITLE, "{body}", "Todo"] + TASK,
                                body=task_body(*arguments))
                self.assertRefused(result, "body criterion %d must be " % number + self.RULE % number)


class BodyTests(NewIssueCase):
    """The order of a body's sections and the read-back of the created body (#2313 criterion 4)."""

    def test_a_body_with_sections_out_of_template_order_is_refused_before_any_gh_call(self):
        for kind in REQUIRED:
            status, options = KIND_ARGS[kind]
            names = fenced_headings(template_text(kind))
            parts = body_for(kind).split("### ")[1:]
            parts[-2], parts[-1] = parts[-1], parts[-2]
            with self.subTest(kind=kind):
                result, _ = run(new(rest_issues=known()), args=[TITLE, "{body}", status] + options,
                                body="".join("### " + part for part in parts))
                self.assertRefused(result, 'body section "### %s" is out of order; the template\'s order is %s'
                                   % (names[-2], ", ".join(names)))

    def test_a_template_section_that_appears_twice_is_refused_before_any_gh_call(self):
        rows = {kind: (kind, "Synthetic repeated text.") for kind in REQUIRED}
        rows["Task, a second Acceptance criteria that breaks the rules"] = ("Task", "- [x] 99. Not Given/when/then.")
        for name, (kind, repeated) in rows.items():
            status, options = KIND_ARGS[kind]
            parts = body_for(kind).split("### ")[1:]
            heading = parts[1].split("\n", 1)[0]
            parts.insert(2, "%s\n\n%s\n\n" % (heading, repeated))
            with self.subTest(body=name):
                result, _ = run(new(rest_issues=known()), args=[TITLE, "{body}", status] + options,
                                body="".join("### " + part for part in parts))
                self.assertRefused(result, 'body section "### %s" appears more than once' % heading)

    def test_the_read_back_confirms_the_created_body(self):
        result, _ = run(new(rest_issues=known()))
        self.assertEqual((0, ""), (result.code, result.err))
        self.assertTrue(result.out.endswith("#901 Milestone: MVP\n#901 Body: matches the body file\n"), result.out)

    def test_a_read_back_body_that_differs_exits_3_naming_Body(self):
        result, _ = run(new(rest_issues=known(), read_back_body="Another body."))
        self.assertEqual(3, result.code, result.err)
        self.assertIn("#901 Body: 13 characters\n", result.out)
        self.assertEqual(["new-issue: #901 (%s) Body is 13 characters, expected %d characters" % (URL, len(BODY.strip())),
                          "new-issue: #901 (%s) was created and left open; edit Body on the issue (set-status.sh "
                          "finishes only the Status) and never rerun new-issue.sh after a Created line" % URL],
                         result.err.splitlines())


class EmptySectionTests(NewIssueCase):
    """A required section that is present but empty is refused and named, with no exception (#2313 criterion 5). Empty
    is a blank content, only HTML comments, or entirely `<...>` placeholders."""

    EMPTY = {"blank": "", "a comment": "<!-- nothing yet -->", "a placeholder": "<The outcome.>",
             "placeholders": "<first>\n\n<second>"}

    def test_a_required_section_present_but_empty_is_refused_and_named(self):
        for kind, required in REQUIRED.items():
            for name in required:
                for how, content in self.EMPTY.items():
                    with self.subTest(kind=kind, section=name, content=how):
                        code, err, refusing = self.run_body(kind, body_for(kind, fill={name: content}))
                        self.assertEqual(2, code, err)
                        self.assertIn('body section "### %s" is empty' % name, err)
                        refusing.assert_not_called()

    def test_an_optional_section_may_be_left_out_or_empty_and_real_text_with_an_inline_placeholder_is_accepted(self):
        answer = "Product owner's answer"
        rows = {"a Question's answer left out": ("Question", {}, (answer,)),
                "a Question's answer left empty": ("Question", {}, ()),
                "a Question's answer as a comment": ("Question", {answer: "<!-- none -->"}, ()),
                "an inline placeholder in real text": ("Feature", {"Outcome": "A list of <T> values."}, ())}
        for name, (kind, fill, drop) in rows.items():
            with self.subTest(body=name):
                code, err, refusing = self.run_body(kind, body_for(kind, drop=drop, fill=fill))
                self.assertEqual((0, ""), (code, err))
                refusing.assert_called_once()

    def test_comments_are_read_as_the_section_finder_reads_them(self):
        refused = {"an unclosed comment": "<!-- pending", "an unclosed comment over lines": "<!-- pending\nmore pending",
                   "an empty comment": "<!-->", "another empty comment": "<!--->"}
        for name, content in refused.items():
            with self.subTest(refused=name):
                code, err, refusing = self.run_body("Feature", body_for("Feature", fill={"Acceptance criteria": content}))
                self.assertEqual(2, code, err)
                self.assertIn('body section "### Acceptance criteria" is empty', err)
                refusing.assert_not_called()
        accepted = {"real text between empty and closed comments": "<!-->Ship validation.<!-- internal -->",
                    "real text after the other empty comment": "<!--->Ship validation.",
                    "real text between closed comments": "<!-- a -->Ship validation.<!-- b -->"}
        for name, content in accepted.items():
            with self.subTest(accepted=name):
                code, err, refusing = self.run_body("Feature", body_for("Feature", fill={"Outcome": content}))
                self.assertEqual((0, ""), (code, err))
                refusing.assert_called_once()

    def test_a_may_be_empty_line_does_not_exempt_a_required_section(self):
        with tempfile.TemporaryDirectory(prefix="new-issue-templates-") as folder:
            for kind in REQUIRED:
                shutil.copy(template_path(kind), folder)
            path = os.path.join(folder, "feature-issue.md")
            with open(path, encoding="utf-8") as f:
                original = f.read()
            with open(path, "w", encoding="utf-8") as f:
                f.write(original.replace("\n```markdown\n", "\nMay be empty: Outcome\n\n```markdown\n", 1))
            code, _, err = in_process(body=body_for("Feature", fill={"Outcome": ""}),
                                      refusing=unittest.mock.Mock(return_value=0),
                                      TEMPLATES=folder)
            self.assertEqual(2, code, err)
            self.assertIn('body section "### Outcome" is empty', err)


def template_placeholder(kind, name):
    """The placeholder text the kind's template holds under the section `name`, as the template gives it."""
    block = template_text(kind).split("```markdown\n", 1)[1].split("\n```", 1)[0]
    part = next(part for part in block.split("### ") if part.startswith(name + "\n"))
    return part.split("\n", 1)[1].strip()


class MarkupTests(NewIssueCase):
    """What counts as a heading and as empty when the body has fences, comments and nested placeholders (#2313, the
    review of PR #2417)."""

    REAL = "### Outcome\n\nSynthetic outcome.\n\n### Acceptance criteria\n\nSynthetic criteria.\n"

    def test_headings_inside_a_fence_or_a_comment_are_not_sections(self):
        rows = {"a tilde fence": "~~~\n%s~~~\n", "a backtick fence that a shorter run doesn't close": "````\n```\n%s````\n",
                "an HTML comment": "<!--\n%s-->\n"}
        for name, wrapper in rows.items():
            with self.subTest(headings=name):
                code, err, refusing = self.run_body("Feature", wrapper % self.REAL)
                self.assertEqual(2, code, err)
                self.assertIn('body is missing section "### Outcome"', err)
                refusing.assert_not_called()

    def test_headings_after_a_closed_fence_or_comment_are_sections(self):
        rows = {"a backtick fence closed by a longer run": "```\ncode\n````\n", "a tilde fence": "~~~\ncode\n~~~\n",
                "a closed comment": "<!-- a note -->\n", "a comment closed on a later line": "<!--\na note\n-->\n",
                "a line of inline code, which opens no fence": "```code``` is inline code\n",
                "a fence opener inside a comment": "<!--\n```\n-->\n",
                "a comment opener inside a fence": "```\n<!--\n```\n"}
        for name, before in rows.items():
            with self.subTest(before=name):
                code, err, refusing = self.run_body("Feature", before + self.REAL)
                self.assertEqual((0, ""), (code, err))
                refusing.assert_called_once()

    def test_a_comment_delimiter_in_a_code_span_or_escaped_opens_no_comment(self):
        rows = {"an opener in a code span": "Document the `<!--` marker.",
                "an opener escaped as literal text": "Document the \\<!-- marker.",
                "an opener in a double-backtick span": "Use ``<!-- `x` `` to open one.",
                "an opener and a closer in code spans": "Write `<!--` to open and `-->` to close.",
                "an opener in a span that a longer run doesn't close": "Use `` x ``` <!-- y `` here.",
                "an opener in a span that a longer run inside doesn't close": "Use `a ``` b <!-- c ` d here."}
        for name, outcome in rows.items():
            with self.subTest(outcome=name):
                code, err, refusing = self.run_body("Feature", body_for("Feature", fill={"Outcome": outcome}))
                self.assertEqual((0, ""), (code, err))
                refusing.assert_called_once()

    def test_a_comment_opener_outside_a_code_span_or_an_escape_opens_a_comment(self):
        rows = {"after a stray backtick": "A stray ` <!--\n%s-->\n", "after a closed span with a backtick in it": "`` ` `` <!--\n%s-->\n",
                "after an escaped backslash": "A path\\\\<!--\n%s-->\n"}
        for name, wrapper in rows.items():
            with self.subTest(opener=name):
                code, err, refusing = self.run_body("Feature", wrapper % self.REAL)
                self.assertEqual(2, code, err)
                self.assertIn('body is missing section "### Outcome"', err)
                refusing.assert_not_called()

    def test_an_empty_comment_closes_at_once_and_hides_no_heading(self):
        rows = {"<!-->": "A note <!--> here.", "<!--->": "A note <!---> here.",
                "<!--> at the end of a line": "A note <!-->", "<!---> at the end of a line": "A note <!--->",
                "<!--> before a real comment": "A note <!--> and <!-- a comment --> here."}
        for name, outcome in rows.items():
            with self.subTest(outcome=name):
                code, err, refusing = self.run_body("Feature", body_for("Feature", fill={"Outcome": outcome}))
                self.assertEqual((0, ""), (code, err))
                refusing.assert_called_once()

    def test_a_comment_that_is_not_an_empty_one_stays_open_to_its_closer(self):
        rows = {"<!--, then a closer on a later line": "<!--\n%s-->\n", "<!---, then a closer on a later line": "<!---\n%s-->\n",
                "<!----, a comment that closes on the next line": "<!----\n%s-->\n",
                "<!-- a note --> before it opens": "<!-- a note --> <!--\n%s-->\n"}
        for name, wrapper in rows.items():
            with self.subTest(opener=name):
                code, err, refusing = self.run_body("Feature", wrapper % self.REAL)
                self.assertEqual(2, code, err)
                self.assertIn('body is missing section "### Outcome"', err)
                refusing.assert_not_called()

    def test_a_comment_only_section_split_by_a_heading_is_empty(self):
        body = "### Outcome\n\n<!--\n### Notes\n-->\n\n### Acceptance criteria\n\nSynthetic criteria.\n"
        code, err, refusing = self.run_body("Feature", body)
        self.assertEqual(2, code, err)
        self.assertIn('body section "### Outcome" is empty', err)
        refusing.assert_not_called()

    def test_the_nested_placeholders_of_the_question_template_are_empty(self):
        for name in ("What it blocks", "Earlier product-owner words"):
            with self.subTest(unchanged=name):
                placeholder = template_placeholder("Question", name)
                self.assertIn("<", placeholder[1:])
                code, err, refusing = self.run_body("Question", body_for("Question", fill={name: placeholder}))
                self.assertEqual(2, code, err)
                self.assertIn('body section "### %s" is empty' % name, err)
                refusing.assert_not_called()

    def test_real_text_with_angle_brackets_is_not_empty(self):
        for text in ("A list of <T> values.", "Blocks <#12> and <#13>.", "<T> is a type", "<a> and <b <c>> text",
                     ">x<", "<unclosed", "a < b"):
            with self.subTest(real=text):
                code, err, refusing = self.run_body("Feature", body_for("Feature", fill={"Outcome": text}))
                self.assertEqual((0, ""), (code, err))
                refusing.assert_called_once()


class KindTests(NewIssueCase):
    """The valid kinds are the kinds that have a template (#2313 criterion 6): a kind with no template, like an
    unknown one, is refused naming the kinds that have one."""

    def test_the_usage_lists_the_kinds_that_have_a_template(self):
        with tempfile.TemporaryDirectory(prefix="new-issue-templates-") as folder:
            for kind in REQUIRED:
                if kind != "Bug":
                    shutil.copy(template_path(kind), folder)
            rows = {"beside a refused kind": ("Todo", ["--kind", "Epic", "--milestone", "MVP", "--label", "debt"]),
                    "beside a malformed command line": ("Bogus", FEATURE)}
            for name, (status, options) in rows.items():
                with self.subTest(usage=name):
                    code, out, err = in_process(status=status, options=options, TEMPLATES=folder)
                    self.assertIn(code, (1, 2))
                    self.assertIn(USAGE.replace("Feature|Requirement|Task|Bug|Question",
                                                "Feature|Requirement|Task|Question"), err)
                    self.assertNotIn("Bug", err)

    def test_a_kind_without_a_template_is_refused_listing_the_kinds_that_have_one(self):
        with tempfile.TemporaryDirectory(prefix="new-issue-templates-") as folder:
            for kind in REQUIRED:
                if kind != "Bug":
                    shutil.copy(template_path(kind), folder)
            rows = {"a kind whose template is missing": ["--kind", "Bug", "--milestone", "MVP", "--label", "debt"],
                    "an unknown kind": ["--kind", "Epic", "--milestone", "MVP", "--label", "debt"]}
            for name, options in rows.items():
                with self.subTest(kind=name):
                    refusing = unittest.mock.Mock(return_value=0)
                    code, out, err = in_process(options=options, refusing=refusing, check_body=unittest.mock.Mock(),
                                                TEMPLATES=folder)
                    self.assertEqual(2, code, err)
                    self.assertIn("new-issue: --kind %s is not one of Feature, Requirement, Task, Question\n"
                                  % options[1], err)
                    refusing.assert_not_called()
        with self.subTest(kind="Bug, with every template present"):
            refusing = unittest.mock.Mock(return_value=0)
            code, out, err = in_process(options=KIND_ARGS["Bug"][1], refusing=refusing, check_body=unittest.mock.Mock())
            self.assertEqual((0, ""), (code, err))
            refusing.assert_called_once()

    def test_the_kind_check_refuses_before_any_body_check_reads_a_template(self):
        with tempfile.TemporaryDirectory(prefix="new-issue-templates-") as folder:
            for kind in REQUIRED:
                if kind != "Bug":
                    shutil.copy(template_path(kind), folder)
            for kind in ("Bug", "Epic"):
                options = ["--kind", kind, "--milestone", "MVP", "--label", "debt"]
                with self.subTest(kind=kind, check="a recording check_body"):
                    check_body = unittest.mock.Mock()
                    code, out, err = in_process(options=options, refusing=unittest.mock.Mock(return_value=0),
                                                check_body=check_body, TEMPLATES=folder)
                    self.assertEqual(2, code, err)
                    check_body.assert_not_called()
                with self.subTest(kind=kind, check="the real check_body, with no template for Bug"):
                    code, out, err = in_process(options=options, refusing=unittest.mock.Mock(return_value=0),
                                                TEMPLATES=folder)
                    self.assertEqual(2, code, err)
                    self.assertIn("new-issue: --kind %s is not one of Feature, Requirement, Task, Question\n" % kind,
                                  err)


class LaneTests(NewIssueCase):
    """A Task body keeps exactly one `Lane:` line on its own, with a valid lane name first, as delivery_check's LANE
    reads it (#2313 criterion 7)."""

    RULE = ('body must have exactly one Lane line on its own, with the lane name first: '
            '"- Lane: Trivial|Standard|High"')
    ACCEPTED = {"a bullet": ("- Lane: Standard", "Standard"), "no bullet": ("Lane: High", "High"),
                "a star bullet": ("* Lane: Trivial", "Trivial"),
                "trailing text": ("- Lane: Standard (High if it changes money)", "Standard")}
    REFUSED = {"no Lane line": "- Parent: #500", "text before the name": "- Lane: see Standard",
               "an unknown lane": "- Lane: Medium", "a lane in lower case": "- Lane: standard",
               "joined to another field": "- Budget: 5 minutes Lane: Standard",
               "two Lane lines": "- Lane: Standard\n- Lane: High"}

    def run_context(self, context):
        """(exit code, stderr, the create step's Mock) of an in-process run of a Task whose Context is `context`."""
        status, options = KIND_ARGS["Task"]
        refusing = unittest.mock.Mock(return_value=0)
        code, _, err = in_process(body=body_for("Task", fill={"Context": context}), status=status, options=options,
                                  refusing=refusing)
        return code, err, refusing

    def test_a_task_body_keeps_the_lane_line_alone_with_the_lane_name_first(self):
        sys.path.insert(0, os.path.dirname(os.path.abspath(script)))
        import delivery_check
        for name, (line, lane) in self.ACCEPTED.items():
            with self.subTest(lane=name):
                context = "- Parent: #500\n%s\n- Budget: 5 minutes" % line
                self.assertEqual(lane, delivery_check.LANE.search(context).group(1))
                code, err, refusing = self.run_context(context)
                self.assertEqual((0, ""), (code, err))
                refusing.assert_called_once()
        for name, context in self.REFUSED.items():
            with self.subTest(refused=name):
                code, err, refusing = self.run_context(context)
                self.assertEqual(2, code, err)
                self.assertIn("new-issue: %s\n" % self.RULE, err)
                refusing.assert_not_called()


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        script = sys.argv.pop(1)
    script = os.path.abspath(script)
    print("script " + script, file=sys.stderr)
    unittest.main(verbosity=2)
