"""Tests for ../select-next.sh. Each test runs the script with the fake `gh` (fake-gh/) first on PATH, through
run_set_status.run, so no test calls GitHub. The project's items are the fake's select_items. Each TestCase class
covers one rule of select_next.py, named in its docstring.

Usage: python3 -I run_select_next.py [path/to/select-next.sh]   (default: ../select-next.sh)
"""
import datetime
import json
import os
import re
import sys
import unittest

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
sys.path.insert(0, os.path.abspath(os.path.join(here, "..", "..", "..", ".process", "scripts", "tests")))
sys.dont_write_bytecode = True  # no __pycache__ in the tree, as select-next.sh's -B
import run_set_status as fake  # noqa: E402  (the fake-gh runner and scenario)

script = os.path.join(here, "..", "select-next.sh")
CURRENT = "MVP1"  # the iteration of the fake's default Iteration field that holds today


def issue(number, status, created, iteration=CURRENT, labels=("stream:tools",), **fields):
    """An item of the fake's select_items: an open issue unless `fields` say otherwise."""
    return dict(number=number, status=status, createdAt=created, iteration=iteration, labels=list(labels),
                **fields)


def run(args, items, **flags):
    return fake.run(args, fake.scenario([], select_items=items, **flags), command=script)


class SelectionTests(unittest.TestCase):
    """select: the open Not Ready issues are returned before any new issue, and named."""

    def test_a_not_ready_issue_is_returned_before_a_todo_issue_and_named(self):
        result = run([], [issue(6, "Todo", "2026-11-01T10:00:00Z"), issue(5, "Not Ready", "2026-11-02T10:00:00Z")])
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(["not-ready #5 Issue 5"], result.out.splitlines()[:1])
        self.assertNotIn("new #6", result.out)


class ScopeTests(unittest.TestCase):
    """scope: only the open Not Ready issues of the current iteration are returned; a closed one, one in another
    iteration and one in the backlog are out of scope. (The stream part is ArgumentTests' and start-task's.)"""

    def test_a_closed_not_ready_issue_is_not_returned(self):
        result = run([], [issue(5, "Not Ready", "2026-11-01T10:00:00Z", state="CLOSED"),
                          issue(7, "Not Ready", "2026-11-02T10:00:00Z")])
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(["not-ready #7 Issue 7"], result.out.splitlines())

    def test_a_not_ready_issue_in_another_iteration_or_the_backlog_is_not_returned(self):
        result = run([], [issue(5, "Not Ready", "2026-11-01T10:00:00Z", iteration="MVP2"),
                          issue(6, "Not Ready", "2026-11-01T11:00:00Z", iteration=None),
                          issue(7, "Not Ready", "2026-11-02T10:00:00Z")])
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(["not-ready #7 Issue 7"], result.out.splitlines())


class OrderTests(unittest.TestCase):
    """oldest_first: the Not Ready issues are returned oldest first by creation time, equal times by issue number, whatever
    order the query returns them in, so the order is the same on every run."""
    # The oldest has the highest number, so an order by number alone differs from the order by creation time.
    ISSUES = [issue(5, "Not Ready", "2026-11-03T10:00:00Z"), issue(9, "Not Ready", "2026-11-01T10:00:00Z"),
              issue(7, "Not Ready", "2026-11-02T10:00:00Z")]

    def test_several_not_ready_issues_are_returned_oldest_first(self):
        result = run([], self.ISSUES)
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(["not-ready #9 Issue 9", "not-ready #7 Issue 7", "not-ready #5 Issue 5"],
                         result.out.splitlines())

    def test_equal_creation_times_are_ordered_by_issue_number(self):
        result = run([], [issue(8, "Not Ready", "2026-11-01T10:00:00Z"), issue(6, "Not Ready", "2026-11-01T10:00:00Z")])
        self.assertEqual(["not-ready #6 Issue 6", "not-ready #8 Issue 8"], result.out.splitlines())

    def test_the_order_is_the_same_on_every_run(self):
        outputs = [run([], self.ISSUES, select_order=order).out for order in ([5, 7, 9], [9, 7, 5], [7, 9, 5])]
        self.assertEqual(1, len(set(outputs)), outputs)
        self.assertEqual(3, len(outputs[0].splitlines()))


