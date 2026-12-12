"""Tests for ../set-status.sh. Each test runs the script with a fake `gh` (the fake-gh folder of the older scripts'
tests) first on PATH, so no test calls GitHub. The fake answers from a per-test JSON state file and records every
call. Each TestCase class covers one function of set_status.py, named in its docstring. The values the script reads
(repository, tracker owner and number, statuses) come from ../../project.json, as the script's own do; the
project-data tests run a copy of the script beside a project.json each test writes.

Usage: python3 -I run_set_status.py [path/to/set-status.sh]   (default: ../set-status.sh)
"""
import ast
import collections
import contextlib
import copy
import functools
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock

here = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True  # no __pycache__ in the tree, as the other runners
script = os.path.join(here, "..", "set-status.sh")
repo_root = os.path.abspath(os.path.join(here, "..", "..", ".."))
fake_dir = os.path.join(repo_root, ".claude", "scripts", "tests", "fake-gh")
sys.path.insert(0, os.path.join(here, ".."))
import set_status  # noqa: E402  (ONE_TASK_RULE, the suffix of the rule's refusals)
with open(os.path.join(repo_root, ".process", "project.json"), encoding="utf-8") as f:
    PROJECT_DATA = json.load(f)
SLUG = PROJECT_DATA["repository"]["slug"]
OWNER, _, NAME = SLUG.partition("/")
OTHER_SLUG = OWNER + "/other"
PARTNER_SLUG = "Partner/" + NAME
BOARD_NUMBER = PROJECT_DATA["tracker"]["number"]
BOARD_TITLE = PROJECT_DATA["tracker"]["title"]
ISSUE_300 = "repos/%s/issues/300" % SLUG

USAGE = 'usage: set-status.sh <issue-number> <Todo|Planned|"In Progress"|Complete|"Needs Review"|Asked|Resolved>'
DONE_REFUSAL = "Only the user sets Done."
READY_REFUSAL = "Only Codex sets Ready."
NOT_READY_REFUSAL = "Only Codex sets Not Ready."
PROJECT_ID = "PVT_test_project"
STATUS_FIELD_ID = "PVTSSF_test_status"
OPTION_IDS = {"Todo": "opt_todo", "Planned": "opt_planned", "In Progress": "opt_in_progress",
              "Complete": "opt_complete", "Ready": "opt_ready", "Not Ready": "opt_not_ready",
              "Needs Review": "opt_needs_review", "Done": "opt_done", "Asked": "opt_asked",
              "Answered": "opt_answered", "Resolved": "opt_resolved"}
ANSWERED_REFUSAL = "Only the product owner sets Answered."
LONG_NUMBER = "1" + "0" * 4300  # 4301 digits, past Python 3.11+'s int-string conversion limit of 4300 (#1901)
IS_QUESTION = "Refused: #%d is a Question; set Asked or Resolved."
NOT_QUESTION = "Refused: #%d isn't a Question; Asked and Resolved are for Questions."
READS = (["project", "view"], ["project", "field-list"], ["project", "item-list"], ["pr", "view"])
Result = collections.namedtuple("Result", "code out err calls final")
# A run is cut off only when it hangs: no gh call for STALL_SECONDS, or more than MAX_CALLS gh calls (the paging row
# makes about 105). A wall-clock ceiling on the whole run failed that row under load (#685).
STALL_SECONDS = 60
MAX_CALLS = 500


def copy_script(tmp, project=None):
    """Copy set-status.sh and set_status.py into tmp/.process/scripts, with a project.json beside them (the real one,
    or `project`, a dictionary, or a string written as given), and the hook library they load from
    tmp/.claude/hooks/lib; the path of the copied set-status.sh. The script reads its project data and its library
    beside its own real path, so the copy is a project of its own."""
    scripts = os.path.join(tmp, ".process", "scripts")
    os.makedirs(scripts)
    for name in ("set-status.sh", "set_status.py", "criteria.py", "pr-metadata", "pr-metadata.py",
                 "train_project.py", "board.py", "gh_process.py", "agent_logs.py"):
        shutil.copy(os.path.join(here, "..", name), scripts)
    target = os.path.join(tmp, ".process", "project.json")
    if project is None:
        shutil.copy(os.path.join(repo_root, ".process", "project.json"), target)
    else:
        with open(target, "w", encoding="utf-8") as f:
            f.write(project if isinstance(project, str) else json.dumps(project))
    shutil.copytree(os.path.join(repo_root, ".claude", "hooks", "lib"), os.path.join(tmp, ".claude", "hooks", "lib"),
                    ignore=shutil.ignore_patterns("__pycache__"))
    return os.path.join(scripts, "set-status.sh")


def item_id(number):
    return "PVTI_%s_%d" % (NAME, number)


def item(number, status=None, repository=SLUG):
    content = {"number": number, "repository": repository, "type": "Issue",
               "url": "https://github.com/%s/issues/%d" % (repository, number)}
    value = {"id": "PVTI_%s_%d" % (repository.split("/")[1], number), "content": content}
    if status is not None:
        value["status"] = status
    return value


def sub(number, state="open", labels=(), repository=SLUG, kind=None, title=None):
    """A sub-issue, in the shape the REST sub_issues listing returns; `kind` is its issue type's name (None: no
    type)."""
    return {"number": number, "title": title, "state": state,
            "repository_url": "https://api.github.com/repos/" + repository,
            "html_url": "https://github.com/%s/issues/%d" % (repository, number),
            "labels": [{"name": name} for name in labels], "type": None if kind is None else {"name": kind}}


def status_field(names=tuple(OPTION_IDS)):
    return {"id": STATUS_FIELD_ID, "name": "Status", "type": "ProjectV2SingleSelectField",
            "options": [{"id": OPTION_IDS[name], "name": name} for name in names]}


def scenario(items, sub_issues=None, fields=None, **flags):
    # 35 filler items put the tested ones past gh's default --limit of 30. The same numbers in another repository,
    # and a Priority field with a "Complete" option listed before Status, catch lookups that match too loosely.
    # A draft issue has no number or repository, as on the real project.
    filler = [{"id": "PVTI_draft", "content": {"title": "Draft", "type": "DraftIssue"}, "status": "Todo"}]
    filler += [item(1000 + i, "Todo") for i in range(35)]
    decoys = [item(n, "Done", repository=OTHER_SLUG) for n in (300, 310)]
    if fields is None:
        fields = [{"id": "PVTF_title", "name": "Title", "type": "ProjectV2Field"},
                  {"id": "PVTSSF_priority", "name": "Priority", "type": "ProjectV2SingleSelectField",
                   "options": [{"id": "opt_priority_complete", "name": "Complete"}]},
                  status_field()]
    value = {"project": {"id": PROJECT_ID, "number": BOARD_NUMBER, "title": BOARD_TITLE}, "fields": fields,
             "items": decoys + filler + items, "sub_issues": {str(k): v for k, v in (sub_issues or {}).items()}}
    value.update(flags)
    return value


def run(args, state, command=None, stall=STALL_SECONDS, max_calls=MAX_CALLS, prepare=None, environment=None):
    """Run the script (or `command`, a path) with the fake gh on a copy of `state`, from a new folder; `prepare`, when
    given, is called with that folder before the script starts, and `environment`, when given, with the script's
    environment dictionary, which it returns changed (a PATH it changes must keep the fake gh first). `command` may
    be a function of that folder that returns the path, for a script `prepare` copied into it."""
    # Ordinary board-operation cases use a typed Feature. Tests of a Task, a
    # Requirement, a Question or missing type provide their own REST records.
    if (len(args)==2 and args[1] in ("Planned","In Progress") and
            re.fullmatch(r"[1-9][0-9]{0,8}",args[0]) and "rest_issues" not in state):
        state = dict(state,rest_issues={args[0]:sub(int(args[0]),kind="Feature")})
    with tempfile.TemporaryDirectory(prefix="set-status-tests-") as tmp:
        if prepare is not None:
            prepare(tmp)
        if callable(command):
            command = command(tmp)
        bin_dir = os.path.join(tmp, "bin")
        os.mkdir(bin_dir)
        # pr-metadata (set_status.metadata_written) is answered "written" without GitHub; anything else runs the real
        # python3.
        with open(os.path.join(bin_dir, "python3"), "w") as f:
            f.write('#!/bin/bash\ncase "$*" in *pr-metadata.py*) exit 0 ;; esac\nexec %s "$@"\n' % sys.executable)
        os.chmod(os.path.join(bin_dir, "python3"), 0o700)
        path = os.pathsep.join([fake_dir, bin_dir, "/usr/bin", "/bin"])
        if shutil.which("gh", path=path) != os.path.join(fake_dir, "gh"):
            raise RuntimeError("refusing to run: the first gh on PATH is not the fake")
        state_path, log_path = os.path.join(tmp, "state.json"), os.path.join(tmp, "calls.jsonl")
        with open(state_path, "w") as f:
            json.dump(state, f)
        open(log_path, "w").close()
        env = {"PATH": path, "HOME": tmp, "FAKE_GH_STATE": state_path, "FAKE_GH_LOG": log_path,
               "GH_HOST": "fake.invalid", "GH_TOKEN": "fake-token"}
        if environment is not None:
            env = environment(env)
        with subprocess.Popen([command or script] + args, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=env, cwd=tmp, start_new_session=True) as process:
            out, err = watch(process, log_path, stall, max_calls)
        with open(log_path) as f:
            calls = [json.loads(line) for line in f if line.strip()]
        with open(state_path) as f:
            final = json.load(f)
    return Result(process.returncode, out, err, calls, final)


def watch(process, log_path, stall, max_calls):
    """The process's (stdout, stderr). Its process group is killed, and the run fails, when no gh call is logged for
    `stall` seconds or more than `max_calls` are logged."""
    calls, progressed = 0, time.monotonic()
    while True:
        try:
            return process.communicate(timeout=0.5)
        except subprocess.TimeoutExpired:
            pass
        with open(log_path) as f:
            logged = sum(1 for _ in f)
        if logged != calls:
            calls, progressed = logged, time.monotonic()
        if calls > max_calls or time.monotonic() - progressed > stall:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            raise RuntimeError("more than %d gh calls: the run hung" % max_calls if calls > max_calls
                               else "no gh call in %d s: the run hung" % stall)


def is_graphql_query(call):
    return call[:3] == ["api", "graphql", "-f"] and len(call) > 3 and call[3].startswith("query=query")


def is_comments_read(call):
    """delivery-check's read of a PR's comments (#2323): `api <path> --paginate --slurp`."""
    return call[:1] == ["api"] and len(call) == 4 and call[2:] == ["--paginate", "--slurp"]


def writes(calls):
    return [c for c in calls if not (c[:2] in READS or (c[:1] == ["api"] and len(c) == 2) or is_graphql_query(c)
                                     or is_comments_read(c))]


def edits(calls):
    return [c for c in calls if c[:2] == ["project", "item-edit"]]


def edit_call(item_id, status):
    return ["project", "item-edit", "--id", item_id, "--project-id", PROJECT_ID, "--field-id", STATUS_FIELD_ID,
            "--single-select-option-id", OPTION_IDS[status], "--format", "json"]


def status_of(final, number):
    found = [i for i in final["items"] if i["content"].get("repository") == SLUG
             and i["content"].get("number") == number]
    return found[0].get("status") if len(found) == 1 else ("missing" if not found else "duplicated")


class SetStatusCase(unittest.TestCase):
    def assertRefused(self, result, blockers, not_listed=()):
        self.assertEqual(2, result.code, result.err)
        for blocker in blockers:
            self.assertIn(blocker, result.err)
        for number in not_listed:
            self.assertNotIn(number, result.err)
        self.assertEqual([], writes(result.calls))

    def assertFailedWithoutWrites(self, result):
        self.assertEqual(3, result.code, result.err)
        self.assertNotIn("Traceback", result.err)
        self.assertEqual([], writes(result.calls))

    def assertSet(self, result, item_id, number, status):
        self.assertEqual(0, result.code, result.err)
        self.assertEqual([edit_call(item_id, status)], edits(result.calls))
        self.assertEqual(status, status_of(result.final, number))
        self.assertEqual("#%d Status: %s" % (number, status), result.out.strip())


class ArgumentTests(SetStatusCase):
    """main: argument checks before any gh call."""

    def test_done_ready_and_not_ready_are_refused_in_any_case_without_gh_calls(self):
        rows = [(word, DONE_REFUSAL) for word in ("Done", "done", "DONE", "dOnE")]
        rows += [(word, READY_REFUSAL) for word in ("Ready", "ready", "READY", "rEaDy")]
        rows += [(word, NOT_READY_REFUSAL) for word in ("Not Ready", "not ready", "NOT READY", "nOt rEaDy")]
        for word, refusal in rows:
            with self.subTest(word=word):
                result = run(["300", word], scenario([item(300, "Complete")]))
                self.assertEqual(2, result.code)
                self.assertIn(refusal, result.err)
                self.assertEqual([], result.calls)

    def test_answered_is_refused_in_any_case_on_any_issue_without_gh_calls(self):
        # #1693 criterion 3: on a Question (by type or label) and on an issue that isn't one.
        records = {"type Question": sub(300, kind="Question"), "label question": sub(300, labels=("question",)),
                   "not a Question": sub(300, kind="Task")}
        for name, record in records.items():
            for word in ("Answered", "answered", "ANSWERED", "aNsWeReD"):
                with self.subTest(issue=name, word=word):
                    result = run(["300", word], scenario([item(300, "Asked")], rest_issues={"300": record}))
                    self.assertEqual((2, "", ANSWERED_REFUSAL + "\n"), (result.code, result.out, result.err))
                    self.assertEqual([], result.calls)

    def test_bad_arguments_print_the_usage_and_exit_1(self):
        rows = [[], ["300"], ["300", "Complete", "extra"], ["abc", "Todo"], ["0", "Todo"], ["-3", "Todo"],
                ["#300", "Todo"], ["300x", "Todo"], ["3_00", "Todo"], ["300 ", "Todo"], ["３００", "Todo"], ["3００", "Todo"],
                ["٣٠٠", "Todo"], ["1000000000", "Todo"], [LONG_NUMBER, "Todo"],
                ["300", "Blocked"], ["300", ""], ["300", "in progress"], ["300", "InProgress"],
                ["300", "Ready", "extra"], ["300", "needs review"], ["300", "Needs review"],
                ["300", "asked"], ["300", "ASKED"], ["300", "Asked "], ["300", " Asked"], ["300", "resolved"],
                ["300", "Resolved\n"], ["300", "Answered "], ["300", "Answered", "extra"]]
        for args in rows:
            with self.subTest(args=[arg[:12] for arg in args]):
                self.assertUsageOnly(run(args, scenario([item(300, "Todo")])))

    def test_a_bad_issue_number_is_a_usage_error_before_the_status_refusals(self):
        # #1901: the issue number is checked before FLOOR and REFUSALS; with 300 those statuses still exit 2 (above).
        rows = [[number, status] for number in ("1000000000", LONG_NUMBER) for status in ("Done", "Ready", "Not Ready")]
        rows += [[number, status] for number in ("٣٠٠", "３００") for status in ("Answered", "answered")]
        for args in rows:
            with self.subTest(args=[args[0][:12], args[1]]):
                self.assertUsageOnly(run(args, scenario([item(300, "Todo")])))

    def test_a_nine_digit_issue_number_is_accepted(self):
        result = run(["999999999", "Planned"], scenario([item(999999999, "Todo")]))
        self.assertSet(result, item_id(999999999), 999999999, "Planned")

    def assertUsageOnly(self, result):
        """Exit 1, stdout empty, stderr exactly the one USAGE line (so no traceback), and no gh call."""
        self.assertEqual((1, "", USAGE + "\n"), (result.code, result.out, result.err))
        self.assertEqual([], result.calls)


class SubIssuePagingTests(SetStatusCase):
    """sub_issues: every page of the sub-issue list."""

    def test_a_blocking_sub_issue_on_the_second_page_is_found(self):
        complete = list(range(401, 501))
        state = scenario([item(300, "In Progress"), item(501, "Planned")] + [item(n, "Complete") for n in complete],
                         {300: [sub(n, "closed") for n in complete] + [sub(501)]})
        result = run(["300", "Complete"], state)
        self.assertRefused(result, ["#501 (Planned)"], ["#401 ", "#500 "])
        self.assertGreaterEqual(len([c for c in result.calls if c[:1] == ["api"] and "/sub_issues?" in c[1]]), 2)

    def test_a_failed_sub_issue_read_exits_3_without_writes(self):
        for name, body in (("JSON error body", True), ("empty list body", "[]")):
            with self.subTest(body=name):
                state = scenario([item(300, "In Progress")], {300: [sub(301)]}, fail_sub_issues=body)
                self.assertFailedWithoutWrites(run(["300", "Complete"], state))

    def test_a_sub_issue_page_that_isnt_a_list_exits_3_without_writes(self):
        # An open closing PR, so a page read as no sub-issues would let Complete be set.
        # raw_pages, not a raw "api" answer, which would reach #300's REST read (#1693) before the page.
        first = ISSUE_300 + "/sub_issues?per_page=100&page=1"
        rows = {name: no_sub_task([{"number": 9, "state": "OPEN"}], raw_pages={first: page})
                for name, page in (("an empty object", {}), ("an empty string", ""), ("null", None))}
        # A full first page of Complete sub-issues, so the page 2 read decides.
        finished = list(range(401, 501))
        rows["a second sub-issue page that is an empty object"] = scenario(
            [item(300, "In Progress")] + [item(n, "Complete") for n in finished], {300: [sub(n) for n in finished]},
            raw_pages={ISSUE_300 + "/sub_issues?per_page=100&page=2": {}})
        for name, state in rows.items():
            with self.subTest(page=name):
                result = run(["300", "Complete"], state)
                self.assertFailedWithoutWrites(result)
                self.assertEqual(1, len(result.err.splitlines()), result.err)
                self.assertEqual("In Progress", status_of(result.final, 300))


class BlockerTests(SetStatusCase):
    """blocker: a sub-issue blocks Complete unless its Status is Complete, Ready or Done (Not Ready and Needs Review
    block)."""

    def test_a_sub_issue_that_is_not_complete_blocks_whether_open_or_closed(self):
        for state_name, number, status in (("open", 302, "In Progress"), ("closed", 306, "In Progress"),
                                           ("closed", 312, "Not Ready"), ("closed", 316, "Needs Review")):
            with self.subTest(state=state_name, status=status):
                state = scenario([item(300, "In Progress"), item(301, "Complete"), item(number, status)],
                                 {300: [sub(301, "closed"), sub(number, state_name)]})
                self.assertRefused(run(["300", "Complete"], state), ["#%d (%s)" % (number, status)], ["#301"])

    def test_a_sub_issue_off_the_project_or_without_status_blocks(self):
        state = scenario([item(300, "In Progress"), item(308)], {300: [sub(307), sub(308)]})
        self.assertRefused(run(["300", "Complete"], state), ["#307 (not on project)", "#308 (no status)"])


# Question #304 as each form #1620 criterion 3 names: the issue type "Question", the `question` label, or both.
QUESTION_FORMS = {"type": {"kind": "Question"}, "label": {"labels": ["question"]},
                  "type and label": {"kind": "Question", "labels": ["tooling", "question"]}}


def question_parent(subs, statuses):
    """Requirement #300 (In Progress) with the sub-issues `subs`; `statuses` maps each sub-issue number on the project
    to its Status."""
    return scenario([item(300, "In Progress")] + [item(n, s) for n, s in statuses.items()], {300: subs})


