import contextlib
import io
import json
import subprocess
import unittest
from unittest.mock import patch

from test_set_status_project import load, project


class SetStatusBoardTests(unittest.TestCase):
    def setUp(self):
        self.s = load(project())
        self.Failure = self.s["Failure"]

    def patch_globals(self, **values):
        return patch.dict(self.s["gh"].__globals__, values)

    def test_status_option_ids_come_from_one_project_lookup_per_run(self):
        calls = []
        answer = {"id": "P", "field": {"id": "F", "options": [{"id": "o1", "name": "Todo"}, {"id": "o2", "name": "Complete"}]}}
        def graphql(query, variables, missing=()):
            calls.append(variables)
            return {"organization": {"projectV2": answer}}
        self.s["PROJECT_IDS"].clear()
        with self.patch_globals(graphql=graphql):
            self.assertEqual(self.s["status_ids"]("Complete"), ("P", "F", "o2"))
            self.assertEqual(self.s["status_ids"]("Todo"), ("P", "F", "o1"))
            with self.assertRaisesRegex(self.s["Failure"], r"^the project's Status field has no option Nope "
                                                           r"\(its options: Todo, Complete\)$"):
                self.s["status_ids"]("Nope")
        self.assertEqual(calls, [{"owner": "example", "number": 7, "statusField": "Status"}])
        self.s["PROJECT_IDS"].clear()
        with self.patch_globals(graphql=lambda *a, **k: {"organization": {"projectV2": {"id": "P", "field": None}}}), \
                self.assertRaisesRegex(self.s["Failure"], r"has no option Todo \(its options: none\)"):
            self.s["status_ids"]("Todo")

    def test_an_issue_off_the_board_is_added_and_a_wrong_read_back_is_a_failure(self):
        item_id, back = self.s["project_item_id"], self.s["read_back"]
        with self.patch_globals(project_item=lambda repository, number, timeout=None: {"id": "I1", "status": "Todo"}):
            self.assertEqual(item_id(4), "I1")
        added = []
        def gh(*args, **kwargs):
            added.append(args)
            return {"id": "I2"}
        with self.patch_globals(project_item=lambda *a, **k: None, gh=gh):
            self.assertEqual(item_id(4), "I2")
        self.assertEqual(added[0][:4], ("project", "item-add", "7", "--owner"))
        self.assertIn("https://github.com/example/project/issues/4", added[0])
        with self.patch_globals(project_item=lambda *a, **k: {"status": "Complete"}):
            self.assertEqual(back(4, "Complete"), "Complete")
        for item in (None, {"status": "Todo"}):
            with self.subTest(item=item), self.patch_globals(project_item=lambda *a, **k: item), \
                    self.assertRaisesRegex(self.Failure, "read back .* for #4, expected 'Complete'"):
                back(4, "Complete")

    def in_progress_answer(self, nodes, more=False, cursor=None):
        return {"data": {"organization": {"projectV2": {"items": {"nodes": nodes, "pageInfo": {"hasNextPage": more, "endCursor": cursor}}}}}}

    def test_in_progress_pages_are_read_with_their_cursor_and_malformed_pages_are_failures(self):
        page = self.s["in_progress_page"]
        seen = []
        def gh(*args, **kwargs):
            seen.append(args)
            return answer
        answer = self.in_progress_answer([1], True, "c2")
        with self.patch_globals(gh=gh):
            self.assertEqual(page(None), ([1], "c2"))
            self.assertEqual(page("c1"), ([1], "c2"))
            answer = self.in_progress_answer([2])
            self.assertEqual(page("c9"), ([2], None))
        self.assertNotIn("cursor=c1", seen[0])
        self.assertIn("cursor=c1", seen[1])
        self.assertIn('filter="Status":"In Progress"', seen[0])
        broken = [{"errors": ["x"]}, {"data": {}}, self.in_progress_answer("x"), self.in_progress_answer([], True, ""),
                  self.in_progress_answer([], True, "same"), self.in_progress_answer([], 1), [1]]
        for value in broken:
            with self.subTest(value=str(value)[:50]), self.patch_globals(gh=lambda *a, **k: value), \
                    self.assertRaises(self.Failure):
                page("same")

    def node(self, number, title="t", kind="Task", status="In Progress", typename="Issue", repository="example/project"):
        return {"content": {"__typename": typename, "number": number, "title": title,
                            "issueType": None if kind is None else {"name": kind}, "repository": {"nameWithOwner": repository}},
                "fieldValueByName": None if status is None else {"name": status}}

    def test_only_tasks_in_progress_count_against_the_cap_and_every_page_is_read(self):
        tasks = self.s["in_progress_tasks"]
        pages = [([self.node(9), self.node(2, repository="other/x"), self.node(3, kind="Bug"), self.node(4, kind=None),
                   self.node(5, status="Planned"), self.node(6, status=None), {"content": {"__typename": "PullRequest"},
                                                                              "fieldValueByName": {"name": "In Progress"}}], "c"),
                 ([self.node(1)], None)]
        with self.patch_globals(in_progress_page=lambda cursor, timeout=None: pages.pop(0)):
            self.assertEqual(tasks(), [("example/project", 1, "t"), ("other/x", 2, "t"), ("example/project", 9, "t")])
        with self.patch_globals(in_progress_page=lambda cursor, timeout=None: ([{"content": {}}], None)), \
                self.assertRaisesRegex(self.Failure, "unexpected output"):
            tasks()

    def test_the_cap_refuses_a_new_start_only_when_ten_other_tasks_are_in_progress(self):
        cap, start = self.s["cap_refusal"], self.s["start_refusal"]
        running = [("example/project", n, "task %d" % n) for n in range(1, 11)]
        with self.patch_globals(in_progress_tasks=lambda timeout=None: running):
            self.assertIsNone(cap(1))
            message = cap(50)
            self.assertTrue(message.startswith("Refused: #50 can't start: 10 Tasks are In Progress (cap 10)"))
            self.assertIn('#1 "task 1", #2 "task 2"', message)
        running.append(("example/project", 11, "task 11"))
        with self.patch_globals(in_progress_tasks=lambda timeout=None: running):
            self.assertIn("11 Tasks are In Progress (cap 10); the first 10 by number", cap(50))
            self.assertNotIn("#11", cap(50))
        # six at work and five parked for their owner or held: the broker names the parked ones and a new Task starts
        with self.patch_globals(in_progress_tasks=lambda timeout=None: running, parked_tasks=lambda: {1, 2, 3, 4, 5}):
            self.assertIsNone(cap(50))
        with self.patch_globals(in_progress_tasks=lambda timeout=None: running, parked_tasks=lambda: {1}):
            self.assertIn("10 Tasks are In Progress (cap 10)", cap(50))
            self.assertIn("; 1 more is In Progress, parked for the owner or held by the process, and not counted: #1; nothing", cap(50))
        self.assertEqual(self.s["parked_tasks"]({"PROCESS_PARKED_TASKS": "157, 341,,x"}), {157, 341})
        self.assertEqual(self.s["parked_tasks"]({}), set())
        record = {"number": 50, "type": {"name": "Task"}}
        with self.patch_globals(cap_refusal=lambda n, timeout=None: "capped"):
            self.assertEqual(start(50, record=record, current="Planned"), "capped")
            self.assertEqual(start(50, record=record, current=None), "capped")
            self.assertIsNone(start(50, record=record, current="Complete"))
            self.assertIsNone(start(50, record={"number": 50, "type": None}, current="Planned"))
            with self.patch_globals(issue=lambda n, timeout=None: record, project_item=lambda *a, **k: {"status": "Todo"}):
                self.assertEqual(start(50), "capped")
            with self.patch_globals(issue=lambda n, timeout=None: record, project_item=lambda *a, **k: None):
                self.assertEqual(start(50), "capped")

    def test_requirement_coverage_asks_the_readiness_broker_before_planning_or_starting(self):
        self.s = load(project(tracker=dict(project()["tracker"], requirementCoverage=True)))
        coverage = self.s["coverage_refusal"]
        def broker(stdout="", code=0, stderr="", error=None):
            def run(argv, **kwargs):
                calls.append(argv)
                if error:
                    raise error
                return subprocess.CompletedProcess(argv, code, stdout, stderr)
            return run
        calls = []
        kinds = {1: "Task", 2: "Requirement", 3: "Feature", 4: None}
        with self.patch_globals(issue=lambda n: {"type": {"name": kinds[n]} if kinds[n] else None}):
            self.assertIsNone(coverage(1, "Complete"))
            with patch("subprocess.run", broker('{"issue": 1, "ready": true}')):
                self.assertIsNone(coverage(1, "In Progress"))
            self.assertIn("--for-start", calls[-1])
            self.assertIn("task-ready", calls[-1])
            with patch("subprocess.run", broker('{"requirement": 2, "ready": true}')):
                self.assertIsNone(coverage(2, "Planned"))
            self.assertEqual(calls[-1][1:4], ["assess-requirement", "--requirement", "2"])
            self.assertIsNone(coverage(2, "In Progress"))
            self.assertIsNone(coverage(3, "Planned"))
            self.assertEqual(coverage(4, "Planned"), "issue #4 needs a verified type before it can enter Planned")
            for runner, expected in ((broker(code=1, stdout=" not ready "), "Task #1 readiness: not ready"),
                                     (broker(code=1, stderr="oops"), "Task #1 readiness: oops"),
                                     (broker(error=OSError()), "Task #1 readiness broker unavailable (OSError)"),
                                     (broker("not json"), "Task #1 readiness broker unavailable (JSONDecodeError)"),
                                     (broker("[]"), "Task #1 has no matching readiness receipt"),
                                     (broker('{"issue": 2, "ready": true}'), "Task #1 has no matching readiness receipt"),
                                     (broker('{"issue": 1, "ready": 1}'), "Task #1 has no matching readiness receipt"),
                                     (broker(error=subprocess.TimeoutExpired("p", 600)), "Task #1 readiness broker unavailable (TimeoutExpired)")):
                with self.subTest(expected=expected), patch("subprocess.run", runner):
                    self.assertEqual(coverage(1, "Planned"), expected)
        self.assertIsNone(load(project(tracker=dict(project()["tracker"], requirementCoverage=False)))["coverage_refusal"](1, "Planned"))

    def run_set_status(self, number=3, status="Complete", **values):
        defaults = dict(question_refusal=lambda n, s: None, coverage_refusal=lambda n, s: None,
                        sub_issues=lambda n: [], blocker=lambda sub: None, is_question=lambda sub: False,
                        closing_prs=lambda n: [{"number": 8, "state": "OPEN"}], queued_prs=lambda n: [],
                        lane_refusal=lambda n, pr: None, delivery_gaps=lambda pr: [], review_gaps=lambda prs: [],
                        issue=lambda n: {"body": "ok"}, metadata_written=lambda pr: True,
                        metadata_failures=lambda pr: ([], 0))
        defaults.update(values)
        criteria = self.s["criteria"]
        err = io.StringIO()
        with self.patch_globals(**defaults), patch.object(criteria, "problems", lambda body: defaults.get("unticked", [])), \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = self.s["set_status"](number, status)
        return code, err.getvalue()

    def test_completion_is_refused_with_its_own_reason_at_each_gate_and_exit_code(self):
        sub = {"number": 9}
        gaps = lambda pr: ["- PR #%d: gap" % pr]
        cases = {
            "done": (dict(status="Done"), 2, "Only the user sets Done."),
            "question": (dict(question_refusal=lambda n, s: "q refused"), 2, "q refused"),
            "coverage": (dict(coverage_refusal=lambda n, s: "not ready"), 2, "Refused: not ready"),
            "no reviewer": (dict(CODE_REVIEWER=None), 2, "no review.codeReviewer"),
            "open sub-issue": (dict(sub_issues=lambda n: [sub], blocker=lambda s: "#9 (Todo)"), 2,
                               "while a sub-issue isn't Complete, Ready or Done. Blocking: #9 (Todo)."),
            "no closing pr": (dict(closing_prs=lambda n: [{"number": 8, "state": "CLOSED"}]), 2, "no open or merged PR lists it"),
            "lane": (dict(lane_refusal=lambda n, pr: "no lane"), 2, "no lane"),
            "delivery": (dict(delivery_gaps=gaps), 2, "can't be Complete until delivery-check passes on its PR at the pushed head:\n- PR #8: gap"),
            "review": (dict(review_gaps=lambda prs: ["- PR #8: no copilot review"]), 2, "unresolved review threads or no Copilot review"),
            "criteria": (dict(unticked=["criterion 1 isn't ticked"]), 2, "- criterion 1 isn't ticked"),
            "write": (dict(metadata_written=lambda pr: False), 3, "pr-metadata --write succeeds on PR #8"),
            "validate cannot run": (dict(metadata_failures=lambda pr: (None, 9)), 3, "--validate can check PR #8 (exit 9)"),
            "validate fails": (dict(metadata_failures=lambda pr: (["- lane too low"], 1)), 2, "- lane too low"),
        }
        for name, (values, code, message) in cases.items():
            with self.subTest(name), patch.dict(self.s["gh"].__globals__, {"status_ids": lambda s: self.fail("wrote status")}):
                got = self.run_set_status(**values)
                self.assertEqual(got[0], code)
                self.assertIn(message, got[1])

    def test_a_task_with_open_or_queued_prs_is_completed_after_every_gate_and_read_back(self):
        edits = []
        done = dict(status_ids=lambda s: ("P", "F", "O"), project_item_id=lambda n: "I", read_back=lambda n, s: s,
                    gh=lambda *a, **k: edits.append(a))
        queued = self.run_set_status(closing_prs=lambda n: [{"number": 8, "state": "OPEN"}, {"number": 9, "state": "MERGED"}],
                                     **done)
        self.assertEqual(queued[0], 0)
        self.assertEqual(edits[0][:3], ("project", "item-edit", "--id"))
        self.assertIn("O", edits[0])
        edits.clear()
        self.assertEqual(self.run_set_status(closing_prs=lambda n: [], queued_prs=lambda n: [11], **done)[0], 0)
        self.assertEqual(self.run_set_status(sub_issues=lambda n: [{"number": 9}], closing_prs=lambda n: [], **done)[0], 0)
        self.assertEqual(len(edits), 2)

    def test_conditional_planning_moves_only_a_todo_issue_that_is_still_open(self):
        base = dict(status_ids=lambda s: ("P", "F", "O"), project_item_id=lambda n: "I", read_back=lambda n, s: s)
        def plan(status, current, state="open"):
            edits = []
            err = io.StringIO()
            with self.patch_globals(**base, gh=lambda *a, **k: edits.append(a), project_item=lambda repo, n: current,
                                    issue=lambda n: {"state": state}, question_refusal=lambda n, s: None,
                                    coverage_refusal=lambda n, s: None), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                try:
                    code = self.s["set_status"](3, status, plan_if_todo=True)
                except self.Failure as error:
                    code = str(error)
            return code, bool(edits), out.getvalue()
        self.assertEqual(plan("Planned", {"id": "I9", "status": "Todo"}), (0, True, "#3 Status: Planned\n"))
        self.assertEqual(plan("Planned", {"id": "I9", "status": "Complete"}), (0, False, "#3 Status: Complete\n"))
        self.assertEqual(plan("Planned", {"id": "I9", "status": "Todo"}, "CLOSED")[1:], (False, "#3 Status: Todo\n"))
        self.assertIn("no current project status", plan("Planned", {"id": "I9"})[0])
        self.assertIn("no current project status", plan("Planned", None)[0])
        self.assertIn("can only set Planned", plan("Todo", {"id": "I9", "status": "Todo"})[0])

    def test_a_sub_issue_blocks_completion_unless_it_is_finished_or_a_question(self):
        blocker = self.s["blocker"]
        sub = lambda number, kind="Task", labels=(): {"number": number, "type": {"name": kind}, "labels": [{"name": n} for n in labels],
                                                      "repository_url": "https://api.github.com/repos/example/project"}
        items = {1: {"status": "Done"}, 2: {"status": "Todo"}, 3: {"status": None}, 4: None}
        with self.patch_globals(project_item=lambda repository, number, timeout=None: items[number]):
            self.assertIsNone(blocker(sub(1)))
            self.assertEqual(blocker(sub(2)), "#2 (Todo)")
            self.assertEqual(blocker(sub(3)), "#3 (no status)")
            self.assertEqual(blocker(sub(4)), "#4 (not on project)")
            self.assertIsNone(blocker(sub(2, "Question")))
            self.assertIsNone(blocker(sub(2, "Task", ["question"])))
            with self.assertRaises(self.Failure):
                blocker(dict(sub(1), repository_url="https://example.com/x"))

    def test_a_project_item_is_read_for_the_registered_project_with_the_callers_timeout(self):
        calls = []
        def read(gh, owner, project, repository, number, field):
            calls.append((owner, project, repository, number, field))
            gh("api", "x")
            return {"id": "I", "status": "Todo"}
        seen = []
        with self.patch_globals(gh=lambda *args, **kwargs: seen.append((args, kwargs)) or {}), \
                patch.object(self.s["board"], "project_item", read):
            self.assertEqual(self.s["project_item"]("example/project", 5, timeout=9), {"id": "I", "status": "Todo"})
        self.assertEqual(calls, [("example", "7", "example/project", 5, "Status")])
        self.assertEqual(seen, [(("api", "x"), {"timeout": 9})])