class RepositoryTests(unittest.TestCase):
    """issues: the project is organization-wide, so an item of another repository is dropped before any selection."""
    OTHER = "DiscipledChurch/other"

    def test_a_not_ready_issue_of_another_repository_is_not_returned(self):
        result = run([], [issue(5, "Not Ready", "2026-11-01T10:00:00Z", repository=self.OTHER),
                          issue(6, "Todo", "2026-11-02T10:00:00Z")])
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(["new #6 Issue 6"], result.out.splitlines())

    def test_a_todo_issue_of_another_repository_is_not_returned(self):
        result = run([], [issue(4, "Todo", "2026-11-01T10:00:00Z", repository=self.OTHER),
                          issue(6, "Todo", "2026-11-02T10:00:00Z")])
        self.assertEqual(["new #6 Issue 6"], result.out.splitlines())


class SnapshotTests(unittest.TestCase):
    """select: the project, and the Iteration field, are read once, and both the Not Ready and the new issues come from
    that one snapshot, so a Not Ready issue the read holds is never passed over for a new one."""

    def test_the_new_issue_path_reads_the_items_and_the_iteration_once(self):
        result = run([], [issue(6, "Todo", "2026-11-01T10:00:00Z")])
        self.assertEqual(["new #6 Issue 6"], result.out.splitlines())
        self.assertEqual(1, result.final["select_calls"])
        self.assertEqual(1, len([c for c in result.calls if any("ProjectV2IterationField" in a for a in c)]))


class NewIssueTests(unittest.TestCase):
    """next_new: with no Not Ready issue, every open Todo, Planned or no-Status issue of the current iteration that
    isn't a Question is returned oldest first, as `new #<number> <title>` lines (exit 0); none is exit 2 with no output."""

    def test_with_no_not_ready_issue_the_oldest_startable_issue_is_returned(self):
        result = run([], [issue(1, "In Progress", "2026-11-01T10:00:00Z"),
                          issue(2, "Todo", "2026-11-01T11:00:00Z", labels=("stream:tools", "question")),
                          issue(3, "Todo", "2026-11-01T12:00:00Z", state="CLOSED"),
                          issue(4, "Planned", "2026-11-01T13:00:00Z"),
                          issue(6, "Todo", "2026-11-02T10:00:00Z"),
                          issue(10, None, "2026-11-03T10:00:00Z")])
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(["new #4 Issue 4", "new #6 Issue 6", "new #10 Issue 10"], result.out.splitlines())

    def test_every_eligible_new_issue_is_printed_oldest_first(self):
        # A launch path takes the first one that passes readiness, so a candidate readiness rejects never stalls it.
        result = run([], [issue(8, "Todo", "2026-11-02T10:00:00Z"), issue(6, "Todo", "2026-11-01T10:00:00Z")])
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(["new #6 Issue 6", "new #8 Issue 8"], result.out.splitlines())

    def test_a_todo_issue_in_another_iteration_or_the_backlog_is_not_returned(self):
        # An eligible issue sits beside the excluded ones, so a selector that prints nothing fails: only it is returned.
        result = run([], [issue(6, "Todo", "2026-11-02T10:00:00Z", iteration="MVP2"),
                          issue(7, "Todo", "2026-11-02T11:00:00Z", iteration=None),
                          issue(8, "Todo", "2026-11-02T12:00:00Z")])
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(["new #8 Issue 8"], result.out.splitlines())


    def test_an_item_that_is_not_an_issue_is_skipped(self):
        # A draft issue (or a pull request) is a project item with an empty content, as on the real project.
        result = run([], [{"draft": True}, issue(6, "Todo", "2026-11-02T10:00:00Z")])
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(["new #6 Issue 6"], result.out.splitlines())


def page(nodes, total=None, **info):
    """The text of one page of the items query, as `gh api graphql` would print it."""
    info = dict({"hasNextPage": False, "endCursor": "cursor-1"}, **info)
    return json.dumps({"data": {"organization": {"projectV2": {"items": {
        "totalCount": len(nodes) if total is None else total, "pageInfo": info, "nodes": nodes}}}}})


def node(number=5, created="2026-11-01T10:00:00Z", status="Not Ready", state="OPEN", iteration=CURRENT, **content_fields):
    """One item of a page of the items query; `content_fields` replace fields of its issue (title, issueType, labels)."""
    content = {"title": "Issue %s" % number, "state": state, "createdAt": created, "issueType": None,
               "repository": {"nameWithOwner": fake.SLUG}, "labels": {"nodes": [{"name": "stream:tools"}]}}
    if number is not None:
        content["number"] = number
    content.update(content_fields)
    return {"status": {"name": status}, "iteration": {"title": iteration}, "content": content}