class QuestionTests(SetStatusCase):
    """is_question: blocker skips a Question sub-issue, one whose issue type is Question or that has the `question`
    label, open or closed, whatever its Status (#1620)."""

    def test_question_sub_issues_dont_block_complete(self):
        for form, fields in QUESTION_FORMS.items():
            for state_name, status in (("open", "Todo"), ("open", "In Progress"), ("closed", "Needs Review"),
                                       ("open", None)):
                for where in ("before", "after"):
                    with self.subTest(form=form, state=state_name, status=status, where=where):
                        question = sub(304, state_name, **fields)
                        subs = [question, sub(301, "closed")] if where == "before" else [sub(301, "closed"), question]
                        statuses = {301: "Complete"} if status is None else {301: "Complete", 304: status}
                        result = run(["300", "Complete"], question_parent(subs, statuses))
                        self.assertSet(result, item_id(300), 300, "Complete")
                        # A Question's Status is never read, so a failed read of it can't hold back Complete.
                        self.assertEqual([], [c for c in result.calls if c[-1:] == ["number=304"]], result.calls)

    def test_a_non_question_sub_issue_still_blocks_and_questions_arent_named(self):
        for form, fields in QUESTION_FORMS.items():
            for where in ("before", "after"):
                with self.subTest(form=form, where=where):
                    question = sub(304, **fields)
                    subs = [question, sub(302, kind="Task")] if where == "before" else [sub(302, kind="Task"), question]
                    result = run(["300", "Complete"], question_parent(subs, {302: "In Progress", 304: "Todo"}))
                    self.assertRefused(result, ["#302 (In Progress)"], ["#304"])
                    self.assertEqual([], [c for c in result.calls if c[-1:] == ["number=304"]], result.calls)

    def test_a_type_or_label_that_isnt_question_still_blocks(self):
        rows = {"no type or label": {}, "type Task": {"kind": "Task"}, "type Bug": {"kind": "Bug"},
                "type question": {"kind": "question"}, "type QUESTION": {"kind": "QUESTION"},
                "type Questions": {"kind": "Questions"}, "type Question with a space": {"kind": "Question "},
                "label Question": {"labels": ["Question"]}, "label questions": {"labels": ["questions"]},
                "label needs-decision": {"labels": ["needs-decision"]}, "label tooling": {"labels": ["tooling"]},
                "label question with a space": {"labels": [" question"]}, "type missing": None}
        for name, fields in rows.items():
            with self.subTest(row=name):
                shaped = sub(304, **(fields or {}))
                if fields is None:
                    del shaped["type"]
                state = question_parent([shaped, sub(301, "closed")], {301: "Complete", 304: "Todo"})
                self.assertRefused(run(["300", "Complete"], state), ["#304 (Todo)"], ["#301"])


class IssueShapeTests(SetStatusCase):
    """type_name and label_names: a sub-issue's type and labels of the wrong shape are unexpected gh output."""

    def test_a_type_or_labels_of_the_wrong_shape_exit_3_on_one_line(self):
        rows = {"type a string": {"type": "Question"}, "type a list": {"type": [{"name": "Question"}]},
                "type an empty object": {"type": {}}, "type name null": {"type": {"name": None}},
                "type name a list": {"type": {"name": ["Question"]}}, "type 0": {"type": 0}, "type empty": {"type": ""},
                "labels null": {"labels": None}, "labels an object": {"labels": {"name": "question"}},
                "labels a string": {"labels": "question"}, "labels missing": None, "labels empty": {"labels": ""},
                "labels an empty object": {"labels": {}}, "labels 0": {"labels": 0}, "type an empty list": {"type": []},
                "label a string": {"labels": ["question"]}, "label null": {"labels": [None]},
                "label without a name": {"labels": [{}]}, "label name null": {"labels": [{"name": None}]},
                "label name a list": {"labels": [{"name": ["question"]}]},
                "Question type, labels null": {"type": {"name": "Question"}, "labels": None},
                "question label, type a string": {"type": "Question", "labels": [{"name": "question"}]}}
        for name, fields in rows.items():
            with self.subTest(row=name):
                shaped = sub(304)
                if fields is None:
                    del shaped["labels"]
                else:
                    shaped.update(fields)
                result = run(["300", "Complete"], question_parent([shaped], {304: "Todo"}))
                self.assertFailedWithoutWrites(result)
                self.assertEqual(1, len(result.err.splitlines()), result.err)
                self.assertEqual(set(), set(re.findall(r"#(\d+)'s", result.err)) - {"304"}, result.err)
                self.assertEqual("In Progress", status_of(result.final, 300))


def closing_read(call):
    """Whether the call is set_status.py's query for the PRs that list an issue in closingIssuesReferences."""
    return call[:2] == ["api", "graphql"] and any("closedByPullRequestsReferences" in a for a in call)


def open_pr_read(call):
    """Whether the call is set_status.py's query for the open PRs (queued_prs)."""
    return call[:2] == ["api", "graphql"] and any("pullRequests(" in a for a in call)


def pull(number, head, base="main", body="", sha="0" * 40):
    """An open PR, in the shape the REST pulls listing returns (the fields the scripts read); the fake answers the
    open-PR GraphQL query from the same entries."""
    return {"number": number, "state": "open", "head": {"ref": head, "sha": sha}, "base": {"ref": base},
            "body": body}


def item_read(call):
    """Whether the call is project_item's query for one issue's project items (lib/board.py)."""
    return call[:2] == ["api", "graphql"] and any("projectItems" in a for a in call)


def closing_failure(output):
    """A fake-gh state key: the closing-PR query alone prints `output` and exits 0 (the other reads are answered)."""
    return {"closing": {"output": output, "code": 0}}


def item_failure(output):
    """A fake-gh state key: the project-item query alone prints `output` and exits 0 (the other reads are answered)."""
    return {"project_item": {"output": output, "code": 0}}


def question_read(call):
    """Whether the call is set_status.question_record's query for an issue's number, type and one page of labels."""
    return (call[:3] == ["api", "graphql", "-f"] and len(call) > 3 and "issueType" in call[3]
            and "projectItems" not in call[3])


def project_read(call):
    """Whether the call is set_status.status_ids' project query (project ID, Status field and its options)."""
    return call[:3] == ["api", "graphql", "-f"] and len(call) > 3 and "ProjectV2SingleSelectField" in call[3]


def no_sub_task(closing_prs, **flags):
    """Task #300 (In Progress) with no sub-issues, whose closing PRs are `closing_prs`; every call must run in the
    folder the script runs from."""
    return scenario([item(300, "In Progress")], expect_cwd=".", closing_prs={"300": closing_prs}, **flags)


def question_only_task(closing_prs):
    """No_sub_task's #300, whose only sub-issues are Questions: an open one by type (Todo) and a closed one by label
    (Needs Review). It counts as having no sub-issues (architect ruling 1 on #1620)."""
    return scenario([item(300, "In Progress"), item(304, "Todo"), item(305, "Needs Review")],
                    {300: [sub(304, kind="Question"), sub(305, "closed", labels=["question"])]}, expect_cwd=".",
                    closing_prs={"300": closing_prs})


def finished_sub_task(closing_prs):
    """No_sub_task's #300 with one finished (closed, Done) Task sub-issue, #301, and its own closing PRs `closing_prs`.
    Complete still runs delivery-check on its open closing PRs (architect ruling, 14:01 EST 2026-11-13, on #1756)."""
    return scenario([item(300, "In Progress"), item(301, "Done")], {300: [sub(301, "closed", kind="Task")]},
                    expect_cwd=".", closing_prs={"300": closing_prs})


def delivery():
    """run_delivery_check, imported on first use: it imports this module, and makes its synthetic git repository
    (COMMITS: main's m1 and its head m2) once."""
    older_tests = os.path.join(repo_root, ".claude", "scripts", "tests")
    if older_tests not in sys.path:
        sys.path.insert(0, older_tests)
    import run_delivery_check
    return run_delivery_check


TASK_MESSAGE = "Lane: Standard\nRefs #300"
# A body that passes delivery-check for task #300 (Lane Standard, no parent), with its Head line's SHA left to fill.
DELIVERED_BODY = "Summary.\n\n- Head: %s\n\nCloses #300\nLane: Standard\n"


@functools.lru_cache(maxsize=None)
def task_commits():
    """Task #300's commits in run_delivery_check's synthetic repository: head, the pushed head (on m1, with
    TASK_MESSAGE); ahead, an unpushed commit on it; and behind, m1, the commit before it. Made once, so every run sees
    the same SHAs."""
    d = delivery()
    head = d.committed(d.COMMITS["m1"], body=TASK_MESSAGE)["oid"]
    return {"head": head, "ahead": d.committed(head, body=TASK_MESSAGE)["oid"], "behind": d.COMMITS["m1"]}


def fake_ticked_body():
    """The body the fake gh gives an issue the state doesn't describe: one criterion QA ticked and recorded."""
    unticked = "### Acceptance criteria\n\n- [ ] 1. Given a task, when it is complete, then QA has ticked this.\n"
    return criteria_module().tick(unticked, 1, "qa-analyst", "test fixture")


def delivered(state, pr=41, body=None, queued=False):
    """`state` with task #300's PR #`pr` on issue-300-task at task_commits()'s head, for delivery-check: its `body`
    (default: DELIVERED_BODY with the head SHA), its closingIssuesReferences (#300, or none when `queued`), #300's REST
    record with a Lane line, #2's REST record as another Task (delivery-check reads the type of each issue a body
    closes or refers to, #2340), and main's head m2."""
    d = delivery()
    head = task_commits()["head"]
    record = dict(sub(300, kind="Task"), body="Task.\n\n- Lane: Standard\n\n" + fake_ticked_body(),
                  parent_issue_url=None)
    other = dict(sub(2, kind="Task"), body="Task.\n", parent_issue_url=None)
    return dict(state, main_sha=d.COMMITS["m2"], rest_issues={"300": record, "2": other}, delivered_pr={
        "number": pr, "body": DELIVERED_BODY % head if body is None else body, "headRefName": "issue-300-task",
        "headRefOid": head, "closingIssuesReferences": [] if queued else [d.closing_reference(300)]})


def at(name):
    """A run() prepare that makes the run's folder the task's work tree: a git repository that borrows the synthetic
    repository's objects, with HEAD detached at task_commits()[`name`]."""

    def prepare(folder):
        d = delivery()
        d.git_in(folder, "init", "-q")
        with open(os.path.join(folder, ".git", "objects", "info", "alternates"), "w") as f:
            f.write(os.path.join(d.REPOSITORY.name, ".git", "objects") + "\n")
        d.git_in(folder, "update-ref", "--no-deref", "HEAD", task_commits()[name])

    return prepare


def pr_read(call, fields):
    """Whether the call is a `gh pr view` of one PR for `fields`: delivery_check.py's read of the whole PR, or
    set_status.py's read of its pushed head (headRefOid)."""
    return call[:2] == ["pr", "view"] and call[-2:] == ["--json", fields]


DELIVERY_FIELDS = "number,body,headRefName,headRefOid,closingIssuesReferences"


class ClosingPrTests(SetStatusCase):
    """closing_prs: Complete for a task without sub-issues needs an open or merged PR that lists it in
    closingIssuesReferences (ruling Q11)."""

    def test_a_task_without_an_open_or_merged_closing_pr_is_refused(self):
        rows = {"no PR": no_sub_task([]), "only a closed PR": no_sub_task([{"number": 41, "state": "CLOSED"}]),
                "two closed PRs": no_sub_task([{"number": 41, "state": "CLOSED"}, {"number": 42, "state": "CLOSED"}]),
                "only Question sub-issues, no PR": question_only_task([])}
        for name, state in rows.items():
            with self.subTest(row=name):
                result = run(["300", "Complete"], state)
                self.assertRefused(result, ["#300", "no open or merged PR"])
                self.assertEqual("In Progress", status_of(result.final, 300))
                # The open-PR read (queued_prs) follows the closing-PR read, and the refusal follows it.
                self.assertTrue(closing_read(result.calls[-2]), result.calls)
                self.assertTrue(open_pr_read(result.calls[-1]), result.calls)

    def test_an_open_or_merged_closing_pr_or_finished_sub_issues_let_complete_be_set(self):
        # A task with finished sub-issues needs no closing PR: with none of its own it is set Complete after the one
        # closing-PR read for delivery-check (architect ruling, 14:01 EST 2026-11-13, on #1756).
        finished = [item(301, "Complete"), item(302, "Done"), item(303, "Ready")]

        def with_subs(subs):
            return scenario([item(300, "In Progress")] + finished, {300: subs}, expect_cwd=".",
                            closing_prs={"300": []})

        # An open PR passes delivery-check from the task's work tree at its pushed head (#1756).
        rows = {"open": (delivered(no_sub_task([{"number": 41, "state": "OPEN"}])), 1),
                "merged": (no_sub_task([{"number": 41, "state": "MERGED"}]), 1),
                "closed then open": (delivered(no_sub_task([{"number": 40, "state": "CLOSED"},
                                                            {"number": 41, "state": "OPEN"}])), 1),
                "closed then merged": (no_sub_task([{"number": 40, "state": "CLOSED"},
                                                    {"number": 41, "state": "MERGED"}]), 1),
                # A listing PR makes the queued-PR read needless, so it isn't made: here it would fail.
                "merged, and the open-PR read would fail": (
                    no_sub_task([{"number": 41, "state": "MERGED"}], fail_open_pr_list=True), 1),
                "only Question sub-issues, an open PR": (
                    delivered(question_only_task([{"number": 41, "state": "OPEN"}])), 1),
                "one finished sub-issue": (with_subs([sub(301, "closed")]), 1),
                "three finished sub-issues": (with_subs([sub(301, "closed"), sub(302, "closed"), sub(303)]), 1)}
        for name, (state, reads) in rows.items():
            with self.subTest(row=name):
                result = run(["300", "Complete"], state, prepare=at("head"))
                self.assertSet(result, item_id(300), 300, "Complete")
                self.assertEqual(reads, len([c for c in result.calls if closing_read(c)]), result.calls)
                # A Question's Status is never read (#1620).
                self.assertEqual([], [c for c in result.calls if c[-1:] in (["number=304"], ["number=305"])],
                                 result.calls)

    def test_unexpected_closing_pr_output_exits_3_on_one_line(self):
        rows = {"nodes null": no_sub_task(None), "nodes an object": no_sub_task({}),
                "nodes a string": no_sub_task("OPEN"), "node null": no_sub_task([None]),
                "node a string": no_sub_task(["OPEN"]), "state missing": no_sub_task([{"number": 41}]),
                "state null": no_sub_task([{"number": 41, "state": None}]),
                "state empty": no_sub_task([{"number": 41, "state": ""}]),
                "state a number": no_sub_task([{"number": 41, "state": 1}]),
                "state a list": no_sub_task([{"number": 41, "state": ["OPEN"]}]),
                "state lowercase": no_sub_task([{"number": 41, "state": "open"}]),
                "state unknown": no_sub_task([{"number": 41, "state": "DRAFT"}]),
                "open, then an unknown state": no_sub_task([{"number": 41, "state": "OPEN"},
                                                            {"number": 42, "state": "DRAFT"}]),
                "issue null": no_sub_task([], query_failures=closing_failure(
                    '{"data": {"repository": {"issue": null}}}')),
                "connection null": no_sub_task([], query_failures=closing_failure(json.dumps({"data": {"repository": {
                    "issue": {"closedByPullRequestsReferences": None}}}}))),
                "no data": no_sub_task([], query_failures=closing_failure('{"errors": [{"message": "x"}]}')),
                "not JSON": no_sub_task([], query_failures=closing_failure("not json")),
                "gh fails": no_sub_task([], query_failures={"closing": {"error": "HTTP 502: Bad Gateway"}}),
                "totalCount above the nodes": no_sub_task([{"number": 41, "state": "OPEN"}], closing_count_extra=1),
                "totalCount below the nodes": no_sub_task([{"number": 41, "state": "OPEN"}], closing_count_extra=-1),
                "finished sub-issues, nodes null": finished_sub_task(None),
                "finished sub-issues, state unknown": finished_sub_task([{"number": 41, "state": "DRAFT"}])}
        for name, state in rows.items():
            with self.subTest(row=name):
                result = run(["300", "Complete"], state)
                self.assertFailedWithoutWrites(result)
                self.assertEqual(1, len(result.err.splitlines()), result.err)
                self.assertEqual("In Progress", status_of(result.final, 300))
                self.assertTrue(closing_read(result.calls[-1]), result.calls)


# GraphQL's reviews(author:) matches a bot only by its login with the [bot] suffix (#2358, PR #2550).
REVIEWER = "copilot-pull-request-reviewer[bot]"
REVIEW_REFUSAL = ("Refused: #300 can't be Complete while a PR has unresolved review threads or no Copilot review on "
                  "its current head.")


def thread(path="api/A.cs", line=12, original=12, resolved=False):
    return {"isResolved": resolved, "path": path, "line": line, "originalLine": original}


def review_state(**gate):
    """Task #300 with its open closing PR #41 delivered at task_commits()'s head, and `gate` as PR #41's review state."""
    return dict(delivered(no_sub_task([{"number": 41, "state": "OPEN"}])), review_reads={"41": gate})


def review_read(call):
    """Whether the call is set_status.py's review read (review_gaps)."""
    return call[:2] == ["api", "graphql"] and any("ReviewGate" in a for a in call)


class ReviewGateTests(SetStatusCase):
    """review_gaps: Complete is refused while a PR it checks has an unresolved review thread, or the code reviewer
    (review.codeReviewer) has no review on the PR's current head; every thread is read, page by page."""

    def complete(self, **gate):
        return run(["300", "Complete"], review_state(**gate), prepare=at("head"))

    def test_an_unresolved_thread_refuses_naming_its_path_and_line_and_sets_nothing(self):
        result = self.complete(threads=[thread(resolved=True, path="web/b.ts"), thread()])
        self.assertRefused(result, [REVIEW_REFUSAL, "- PR #41: unresolved review thread at api/A.cs:12"],
                           not_listed=["web/b.ts"])
        self.assertEqual("In Progress", status_of(result.final, 300))
        self.assertEqual([], edits(result.calls))

    def test_an_outdated_thread_names_its_original_line_and_a_file_thread_its_path_alone(self):
        rows = {"outdated": (thread(line=None, original=7), "- PR #41: unresolved review thread at api/A.cs:7"),
                "file": (thread(line=None, original=None), "- PR #41: unresolved review thread at api/A.cs\n")}
        for name, (found, line) in rows.items():
            with self.subTest(row=name):
                result = self.complete(threads=[found])
                self.assertRefused(result, [REVIEW_REFUSAL, line.strip()])
                if name == "file":
                    self.assertNotIn("api/A.cs:", result.err)

    def test_each_unresolved_thread_is_named(self):
        result = self.complete(threads=[thread(), thread(path="api/B.cs", line=3)])
        self.assertRefused(result, ["unresolved review thread at api/A.cs:12", "unresolved review thread at api/B.cs:3"])

    def test_no_review_or_a_review_on_an_older_head_by_the_reviewer_refuses(self):
        head = task_commits()["head"]
        for name, reviews in {"none": [], "older head": [{"commit": {"oid": "1" * 40}, "submittedAt": "x"}]}.items():
            with self.subTest(row=name):
                result = self.complete(reviews=reviews)
                self.assertRefused(result, [REVIEW_REFUSAL, "- PR #41: no %s review on head %s" % (REVIEWER, head)])
                self.assertEqual([], edits(result.calls))

    def test_every_thread_resolved_and_the_review_on_the_head_lets_complete_be_set(self):
        result = self.complete(threads=[thread(resolved=True)])
        self.assertSet(result, item_id(300), 300, "Complete")
        self.assertEqual(1, len([c for c in result.calls if review_read(c)]), result.calls)

    def test_threads_past_the_first_page_are_read_and_named(self):
        threads = [thread(path="f%03d.cs" % n, resolved=True) for n in range(150)]
        threads[120] = thread(path="late.cs", line=99)
        result = self.complete(threads=threads)
        self.assertRefused(result, [REVIEW_REFUSAL, "- PR #41: unresolved review thread at late.cs:99"])
        reads = [c for c in result.calls if review_read(c)]
        self.assertEqual(2, len(reads), result.calls)
        self.assertNotIn("after=cursor-100", reads[0])
        self.assertIn("after=cursor-100", reads[1])

    def test_one_pr_with_two_threads_is_one_call(self):
        result = self.complete(threads=[thread(resolved=True), thread(resolved=True)])
        self.assertEqual(1, len([c for c in result.calls if review_read(c)]), result.calls)

    def reads_of(self, reviews, numbers):
        """(the gaps review_gaps(numbers) returns, the calls the fake gh recorded) with the fake gh first on PATH."""
        review_gaps = getattr(set_status, "review_gaps", None)
        self.assertIsNotNone(review_gaps, "set_status has no review_gaps")
        with tempfile.TemporaryDirectory(prefix="review-gaps-") as tmp:
            state_path, log_path = os.path.join(tmp, "state.json"), os.path.join(tmp, "calls.jsonl")
            with open(state_path, "w") as f:
                json.dump({"review_reads": reviews}, f)
            open(log_path, "w").close()
            environment = {"PATH": fake_dir + os.pathsep + os.environ["PATH"], "FAKE_GH_STATE": state_path,
                           "FAKE_GH_LOG": log_path}
            with unittest.mock.patch.dict(os.environ, environment):
                gaps = review_gaps(numbers)
            with open(log_path) as f:
                return gaps, [json.loads(line) for line in f if line.strip()]

    def test_two_prs_are_one_call_with_two_aliases(self):
        gaps, calls = self.reads_of({"41": {"threads": [thread(path="a.cs")]}, "42": {"head": "2" * 40}}, [41, 42])
        self.assertEqual(1, len(calls), calls)
        self.assertIn("pr41: pullRequest(number: 41)", calls[0][3])
        self.assertIn("pr42: pullRequest(number: 42)", calls[0][3])
        self.assertEqual(["- PR #41: unresolved review thread at a.cs:12"], gaps)

    def test_a_pr_with_150_threads_is_two_calls_and_only_it_is_read_again(self):
        gaps, calls = self.reads_of({"41": {"threads": [thread(resolved=True) for _ in range(150)]}, "42": {}},
                                    [41, 42])
        self.assertEqual([], gaps)
        self.assertEqual(2, len(calls), calls)
        self.assertIn("pr41: pullRequest(number: 41)", calls[1][3])
        self.assertNotIn("pr42:", calls[1][3])
        self.assertIn("after=cursor-100", calls[1])

    def test_150_resolved_threads_are_no_reason_to_refuse(self):
        result = self.complete(threads=[thread(path="f%03d.cs" % n, resolved=True) for n in range(150)])
        self.assertSet(result, item_id(300), 300, "Complete")

    def test_a_failed_or_misshapen_review_read_exits_3_with_nothing_set(self):
        rows = {"gh fails": review_state() | {"fail_review_read": True},
                "a thread that isn't an object": review_state(threads=["x"]),
                "a thread with no resolved flag": review_state(threads=[{"path": "a", "line": 1}])}
        for name, state in rows.items():
            with self.subTest(row=name):
                self.assertFailedWithoutWrites(run(["300", "Complete"], state, prepare=at("head")))

    def test_a_project_without_the_reviewer_login_refuses_complete_naming_the_key(self):
        data = copy.deepcopy(PROJECT_DATA)
        data.get("review", {}).pop("codeReviewer", None)
        result = run_project(data, ["300", "Complete"], review_state())
        self.assertRefused(result, ["review.codeReviewer"])
        self.assertEqual(1, len(result.err.splitlines()), result.err)
        self.assertEqual([], edits(result.calls))
        self.assertEqual("In Progress", status_of(result.final, 300))

    def test_the_project_json_names_the_code_reviewer(self):
        self.assertEqual(REVIEWER, PROJECT_DATA.get("review", {}).get("codeReviewer"))