TODO = node(6, status="Todo")  # a valid new-issue candidate that a malformed page must not fall through to


class FailClosedCase(unittest.TestCase):
    def assertFailsClosed(self, result, phrase):
        """Exit 3, the failure named on one stderr line, and no selection printed."""
        self.assertEqual(3, result.code, result.err)
        self.assertIn(phrase, result.err)
        self.assertTrue(result.err.startswith("select-next: "), result.err)
        self.assertEqual("", result.out)


class QueryFailureTests(FailClosedCase):
    """read_page: a query that fails, or whose output isn't a page of items of the expected shape, fails closed: exit 3,
    the failure named, and no new issue picked."""
    ITEMS = [issue(6, "Todo", "2026-11-01T10:00:00Z")]

    def test_a_failed_query_exits_3_names_the_failure_and_picks_no_issue(self):
        self.assertFailsClosed(run([], self.ITEMS, fail_select_items=True), "HTTP 502: Bad Gateway")

    def test_malformed_output_exits_3_naming_it(self):
        rows = {"not JSON": ("not json", "isn't UTF-8 JSON"),
                "no data": ('{"errors": []}', "returned no items"),
                "nodes not a list": (page("x"), "aren't a list"),
                "an item with no number": (page([node(None), TODO]), "has no number"),
                "a createdAt that isn't a date": (page([node(5, "yesterday"), TODO]), "createdAt isn't a date")}
        for name, (text, phrase) in rows.items():
            with self.subTest(row=name):
                self.assertFailsClosed(run([], self.ITEMS, select_raw=text), phrase)

    def test_a_malformed_field_that_decides_the_scope_exits_3_naming_it(self):
        # Each page holds a valid Todo candidate beside the malformed Not Ready issue: selection must not fall through to it.
        rows = {"a state that is null": (node(5, state=None), "#5's state isn't OPEN or CLOSED"),
                "a Status object with no name": (node(5, status=None), "#5's Status has no name"),
                "an Iteration object with no title": (node(5, iteration=None), "#5's Iteration has no title"),
                "labels that are null": (node(5, labels=None), "#5's labels aren't a list"),
                "labels that aren't a list": (node(5, labels={"nodes": "stream:tools"}), "#5's labels aren't a list"),
                "a label with no name": (node(5, labels={"nodes": [{}]}), "#5's label has no name"),
                "a label whose name isn't text": (node(5, labels={"nodes": [{"name": 7}]}), "#5's label has no name"),
                "a title that is null": (node(5, title=None), "#5's title isn't text"),
                "an issue type with no name": (node(5, issueType={"name": None}), "#5's issue type has no name"),
                "a repository that is null": (node(5, repository=None), "#5's repository has no nameWithOwner"),
                "a nameWithOwner that is null": (node(5, repository={"nameWithOwner": None}),
                                                 "#5's repository has no nameWithOwner"),
                "a nameWithOwner that isn't text": (node(5, repository={"nameWithOwner": 7}),
                                                    "#5's repository has no nameWithOwner"),
                "a repository with no nameWithOwner key": (node(5, repository={}),
                                                           "#5's repository has no nameWithOwner")}
        for name, (bad, phrase) in rows.items():
            with self.subTest(row=name):
                self.assertFailsClosed(run([], self.ITEMS, select_raw=page([bad, TODO])), phrase)


class PagingTests(FailClosedCase):
    """read_items: the pages are read until the last, and the items read must match totalCount."""

    def test_pages_are_read_until_the_last(self):
        items = [issue(n, "Not Ready", "2026-11-0%dT10:00:00Z" % n) for n in (1, 2, 3)]
        result = run([], items, select_page_size=2)
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(["not-ready #%d Issue %d" % (n, n) for n in (1, 2, 3)], result.out.splitlines())

    def test_a_truncated_or_unfinished_page_sequence_exits_3(self):
        items = [issue(n, "Not Ready", "2026-11-0%dT10:00:00Z" % n) for n in (1, 2)]
        rows = {"totalCount above the items read": ({"select_total": 5}, "totalCount 5 differs from the 2 items"),
                "hasNextPage without endCursor": ({"select_page_info": {"hasNextPage": True, "endCursor": None}},
                                                  "hasNextPage without an endCursor")}
        for name, (flags, phrase) in rows.items():
            with self.subTest(row=name):
                self.assertFailsClosed(run([], items, **flags), phrase)

    def test_a_page_without_a_usable_continuation_exits_3(self):
        # A Todo candidate sits beside the Not Ready issue, and totalCount matches the items read, so only the paging
        # fields can tell the read is bad. The repeated cursor is served again by the fake, so a reader that doesn't
        # check it pages until the fake's limit instead of finishing.
        items = [issue(5, "Not Ready", "2026-11-01T10:00:00Z"), issue(6, "Todo", "2026-11-02T10:00:00Z")]
        rows = {"hasNextPage missing": ({"select_page_drop": ["hasNextPage"]}, "hasNextPage isn't true or false"),
                "hasNextPage null": ({"select_page_info": {"hasNextPage": None}}, "hasNextPage isn't true or false"),
                "hasNextPage not a boolean": ({"select_page_info": {"hasNextPage": "false"}},
                                              "hasNextPage isn't true or false"),
                "an empty endCursor": ({"select_page_info": {"hasNextPage": True, "endCursor": ""}},
                                       "hasNextPage without an endCursor"),
                "an endCursor that isn't text": ({"select_page_info": {"hasNextPage": True, "endCursor": 5}},
                                                 "hasNextPage without an endCursor"),
                "a cursor served twice": ({"select_page_info": {"hasNextPage": True, "endCursor": "cursor-0"}},
                                          "returned the endCursor cursor-0 twice")}
        for name, (flags, phrase) in rows.items():
            with self.subTest(row=name):
                self.assertFailsClosed(run([], items, **flags), phrase)


class IterationTests(FailClosedCase):
    """current_iteration: a day in no iteration, or a failed Iteration-field read, fails closed."""
    ITEMS = [issue(5, "Not Ready", "2026-11-01T10:00:00Z")]
    PAST = {"id": "PVTIF_past", "configuration": {"completedIterations": [], "iterations": [
        {"id": "it_old", "title": "MVP0", "startDate": "2020-01-01", "duration": 7}]}}

    def test_a_day_in_no_iteration_exits_3_naming_it(self):
        self.assertFailsClosed(run([], self.ITEMS, iteration_field=self.PAST), "is in no iteration")

    def test_a_failed_iteration_field_read_exits_3(self):
        result = run([], self.ITEMS, fail_iteration_field=True)
        self.assertFailsClosed(result, "HTTP 502: Bad Gateway")
        self.assertEqual(1, result.final["select_calls"])  # the items were read; the Iteration-field read failed

    def test_an_iteration_configuration_that_can_not_be_read_exits_3_naming_it(self):
        # The current iteration is the scope: a title that is null would match no issue's Iteration, so the Not Ready
        # issue would be passed over for the Todo issue beside it.
        items = [issue(5, "Not Ready", "2026-11-01T10:00:00Z"), issue(6, "Todo", "2026-11-02T10:00:00Z")]
        rows = {"a title that is null": ({"title": None}, "iteration title isn't a nonempty text"),
                "an empty title": ({"title": ""}, "iteration title isn't a nonempty text"),
                "a title that isn't text": ({"title": 4}, "iteration title isn't a nonempty text"),
                "a startDate that isn't a date": ({"startDate": "soon"}, "iteration startDate isn't a date"),
                "a duration that isn't a number": ({"duration": "long"}, "iteration duration isn't a number")}
        for name, (changes, phrase) in rows.items():
            with self.subTest(row=name):
                self.assertFailsClosed(run([], items, iteration_changes=changes), phrase)

    def test_a_completed_iteration_that_can_not_be_read_exits_3_naming_it(self):
        # A completed iteration is read too (new_issue.iterations orders and searches them with the open ones), so one
        # that can't be read fails the selection even though the current iteration is valid.
        items = [issue(5, "Not Ready", "2026-11-01T10:00:00Z"), issue(6, "Todo", "2026-11-02T10:00:00Z")]
        today = datetime.date.today()
        current = {"id": "it_now", "title": CURRENT, "startDate": (today - datetime.timedelta(days=1)).isoformat(),
                   "duration": 14}
        rows = {"a title that is null": ({"title": None}, "iteration title isn't a nonempty text"),
                "a startDate that isn't a date": ({"startDate": "soon"}, "iteration startDate isn't a date")}
        for name, (changes, phrase) in rows.items():
            with self.subTest(row=name):
                done = dict({"id": "it_done", "title": "Done0", "startDate": "2020-01-01", "duration": 7}, **changes)
                field = {"id": "PVTIF_x", "configuration": {"iterations": [current], "completedIterations": [done]}}
                self.assertFailsClosed(run([], items, iteration_field=field), phrase)