def criteria_module():
    """criteria.py beside set_status.py, to build issue bodies with QA's ticks the way `criteria tick` records them."""
    spec = importlib.util.spec_from_file_location("criteria", os.path.join(here, "..", "criteria.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CRITERIA_BODY = ("### Acceptance criteria\n\n- [ ] 1. Given a, when b, then c.\n- [ ] 2. Given d, when e, then f.\n\n"
                 "### Context\n\n- Lane: Standard\n")


def with_body(state, body):
    """`state` (from delivered) with task #300's issue body replaced."""
    record = dict(state["rest_issues"]["300"], body=body)
    return dict(state, rest_issues={"300": record})


class CriteriaTests(SetStatusCase):
    """set_status's Complete refusal for a task whose acceptance criteria QA hasn't all ticked (#2316)."""

    def complete(self, body):
        return run(["300", "Complete"], with_body(delivered(no_sub_task([{"number": 41, "state": "OPEN"}])), body),
                   prepare=at("head"))

    def test_an_unticked_criterion_refuses_complete_and_names_each_one(self):
        result = self.complete(CRITERIA_BODY)
        self.assertRefused(result, ["#300", "criterion 1", "criterion 2"])
        self.assertEqual("In Progress", status_of(result.final, 300))

    def test_a_body_with_no_checkbox_criteria_refuses_complete(self):
        result = self.complete("### Acceptance criteria\n\n1. Given a, when b, then c.\n\n- Lane: Standard\n")
        self.assertRefused(result, ["#300", "no checkbox criteria"])
        self.assertEqual("In Progress", status_of(result.final, 300))

    def test_every_criterion_ticked_by_qa_lets_complete_proceed(self):
        criteria = criteria_module()
        body = criteria.tick(criteria.tick(CRITERIA_BODY, 1, "qa-analyst", "x"), 2, "qa-analyst", "y")
        result = self.complete(body)
        self.assertSet(result, item_id(300), 300, "Complete")

    def test_a_tick_typed_into_the_body_without_qa_recording_it_refuses_complete(self):
        result = self.complete(CRITERIA_BODY.replace("- [ ]", "- [x]"))
        self.assertRefused(result, ["#300", "QA didn't record it"])


class QueuedPrTests(SetStatusCase):
    """queued_prs: with no open or merged closing PR, Complete for a task without sub-issues also accepts an open PR
    based on another open PR's head branch whose body has one closing keyword for the task, closes no issue twice
    and closes none in another repository (#1418), since GitHub lists closing references only for PRs based on the
    default branch (#1486). Every other case is refused."""

    def test_an_open_pr_queued_on_another_open_pr_that_closes_the_task_lets_complete_be_set(self):
        # The bottom PR supplies the head branch used to find the queued closing PR.
        # The queued PR's body also supplies the Head and Lane lines required by delivery-check.
        bottom = pull(500, "issue-500-a", body="Closes #500", sha=task_commits()["behind"])
        delivery_lines = "\n- Head: %s\nLane: Standard\n" % task_commits()["head"]
        rows = {"on the bottom PR": (
                    [], [bottom, pull(501, "issue-300-task", "issue-500-a", "Summary.\n\nCloses #300\n")]),
                "listed first, a keyword with a colon": (
                    [], [pull(501, "issue-300-task", "issue-500-a", "Fixes: #300\nRefs #2\n"), bottom]),
                "beside a closed closing PR": (
                    [{"number": 41, "state": "CLOSED"}],
                    [bottom, pull(501, "issue-300-task", "issue-500-a", "Closes #300")])}
        for name, (closing, prs) in rows.items():
            with self.subTest(row=name):
                body = [pr["body"] for pr in prs if pr["number"] == 501][0] + delivery_lines
                state = delivered(no_sub_task(closing, open_prs=prs), pr=501, body=body, queued=True)
                result = run(["300", "Complete"], state, prepare=at("head"))
                self.assertSet(result, item_id(300), 300, "Complete")
                # set-status reads open PRs once before its first pr view; main-only delivery-check adds no open-PR read.
                own = result.calls[:next((i for i, c in enumerate(result.calls) if c[:2] == ["pr", "view"]),
                                         len(result.calls))]
                self.assertEqual(1, len([c for c in own if open_pr_read(c)]), result.calls)
                self.assertEqual(1, len([c for c in result.calls if open_pr_read(c)]), result.calls)

    def test_every_other_open_pr_is_refused(self):
        bottom = pull(500, "issue-500-a", body="Closes #500")
        rows = {"based on main": pull(501, "issue-300-task", body="Closes #300"),
                "based on a branch with no open PR": pull(501, "issue-300-task", "issue-499-gone", "Closes #300"),
                "no closing keyword": pull(501, "issue-300-task", "issue-500-a", "Refs #300"),
                "two for the task": pull(501, "issue-300-task", "issue-500-a", "Closes #300\nFixes #300"),
                "another issue twice": pull(501, "issue-300-task", "issue-500-a", "Closes #300\nFixes #2\nFixes #2"),
                "another issue only": pull(501, "issue-300-task", "issue-500-a", "Closes #301"),
                "another repository": pull(501, "issue-300-task", "issue-500-a", "Closes %s#300" % PARTNER_SLUG),
                "another repository beside the task": pull(501, "issue-300-task", "issue-500-a",
                                                           "Closes #300\nCloses %s#2" % PARTNER_SLUG)}
        for name, pr in rows.items():
            with self.subTest(row=name):
                result = run(["300", "Complete"], no_sub_task([], open_prs=[bottom, pr]))
                self.assertRefused(result, ["#300", "no open or merged PR"])
                self.assertEqual("In Progress", status_of(result.final, 300))
                self.assertTrue(open_pr_read(result.calls[-1]), result.calls)

    def test_a_failed_or_incomplete_open_pr_read_exits_3(self):
        queued = [pull(500, "issue-500-a"), pull(501, "issue-300-task", "issue-500-a", "Closes #300")]
        rows = {"read fails": no_sub_task([], open_prs=queued, fail_open_pr_list=True),
                "totalCount above the nodes": no_sub_task([], open_prs=queued, open_pr_count_extra=1),
                "nodes null": no_sub_task([], open_prs=None)}
        for name, state in rows.items():
            with self.subTest(row=name):
                result = run(["300", "Complete"], state)
                self.assertFailedWithoutWrites(result)
                self.assertEqual(1, len(result.err.splitlines()), result.err)
                self.assertEqual("In Progress", status_of(result.final, 300))
                self.assertTrue(open_pr_read(result.calls[-1]), result.calls)


DELIVERY_REFUSAL = "Refused: #300 can't be Complete until delivery-check passes on its PR at the pushed head:"


def queued_task(body, closing=()):
    """Task #300 with no sub-issues and the closing PRs `closing`, whose PR #501 is queued on PR #500 and has `body`, in
    both the open-PR listing and delivery-check's PR read."""
    bottom = pull(500, "issue-500-a", body="Closes #500", sha=task_commits()["behind"])
    prs = [bottom, pull(501, "issue-300-task", "issue-500-a", body)]
    return delivered(no_sub_task(list(closing), open_prs=prs), pr=501, body=body, queued=True)


def delivery_check_ends(case, action):
    """A run() `environment` that puts a python3 ahead of the run's own that does the shell `action` (such as `exit 1`)
    instead of running delivery_check.py, and the run's own python3 for anything else; its folder is removed after
    `case`."""
    folder = tempfile.mkdtemp(prefix="set-status-wrapper-")
    case.addCleanup(shutil.rmtree, folder)
    with open(os.path.join(folder, "python3"), "w") as f:
        f.write('#!/bin/bash\ncase "$*" in *delivery_check.py*) %s ;; *pr-metadata.py*) exit 0 ;; esac\nexec %s "$@"\n'
                % (action, sys.executable))
    os.chmod(os.path.join(folder, "python3"), 0o700)

    def environment(env):
        parts = env["PATH"].split(os.pathsep)
        env["PATH"] = os.pathsep.join([parts[0], folder] + parts[1:])  # the fake gh stays first
        return env

    return environment


def python_answering(case, actions):
    """A run() `environment` that puts a python3 ahead of the run's own that does, for the first `case` pattern of
    `actions` (shell pattern: shell action) its arguments match, that action; other pr-metadata.py runs exit 0 and
    anything else runs the run's own python3. Its folder is removed after `case`."""
    folder = tempfile.mkdtemp(prefix="set-status-python-")
    case.addCleanup(shutil.rmtree, folder)
    arms = "".join("%s) %s ;; " % (pattern, action) for pattern, action in actions.items())
    with open(os.path.join(folder, "python3"), "w") as f:
        f.write('#!/bin/bash\ncase "$*" in %s*pr-metadata.py*) exit 0 ;; esac\nexec %s "$@"\n' % (arms, sys.executable))
    os.chmod(os.path.join(folder, "python3"), 0o700)

    def environment(env):
        parts = env["PATH"].split(os.pathsep)
        env["PATH"] = os.pathsep.join([parts[0], folder] + parts[1:])  # the fake gh stays first
        return env

    return environment


class LaneLineTests(SetStatusCase):
    """lane_refusal: before delivery-check, an open PR whose body has no Lane line gets the task issue's (the first
    Lane line of its body), and a task issue with none refuses Complete naming the fix."""

    def test_a_body_without_a_lane_line_gets_the_tasks_before_delivery_check(self):
        head = task_commits()["head"]
        result = run(["300", "Complete"], delivered(no_sub_task([{"number": 41, "state": "OPEN"}]),
                                                    body="- Head: %s\n\nCloses #300\n" % head), prepare=at("head"))
        self.assertSet(result, item_id(300), 300, "Complete")
        self.assertEqual("- Head: %s\n\nCloses #300\n\nLane: Standard\n" % head, result.final["delivered_pr"]["body"])
        write = [i for i, c in enumerate(result.calls) if c[:2] == ["pr", "edit"]]
        self.assertEqual(1, len(write), result.calls)
        self.assertLess(write[0], next(i for i, c in enumerate(result.calls) if pr_read(c, DELIVERY_FIELDS)))

    def test_a_body_edited_before_the_lane_write_exits_3_without_writing(self):
        head = task_commits()["head"]
        first = "- Head: %s\n\nCloses #300\n" % head
        state = delivered(no_sub_task([{"number": 41, "state": "OPEN"}]), body=first)
        state["body_reads"] = [first, first + "\nEdited by someone.\n"]
        result = run(["300", "Complete"], state, prepare=at("head"))
        self.assertFailedWithoutWrites(result)
        self.assertEqual("set-status: PR #41's description changed while set-status ran; run it again\n", result.err)
        self.assertEqual(first, result.final["delivered_pr"]["body"])

    def test_a_body_with_a_lane_line_is_not_written(self):
        result = run(["300", "Complete"], delivered(no_sub_task([{"number": 41, "state": "OPEN"}])),
                     prepare=at("head"))
        self.assertSet(result, item_id(300), 300, "Complete")
        self.assertEqual([], [c for c in result.calls if c[:2] == ["pr", "edit"]])

    def test_a_task_without_a_lane_line_is_refused_naming_the_issue_and_the_fix(self):
        state = delivered(no_sub_task([{"number": 41, "state": "OPEN"}]), body="Closes #300\n")
        state["rest_issues"]["300"]["body"] = "Task.\n\n" + fake_ticked_body()
        result = run(["300", "Complete"], state, prepare=at("head"))
        self.assertRefused(result, [])
        self.assertEqual("Refused: #300 can't be Complete: PR #41's body has no Lane: line and #300 has none to copy; "
                         "add `- Lane: <lane>` to #300's Context.\n", result.err)
        self.assertEqual([], [c for c in result.calls if pr_read(c, DELIVERY_FIELDS)])


class DeliveryCheckTests(SetStatusCase):
    """delivery_gaps: Complete for a task with an open PR, one that lists it in closingIssuesReferences or one queued
    on another open PR, runs delivery-check.sh on that PR from the current folder, and is set only when it passes
    (#1756)."""

    def test_complete_is_set_when_delivery_check_passes_at_the_pushed_head(self):
        lines = "\n- Head: %s\nLane: Standard\n" % task_commits()["head"]
        rows = {"an open closing PR": (delivered(no_sub_task([{"number": 41, "state": "OPEN"}])), 41),
                "an open closing PR #1": (delivered(no_sub_task([{"number": 1, "state": "OPEN"}]), pr=1), 1),
                "a merged and an open closing PR": (delivered(no_sub_task(
                    [{"number": 40, "state": "MERGED"}, {"number": 41, "state": "OPEN"}])), 41),
                "a queued PR": (queued_task("Closes #300" + lines), 501),
                "finished sub-issues and an open closing PR": (
                    delivered(finished_sub_task([{"number": 41, "state": "OPEN"}])), 41)}
        for name, (state, pr) in rows.items():
            with self.subTest(row=name):
                result = run(["300", "Complete"], state, prepare=at("head"))
                self.assertSet(result, item_id(300), 300, "Complete")
                reads = [c for c in result.calls if pr_read(c, DELIVERY_FIELDS) or pr_read(c, "headRefOid")]
                head_read = ["pr", "view", str(pr), "--repo", SLUG, "--json", "headRefOid"]
                self.assertEqual([head_read, ["pr", "view", str(pr), "--repo", SLUG, "--json", DELIVERY_FIELDS],
                                  head_read], reads, result.calls)
                # The pushed head is read again after delivery-check, and both come before the Status is written.
                indexes = [i for i, c in enumerate(result.calls) if c in reads]
                self.assertLess(indexes[2], result.calls.index(edits(result.calls)[0]))

    def test_a_pr_metadata_write_that_fails_refuses_complete_and_names_the_pr(self):
        folder = tempfile.mkdtemp(prefix="set-status-metadata-")
        self.addCleanup(shutil.rmtree, folder)
        with open(os.path.join(folder, "python3"), "w") as f:
            f.write('#!/bin/bash\ncase "$*" in *pr-metadata.py*) exit 1 ;; esac\nexec %s "$@"\n' % sys.executable)
        os.chmod(os.path.join(folder, "python3"), 0o700)

        def environment(env):
            parts = env["PATH"].split(os.pathsep)
            env["PATH"] = os.pathsep.join([parts[0], folder] + parts[1:])  # the fake gh stays first
            return env

        result = run(["300", "Complete"], delivered(no_sub_task([{"number": 41, "state": "OPEN"}])),
                     prepare=at("head"), environment=environment)
        self.assertEqual(3, result.code, result.err)
        self.assertIn("Refused: #300 can't be Complete until pr-metadata --write succeeds on PR #41.", result.err)
        self.assertEqual([], edits(result.calls))

    def test_a_failed_pr_metadata_validate_refuses_complete_with_its_failure_lines(self):
        failure = "- Refused: PR #41's lane Standard is below High, which risk R2 requires."
        result = run(["300", "Complete"], delivered(no_sub_task([{"number": 41, "state": "OPEN"}])),
                     prepare=at("head"), environment=python_answering(self, {
                         "*pr-metadata.py*--validate*": "printf '%%s\\n' 'pr-metadata: invalid' '%s' 'warning: w'; "
                                                        "exit 1" % failure.replace("'", "'\\''")}))
        self.assertEqual(2, result.code, result.err)
        self.assertEqual(["Refused: #300 can't be Complete until pr-metadata --validate passes on PR #41:", failure],
                         result.err.splitlines())
        self.assertEqual([], edits(result.calls))

    def test_a_pr_metadata_validate_that_cant_check_exits_3(self):
        result = run(["300", "Complete"], delivered(no_sub_task([{"number": 41, "state": "OPEN"}])),
                     prepare=at("head"), environment=python_answering(self, {
                         "*pr-metadata.py*--validate*": "echo 'pr-metadata: gh api graphql failed' >&2; exit 3"}))
        self.assertEqual(3, result.code, result.err)
        self.assertIn("Refused: #300 can't be Complete until pr-metadata --validate can check PR #41 (exit 3)",
                      result.err)
        self.assertEqual([], edits(result.calls))

    def test_a_delivery_check_problem_refuses_complete_naming_each_one(self):
        head = task_commits()["head"]
        # A body with no Lane line gets the task's (LaneLineTests); one naming another lane is still a gap.
        rows = {"another Lane line": (delivered(no_sub_task([{"number": 41, "state": "OPEN"}]),
                                                body="- Head: %s\n\nCloses #300\nLane: High\n" % head),
                                      ["- PR #41: the body has no Lane: Standard line"]),
                "no Head line and another Lane line": (
                    delivered(no_sub_task([{"number": 41, "state": "OPEN"}]), body="Closes #300\nLane: High\n"),
                    ["- PR #41: the body has no Head: <sha> line", "- PR #41: the body has no Lane: Standard line"]),
                "a queued PR with another Lane line": (queued_task("Closes #300\n- Head: %s\nLane: High\n" % head),
                                                       ["- PR #501: the body has no Lane: Standard line"]),
                "a queued PR that closes another task too (#1418)": (
                    queued_task("Closes #2\nFixes #300\n- Head: %s\nLane: Standard\n" % head),
                    ["- PR #501: PR #501 closes no single %s task: closingIssuesReferences "
                     "lists 0 and the body has 2 closing keywords; it needs exactly one, such as Closes #<task>; %s" % (SLUG, set_status.ONE_TASK_RULE)])}
        for name, (state, gaps) in rows.items():
            with self.subTest(row=name):
                result = run(["300", "Complete"], state, prepare=at("head"))
                self.assertRefused(result, [])
                self.assertEqual(("", "\n".join([DELIVERY_REFUSAL] + gaps) + "\n"), (result.out, result.err))
                self.assertEqual("In Progress", status_of(result.final, 300))
                self.assertEqual(1, len([c for c in result.calls if pr_read(c, DELIVERY_FIELDS)]), result.calls)

    def test_the_refusal_names_the_completion_status_from_the_data(self):
        project = project_with((("tracker", "completion", "status"), "Needs Review"),
                               (("tracker", "completion", "finished"), ["Needs Review"]))

        def prepare(tmp):
            copy_script(tmp, project)
            # delivery-check.sh and delivery_check.py, beside the copied set_status.py that runs them.
            for name in ("delivery-check.sh", "delivery_check.py"):
                shutil.copy2(os.path.join(repo_root, ".process", "scripts", name),
                             os.path.join(tmp, ".process", "scripts"))
            at("head")(tmp)

        state = delivered(no_sub_task([{"number": 41, "state": "OPEN"}]), body="Closes #300\nLane: High\n")
        result = run(["300", "Needs Review"], state, prepare=prepare,
                     command=lambda tmp: os.path.join(tmp, ".process", "scripts", "set-status.sh"))
        self.assertEqual((2, "", [
            "Refused: #300 can't be Needs Review until delivery-check passes on its PR at the pushed head:",
            "- PR #41: the body has no Head: <sha> line", "- PR #41: the body has no Lane: Standard line"]),
                         (result.code, result.out, result.err.splitlines()))
        self.assertEqual([], writes(result.calls))

    def test_set_status_called_without_a_flag_runs_delivery_check_for_complete(self):
        # set_status(task, "Complete") itself, called in-process with no flag, as any caller but main would (#1822).
        head = task_commits()["head"]
        rows = {"an open closing PR": (delivered(no_sub_task([{"number": 41, "state": "OPEN"}]),
                                                 body="- Head: %s\n\nCloses #300\nLane: High\n" % head), 41),
                "a queued PR": (queued_task("Closes #300\n- Head: %s\nLane: High\n" % head), 501)}
        call = ("import sys; sys.path.insert(0, %r); import set_status; sys.exit(set_status.set_status(300, "
                "'Complete'))" % os.path.dirname(os.path.realpath(script)))
        for name, (state, pr) in rows.items():
            with self.subTest(row=name):
                result = run(["-I", "-B", "-c", call], state, command=sys.executable, prepare=at("head"))
                self.assertRefused(result, [])
                self.assertEqual(("", "\n".join([DELIVERY_REFUSAL, "- PR #%d: the body has no Lane: Standard line"
                                                 % pr]) + "\n"), (result.out, result.err))
                self.assertEqual("In Progress", status_of(result.final, 300))

    def test_a_delivery_check_that_cant_run_or_a_bad_pr_number_exits_3_without_writes(self):
        task = delivered(no_sub_task([{"number": 41, "state": "OPEN"}]))
        failed = "delivery-check on PR #41 failed (exit %s)"
        # delivery-check's own exit 3 and its reason, passed on; then an exit 1 and a kill, which it never gives.
        rows = {"main's head read fails": (task | {"fail_main_branch": True},
                                           (failed % 3, "HTTP 502: Bad Gateway")),
                "main's head isn't here": (task | {"main_sha": "f" * 40},
                                           (failed % 3, "main's head %s isn't in this repository; fetch it"
                                            % ("f" * 40))),
                "delivery-check exits 1": (task, (failed % 1, "out of memory")),
                "delivery-check is killed": (task, (failed % -9,))}
        environments = {"delivery-check exits 1": delivery_check_ends(self, "echo 'out of memory' >&2; exit 1"),
                        "delivery-check is killed": delivery_check_ends(self, "kill -9 $$")}
        rows["closing PR number missing"] = (delivered(no_sub_task([{"state": "OPEN"}])), "KeyError('number')")
        rows["a second open closing PR"] = (delivered(no_sub_task([{"number": 41, "state": "OPEN"},
                                                                   {"number": 42, "state": "OPEN"}])), '"42"')
        for name, (number, shown) in {"null": (None, "None"), "a string": ("41", "'41'"), "0": (0, "0"),
                                      "true": (True, "True"), "-41": (-41, "-41"), "41.0": (41.0, "41.0")}.items():
            rows["closing PR number " + name] = (delivered(no_sub_task([{"number": number, "state": "OPEN"}])),
                                                 "PR number %s isn't a positive whole number" % shown)
        rows["queued PR number a string"] = (delivered(no_sub_task([], open_prs=[
            pull(500, "issue-500-a", body="Closes #500", sha=task_commits()["behind"]),
            pull("501", "issue-300-task", "issue-500-a", "Closes #300")]), pr=501, queued=True),
            "PR number '501' isn't a positive whole number")
        for name, (state, words) in rows.items():
            with self.subTest(row=name):
                result = run(["300", "Complete"], state, prepare=at("head"), environment=environments.get(name))
                self.assertFailedWithoutWrites(result)
                self.assertEqual(1, len(result.err.splitlines()), result.err)
                self.assertTrue(result.err.startswith("set-status: "), result.err)
                for word in (words,) if isinstance(words, str) else words:
                    self.assertIn(word, result.err)
                self.assertEqual("In Progress", status_of(result.final, 300))


def scripts_copy(case, breakage=None):
    """The path of set-status.sh in a copy of the project in a new folder removed after `case`: the moved script, its
    project.json and the hook library (copy_script), and delivery-check.sh with delivery_check.py beside them, with
    `breakage(path of the copy's delivery_check.py)` run first. set-status.sh runs the delivery-check.sh beside
    set_status.py, so the copy's is the one that runs."""
    folder = tempfile.mkdtemp(prefix="set-status-scripts-")
    case.addCleanup(shutil.rmtree, folder)
    path = copy_script(folder)
    scripts = os.path.dirname(path)
    for name in ("delivery-check.sh", "delivery_check.py"):
        shutil.copy2(os.path.join(repo_root, ".process", "scripts", name), scripts)
    if breakage is not None:
        breakage(os.path.join(scripts, "delivery_check.py"))
    return path


def unlinked(path):
    os.remove(path)


def broken_link(path):
    os.remove(path)
    os.symlink("no-such-delivery-check.py", path)


def unreadable(path):
    os.chmod(path, 0)


def emptied(path):
    open(path, "w").close()


class NotCheckedTests(SetStatusCase):
    """A delivery-check.sh that exits 2 without a problem line on stdout, or with error text on stderr, never checked
    the PR (a python3 that can't open delivery_check.py exits 2 with an empty stdout): Complete is refused with exit 3
    and that reason, and nothing is written (#1756, Codex round 1)."""

    DIDNT_CHECK = "delivery-check on PR #41 didn't check the PR"

    def assertNotChecked(self, result, words):
        self.assertFailedWithoutWrites(result)
        self.assertEqual(1, len(result.err.splitlines()), result.err)
        self.assertTrue(result.err.startswith("set-status: "), result.err)
        for word in (self.DIDNT_CHECK,) + words:
            self.assertIn(word, result.err)
        self.assertEqual("In Progress", status_of(result.final, 300))
        # The pushed head is read a second time, after delivery-check, only when it exited 0 or 2 and the exit 2 was a
        # report (the exit 0 check needs both reads, to accept the head delivery-check named).
        reads = 2 if "(exit 0)" in words else 1
        self.assertEqual(reads, len([c for c in result.calls if pr_read(c, "headRefOid")]), result.calls)

    def check_with(self, breakage):
        state = delivered(no_sub_task([{"number": 41, "state": "OPEN"}]))
        return run(["300", "Complete"], state, prepare=at("head"), command=scripts_copy(self, breakage))

    def test_the_copied_scripts_set_complete_when_delivery_check_passes(self):
        # The positive control for the rows below: the same copy, unbroken (mutation-red, it passes at the stub).
        state = delivered(no_sub_task([{"number": 41, "state": "OPEN"}]))
        result = run(["300", "Complete"], state, prepare=at("head"), command=scripts_copy(self))
        self.assertSet(result, item_id(300), 300, "Complete")

    def test_a_missing_delivery_check_script_exits_3_without_writes(self):
        self.assertNotChecked(self.check_with(unlinked), ("can't open file", "No such file or directory"))

    def test_a_broken_link_for_the_delivery_check_script_exits_3_without_writes(self):
        self.assertNotChecked(self.check_with(broken_link), ("can't open file", "No such file or directory"))

    def test_an_unreadable_delivery_check_script_exits_3_without_writes(self):
        self.assertNotChecked(self.check_with(unreadable), ("can't open file", "Permission denied"))

    def test_an_exit_2_with_no_output_exits_3_without_writes(self):
        state = delivered(no_sub_task([{"number": 41, "state": "OPEN"}]))
        result = run(["300", "Complete"], state, prepare=at("head"), environment=delivery_check_ends(self, "exit 2"))
        self.assertNotChecked(result, ("no error text",))

    def test_an_exit_2_with_only_a_blank_line_and_spaces_exits_3_without_writes(self):
        # Mutation-red: a stdout with no problem line in it (a newline and spaces) is no report.
        state = delivered(no_sub_task([{"number": 41, "state": "OPEN"}]))
        result = run(["300", "Complete"], state, prepare=at("head"),
                     environment=delivery_check_ends(self, "echo; echo '  '; exit 2"))
        self.assertNotChecked(result, ("no error text",))

    def test_a_zero_byte_delivery_check_script_exits_3_without_writes(self):
        # python3 runs an empty script and exits 0 with no output: QA round 6, F1.
        self.assertNotChecked(self.check_with(emptied), ("(exit 0)", "no output"))

    def exit_0_printing(self, line, errors=""):
        """The run's result when delivery-check.sh exits 0 after printing `line` (and `errors` on stderr)."""
        action = "echo '%s'" % line + ("; echo '%s' >&2" % errors if errors else "") + "; exit 0"
        state = delivered(no_sub_task([{"number": 41, "state": "OPEN"}]))
        return run(["300", "Complete"], state, prepare=at("head"), environment=delivery_check_ends(self, action))

    def test_a_pass_line_for_another_pr_exits_3_without_writes(self):
        line = "PR #42: no delivery problems found (head %s)" % task_commits()["head"]
        self.assertNotChecked(self.exit_0_printing(line), ("(exit 0)", line))

    def test_a_pass_line_for_another_head_exits_3_without_writes(self):
        line = "PR #41: no delivery problems found (head %s)" % ("f" * 40)
        self.assertNotChecked(self.exit_0_printing(line), ("(exit 0)", line))

    def test_a_pass_line_with_an_extra_line_exits_3_without_writes(self):
        line = "PR #41: no delivery problems found (head %s)" % task_commits()["head"]
        result = self.exit_0_printing(line + "'; echo 'an extra line")
        self.assertNotChecked(result, ("(exit 0)", "an extra line"))

    def test_a_pass_line_after_a_blank_line_exits_3_without_writes(self):
        # Mutation-red: kills a stdout compared after strip().
        line = "PR #41: no delivery problems found (head %s)" % task_commits()["head"]
        result = self.exit_0_printing("'; echo '" + line)
        self.assertNotChecked(result, ("(exit 0)", line))

    def test_a_pass_line_with_only_whitespace_on_stderr_exits_3_without_writes(self):
        # Mutation-red (QA round 7, F2): kills `or done.stderr` turned into `or done.stderr.strip()` in the exit-0 guard.
        line = "PR #41: no delivery problems found (head %s)" % task_commits()["head"]
        self.assertNotChecked(self.exit_0_printing(line, "  "), ("(exit 0)",))

    def test_a_pass_line_with_text_on_stderr_exits_3_without_writes(self):
        line = "PR #41: no delivery problems found (head %s)" % task_commits()["head"]
        self.assertNotChecked(self.exit_0_printing(line, "disk is full"), ("(exit 0)", "disk is full"))

    def test_moving_head_does_not_hide_invalid_checker_output(self):
        # Characterization/mutation-red: movement must never bypass the checker's exact output contract.
        commits = task_commits()
        line = "PR #41: no delivery problems found (head %s)\n" % commits["head"]
        rows = {"empty": ("", ""), "wrong PR": (line.replace("#41", "#42"), ""),
                "short SHA": (line.replace(commits["head"], "a" * 39), ""),
                "long SHA": (line.replace(commits["head"], "a" * 41), ""),
                "uppercase SHA": (line.replace(commits["head"], "A" * 40), ""),
                "nonhex SHA": (line.replace(commits["head"], "g" * 40), ""),
                "missing newline": (line[:-1], ""), "extra newline": (line + "\n", ""),
                "leading newline": ("\n" + line, ""), "extra text": (line + "extra\n", ""),
                "stderr": (line, "disk is full"), "blank stderr": (line, "\n")}
        state = delivered(no_sub_task([{"number": 41, "state": "OPEN"}]))
        state["head_reads"] = [commits["behind"], commits["ahead"]]
        for name, (output, errors) in rows.items():
            with self.subTest(row=name):
                action = "printf '%%s' '%s'; printf '%%s' '%s' >&2; exit 0" % (output, errors)
                result = run(["300", "Complete"], state, prepare=at("behind"),
                             environment=delivery_check_ends(self, action))
                self.assertNotChecked(result, ("(exit 0)",))

    def test_a_problem_line_with_only_whitespace_on_stderr_still_exits_2_naming_the_gap(self):
        # Mutation-red: kills `done.stderr.strip()` turned into `done.stderr` (QA round 6, F2).
        state = delivered(no_sub_task([{"number": 41, "state": "OPEN"}]))
        for name, whitespace in {"a newline": r"\n", "two spaces": "  "}.items():
            with self.subTest(row=name):
                action = "echo 'a problem'; printf '%s' >&2; exit 2" % whitespace
                result = run(["300", "Complete"], state, prepare=at("head"),
                             environment=delivery_check_ends(self, action))
                self.assertRefused(result, [])
                self.assertEqual(("", "\n".join([DELIVERY_REFUSAL, "- PR #41: a problem"]) + "\n"),
                                 (result.out, result.err))

    def test_an_exit_2_with_error_text_beside_a_problem_line_exits_3_without_writes(self):
        state = delivered(no_sub_task([{"number": 41, "state": "OPEN"}]))
        result = run(["300", "Complete"], state, prepare=at("head"),
                     environment=delivery_check_ends(self, "echo 'a problem'; echo 'disk is full' >&2; exit 2"))
        self.assertNotChecked(result, ("disk is full",))


class ExemptionReportTests(SetStatusCase):
    """delivery_gaps (#2323, F6): delivery-check's exemption report lines, in their five exact forms, may precede the
    pass line on an exit 0 and are not gaps on an exit 2; anything else beside the pass line, error text, or an exit 2
    with report lines only is a Failure that never checked the PR."""

    URL = "https://github.com/%s/pull/41#issuecomment-7" % SLUG

    def reports(self):
        return ["exempt (approved %s): commit f1693b86 has no Refs #300 line" % self.URL,
                "unused exemption (%s): commit 0123abcd has no Lane: Standard line" % self.URL,
                "ignored exemption %s by mallory: not posted by a11smiles" % self.URL,
                "refused exemption %s by a11smiles: no link" % self.URL,
                "refused exemption entry (%s): the body has no Head: <sha> line" % self.URL]

    def printing(self, lines, code, errors=""):
        """The run's result when delivery-check.sh prints `lines` (and `errors` on stderr) and exits `code`."""
        action = "".join("echo %s; " % shlex.quote(line) for line in lines) + (
            "echo %s >&2; " % shlex.quote(errors) if errors else "")
        state = delivered(no_sub_task([{"number": 41, "state": "OPEN"}]))
        return run(["300", "Complete"], state, prepare=at("head"),
                   environment=delivery_check_ends(self, action + "exit %d" % code))

    def passed(self):
        return "PR #41: no delivery problems found (head %s)" % task_commits()["head"]

    def assertNotChecked(self, result):
        self.assertFailedWithoutWrites(result)
        self.assertTrue(result.err.startswith("set-status: delivery-check on PR #41 didn't check the PR"), result.err)

    def test_report_lines_before_the_pass_line_allow_complete(self):
        result = self.printing(self.reports() + [self.passed()], 0)
        self.assertSet(result, item_id(300), 300, "Complete")

    def test_the_ignored_line_for_a_main_with_no_owner_login_is_a_report_form(self):
        line = "ignored exemption %s by mallory: main's project.json names no productOwnerLogin" % self.URL
        result = self.printing([line, self.passed()], 0)
        self.assertSet(result, item_id(300), 300, "Complete")

    def test_a_line_that_is_not_one_of_the_report_forms_before_the_pass_line_exits_3(self):
        forged = ["exempt (approved %s): the body has no Head: <sha> line" % self.URL,
                  "exempt (approved %s): commit f1693b86 has no Refs #300 line and more" % self.URL,
                  "exempt (approved http://example.com/x): commit f1693b86 has no Refs #300 line",
                  "unused exemption (%s): commit f1693b86 holds a closing keyword; use Refs #300" % self.URL,
                  "ignored exemption %s by mallory" % self.URL, "refused exemption %s by a11smiles: no test" % self.URL,
                  "refused exemption entry (): ", "a problem", "PR #42: no delivery problems found (head %s)" % ("a" * 40)]
        for line in forged:
            with self.subTest(line=line):
                self.assertNotChecked(self.printing([line, self.passed()], 0))

    def test_text_on_stderr_beside_report_lines_exits_3_on_both_exits(self):
        self.assertNotChecked(self.printing(self.reports() + [self.passed()], 0, "disk is full"))
        self.assertNotChecked(self.printing(self.reports() + ["a problem"], 2, "disk is full"))

    def test_an_exit_2_names_only_the_lines_that_are_no_report(self):
        result = self.printing(self.reports()[:1] + ["a problem"] + self.reports()[1:] + ["another problem"], 2)
        self.assertRefused(result, [])
        self.assertEqual(("", "\n".join([DELIVERY_REFUSAL, "- PR #41: a problem", "- PR #41: another problem"]) + "\n"),
                         (result.out, result.err))

    def test_an_exit_2_with_report_lines_only_exits_3(self):
        self.assertNotChecked(self.printing(self.reports(), 2))


class InterruptTests(SetStatusCase):
    """A SIGINT, SIGTERM or SIGHUP that reaches set-status.sh's python3 while delivery-check runs ends it with one line
    and the signal's exit code (128 + its number), no traceback and no write; the delivery-check it started is killed
    (#1756, the architect's ruling at 01:14 EST). The signal is sent by the delivery-check stand-in to its parent,
    set_status.py. An inherited ignored SIGINT must not disable the entry point's interrupt contract."""

    def test_a_signal_during_delivery_check_ends_set_status_on_one_line_without_writes(self):
        state = delivered(no_sub_task([{"number": 41, "state": "OPEN"}]))
        rows = (("SIGINT", 2, False), ("SIGTERM", 15, False), ("SIGHUP", 1, False), ("SIGINT", 2, True))
        for name, number, ignored in rows:
            with self.subTest(signal=name, inherited_sigint="ignored" if ignored else "default"), \
                    tempfile.TemporaryDirectory(prefix="set-status-checker-") as folder:
                pid_file = os.path.join(folder, "pid")
                action = "echo $$ > '%s'; kill -%s $PPID; exec sleep 30" % (pid_file, name[3:])
                previous = signal.signal(signal.SIGINT, signal.SIG_IGN if ignored else signal.SIG_DFL)
                try:
                    result = run(["300", "Complete"], state, prepare=at("head"),
                                 environment=delivery_check_ends(self, action))
                finally:
                    signal.signal(signal.SIGINT, previous)
                self.assertEqual(128 + number, result.code, result.err)
                self.assertEqual("", result.out)
                self.assertEqual("set-status: interrupted by %s\n" % name, result.err)
                self.assertEqual([], writes(result.calls))
                self.assertEqual("In Progress", status_of(result.final, 300))
                with open(pid_file) as f:
                    checker_pid = int(f.read())
                with self.assertRaises(ProcessLookupError):
                    os.kill(checker_pid, 0)


def signalling_import(signal_name):
    """A scripts_copy breakage that makes board.py in the copy, which set_status.py imports before main, send the
    run's own python3 the signal `signal_name` as soon as it is imported (the startup window, QA round 7, F3)."""

    def breakage(path):
        library = os.path.join(os.path.dirname(path), "board.py")
        with open(library) as f:
            text = f.read()
        with open(library, "w") as f:
            f.write("import os as _os, signal as _signal\n_os.kill(_os.getpid(), _signal.%s)\n" % signal_name + text)

    return breakage


class StartupInterruptTests(SetStatusCase):
    """A SIGINT, SIGTERM or SIGHUP that reaches set_status.py while it loads its imports, before main, ends it on
    one line with 128 plus the signal's number, no traceback, and no gh call (#1756, QA round 7, F3)."""

    def test_a_signal_while_the_hook_library_loads_ends_set_status_on_one_line(self):
        state = delivered(no_sub_task([{"number": 41, "state": "OPEN"}]))
        for name, number in (("SIGINT", 2), ("SIGTERM", 15), ("SIGHUP", 1)):
            with self.subTest(signal=name):
                result = run(["300", "Complete"], state, prepare=at("head"),
                             command=scripts_copy(self, signalling_import(name)))
                self.assertEqual(128 + number, result.code, result.err)
                self.assertEqual(("", "set-status: interrupted by %s\n" % name), (result.out, result.err))
                self.assertEqual([], result.calls)


    def test_importing_set_status_leaves_the_signal_handlers_alone(self):
        # Mutation-red: kills the `__main__` guard around install_interrupt turned always true (open_pr.py and the
        # other scripts import set_status and keep their own signals).
        code = ("import signal, sys\nsys.path.insert(0, %r)\nnames = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)\n"
                "before = [signal.getsignal(n) for n in names]\nimport set_status\n"
                "print([signal.getsignal(n) for n in names] == before)\n" % os.path.dirname(os.path.abspath(script)))
        done = subprocess.run([sys.executable, "-I", "-B", "-c", code], capture_output=True, text=True)
        self.assertEqual(("True\n", ""), (done.stdout, done.stderr))


class PushedHeadTests(SetStatusCase):
    """pushed_head and local_head: Complete is refused, naming both SHAs, when the current folder's HEAD isn't the open
    PR's pushed head, beside any delivery-check problem (#1756)."""

    def test_a_local_head_that_isnt_the_pushed_head_refuses_complete(self):
        commits = task_commits()
        moved = "- PR #%d: the local head %s isn't the pushed head %s"
        lines = "\n- Head: %s\nLane: Standard\n" % commits["head"]
        rows = {"behind": ("behind", delivered(no_sub_task([{"number": 41, "state": "OPEN"}])),
                           [moved % (41, commits["behind"], commits["head"])]),
                "ahead, not pushed": ("ahead", delivered(no_sub_task([{"number": 41, "state": "OPEN"}])),
                                      [moved % (41, commits["ahead"], commits["head"])]),
                "ahead of a queued PR": ("ahead", queued_task("Closes #300" + lines),
                                         [moved % (501, commits["ahead"], commits["head"])]),
                "behind, and another Lane line": (
                    "behind", delivered(no_sub_task([{"number": 41, "state": "OPEN"}]),
                                        body="- Head: %s\n\nCloses #300\nLane: High\n" % commits["head"]),
                    [moved % (41, commits["behind"], commits["head"]),
                     "- PR #41: the body has no Lane: Standard line"]),
                # QA's probe on #1813: finished sub-issues don't skip the task's own open closing PR.
                "behind, another Lane line, and finished sub-issues": (
                    "behind", delivered(finished_sub_task([{"number": 41, "state": "OPEN"}]),
                                        body="- Head: %s\n\nCloses #300\nLane: High\n" % commits["head"]),
                    [moved % (41, commits["behind"], commits["head"]),
                     "- PR #41: the body has no Lane: Standard line"])}
        for name, (local, state, gaps) in rows.items():
            with self.subTest(row=name):
                result = run(["300", "Complete"], state, prepare=at(local))
                self.assertRefused(result, [])
                self.assertEqual(("", "\n".join([DELIVERY_REFUSAL] + gaps) + "\n"), (result.out, result.err))
                self.assertEqual("In Progress", status_of(result.final, 300))

    def test_an_unreadable_local_or_pushed_head_exits_3_without_writes(self):
        def unborn(folder):
            delivery().git_in(folder, "init", "-q")

        task = delivered(no_sub_task([{"number": 41, "state": "OPEN"}]))
        no_head = "the current folder has no HEAD commit"
        rows = {"no git repository here": (task, None, no_head), "an unborn HEAD": (task, unborn, no_head),
                "the head read fails": (task | {"fail_head_read": True}, at("head"), "HTTP 502: Bad Gateway"),
                # The pushed head is read before the local one, so its failure is the one shown.
                "no git repository here and the head read fails": (task | {"fail_head_read": True}, None,
                                                                   "HTTP 502: Bad Gateway")}
        for name, text in {"isn't JSON": "not json", "is null": "null", "is a list": "[]", "is a string": '"x"',
                           "is 0": "0", "has no headRefOid": "{}"}.items():
            rows["the head read " + name] = (task | {"head_read_output": text}, at("head"), "set-status: ")
        for name, value in {"null": None, "empty": "", "short": task_commits()["head"][:7],
                            "uppercase": task_commits()["head"].upper(), "a list": [task_commits()["head"]],
                            "with a newline": task_commits()["head"] + "\n"}.items():
            rows["the pushed head " + name] = (task | {"delivered_pr": dict(task["delivered_pr"], headRefOid=value)},
                                              at("head"), "PR #41's headRefOid isn't a commit SHA")
        for name, (state, prepare, text) in rows.items():
            with self.subTest(row=name):
                result = run(["300", "Complete"], state, prepare=prepare)
                self.assertFailedWithoutWrites(result)
                self.assertEqual(1, len(result.err.splitlines()), result.err)
                self.assertTrue(result.err.startswith("set-status: "), result.err)
                self.assertIn(text, result.err)
                self.assertEqual("In Progress", status_of(result.final, 300))
                # Neither head can be compared, so delivery-check never runs.
                self.assertEqual([], [c for c in result.calls if pr_read(c, DELIVERY_FIELDS)], result.calls)

    def test_a_pushed_head_that_cant_be_read_again_exits_3_without_writes(self):
        head = task_commits()["head"]
        task = delivered(no_sub_task([{"number": 41, "state": "OPEN"}]))
        rows = {"the second read fails": ([head, None], "HTTP 502: Bad Gateway"),
                "the second read isn't a commit SHA": ([head, "abc"], "PR #41's headRefOid isn't a commit SHA")}
        for name, (reads, text) in rows.items():
            with self.subTest(row=name):
                result = run(["300", "Complete"], task | {"head_reads": reads}, prepare=at("head"))
                self.assertFailedWithoutWrites(result)
                self.assertEqual(1, len(result.err.splitlines()), result.err)
                self.assertTrue(result.err.startswith("set-status: "), result.err)
                self.assertIn(text, result.err)
                self.assertEqual("In Progress", status_of(result.final, 300))
                # delivery-check ran between the two reads.
                self.assertEqual(1, len([c for c in result.calls if pr_read(c, DELIVERY_FIELDS)]), result.calls)

    def test_a_pushed_head_that_moves_during_delivery_check_refuses_complete(self):
        # QA's probe on #1813: a push between set-status's read of the pushed head and delivery-check's read of the PR.
        commits = task_commits()
        lines = "\n- Head: %s\nLane: Standard\n" % commits["head"]
        later = "- PR #%d: the pushed head moved to %s while delivery-check ran; the local head is %s"
        stale = "- PR #%d: the local head %s isn't the pushed head %s"
        rows = {"behind, after a clean check": (
                    "behind", delivered(no_sub_task([{"number": 41, "state": "OPEN"}])),
                    [commits["behind"], commits["head"]], [later % (41, commits["head"], commits["behind"])]),
                "behind, after a problem": (
                    "behind", delivered(no_sub_task([{"number": 41, "state": "OPEN"}]),
                                        body="- Head: %s\n\nCloses #300\nLane: High\n" % commits["head"]),
                    [commits["behind"], commits["head"]],
                    ["- PR #41: the body has no Lane: Standard line",
                     later % (41, commits["head"], commits["behind"])]),
                "current, then pushed past": (
                    "head", delivered(no_sub_task([{"number": 41, "state": "OPEN"}])),
                    [commits["head"], commits["ahead"]], [later % (41, commits["ahead"], commits["head"])]),
                "behind, then pushed past": (
                    "behind", delivered(no_sub_task([{"number": 41, "state": "OPEN"}])),
                    [commits["behind"], commits["ahead"]], [later % (41, commits["ahead"], commits["behind"])]),
                "a queued PR": ("behind", queued_task("Closes #300" + lines), [commits["behind"], commits["head"]],
                                [later % (501, commits["head"], commits["behind"])]),
                # Already behind at the first read and still behind at the second: the first gap says it all.
                "behind at both reads": (
                    "behind", delivered(no_sub_task([{"number": 41, "state": "OPEN"}])),
                    [commits["head"], commits["head"]], [stale % (41, commits["behind"], commits["head"])]),
                # Behind at the first read, the pushed head back at the local head at the second.
                "behind, then back at the local head": (
                    "behind", delivered(no_sub_task([{"number": 41, "state": "OPEN"}])),
                    [commits["head"], commits["behind"]], [stale % (41, commits["behind"], commits["head"])]),
                # A head that is a run of characters across the other two's join isn't either of them.
                "behind, then a head that straddles the two": (
                    "behind", delivered(no_sub_task([{"number": 41, "state": "OPEN"}])),
                    [commits["head"], commits["behind"][1:] + commits["head"][:1]],
                    [stale % (41, commits["behind"], commits["head"]),
                     later % (41, commits["behind"][1:] + commits["head"][:1], commits["behind"])])}
        for name, (local, state, reads, gaps) in rows.items():
            with self.subTest(row=name):
                result = run(["300", "Complete"], state | {"head_reads": reads}, prepare=at(local))
                self.assertRefused(result, [])
                self.assertEqual(("", "\n".join([DELIVERY_REFUSAL] + gaps) + "\n"), (result.out, result.err))
                self.assertEqual("In Progress", status_of(result.final, 300))


class SetStatusTests(SetStatusCase):
    """set_status: only Complete checks sub-issues."""

    def test_complete_is_set_when_every_sub_issue_is_complete_ready_or_done(self):
        state = scenario([item(300, "In Progress"), item(301, "Complete"), item(305, "Done"), item(309, "Complete"),
                          item(311, "Ready"), item(313, "Complete", repository=PARTNER_SLUG)],
                         {300: [sub(301, "closed"), sub(305, "closed"), sub(309), sub(311, "closed"),
                                sub(300, "closed", repository=OTHER_SLUG),
                                sub(313, "closed", repository=PARTNER_SLUG)]})
        self.assertSet(run(["300", "Complete"], state), item_id(300), 300, "Complete")

    def test_other_statuses_are_set_without_reading_sub_issues(self):
        for status in ("Todo", "Planned", "In Progress", "Needs Review"):
            with self.subTest(status=status):
                result = run(["300", status], scenario([item(300, "Complete"), item(302, "Todo")], {300: [sub(302)]}))
                # The only api calls are lookups of #300 itself (its REST record and project item): no sub-issue list,
                # and no lookup of #302.
                self.assertEqual([], [c for c in result.calls if c[:1] == ["api"] and c[-1] not in (
                    "number=300", ISSUE_300) and not project_read(c) and not item_read(c)])
                self.assertSet(result, item_id(300), 300, status)

    def test_a_failed_item_edit_exits_3_without_a_status_line(self):
        state = scenario([item(300, "Todo")], raw_error={"item-edit": "HTTP 502: Bad Gateway"})
        result = run(["300", "Planned"], state)
        self.assertEqual(3, result.code, result.err)
        self.assertIn("item-edit failed", result.err)
        self.assertNotIn("Status:", result.out)
        self.assertEqual("Todo", status_of(result.final, 300))


class GhOutputTests(SetStatusCase):
    """gh and main: unexpected gh output is a failure, not a crash."""

    def test_unexpected_gh_output_exits_3_without_writes(self):
        # The item-lookup rows set Planned, which reads no sub-issues and no closing PRs, so their bad GraphQL output
        # reaches project_item (#685); Complete would send it to the closing-PR query first. The sub-issue rows set
        # Complete and fail before any item lookup.
        # The sub_issues object is that read's answer alone: a raw "api" answer would reach #300's REST read first.
        sub_rows = {"sub_issues object (TypeError)": scenario([item(300, "Todo")],
                                                              {300: {"message": "Moved Permanently"}}),
                    "repository_url without /repos/": scenario(
                        [item(300, "Todo")], {300: [dict(sub(301), repository_url="https://example.invalid/x")]}),
                    "a Question's repository_url without /repos/": scenario(
                        [item(300, "Todo")], {300: [dict(sub(304, kind="Question"),
                                                         repository_url="https://example.invalid/x")]}),
                    "repository_url that isn't a string": scenario(
                        [item(300, "Todo")], {300: [dict(sub(301), repository_url=7)]}),
                    "repository_url with a trailing /issues": scenario(
                        [item(300, "Todo"), item(301, "Complete")],
                        {300: [dict(sub(301), repository_url=sub(301)["repository_url"] + "/issues")]}),
                    "a Question's repository_url with a trailing /issues": scenario(
                        [item(300, "Todo")], {300: [dict(sub(304, kind="Question"),
                                                         repository_url=sub(304)["repository_url"] + "/issues")]},
                        closing_prs={"300": [{"number": 9, "state": "OPEN"}]}),
                    "a Question's repository_url without an owner": scenario(
                        [item(300, "Todo")], {300: [dict(sub(304, kind="Question"),
                                                         repository_url="https://api.github.com/repos//" + NAME)]},
                        closing_prs={"300": [{"number": 9, "state": "OPEN"}]}),
                    "a Question's repository_url without a name": scenario(
                        [item(300, "Todo")], {300: [dict(sub(304, kind="Question"),
                                                         repository_url="https://api.github.com/repos/%s/" % OWNER)]},
                        closing_prs={"300": [{"number": 9, "state": "OPEN"}]})}
        lookup_rows = {
                "non-JSON item lookup": scenario([item(300, "Todo")], query_failures=item_failure("not json")),
                "item lookup without data (KeyError)": scenario([item(300, "Todo")],
                                                                query_failures=item_failure('{"errors": []}')),
                "item lookup of a missing issue (TypeError)": scenario(
                    [item(300, "Todo")], query_failures=item_failure('{"data": {"repository": {"issue": null}}}')),
                "item lookup with a Status that isn't an object (TypeError)": scenario(
                    [item(300, "Todo")], query_failures=item_failure(json.dumps({"data": {"repository": {"issue": {
                        "projectItems": {"nodes": [{"id": item_id(300), "fieldValueByName": "Todo", "project": {
                            "number": BOARD_NUMBER, "owner": {"login": OWNER}}}]}}}}}))),
                "item lookup output not UTF-8": scenario([item(300, "Todo")], query_failures=item_failure("\udcff x")),
                "item lookup error not UTF-8": scenario([item(300, "Todo")],
                                                        query_failures={"project_item": {"error": "\udcff x"}}),
                "item lookup JSON holding a byte that isn't UTF-8": scenario(
                    [item(300, "Todo")], query_failures=item_failure('{"data": null, "x": "\udcff"}'))}
        rows = [(name, "Complete", state, False) for name, state in sub_rows.items()]
        rows += [(name, "Planned", state, True) for name, state in lookup_rows.items()]
        for name, status, state, looked_up in rows:
            with self.subTest(row=name):
                result = run(["300", status], state)
                self.assertFailedWithoutWrites(result)
                self.assertEqual(1, len(result.err.splitlines()), result.err)
                self.assertEqual(looked_up, item_read(result.calls[-1]), result.calls)


class StatusIdTests(SetStatusCase):
    """status_ids: project, Status field and option IDs, looked up at run time."""

    def test_a_missing_status_field_or_option_exits_3_without_writes(self):
        rows = {"no Status field": [{"id": "PVTF_title", "name": "Title", "type": "ProjectV2Field"}],
                "no Planned option": [status_field(("Todo", "In Progress", "Complete", "Done"))]}
        for name, fields in rows.items():
            with self.subTest(row=name):
                self.assertFailedWithoutWrites(run(["300", "Planned"], scenario([item(300, "Todo")], fields=fields)))

    def test_the_ids_come_from_one_graphql_query_and_no_project_cli_read_is_made(self):
        result = run(["300", "Planned"], scenario([item(300, "Todo")]))
        self.assertSet(result, item_id(300), 300, "Planned")
        self.assertEqual([], [c for c in result.calls if c[:2] in (["project", "view"], ["project", "field-list"],
                                                                   ["project", "item-list"])])
        reads = [c for c in result.calls if project_read(c)]
        self.assertEqual(1, len(reads))
        self.assertEqual(["-f", "owner=" + OWNER, "-F", "number=%d" % BOARD_NUMBER, "-f", "statusField=Status"],
                         reads[0][4:])

    def test_the_project_query_is_built_from_the_selection_baseline_bugs_embeds(self):
        selection = getattr(set_status, "PROJECT_SELECTION", None)
        self.assertIsNotNone(selection, "set_status has no PROJECT_SELECTION")
        self.assertIn(selection, set_status.PROJECT_QUERY)
        self.assertEqual("""query($owner: String!, $number: Int!, $statusField: String!) {
  organization(login: $owner) { projectV2(number: $number) {
    id
    field(name: $statusField) { ... on ProjectV2SingleSelectField { id options { id name } } }
  } }
}""", set_status.PROJECT_QUERY)

    def test_each_wrong_shape_of_the_project_answer_keeps_its_exact_line(self):
        rows = {"no Status field": (dict(fields=[{"id": "PVTF_title", "name": "Title", "type": "ProjectV2Field"}]),
                                    "unexpected gh output: StopIteration()"),
                "no Planned option": (dict(fields=[status_field(("Todo", "In Progress", "Complete", "Done"))]),
                                      "unexpected gh output: StopIteration()"),
                "a project without an id": (dict(project_value={}), "unexpected gh output: KeyError('id')"),
                "a project that is a list": (dict(project_value=[]), "unexpected gh output: TypeError('list indices "
                                             "must be integers or slices, not str')"),
                "a failed project query": (dict(query_failures={"project": {"error": "HTTP 502: Bad Gateway"}}),
                                           "gh api graphql failed (exit 1): HTTP 502: Bad Gateway")}
        for name, (flags, reason) in rows.items():
            with self.subTest(row=name):
                result = run(["300", "Planned"], scenario([item(300, "Todo")], **flags))
                self.assertEqual((3, "", "set-status: %s\n" % reason), (result.code, result.out, result.err))
                self.assertEqual([], writes(result.calls))

    def test_a_rate_limited_read_is_exit_3_with_gh_apis_line_and_no_edit(self):
        # set_status.reported ends every Failure, a RateLimited included, with exit 3 (the plan's "exit 75" was wrong).
        for name in ("project", "question"):
            with self.subTest(read=name):
                state = scenario([item(300, "Todo")], query_failures={name: {"error": "gh-gate: wait", "code": 75}})
                result = run(["300", "Planned"], state)
                self.assertEqual((3, "", "set-status: gh api graphql failed (exit 75): gh-gate: wait\n"),
                                 (result.code, result.out, result.err))
                self.assertEqual([], edits(result.calls))

    def test_the_status_field_is_found_past_the_default_field_limit(self):
        fields = [{"id": "PVTF_text_%d" % i, "name": "Text %d" % i, "type": "ProjectV2Field"} for i in range(30)]
        result = run(["300", "Planned"], scenario([item(300, "Todo")], fields=fields + [status_field()]))
        self.assertSet(result, item_id(300), 300, "Planned")


class ProjectItemTests(SetStatusCase):
    """project_item_id: an issue that isn't on the project is added first; the issue is looked up, not the project
    listed."""

    def test_an_issue_not_on_the_project_is_added_then_set(self):
        result = run(["310", "Planned"], scenario([]))
        adds = [c for c in result.calls if c[:2] == ["project", "item-add"]]
        self.assertEqual(1, len(adds), result.calls)
        self.assertEqual("https://github.com/%s/issues/310" % SLUG, adds[0][adds[0].index("--url") + 1])
        self.assertLess(result.calls.index(adds[0]), result.calls.index(edits(result.calls)[0]))
        self.assertSet(result, "PVTI_added_310", 310, "Planned")

    def test_a_just_added_issue_is_set_without_listing_the_project(self):
        # #325: right after an add, the project listing returned one item more than its totalCount ("227 of 226").
        result = run(["310", "Planned"], scenario([], total_count_extra=-1))
        self.assertSet(result, "PVTI_added_310", 310, "Planned")
        self.assertEqual([], [c for c in result.calls if c[:2] == ["project", "item-list"]])


class ReadBackTests(SetStatusCase):
    """read_back: the Status is read back after the edit."""

    def test_a_read_back_that_differs_exits_3(self):
        result = run(["300", "Planned"], scenario([item(300, "Todo")], edit_noop=True))
        self.assertEqual(3, result.code, result.err)
        self.assertIn("Todo", result.err)
        self.assertIn("Planned", result.err)
        self.assertNotIn("Status:", result.out)

    def test_a_read_back_that_finds_the_issue_off_the_project_exits_3(self):
        result = run(["300", "Planned"], scenario([item(300, "Todo")], edit_removes=True))
        self.assertEqual(3, result.code, result.err)
        self.assertEqual("set-status: read back None for #300, expected 'Planned'", result.err.strip())
        self.assertNotIn("Status:", result.out)


# #300's REST record in each form that is a Question (#1620's is_question: type Question or the `question` label, open
# or closed), and in each near miss that isn't (exact case, the exact label).
QUESTIONS = {"type Question": sub(300, kind="Question"), "label question": sub(300, labels=("question",)),
             "closed, type Question": sub(300, "closed", kind="Question"),
             "label question, type Task": sub(300, labels=("area", "question"), kind="Task")}
NOT_QUESTIONS = {"no type or labels": sub(300), "type Task": sub(300, kind="Task"),
                 "type question": sub(300, kind="question"), "label Question": sub(300, labels=("Question",)),
                 "label questions": sub(300, labels=("questions",)), "label ' question'": sub(300, labels=(" question",)),
                 "closed, type Bug": sub(300, "closed", labels=("bug",), kind="Bug")}


class QuestionStatusTests(SetStatusCase):
    """question_refusal: a Question takes only Asked or Resolved, and only a Question takes them (#1693)."""

    def test_asked_and_resolved_are_set_on_a_question(self):
        for name, record in QUESTIONS.items():
            for status in ("Asked", "Resolved"):
                with self.subTest(issue=name, status=status):
                    result = run(["300", status], scenario([item(300, "Asked")], rest_issues={"300": record}))
                    self.assertSet(result, item_id(300), 300, status)
                    self.assertEqual(1, len([c for c in result.calls if question_read(c)]))
                    self.assertEqual([], [c for c in result.calls if c[:2] == ["api", ISSUE_300]])

    def test_every_other_status_is_refused_on_a_question(self):
        # Complete is refused for the Question before its blocking sub-issue #302 is read.
        for name, record in QUESTIONS.items():
            for status in ("Todo", "Planned", "In Progress", "Complete", "Needs Review"):
                with self.subTest(issue=name, status=status):
                    state = scenario([item(300, "Asked"), item(302, "Planned")], {300: [sub(302)]},
                                     rest_issues={"300": record})
                    result = run(["300", status], state)
                    self.assertEqual((2, "", IS_QUESTION % 300 + "\n"), (result.code, result.out, result.err))
                    self.assertEqual([True], [question_read(c) for c in result.calls])
                    self.assertEqual("Asked", status_of(result.final, 300))

    def test_asked_and_resolved_are_refused_on_an_issue_that_isnt_a_question(self):
        for name, record in NOT_QUESTIONS.items():
            for status in ("Asked", "Resolved"):
                with self.subTest(issue=name, status=status):
                    result = run(["300", status], scenario([item(300, "Todo")], rest_issues={"300": record}))
                    self.assertEqual((2, "", NOT_QUESTION % 300 + "\n"), (result.code, result.out, result.err))
                    self.assertEqual([True], [question_read(c) for c in result.calls])
                    self.assertEqual("Todo", status_of(result.final, 300))

    def test_a_question_label_past_the_first_hundred_still_makes_a_question(self):
        # The 101st label is on the second page of the labels: every page is read, so no label is cut off at 100.
        labels = ["label-%03d" % n for n in range(100)] + ["question"]
        for status in ("Todo", "Planned"):
            with self.subTest(status=status):
                state = scenario([item(300, "Asked")], rest_issues={"300": sub(300, labels=labels)})
                result = run(["300", status], state)
                self.assertEqual((2, "", IS_QUESTION % 300 + "\n"), (result.code, result.out, result.err))
                self.assertEqual([True, True], [question_read(c) for c in result.calls])
                self.assertIn("after=cursor-100", result.calls[1])
                self.assertEqual([], [c for c in result.calls if c[:2] in (["project", "item-add"],
                                                                           ["project", "item-edit"])])
        with self.subTest(row="a page with a next page and no cursor"):
            output = json.dumps({"data": {"repository": {"issue": {"number": 300, "issueType": None, "labels": {
                "nodes": [{"name": "a"}], "pageInfo": {"hasNextPage": True, "endCursor": None}}}}}})
            result = run(["300", "Planned"], scenario([item(300, "Todo")], query_failures={
                "question": {"output": output, "code": 0}}))
            self.assertEqual((3, "", "set-status: #300's labels have another page but no cursor to read it with\n"),
                             (result.code, result.out, result.err))

    def test_a_failed_or_misshapen_issue_read_exits_3_without_writes(self):
        record = sub(300, kind="Question")
        rows = {"not found": dict(rest_issues={}),
                "a failed read": dict(query_failures={"question": {"error": "HTTP 502: Bad Gateway"}})}
        for name, text in {"null": "null", "a list": "[]", "an empty string": '""', "0": "0", "a string": '"x"',
                           "an object": "{}"}.items():
            rows[name] = dict(query_failures={"question": {"output": text, "code": 0}})
        for name, value in {"no number": {k: v for k, v in record.items() if k != "number"},
                            "number null": record | {"number": None}, "number a list": record | {"number": []},
                            "another number": record | {"number": 301}, "number a string": record | {"number": "300"},
                            "no labels": {k: v for k, v in record.items() if k != "labels"},
                            "labels null": record | {"labels": None}, "labels an object": record | {"labels": {}},
                            "a label without a name": record | {"labels": [{}]},
                            "a label named null": record | {"labels": [{"name": None}]},
                            "type a list": record | {"type": []}, "type without a name": record | {"type": {}},
                            "type named null": record | {"type": {"name": None}}}.items():
            rows[name] = dict(rest_issues={"300": value})
        for status in ("Asked", "Todo"):
            for name, flags in rows.items():
                with self.subTest(row=name, status=status):
                    result = run(["300", status], scenario([item(300, "Planned")], **flags))
                    self.assertFailedWithoutWrites(result)
                    self.assertEqual(1, len(result.err.splitlines()), result.err)
                    self.assertTrue(result.err.startswith("set-status: "), result.err)
                    self.assertEqual("Planned", status_of(result.final, 300))

    def test_a_failed_question_read_is_gh_apis_line(self):
        for status in ("Asked", "Todo"):
            with self.subTest(status=status):
                state = scenario([item(300, "Planned")],
                                 query_failures={"question": {"error": "HTTP 502: Bad Gateway"}})
                result = run(["300", status], state)
                self.assertEqual((3, "", "set-status: gh api graphql failed (exit 1): HTTP 502: Bad Gateway\n"),
                                 (result.code, result.out, result.err))


MISSING = object()
STAFF = ["application-architect", "project-manager"]
# A project that uses every key the script reads. Its statuses and owners are literals, so a test names the data it
# changes; the copied script and fake gh read the same project data.
FULL = {
    "name": "kit-test", "productOwnerLogin": "a11smiles", "owners": {role: ["duty"] for role in STAFF + ["codex-reviewer", "product-owner", "business-analyst"]},
    "labels": {"type": ["bug"], "question": "question"}, "matrix": [{"id": "check", "command": ["true"]}],
    "review": {"codeReviewer": "copilot-pull-request-reviewer[bot]"},
    "repository": {"host": "github", "slug": SLUG, "defaultBranch": "main"},
    "tracker": {
        "kind": "github-project", "owner": OWNER, "number": BOARD_NUMBER, "statusField": "Status",
        "statuses": [{"name": name, "setBy": STAFF} for name in ("Todo", "Planned", "In Progress", "Complete")]
        + [{"name": "Ready", "setBy": ["codex-reviewer"]},
           {"name": "Not Ready", "setBy": ["codex-reviewer"]},
           {"name": "Needs Review", "setBy": STAFF},
           {"name": "Done", "setBy": ["product-owner"]},
           {"name": "Asked", "setBy": STAFF},
           {"name": "Answered", "setBy": ["product-owner"]},
           {"name": "Resolved", "setBy": STAFF}],
        "scriptSetBy": STAFF,
        "completion": {"status": "Complete", "finished": ["Complete", "Ready", "Done"]},
        "questions": {"type": "Question", "statuses": ["Asked", "Resolved"]}}}
MINIMAL = {key: FULL[key] for key in ("name", "owners", "labels", "matrix")}
SETTABLE_USAGE = 'usage: set-status.sh <issue-number> <Todo|Planned|"In Progress"|Complete|"Needs Review"|Asked|Resolved>'


def project_with(*edits, base=FULL):
    """A deep copy of `base` with each (path, value) applied; a path is a tuple of keys and list indexes, and a value
    of MISSING removes the key."""
    data = copy.deepcopy(base)
    for path, value in edits:
        parent = data
        for key in path[:-1]:
            parent = parent[key]
        if value is MISSING:
            del parent[path[-1]]
        else:
            parent[path[-1]] = value
    return data


def run_project(project, args, state, **kwargs):
    """run() on a copy of the script beside `project` (copy_script), in a project of its own."""
    return run(args, state, prepare=lambda tmp: copy_script(tmp, project),
               command=lambda tmp: os.path.join(tmp, ".process", "scripts", "set-status.sh"),
               environment=lambda env: {**env, "FAKE_GH_PROJECT": os.path.join(env["HOME"], ".process", "project.json")},
               **kwargs)


# The portability terms main's heavy-lock kit files and heavy_wrapper.py hold, and only they: the script names the lane wrapper whose
# command group it can end, and its runner runs this project's real wrapper in a synthetic project. Any other file,
# and any other term in these two, is still reported.
# (The terms are joined from parts so that this file doesn't hold them itself: the scan reads this file too.)
LANE = "heavy" + "-lane"
LANE_RUNNER = "run_heavy" + "_lane.py"  # the runner the kit holds for this project's slot script
ALLOWED_TERMS = {"heavy-lock.py": {LANE},
                 "heavy_wrapper.py": {LANE},
                 "tests/run_heavy_lock.py": {"multi" + "pli", LANE, "heavy" + "_lane", "multi" + "pli_" + "heavy" + "_lane_pool"},
                 "tests/" + LANE_RUNNER: {"multi" + "pli", LANE, "heavy" + "_lane", "multi" + "pli_" + "heavy" + "_lane_pool"},
                 # QA-matrix tests check the project's own pool and lane names; the manual-ops fixture is #2319's
                 # verbatim snapshot of the audited files.
                 "tests/run_qa_matrix.py": {"multi" + "pli", "heavy" + "_lane", "multi" + "pli_sql_pool"},
                 "tests/fixtures/manual-ops/inventory-82cc1f546.md": {LANE}}


def portability_found(folder, terms, allowed):
    """Each "<path under folder>: <term>" for a term (case-folded) that a file under `folder` holds, but for the
    (path, term) pairs `allowed` gives."""
    found = []
    for directory, _, names in os.walk(folder):
        for name in names:
            if name.endswith(".pyc"):
                continue
            path = os.path.relpath(os.path.join(directory, name), folder).replace(os.sep, "/")
            with open(os.path.join(directory, name), encoding="utf-8") as f:
                text = f.read().casefold()
            found += ["%s: %s" % (path, term) for term in map(str.casefold, terms)
                      if term in text and term not in allowed.get(path, ())]
    return found


class ProjectDataTests(SetStatusCase):
    """The values the script reads from project.json: the real file, and no moved file naming a project's own terms."""

    def test_the_project_json_holds_each_value_the_script_reads(self):
        tracker = PROJECT_DATA["tracker"]
        setters = {s["name"]: s["setBy"] for s in tracker["statuses"]}
        self.assertEqual({"Todo": STAFF, "Planned": STAFF, "In Progress": STAFF, "Complete": STAFF,
                          "Ready": ["codex-reviewer"], "Not Ready": ["codex-reviewer", "codex-train-operator"],
                          "Needs Review": STAFF, "Merged": ["codex-train-operator"], "Done": ["product-owner"],
                          "Asked": ["business-analyst"], "Answered": ["product-owner"],
                          "Resolved": ["business-analyst"]}, setters)  # Merged and the train's Not Ready: #2456
        # The statuses the script never sets are in the script, whatever refusal text this file holds (FloorTests).
        self.assertEqual(STAFF + ["business-analyst"], tracker["scriptSetBy"])
        # Merged finishes a child as Ready and Done do (#2456, Copilot on PR #2625).
        self.assertEqual({"status": "Complete", "finished": ["Complete", "Ready", "Merged", "Done"]},
                         tracker["completion"])
        self.assertEqual({"type": "Question", "statuses": ["Asked", "Resolved"]}, tracker["questions"])

    def test_no_moved_file_names_a_portability_term(self):
        terms = [term.casefold() for term in PROJECT_DATA["portability"]["terms"]]
        self.assertEqual([], portability_found(os.path.join(repo_root, ".process", "scripts"), terms, ALLOWED_TERMS))

    def test_the_allowance_hides_no_other_file_and_no_other_term(self):
        with tempfile.TemporaryDirectory() as folder:
            os.makedirs(os.path.join(folder, "tests"))
            for name in ("heavy-lock.py", os.path.join("tests", "run_heavy_lock.py"), os.path.join("tests", LANE_RUNNER),
                         LANE_RUNNER, "other.py"):
                with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
                    f.write(LANE + " Alpha-Term")
            found = portability_found(folder, [LANE, "ALPHA-term"], ALLOWED_TERMS)
        self.assertEqual(["heavy-lock.py: alpha-term", "other.py: alpha-term", "other.py: " + LANE,
                          LANE_RUNNER + ": alpha-term", LANE_RUNNER + ": " + LANE,
                          "tests/" + LANE_RUNNER + ": alpha-term", "tests/run_heavy_lock.py: alpha-term"], sorted(found))


class SkippedPartTests(SetStatusCase):
    """main and set_status: a project.json without an optional key skips that part and names it on stderr."""

    def assertSkipped(self, result, *named):
        self.assertEqual(0, result.code, result.err)
        for text in named:
            self.assertIn(text, result.err)
        self.assertNotIn("Traceback", result.err)

    def test_a_minimal_project_without_a_tracker_skips_every_status_change(self):
        for args in (["300", "Planned"], ["300", "Complete"]):
            with self.subTest(args=args):
                result = run_project(MINIMAL, args, scenario([item(300, "Todo")]))
                self.assertSkipped(result, "set-status: skipped: no tracker")
                self.assertIn('"tracker"', result.err)
                self.assertEqual((0, "", []), (result.code, result.out, result.calls))
                self.assertEqual("Todo", status_of(result.final, 300))

    def test_a_tracker_without_a_repository_skips(self):
        result = run_project(project_with((("repository",), MISSING)), ["300", "Planned"],
                             scenario([item(300, "Todo")]))
        self.assertSkipped(result, "set-status: skipped: no repository", '"repository"')
        self.assertEqual((0, "", []), (result.code, result.out, result.calls))

    def test_a_tracker_of_another_kind_skips(self):
        result = run_project(project_with((("tracker", "kind"), "jira")), ["300", "Planned"],
                             scenario([item(300, "Todo")]))
        self.assertSkipped(result, "set-status: skipped: tracker kind jira")
        self.assertEqual((0, "", []), (result.code, result.out, result.calls))


class FailClosedTests(SetStatusCase):
    """read_tracker: a project with a tracker must hold the keys that guard its statuses (tracker.scriptSetBy,
    tracker.completion, tracker.questions), and a finished status can't come before the completion status; each is
    exit 1, one line naming the key, no gh call (the architect's ruling A on #1831)."""

    def test_a_tracker_missing_a_guard_key_is_refused_naming_the_key_without_gh_calls(self):
        for key in ("scriptSetBy", "completion", "questions"):
            for status in ("Planned", "Complete", "Asked"):
                with self.subTest(key=key, status=status):
                    result = run_project(project_with((("tracker", key), MISSING)), ["300", status],
                                         scenario([item(300, "Todo")]))
                    self.assertEqual((1, [], "set-status: project.json: tracker.%s is required\n" % key),
                                     (result.code, result.calls, result.err))

    def test_a_finished_status_before_the_completion_status_is_refused_without_gh_calls(self):
        for early in ("Todo", "Planned", "In Progress"):
            with self.subTest(finished=early):
                project = project_with((("tracker", "completion", "finished"), ["Complete", "Ready", "Done", early]))
                result = run_project(project, ["300", "Planned"], scenario([item(300, "Todo")]))
                self.assertEqual(1, result.code, result.err)
                self.assertEqual([], result.calls)
                self.assertTrue(result.err.startswith("set-status: project.json: tracker.completion.finished "),
                                result.err)

    def test_a_finished_status_after_the_completion_status_is_not_refused(self):
        project = project_with((("tracker", "completion", "finished"), ["Complete", "Needs Review", "Resolved"]))
        self.assertSet(run_project(project, ["300", "Planned"], scenario([item(300, "Todo")])), item_id(300), 300,
                       "Planned")


class BusinessAnalystTests(SetStatusCase):
    """A script that acts for the business analyst (tracker.scriptSetBy names it) sets the question statuses its
    setBy gives it, on a Question only, and refuses the floor statuses and every other status its owners don't set."""

    PROJECT = project_with((("tracker", "scriptSetBy"), ["business-analyst"]),
                           (("tracker", "statuses", 8, "setBy"), ["business-analyst"]),
                           (("tracker", "statuses", 10, "setBy"), ["business-analyst"]))

    def test_the_business_analyst_sets_asked_and_resolved_on_a_question(self):
        for status in ("Asked", "Resolved"):
            with self.subTest(status=status):
                state = scenario([item(300, "Asked")], rest_issues={"300": sub(300, kind="Question")})
                self.assertSet(run_project(self.PROJECT, ["300", status], state), item_id(300), 300, status)

    def test_the_business_analyst_sets_neither_asked_nor_resolved_on_an_issue_that_is_not_a_question(self):
        result = run_project(self.PROJECT, ["300", "Asked"],
                             scenario([item(300, "Todo")], rest_issues={"300": sub(300, kind="Task")}))
        self.assertEqual((2, NOT_QUESTION % 300 + "\n", []), (result.code, result.err, writes(result.calls)))

    def test_the_business_analyst_sets_no_status_the_other_owners_set_and_no_floor_status(self):
        refused = {"Todo": "Refused: Todo is set only by application-architect, project-manager.",
                   "Planned": "Refused: Planned is set only by application-architect, project-manager.",
                   "Complete": "Refused: Complete is set only by application-architect, project-manager.",
                   "Done": DONE_REFUSAL, "Ready": READY_REFUSAL, "Not Ready": NOT_READY_REFUSAL,
                   "Answered": ANSWERED_REFUSAL}
        for status, message in refused.items():
            with self.subTest(status=status):
                result = run_project(self.PROJECT, ["300", status], scenario([item(300, "Todo")]))
                self.assertEqual((2, message + "\n", []), (result.code, result.err, result.calls))


class FloorTests(SetStatusCase):
    """main and set_status: Done, Ready, Not Ready and Answered are never set by this script, in any spelling and
    whatever project.json says (the architect's ruling B on #1831): exit 2, the messages the script always printed,
    no gh call."""

    FLOOR = {"Done": DONE_REFUSAL, "Ready": READY_REFUSAL, "Not Ready": NOT_READY_REFUSAL,
             "Answered": ANSWERED_REFUSAL}
    EDITS = {
        "scriptSetBy deleted": [(("tracker", "scriptSetBy"), MISSING)],
        "codex-reviewer added to scriptSetBy": [(("tracker", "scriptSetBy"), STAFF + ["codex-reviewer"])],
        "product-owner added to scriptSetBy": [(("tracker", "scriptSetBy"), STAFF + ["product-owner"])],
        "Done set by the architect": [(("tracker", "statuses", 7, "setBy"), ["application-architect"])],
        "Ready set by the project manager": [(("tracker", "statuses", 4, "setBy"), ["project-manager"])],
        "Not Ready set by the project manager": [(("tracker", "statuses", 5, "setBy"), ["project-manager"])],
        "Answered set by the project manager": [(("tracker", "statuses", 9, "setBy"), ["project-manager"])],
        "a refusal text for each": [(("tracker", "statuses", i, "refusal"), "Allowed.") for i in (4, 5, 7, 9)],
        "no statuses edit": []}

    def test_a_floor_status_is_refused_in_any_spelling_whatever_the_project_says_without_gh_calls(self):
        for name, edits_ in self.EDITS.items():
            project = project_with(*edits_)
            for status, message in self.FLOOR.items():
                for word in (status, status.upper(), status.swapcase()):
                    with self.subTest(project=name, word=word):
                        result = run_project(project, ["300", word], scenario([item(300, "Complete")]))
                        self.assertEqual((2, message + "\n", []), (result.code, result.err, result.calls))

    def test_a_floor_status_is_refused_even_when_project_json_is_unreadable(self):
        for status, message in self.FLOOR.items():
            with self.subTest(status=status):
                result = run_project("{", ["300", status], scenario([item(300, "Complete")]))
                self.assertEqual((2, message + "\n", []), (result.code, result.err, result.calls))

    def test_the_refusals_the_importers_read_hold_the_floor_whatever_the_project_says(self):
        code = ("import importlib.util, json, sys\n"
                "spec = importlib.util.spec_from_file_location('set_status', sys.argv[1])\n"
                "module = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(module)\n"
                "print(json.dumps(module.REFUSALS, sort_keys=True))\n")
        project = project_with(*self.EDITS["a refusal text for each"], *self.EDITS["Done set by the architect"])
        with tempfile.TemporaryDirectory(prefix="set-status-refusals-") as tmp:
            copied = copy_script(tmp, project)
            done = subprocess.run([sys.executable, "-I", "-B", "-c", code, os.path.join(os.path.dirname(copied),
                                                                                         "set_status.py")],
                                  capture_output=True, text=True, timeout=60)
        self.assertEqual(0, done.returncode, done.stderr)
        floor = {k.casefold(): v for k, v in self.FLOOR.items()}
        self.assertEqual(floor, json.loads(done.stdout))

    def test_a_status_whose_name_is_part_of_a_floor_status_is_not_refused(self):
        project = project_with((("tracker", "statuses"), FULL["tracker"]["statuses"] + [{"name": "Not", "setBy": STAFF}]))
        field = dict(status_field(), options=status_field()["options"] + [{"id": "opt_not", "name": "Not"}])
        result = run_project(project, ["300", "Not"], scenario([item(300, "Todo")], fields=[field]))
        self.assertEqual("opt_not", edits(result.calls)[0][-3])

    def test_set_status_itself_refuses_a_floor_status_before_any_gh_call(self):
        sys.path.insert(0, os.path.join(here, ".."))
        import set_status
        for status, message in self.FLOOR.items():
            for word in (status, status.upper()):
                with self.subTest(word=word), unittest.mock.patch.object(set_status, "gh") as gh, \
                        contextlib.redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(2, set_status.set_status(300, word))
                    self.assertEqual(message + "\n", err.getvalue())
                    gh.assert_not_called()


class DataDrivenTests(SetStatusCase):
    """Each value the script reads from project.json changes what it does."""

    def test_a_status_whose_setters_are_not_the_script_owners_is_refused_in_any_case_before_gh(self):
        project = project_with((("tracker", "statuses", 1, "setBy"), ["product-owner"]))
        for word in ("Planned", "planned", "PLANNED", "pLaNnEd"):
            with self.subTest(word=word):
                result = run_project(project, ["300", word], scenario([item(300, "Todo")]))
                self.assertEqual((2, [], "Refused: Planned is set only by product-owner.\n"),
                                 (result.code, result.calls, result.err))

    def test_a_refusal_text_in_the_data_is_printed_as_given(self):
        project = project_with((("tracker", "statuses", 1, "setBy"), ["product-owner"]),
                               (("tracker", "statuses", 1, "refusal"), "Planning is closed. Ünï"))
        result = run_project(project, ["300", "Planned"], scenario([item(300, "Todo")]))
        self.assertEqual((2, [], "Planning is closed. Ünï\n"), (result.code, result.calls, result.err))

    def test_the_usage_lists_the_statuses_the_script_owners_set(self):
        project = project_with((("tracker", "statuses", 1, "setBy"), ["product-owner"]))
        result = run_project(project, ["300", "Bogus"], scenario([item(300, "Todo")]))
        self.assertEqual((1, [], SETTABLE_USAGE.replace("Planned|", "") + "\n"),
                         (result.code, result.calls, result.err))

    def test_the_finished_statuses_come_from_the_data(self):
        project = project_with((("tracker", "completion", "finished"), ["Needs Review"]))
        done = scenario([item(300, "In Progress"), item(301, "Needs Review")], {300: [sub(301, "closed")]})
        self.assertSet(run_project(project, ["300", "Complete"], done), item_id(300), 300, "Complete")
        ready = scenario([item(300, "In Progress"), item(301, "Ready")], {300: [sub(301, "closed")]})
        self.assertRefused(run_project(project, ["300", "Complete"], ready), ["#301 (Ready)"])

    def test_the_status_that_needs_finished_sub_issues_comes_from_the_data(self):
        project = project_with((("tracker", "completion", "status"), "Needs Review"),
                               (("tracker", "completion", "finished"), ["Needs Review"]))
        state = scenario([item(300, "In Progress"), item(301, "Todo")], {300: [sub(301)]})
        refused = run_project(project, ["300", "Needs Review"], state)
        self.assertRefused(refused, ["#300 can't be Needs Review while a sub-issue isn't Needs Review.",
                                     "#301 (Todo)"])
        self.assertSet(run_project(project, ["300", "Complete"], state), item_id(300), 300, "Complete")

    def test_the_question_type_and_statuses_come_from_the_data(self):
        project = project_with((("tracker", "questions"), {"type": "Query", "statuses": ["Asked"]}))
        state = scenario([item(300, "Asked")], rest_issues={"300": sub(300, kind="Query")})
        refused = run_project(project, ["300", "Planned"], state)
        self.assertEqual((2, "Refused: #300 is a Query; set Asked.\n"), (refused.code, refused.err))
        self.assertSet(run_project(project, ["300", "Asked"], state), item_id(300), 300, "Asked")
        plain = scenario([item(300, "Todo")], rest_issues={"300": sub(300, kind="Task")})
        not_query = run_project(project, ["300", "Asked"], plain)
        self.assertEqual((2, "Refused: #300 isn't a Query; Asked is for Querys.\n"), (not_query.code, not_query.err))

    def test_the_question_label_comes_from_the_data(self):
        project = project_with((("labels", "question"), "ask"))
        state = scenario([item(300, "Asked")], rest_issues={"300": sub(300, labels=("ask",))})
        self.assertSet(run_project(project, ["300", "Resolved"], state), item_id(300), 300, "Resolved")
        other = scenario([item(300, "Asked")], rest_issues={"300": sub(300, labels=("question",))})
        self.assertEqual("Refused: #300 isn't a Question; Asked and Resolved are for Questions.\n",
                         run_project(project, ["300", "Resolved"], other).err)

    def test_the_status_field_comes_from_the_data(self):
        project = project_with((("tracker", "statusField"), "Stage"))
        # A field named Status (the default name) comes first, with another ID. The fake gh refuses an edit of any
        # field not named Status (its hardcoded value), so the edit call is the evidence: it names Stage's ID.
        decoy = dict(status_field(), id="PVTSSF_decoy")
        stage = dict(status_field(), name="Stage", id="PVTSSF_stage")
        result = run_project(project, ["300", "Planned"], scenario([item(300, "Todo")], fields=[decoy, stage]))
        self.assertEqual(["--field-id", "PVTSSF_stage"], edits(result.calls)[0][6:8])
        self.assertEqual([], edits(run_project(project, ["300", "Planned"],
                                               scenario([item(300, "Todo")], fields=[decoy])).calls))

    def test_the_tracker_owner_and_number_come_from_the_data(self):
        project = project_with((("tracker", "owner"), "OtherOrg"), (("tracker", "number"), 7))
        result = run_project(project, ["300", "Planned"], scenario([item(300, "Todo")]))
        # The Question rule reads the issue first, then the board is looked up from the project's owner and number.
        self.assertTrue(question_read(result.calls[0]), result.calls[0])
        self.assertTrue(project_read(result.calls[1]), result.calls[1])
        self.assertEqual(["-f", "owner=OtherOrg", "-F", "number=7", "-f", "statusField=Status"], result.calls[1][4:])
        self.assertSet(result, item_id(300), 300, "Planned")

    def test_the_item_read_names_the_status_field_by_variable_from_the_data(self):
        project = project_with((("tracker", "statusField"), "Stage"))
        result = run_project(project, ["300", "Planned"], scenario([item(300, "Todo")], fields=[
            dict(status_field(), name="Stage")]))
        self.assertSet(result, item_id(300), 300, "Planned")
        reads = [c for c in result.calls if item_read(c)]
        self.assertTrue(reads, result.calls)
        for call in reads:
            self.assertIn("statusField=Stage", call)
            self.assertNotIn('name: "Status"', call[3])
            self.assertIn("fieldValueByName(name: $statusField)", call[3])

    def test_the_repository_comes_from_the_data(self):
        project = project_with((("repository", "slug"), "OtherOrg/other-repo"))
        result = run_project(project, ["300", "Planned"], scenario([item(300, "Todo")]))
        self.assertTrue(question_read(result.calls[0]), result.calls[0])
        self.assertEqual(["-f", "owner=OtherOrg", "-f", "name=other-repo", "-F", "number=300"], result.calls[0][4:])

    def test_a_project_without_a_question_label_still_sets_a_status(self):
        project = project_with((("labels", "question"), MISSING))
        state = scenario([item(300, "Todo")], rest_issues={"300": sub(300, labels=("question",))})
        self.assertSet(run_project(project, ["300", "Planned"], state), item_id(300), 300, "Planned")

    def test_a_status_with_several_setters_is_set_when_one_is_a_script_owner(self):
        project = project_with((("tracker", "statuses", 1, "setBy"), ["product-owner", "project-manager"]))
        self.assertSet(run_project(project, ["300", "Planned"], scenario([item(300, "Todo")])), item_id(300), 300,
                       "Planned")

    def test_the_default_refusal_names_every_setter_in_the_datas_order(self):
        project = project_with((("tracker", "statuses", 1, "setBy"), ["product-owner", "codex-reviewer"]))
        result = run_project(project, ["300", "Planned"], scenario([item(300, "Todo")]))
        self.assertEqual("Refused: Planned is set only by product-owner, codex-reviewer.\n", result.err)

    def test_a_project_error_is_reported_before_a_usage_error(self):
        result = run_project(project_with((("tracker", "number"), 0)), [], scenario([]))
        self.assertEqual((1, "set-status: project.json: tracker.number must be a positive integer\n"),
                         (result.code, result.err))


# Each row is ((path, value), the key the refusal names): a wrong value for each key the script reads.
TEXTS = [MISSING, "", 5, None, ["x"]]
LISTS = [MISSING, [], "x", 5, None, [5], [""], ["Nope"]]
SWEEP = (
    [((("repository",), v), "repository") for v in ("x", [], None, 5)]
    + [((("repository",), {}), "repository.slug")]
    + [((("repository", "slug"), v), "repository.slug") for v in (MISSING, "", 5, None, "noslash", "a/b/c", "a b/c")]
    + [((("tracker",), v), "tracker") for v in ("x", [], None, 5)]
    + [((("tracker",), {}), "tracker.kind")]
    + [((("tracker", "kind"), v), "tracker.kind") for v in TEXTS]
    + [((("tracker", "owner"), v), "tracker.owner") for v in TEXTS]
    + [((("tracker", "number"), v), "tracker.number") for v in (MISSING, 0, -1, "2", 2.0, 2.5, True, None)]
    + [((("tracker", "statusField"), v), "tracker.statusField") for v in TEXTS]
    + [((("tracker", "statuses"), v), "tracker.statuses") for v in (MISSING, [], "x", {}, 5, None)]
    + [((("tracker", "statuses"), v), "tracker.statuses[0]") for v in ([5], [None], [[]])]
    + [((("tracker", "statuses", 0, "name"), v), "tracker.statuses[0].name") for v in TEXTS]
    + [((("tracker", "statuses", 0, "setBy"), v), "tracker.statuses[0].setBy")
       for v in (MISSING, [], "x", 5, None, [5], [""], ["nobody"])]
    + [((("tracker", "statuses", 0, "refusal"), v), "tracker.statuses[0].refusal") for v in ("", 5, None, ["x"])]
    + [((("tracker", "statuses", 1, "name"), "Todo"), "tracker.statuses[1].name")]
    + [((("tracker", "scriptSetBy"), v), "tracker.scriptSetBy") for v in LISTS]
    + [((("tracker", "completion"), v), "tracker.completion") for v in (MISSING, "x", [], None, 5)]
    + [((("tracker", "completion", "finished"), ["Complete", early]), "tracker.completion.finished")
       for early in ("Todo", "Planned", "In Progress")]
    + [((("tracker", "completion"), {}), "tracker.completion.status")]
    + [((("tracker", "completion", "status"), v), "tracker.completion.status") for v in TEXTS + ["Nope"]]
    + [((("tracker", "completion", "finished"), v), "tracker.completion.finished") for v in LISTS]
    + [((("tracker", "questions"), v), "tracker.questions") for v in (MISSING, "x", [], None, 5)]
    + [((("tracker", "questions"), {}), "tracker.questions.type")]
    + [((("tracker", "questions", "type"), v), "tracker.questions.type") for v in TEXTS]
    + [((("tracker", "questions", "statuses"), v), "tracker.questions.statuses") for v in LISTS]
    + [((("labels",), v), "labels") for v in ("x", [], None, 5)]
    + [((("labels", "question"), v), "labels.question") for v in ("", 5, None, ["x"])]
    + [((("owners",), v), "owners") for v in (MISSING, "x", [], None, 5)]
    + [((("owners",), {}), "tracker.statuses[0].setBy")]
    # A name that is part of a known one, or a known one with another letter, is not known.
    + [((("tracker", "statuses", 0, "setBy"), ["manager"]), "tracker.statuses[0].setBy")]
    + [((("tracker", "scriptSetBy"), ["manager"]), "tracker.scriptSetBy")]
    + [((("tracker", "completion", "status"), "Compl"), "tracker.completion.status")]
    + [((("tracker", "completion", "finished"), ["Compl"]), "tracker.completion.finished")]
    + [((("tracker", "questions", "statuses"), ["Ask"]), "tracker.questions.statuses")]
)


class EveryInputTests(SetStatusCase):
    """Every project.json key the script reads, wrong in each way (absent, empty, wrong type, unknown name): a
    one-line project.json refusal naming the key, exit 1, no gh call."""

    def test_a_wrong_value_for_a_key_is_refused_naming_the_key_without_gh_calls(self):
        for edit, key in SWEEP:
            with self.subTest(path=edit[0], value=repr(edit[1]) if edit[1] is not MISSING else "missing"):
                result = run_project(project_with(edit), ["300", "Planned"], scenario([item(300, "Todo")]))
                self.assertEqual(1, result.code, result.err)
                self.assertEqual([], result.calls)
                self.assertEqual("set-status: project.json: ", result.err[:26])
                self.assertTrue(result.err.startswith("set-status: project.json: %s " % key), result.err)
                self.assertEqual(1, len(result.err.splitlines()), result.err)
                self.assertNotIn("Traceback", result.err)

    def test_an_unreadable_project_json_is_refused_without_gh_calls(self):
        rows = {"not JSON": "{", "empty file": "", "an array": "[]", "null": "null", "a string": '"x"'}
        for name, text in rows.items():
            with self.subTest(row=name):
                result = run_project(text, ["300", "Planned"], scenario([item(300, "Todo")]))
                self.assertEqual(1, result.code, result.err)
                self.assertEqual([], result.calls)
                self.assertEqual("set-status: project.json: ", result.err[:26])
                self.assertNotIn("Traceback", result.err)

    def test_a_missing_project_json_is_refused_without_gh_calls(self):
        def prepare(tmp):
            copy_script(tmp)
            os.remove(os.path.join(tmp, ".process", "project.json"))
        result = run(["300", "Planned"], scenario([item(300, "Todo")]), prepare=prepare,
                     command=lambda tmp: os.path.join(tmp, ".process", "scripts", "set-status.sh"))
        self.assertEqual((1, []), (result.code, result.calls))
        self.assertEqual("set-status: project.json: ", result.err[:26])

    def test_a_bad_issue_number_or_argument_count_is_a_usage_error_even_without_a_tracker(self):
        for args in ([], ["300"], ["0", "Planned"], ["abc", "Planned"], ["300", "Planned", "x"]):
            with self.subTest(args=args):
                result = run_project(MINIMAL, args, scenario([]))
                self.assertEqual((1, [], "usage: set-status.sh <issue-number> <status>\n"),
                                 (result.code, result.calls, result.err))


class IsolatedRunTests(SetStatusCase):
    """set-status.sh runs python3 -I: a module planted beside set_status.py is never imported (as the other scripts)."""

    def test_a_json_module_planted_beside_the_script_is_not_imported(self):
        def prepare(tmp):
            copy_script(tmp, MINIMAL)
            with open(os.path.join(tmp, ".process", "scripts", "json.py"), "w", encoding="utf-8") as f:
                f.write("import sys\nsys.exit(7)\n")
        result = run(["300", "Planned"], scenario([item(300, "Todo")]), prepare=prepare,
                     command=lambda tmp: os.path.join(tmp, ".process", "scripts", "set-status.sh"))
        self.assertEqual((0, []), (result.code, result.calls), result.err)
        self.assertIn("skipped: no tracker", result.err)


class OldPathTests(SetStatusCase):
    """The wrappers that stay at the old .claude/scripts paths run the moved script, the moved module and the moved
    runner."""

    old_scripts = os.path.join(repo_root, ".claude", "scripts")

    @staticmethod
    def launcher(folder, python_file):
        """A sh launcher in `folder` that runs `python_file` with python3 -I and the arguments it gets."""
        path = os.path.join(folder, "launch")
        with open(path, "w") as f:
            f.write('#!/bin/sh\nexec python3 -I "%s" "$@"\n' % python_file)
        os.chmod(path, 0o755)
        return path

    def linked_python(self, target):
        """A launcher that runs a symlink to `target` (a path, or a function of the run's folder), found by the
        script through that link's real path."""
        def command(tmp):
            os.mkdir(os.path.join(tmp, "elsewhere"))
            link = os.path.join(tmp, "elsewhere", "set_status.py")
            os.symlink(target(tmp) if callable(target) else target, link)
            return self.launcher(os.path.join(tmp, "elsewhere"), link)
        return command

    def copied_wrapper(self, tmp, project_beside=True):
        """Copy the old module path to tmp/scripts, beside a copy of the moved script when `project_beside`; its
        path."""
        if project_beside:
            copy_script(tmp)
        os.makedirs(os.path.join(tmp, "scripts"))
        return shutil.copy(os.path.join(self.old_scripts, "set_status.py"), os.path.join(tmp, "scripts"))

    def test_a_copy_of_the_old_module_path_finds_the_moved_script_in_an_ancestor_folder(self):
        paths = []
        result = run(["300", "Planned"], scenario([item(300, "Todo")]),
                     prepare=lambda tmp: paths.append(self.copied_wrapper(tmp)),
                     command=lambda tmp: self.launcher(tmp, paths[0]))
        self.assertSet(result, item_id(300), 300, "Planned")

    def test_a_copy_of_the_old_module_path_with_no_moved_script_above_it_exits_with_a_message(self):
        paths = []
        result = run(["300", "Planned"], scenario([item(300, "Todo")]),
                     prepare=lambda tmp: paths.append(self.copied_wrapper(tmp, project_beside=False)),
                     command=lambda tmp: self.launcher(tmp, paths[0]))
        self.assertEqual((1, [], "set_status.py: no .process/scripts/set_status.py in any folder above it\n"),
                         (result.code, result.calls, result.err))

    def test_a_link_to_the_moved_module_finds_the_project_beside_the_real_file(self):
        command = self.linked_python(lambda tmp: os.path.join(tmp, ".process", "scripts", "set_status.py"))
        result = run(["300", "Planned"], scenario([item(300, "Todo")]), command=command,
                     prepare=lambda tmp: copy_script(tmp, MINIMAL))
        self.assertEqual((0, "", []), (result.code, result.out, result.calls))
        self.assertIn("skipped: no tracker", result.err)

    def test_a_link_to_the_old_module_path_finds_the_moved_script_beside_the_real_file(self):
        result = run(["300", "Planned"], scenario([item(300, "Todo")]),
                     command=self.linked_python(os.path.join(self.old_scripts, "set_status.py")))
        self.assertSet(result, item_id(300), 300, "Planned")

    def test_the_old_module_path_run_as_a_script_exits_with_the_moved_scripts_refusal(self):
        result = run(["300", "Done"], scenario([item(300, "Complete")]),
                     command=self.linked_python(os.path.join(self.old_scripts, "set_status.py")))
        self.assertEqual((2, DONE_REFUSAL + "\n", []), (result.code, result.err, result.calls))

    def test_the_old_set_status_path_sets_the_status_through_the_moved_script(self):
        result = run(["300", "Planned"], scenario([item(300, "Todo")]),
                     command=os.path.join(self.old_scripts, "set-status.sh"))
        self.assertSet(result, item_id(300), 300, "Planned")

    def test_the_old_set_status_path_exits_with_the_moved_scripts_refusal(self):
        result = run(["300", "Done"], scenario([item(300, "Complete")]),
                     command=os.path.join(self.old_scripts, "set-status.sh"))
        self.assertEqual((2, DONE_REFUSAL + "\n", []), (result.code, result.err, result.calls))

    def test_the_old_module_path_imports_the_moved_module_so_a_patch_reaches_its_functions(self):
        code = ("import os, sys, unittest.mock\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "import set_status\n"
                "assert sys.modules['set_status'] is set_status\n"
                "assert os.path.realpath(set_status.__file__) == os.path.realpath(sys.argv[2]), set_status.__file__\n"
                "with unittest.mock.patch.object(set_status, 'gh', return_value=[1]) as g:\n"
                "    assert set_status.api_listing('repos/x/y') == [1]\n"
                "    g.assert_called_once()\n"
                "print('patched')\n")
        done = subprocess.run([sys.executable, "-I", "-B", "-c", code, self.old_scripts,
                               os.path.join(here, "..", "set_status.py")], capture_output=True, text=True, timeout=60)
        self.assertEqual((0, "patched\n"), (done.returncode, done.stdout), done.stderr)

    def test_the_old_runner_path_runs_the_moved_runner(self):
        old = os.path.join(self.old_scripts, "tests", "run_set_status.py")
        done = subprocess.run([sys.executable, "-I", "-B", old, script,
                               "UnparsedGhTests.test_unparsed_output_is_returned_as_bytes"],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertIn("Ran 1 test", done.stderr)

    def test_the_old_runner_path_exposes_the_moved_runners_helpers(self):
        code = ("import sys\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "import run_set_status as fake\n"
                "assert sys.modules['run_set_status'] is fake, 'not registered'\n"
                "assert fake.run.__globals__ is vars(fake), 'run belongs to another module'\n"
                "assert fake.item(300)['id'] == fake.item_id(300)\n"
                "print('helpers')\n")
        done = subprocess.run([sys.executable, "-I", "-B", "-c", code, os.path.join(self.old_scripts, "tests")],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual((0, "helpers\n"), (done.returncode, done.stdout), done.stderr)


VIEW = "gh project view %d --owner %s --format json >/dev/null" % (BOARD_NUMBER, OWNER)


class RunTests(unittest.TestCase):
    """run: a slow run that keeps calling gh finishes; a run that stops calling gh, or calls it past the limit, is cut
    off, with every process it started."""

    def run_command(self, body, **limits):
        """run() on a sh script with `body`, in a temporary folder of its own."""
        with tempfile.TemporaryDirectory(prefix="set-status-command-") as tmp:
            path = os.path.join(tmp, "command")
            with open(path, "w") as f:
                f.write("#!/bin/sh\n" + body + "\n")
            os.chmod(path, 0o755)
            return run([], scenario([]), command=path, **limits)

    def test_a_run_slower_than_the_stall_window_finishes_while_it_calls_gh(self):
        result = self.run_command("for i in 1 2 3 4 5 6 7; do %s || exit 1; sleep 1; done" % VIEW, stall=5,
                                  max_calls=7)
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(7, len(result.calls))

    def test_a_run_that_stops_calling_gh_is_cut_off(self):
        # The sleep is the shell's child, which holds the output pipes: unless the whole group is killed, run() waits
        # the 30 s out.
        start = time.monotonic()
        with self.assertRaisesRegex(RuntimeError, r"^no gh call in 2 s: the run hung$"):
            self.run_command(VIEW + "\nsleep 30", stall=2)
        self.assertLess(time.monotonic() - start, 20)

    def test_a_run_past_the_call_limit_is_cut_off(self):
        # The stall window outlasts the sleep, so only the call limit can cut this run off.
        with self.assertRaisesRegex(RuntimeError, r"^more than 5 gh calls: the run hung$"):
            self.run_command("for i in 1 2 3 4 5 6; do %s; done\nsleep 30" % VIEW, stall=60, max_calls=5)


class DefaultCallTests(SetStatusCase):
    """set_status called in-process with no flag, as any caller but set-status.sh's main would: a task with finished
    sub-issues still has its closing PRs read, and a failed read refuses Complete (#1756; #1822 criterion 2 removed the
    flag that skipped the read)."""

    def test_finished_sub_issues_still_need_a_closing_pr_read(self):
        # Closing PRs that aren't even a list: the read fails, so Complete is refused with exit 3 and nothing written.
        state = scenario([item(300, "In Progress"), item(301, "Done")], {300: [sub(301, "closed", kind="Task")]},
                         closing_prs={"300": None})
        call = ("import sys; sys.path.insert(0, sys.argv[1]); import set_status; "
                "sys.exit(set_status.reported('set-status', lambda: set_status.set_status(300, 'Complete')))")
        with tempfile.TemporaryDirectory(prefix="set-status-default-") as tmp:
            path = os.path.join(tmp, "command")
            with open(path, "w") as f:
                f.write('#!/bin/sh\nexec python3 -I -B -c "%s" "%s"\n' % (call, os.path.dirname(script)))
            os.chmod(path, 0o755)
            result = run([], state, command=path)
        self.assertFailedWithoutWrites(result)
        self.assertEqual("set-status: gh api graphql returned closing PRs for #300 that aren't a list of OPEN, MERGED or "
                         "CLOSED PRs\n", result.err)
        self.assertEqual("In Progress", status_of(result.final, 300))
        self.assertEqual(1, len([c for c in result.calls if closing_read(c)]), result.calls)


class UnparsedGhTests(unittest.TestCase):
    """gh(parse=False), called in-process with the fake gh first on PATH: gh's stdout comes back as bytes, unparsed."""

    def test_unparsed_output_is_returned_as_bytes(self):
        sys.path.insert(0, os.path.join(here, ".."))
        import set_status
        with tempfile.TemporaryDirectory(prefix="set-status-gh-") as tmp:
            bin_dir = os.path.join(tmp, "bin")
            os.mkdir(bin_dir)
            os.symlink(sys.executable, os.path.join(bin_dir, "python3"))
            state_path, log_path = os.path.join(tmp, "state.json"), os.path.join(tmp, "calls.jsonl")
            with open(state_path, "w") as f:
                json.dump({"raw_output": {"create": "https://example.invalid/pull/41 \udcff"}}, f)
            saved = dict(os.environ)
            os.environ.update({"PATH": os.pathsep.join([fake_dir, bin_dir, "/usr/bin", "/bin"]),
                               "FAKE_GH_STATE": state_path, "FAKE_GH_LOG": log_path})
            try:
                if shutil.which("gh") != os.path.join(fake_dir, "gh"):
                    raise RuntimeError("refusing to run: the first gh on PATH is not the fake")
                out = set_status.gh("pr", "create", parse=False)
            finally:
                os.environ.clear()
                os.environ.update(saved)
        self.assertEqual(b"https://example.invalid/pull/41 \xff\n", out)


class GhFailureKindTests(unittest.TestCase):
    """gh() raises a NotFound or a RateLimited, both Failures, for the two answers a caller can act on (#2349: a missing
    issue is a FAILED claim, a rate limit ends the run with exit 75); every other failure stays a plain Failure. The
    stderr texts are gh 2.103.3's own, as `gh api` printed them for a missing comment and a missing issue number."""

    def refused(self, stderr, code=1):
        """The exception gh() raises for a gh that prints `stderr` and exits `code`."""
        sys.path.insert(0, os.path.join(here, ".."))
        import set_status
        with tempfile.TemporaryDirectory(prefix="set-status-kind-") as tmp:
            stub = os.path.join(tmp, "gh")
            with open(stub, "w") as f:
                f.write("#!/bin/sh\nprintf '%s\\n' \"$STUB_STDERR\" >&2\nexit \"$STUB_CODE\"\n")
            os.chmod(stub, 0o755)
            saved = dict(os.environ)
            os.environ.update({"PATH": os.pathsep.join([tmp, "/usr/bin", "/bin"]), "STUB_STDERR": stderr,
                               "STUB_CODE": str(code)})
            try:
                with self.assertRaises(set_status.Failure) as caught:
                    set_status.gh("api", "repos/example/repo/issues/comments/1")
            finally:
                os.environ.clear()
                os.environ.update(saved)
        return caught.exception, set_status

    def test_http_404_is_not_found(self):
        error, set_status = self.refused("gh: Not Found (HTTP 404)")
        self.assertIsInstance(error, set_status.NotFound)

    def test_a_graphql_number_that_does_not_resolve_is_not_found(self):
        error, set_status = self.refused("gh: Could not resolve to an issue or pull request with the number of 99.")
        self.assertIsInstance(error, set_status.NotFound)

    def test_any_other_failure_is_neither_not_found_nor_rate_limited(self):
        error, set_status = self.refused("gh: HTTP 500: Server Error")
        self.assertIs(type(error), set_status.Failure)

    def test_the_gates_refusal_exit_is_rate_limited(self):
        error, set_status = self.refused("gh-gate: wait until 12:00", code=75)
        self.assertIsInstance(error, set_status.RateLimited)

    def test_githubs_primary_and_secondary_texts_are_rate_limited(self):
        for text in ("gh: API rate limit exceeded for user ID 1.", "gh: API rate limit already exceeded for user ID 1.",
                     "gh: You have exceeded a secondary rate limit.", "gh: was submitted too quickly"):
            with self.subTest(text=text):
                error, set_status = self.refused(text)
                self.assertIsInstance(error, set_status.RateLimited)

    def test_the_two_new_kinds_are_failures_and_distinct(self):
        sys.path.insert(0, os.path.join(here, ".."))
        import set_status
        self.assertTrue(issubclass(set_status.NotFound, set_status.Failure))
        self.assertTrue(issubclass(set_status.RateLimited, set_status.Failure))
        self.assertFalse(issubclass(set_status.NotFound, set_status.RateLimited))
        self.assertFalse(issubclass(set_status.RateLimited, set_status.NotFound))

    def test_the_rate_limit_text_is_the_gates(self):
        sys.path.insert(0, os.path.join(here, ".."))
        import set_status
        with open(os.path.join(repo_root, ".claude", "scripts", "gh_gate.py"), encoding="utf-8") as f:
            source = f.read()
        gate = [ast.literal_eval(re.search(r"^\s+%s = re\.compile\((rb\"[^\"]*\")\)$" % name, source, re.M).group(1))
                for name in ("PRIMARY", "SECONDARY")]
        self.assertEqual(b"|".join(gate), set_status.RATE_LIMIT_TEXT.pattern)
        self.assertEqual(75, set_status.GATE_REFUSED)


class GraphqlCallTests(unittest.TestCase):
    """set_status.run (the one place that runs gh) and set_status.graphql (a GraphQL read: exit 0 gives its data; a
    nonzero exit gives partial data only for a NOT_FOUND on an alias the caller named missing; every other failure is
    gh's own line, the same failure() classification as gh()), with a stub gh that prints what the test gives it."""

    def stubbed(self, action, stdout="", stderr="", code=0):
        """action(set_status) with a gh on PATH that prints stdout and stderr, exits `code` and logs its arguments;
        returns (action's result or the exception it raised, the logged arguments)."""
        sys.path.insert(0, os.path.join(here, ".."))
        with tempfile.TemporaryDirectory(prefix="set-status-graphql-") as tmp:
            stub, log = os.path.join(tmp, "gh"), os.path.join(tmp, "args.txt")
            with open(stub, "w") as f:
                f.write("#!/bin/sh\nprintf '%s\\n' \"$@\" >> \"$STUB_LOG\"\nprintf '%s' \"$STUB_STDOUT\"\n"
                        "printf '%s\\n' \"$STUB_STDERR\" >&2\nexit \"$STUB_CODE\"\n")
            os.chmod(stub, 0o755)
            saved = dict(os.environ)
            os.environ.update({"PATH": os.pathsep.join([tmp, "/usr/bin", "/bin"]), "STUB_LOG": log,
                               "STUB_STDOUT": stdout, "STUB_STDERR": stderr, "STUB_CODE": str(code)})
            try:
                try:
                    found = action(set_status)
                except Exception as error:
                    found = error
            finally:
                os.environ.clear()
                os.environ.update(saved)
            with open(log) as f:
                logged = f.read().split("\n")[:-1]
        return found, logged

    def partial(self, errors, data=None):
        return json.dumps({"data": {"p": None, "b0": {"state": "OPEN"}} if data is None else data, "errors": errors})

    def missing(self, alias="p", kind="NOT_FOUND"):
        return {"type": kind, "path": ["repository", alias], "message": "x"}

    def graphql(self, stdout, stderr="gh: boom", code=1):
        return self.stubbed(lambda s: s.graphql("query { x }", {"owner": "o", "number": 3, "name": "n"},
                                                missing=("p", "b0")), stdout, stderr, code)[0]

    def test_run_is_the_one_place_that_runs_gh_and_returns_the_completed_process(self):
        done, logged = self.stubbed(lambda s: s.run(["api", "x"]), "out", "err", 3)
        self.assertEqual((3, b"out", b"err\n", ["api", "x"]), (done.returncode, done.stdout, done.stderr, logged))

    def test_run_with_no_gh_is_a_failure(self):
        sys.path.insert(0, os.path.join(here, ".."))
        saved = dict(os.environ)
        os.environ["PATH"] = "/nonexistent"
        try:
            with self.assertRaises(set_status.Failure) as caught:
                set_status.run(["api", "x"])
        finally:
            os.environ.clear()
            os.environ.update(saved)
        self.assertTrue(str(caught.exception).startswith("can't run gh: "), str(caught.exception))

    def test_graphql_sends_the_query_and_each_variable_and_returns_the_data(self):
        found, logged = self.stubbed(lambda s: s.graphql("query { x }", {"owner": "o", "number": 3, "name": "n"}),
                                     '{"data": {"a": 1}}')
        self.assertEqual({"a": 1}, found)
        self.assertEqual(["api", "graphql", "-f", "query=query { x }", "-f", "owner=o", "-F", "number=3", "-f",
                          "name=n"], logged)

    def test_output_that_is_not_json_or_has_no_data_is_a_failure_or_unexpected(self):
        sys.path.insert(0, os.path.join(here, ".."))
        found = self.graphql("not json", code=0)
        self.assertIs(type(found), set_status.Failure)
        self.assertEqual("gh api graphql returned output that isn't UTF-8 JSON", str(found))
        self.assertIsInstance(self.graphql("{}", code=0), KeyError)

    def test_a_not_found_on_a_missing_alias_returns_the_data_with_that_alias_null(self):
        found = self.graphql(self.partial([self.missing("p"), self.missing("b0")]))
        self.assertEqual({"p": None, "b0": {"state": "OPEN"}}, found)

    def test_every_other_nonzero_answer_is_gh_apis_failure_line(self):
        sys.path.insert(0, os.path.join(here, ".."))
        rows = {"mixed errors": self.partial([self.missing("b0"), self.missing("b0", "FORBIDDEN")]),
                "empty errors": self.partial([]), "no errors": json.dumps({"data": {}}),
                "another error type": self.partial([self.missing("p", "FORBIDDEN")]),
                "a not found on another alias": self.partial([self.missing("l0")]),
                "a not found with no path": self.partial([{"type": "NOT_FOUND"}]),
                "errors that aren't a list": self.partial({"type": "NOT_FOUND"}),
                "no data": json.dumps({"errors": [self.missing("p")]}), "not JSON": "not json"}
        for name, stdout in rows.items():
            with self.subTest(row=name):
                found = self.graphql(stdout)
                self.assertIs(type(found), set_status.Failure)
                self.assertEqual("gh api graphql failed (exit 1): gh: boom", str(found))

    def test_a_rate_limit_is_rate_limited_whatever_stdout_holds(self):
        sys.path.insert(0, os.path.join(here, ".."))
        partial = self.partial([self.missing("p")])
        rows = {"the gate's exit 75": (partial, "gh-gate: wait", 75, "gh api graphql failed (exit 75): gh-gate: wait"),
                "the rate limit text": (partial, "gh: API rate limit exceeded", 1,
                                        "gh api graphql failed (exit 1): gh: API rate limit exceeded"),
                "no stdout": ("", "gh: was submitted too quickly", 1,
                              "gh api graphql failed (exit 1): gh: was submitted too quickly")}
        for name, (stdout, stderr, code, line) in rows.items():
            with self.subTest(row=name):
                found = self.graphql(stdout, stderr, code)
                self.assertIs(type(found), set_status.RateLimited)
                self.assertEqual(line, str(found))


class IterationFieldConfigTests(unittest.TestCase):
    """tracker.iterationField (#2486): the name of the Iteration field new-issue.sh places issues in, optional."""

    def tracker(self, **changes):
        sys.path.insert(0, os.path.join(here, ".."))
        values = copy.deepcopy(PROJECT_DATA["tracker"])
        values.update(changes)
        return set_status.read_tracker(values, PROJECT_DATA["owners"])

    def test_the_project_names_the_field_and_a_tracker_without_the_key_defaults_to_iteration(self):
        self.assertEqual("Iteration", PROJECT_DATA["tracker"]["iterationField"])
        found = copy.deepcopy(PROJECT_DATA["tracker"])
        del found["iterationField"]
        sys.path.insert(0, os.path.join(here, ".."))
        self.assertEqual("Iteration", set_status.read_tracker(found, PROJECT_DATA["owners"])["iteration_field"])
        self.assertEqual("Sprint", self.tracker(iterationField="Sprint")["iteration_field"])

    def test_a_field_name_that_is_not_a_non_empty_string_is_a_project_error(self):
        sys.path.insert(0, os.path.join(here, ".."))
        for value in ("", None, 3, ["Sprint"]):
            with self.subTest(value=value):
                with self.assertRaises(set_status.ProjectError) as caught:
                    self.tracker(iterationField=value)
                self.assertEqual("tracker.iterationField must be a non-empty string", str(caught.exception))

    def test_the_schema_holds_the_key_as_an_optional_described_string(self):
        with open(os.path.join(repo_root, ".process", "project.schema.json"), encoding="utf-8") as f:
            schema = json.load(f)["properties"]["tracker"]
        field = schema["properties"]["iterationField"]
        self.assertEqual("string", field["type"])
        self.assertTrue(field["description"])
        self.assertNotIn("iterationField", schema["required"])


class PlainRunTests(unittest.TestCase):
    """The runner itself: a plain run, without -B, writes no __pycache__ beside set_status.py, which it imports
    (#424)."""

    def test_a_plain_run_writes_no_bytecode(self):
        with tempfile.TemporaryDirectory(prefix="set-status-copy-") as tmp:
            copied = copy_script(tmp)
            tests = os.path.join(tmp, ".process", "scripts", "tests")
            os.mkdir(tests)
            shutil.copytree(fake_dir, os.path.join(tmp, ".claude", "scripts", "tests", "fake-gh"),
                            ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copy(os.path.abspath(__file__), tests)
            p = subprocess.run([sys.executable, "-I", os.path.join(tests, os.path.basename(__file__)), copied,
                                "UnparsedGhTests.test_unparsed_output_is_returned_as_bytes"],
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(0, p.returncode, p.stderr)
            self.assertEqual([], [root for root, dirs, _ in os.walk(tmp) if "__pycache__" in dirs])


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        script = sys.argv.pop(1)
    script = os.path.abspath(script)
    print("script " + script, file=sys.stderr)
    unittest.main(verbosity=2)