ROOT = os.path.abspath(os.path.join(here, "..", "..", ".."))
ITEM = re.compile(r"\s*(?:>\s*)?(?:\d+\.|-)\s")
SELECTING = re.compile(r"next (ready )?(task|issue)|picks? (the )?(next|an) |launch(es)? (the )?next|"
                       r"dispatch(es)? (the )?next|select(s|ing)? (the |its )?next", re.IGNORECASE)
JOBS = ".claude/scheduled-jobs.md"
CODEX = ".process/adapters/codex/codex-review.md"
DIRECTOR = ".process/roles/director.md"
ARCHITECT = ".process/roles/architect.md"
FREEZE = ".process/workflows/code-freeze.md"
SHARED = ("select-next.sh", "--stream", "before any new issue")
# A path that launches or dispatches a new issue takes the first `new` line that passes readiness, so a candidate
# readiness rejects never stalls the stream.
LAUNCH = SHARED + ("passes readiness",)
# Every path that selects stops when select-next.sh fails: its exit 3 means no selection at all, not an empty one.
STOP = ("exits 3", "select nothing and stop")


def text_of(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as f:
        return f.read()


def passage(path, anchor):
    """The item of the file that holds the first line containing `anchor`, from that line to the next blank line or
    list item, as one string with the line breaks and any blockquote marks replaced by single spaces, so a phrase the
    document wraps still matches."""
    lines = text_of(path).splitlines()
    start = next(i for i, line in enumerate(lines) if anchor in line)
    found = [lines[start].strip(" >")]
    for line in lines[start + 1:]:
        if not line.strip(" >") or ITEM.match(line):
            break
        found.append(line.strip(" >"))
    return " ".join(found)


def job(name):
    rows = [row for row in text_of(JOBS).splitlines() if row.startswith("| "+name+" |")]
    if len(rows) != 1:
        raise AssertionError("expected one schedule for "+name)
    return rows[0]


class SelectionPaths(unittest.TestCase):
    """Check the selection paths of #2300 criterion 4. Managed paths use the owning Director.
    Standalone commands keep their stream, readiness, ordering and failure contracts.
    P17, start-task.sh, is covered by NotReadyTests in run_start_task.py."""

    def assertRule(self, path, anchor, *needles):
        """The passage of `path` that holds `anchor`, the decision point and no more, names the shared check (SHARED or
        `needles`), makes the selection depend on its result, and stops on its failure (STOP)."""
        found = passage(path, anchor)
        for needle in (*(needles or SHARED), *STOP):
            self.assertIn(needle, found, "%s: %s" % (path, anchor))

    def managed(self, path, *rules):
        procedure = ".process/workflows/herdr-task-session.md"
        if path != procedure:
            link = re.search(r"\[Herdr selection procedure\]\(([^)]+)\)",text_of(path))
            self.assertIsNotNone(link,path)
            self.assertEqual(os.path.normpath(os.path.join(os.path.dirname(path),link.group(1))),procedure)
        policy = text_of(procedure)
        for rule in ("process-director next","assigned streams","Not Ready work before new Tasks",
                     "passes readiness","failed tracker read, stop admission",*rules):
            self.assertIn(rule,policy)

    def test_p1_job_1_takes_its_not_ready_issues_from_select_next(self):
        self.assertIn("current iteration's Not Ready tasks before selecting new work",job("Review and repair"))
        self.assertNotRegex(job("Review and repair"),r"\bgh\s")

    def test_p2_job_2_reports_the_select_next_not_ready_list_first(self):
        self.assertIn("selected iteration's Not Ready queue first, then Needs Review",job("Architect progress"))

    def test_p3_job_3_selects_no_issue(self):
        found = job("Performance coaching")
        self.assertIn("performance coach reviews evidence since the last completed coaching window", found)
        self.assertIsNone(SELECTING.search(found))

    def test_p4_job_4_selects_no_issue_and_names_the_existing_procedure(self):
        self.assertIn(CODEX, job("Completed-work review"))
        self.assertIsNone(SELECTING.search(text_of(CODEX)))

    def test_p5_the_code_freeze_checks_select_next_before_new_items(self):
        # The managed queue rule gives the selection to the owning Director: it assigns the Not Ready findings of the
        # session's stream before any new issue, and a failed backlog read keeps the assignment pending.
        queue = passage(FREEZE, "The queue comes first, in every session")
        for needed in ("The Director assigns Not Ready findings in the session's stream before new issues",
                       "If the backlog read fails, keep the assignment pending"):
            self.assertIn(needed, queue)
        again = passage(FREEZE, "Sessions may take on new items again")
        for needed in ("each session receiving assignments from its project Director",
                       "Resolve Not Ready issues in the session's stream before selecting a new issue",
                       "If the backlog read fails, keep the assignment pending"):
            self.assertIn(needed, again)

    def test_p6_job_6_dispatches_only_the_business_analyst(self):
        found = job("Question sweep")
        self.assertIn("business analyst reads Answered questions", found)
        self.assertIsNone(SELECTING.search(found))
        self.assertNotIn("start-task", found)

    def test_p7_the_questions_gate_is_a_start_gate_not_a_selection(self):
        self.assertIn("started or dispatched", passage(".process/workflows/questions.md", "Questions come before work"))
        self.assertIn("def unanswered(", text_of(".claude/scripts/start_task.py"))

    def test_p8_the_director_launches_what_select_next_returns(self):
        self.managed(DIRECTOR)
        self.managed(".claude/agents/director.md")

    def test_p8_the_director_mirror_names_select_next_too(self):
        self.managed(".github/agents/director.agent.md")

    def test_p9_the_director_resumes_the_selected_repair_with_its_recorded_budget(self):
        self.managed(DIRECTOR,"resumes the recorded Task at its existing stage, branch and budget")

    def test_p10_a_herdr_worker_launches_only_for_the_selected_task(self):
        self.managed(".process/workflows/herdr-task-session.md","process-director dispatch <issue>",
                     "Only the owning Director can reserve the next assignment")

    def test_p11_the_architect_dispatch_gate_adds_select_next(self):
        self.managed(ARCHITECT,"every board page for the selected iteration")

    def test_p12_the_architect_dispatches_the_next_ready_work_from_select_next(self):
        self.managed(ARCHITECT,"first eligible Task","can acquire its resources")

    def test_p13_the_architect_queue_findings_are_the_select_next_list(self):
        self.managed(ARCHITECT,"Handle eligible Not Ready work before new Tasks")

    def test_p14_a_freed_role_gets_the_task_select_next_returns(self):
        self.managed(ARCHITECT,"Returning capacity triggers the same selection")

    def test_p15_the_architect_fixes_the_select_next_not_ready_items(self):
        self.managed(ARCHITECT,"architect reports repair evidence to the Director")

    def test_p16_a_developer_starts_its_next_task_only_through_start_task(self):
        found = passage(".process/roles/developer.md", "the developer starts its next Ready task")
        for needle in ("only through `start-task.sh`", "Not Ready", "exit 3", "starts nothing"):
            self.assertIn(needle, found)

    def test_p18_launch_rules_admits_a_launch_and_selects_nothing(self):
        self.assertIn("Readiness is checked upstream", text_of(".process/scripts/launch-rules.md"))
        self.assertNotIn("select-next", text_of(".process/scripts/launch-rules.md"))

    def test_no_other_agent_file_selects_an_issue(self):
        listed = ("director.md", "application-architect.md", "director.agent.md", "application-architect.agent.md")
        found = []
        for folder in (".claude/agents", ".github/agents"):
            for name in sorted(os.listdir(os.path.join(ROOT, folder))):
                if name not in listed and SELECTING.search(text_of(os.path.join(folder, name))):
                    found.append(os.path.join(folder, name))
        self.assertEqual([], found)


class ArgumentTests(unittest.TestCase):
    """main: --stream <label> (repeatable) limits the Not Ready issues to those sharing a stream:* label with it; a
    label that isn't one of project.json's labels.stream is refused with exit 1, naming it."""

    def test_a_stream_option_limits_not_ready_issues_to_that_stream(self):
        result = run(["--stream", "stream:tools"],
                     [issue(5, "Not Ready", "2026-11-01T10:00:00Z", labels=("stream:web",)),
                      issue(6, "Not Ready", "2026-11-02T10:00:00Z")])
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(["not-ready #6 Issue 6"], result.out.splitlines())

    def test_an_unknown_stream_label_exits_1_naming_it(self):
        result = run(["--stream", "stream:nope"], [issue(5, "Not Ready", "2026-11-01T10:00:00Z")])
        self.assertEqual(1, result.code)
        self.assertIn("stream:nope", result.err)
        self.assertEqual("", result.out)


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        script = sys.argv.pop(1)
    script = os.path.abspath(script)
    print("script " + script, file=sys.stderr)
    unittest.main(verbosity=2)
