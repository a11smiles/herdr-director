import contextlib
import datetime
import io
import json
import subprocess
import unittest
from unittest.mock import patch

from test_new_issue_options import load_new_issue

DAY = datetime.date(2026, 12, 9)


def iteration(number):
    start = datetime.date(2026, 12, 7) + datetime.timedelta(days=14 * (number - 1))
    return {"id": "I%d" % number, "title": "MVP%d" % number, "startDate": start.isoformat(), "duration": 14}


def item(status="Todo", iteration=None, number=7):
    return {"id": "ITEM", "project": {"number": number, "owner": {"login": "example"}},
            "status": {"name": status} if status else None, "iteration": {"title": iteration} if iteration else None}


def issue(kind="Task", labels=(), parent=None, blocked=(), items=None, milestone="M1", body="body"):
    return {"issueType": {"name": kind} if kind else None, "labels": {"nodes": [{"name": n} for n in labels]},
            "milestone": {"title": milestone} if milestone else None, "body": body,
            "parent": {"number": parent} if parent else None, "blockedBy": {"nodes": [{"number": n} for n in blocked]},
            "projectItems": {"nodes": [item() if items is None else x for x in ([] if items is None else items)] if items is not None else [item()]}}


class NewIssueRemoteTests(unittest.TestCase):
    def setUp(self):
        self.n = load_new_issue(self)
        self.status = self.n["set_status"]
        self.Refusal = self.n["Refusal"]
        self.ordered = [iteration(k) for k in range(1, 6)]

    def spec(self, **changes):
        values = dict(title="T", body_file="/b.md", status="Todo", kind="Task", milestone="M1", labels=["a", "b"],
                      parent=5, blockers=[6, 7], body="body", tasks=None, cap=None)
        values.update(changes)
        return self.n["Spec"](**values)

    def test_the_validation_query_declares_every_input_as_a_variable_and_never_inlines_it(self):
        query, variables, missing = self.n["validate_query"](self.spec(milestone='M"1'))
        self.assertEqual(variables, {"owner": "example", "name": "project", "milestone": 'M"1', "l0": "a", "l1": "b",
                                     "p": 5, "b0": 6, "b1": 7})
        self.assertEqual(missing, ("p", "b0", "b1"))
        self.assertIn("l1: label(name: $l1) { name }", query)
        self.assertIn("b1: issueOrPullRequest(number: $b1)", query)
        self.assertNotIn('M"1', query)
        no_parent = self.n["validate_query"](self.spec(parent=None, blockers=[]))
        self.assertEqual(no_parent[2], ())

    def validated(self, **answer):
        found = {"l0": {"name": "a"}, "l1": {"name": "b"}, "m": {"nodes": [{"title": "M1"}], "pageInfo": {"hasNextPage": False}},
                 "p": {"__typename": "Issue", "state": "OPEN"}, "b0": {"__typename": "Issue", "state": "OPEN"},
                 "b1": {"__typename": "Issue", "state": "OPEN"}}
        found.update(answer)
        with patch.object(self.status, "graphql", return_value={"repository": found}):
            return self.n["validate_remote"](self.spec())

    def test_remote_validation_names_the_first_wrong_input_in_its_documented_order(self):
        self.assertIsNone(self.validated())
        pages = {"nodes": [{"title": "Other"}], "pageInfo": {"hasNextPage": False}}
        cases = [({"l1": None, "m": pages}, "label b does not exist in example/project"),
                 ({"l0": {"name": "A"}}, "label a does not exist"), ({"m": pages}, "--milestone M1 is not an open milestone"),
                 ({"p": None}, "--parent 5 does not exist"), ({"p": {"__typename": "PullRequest"}}, "--parent 5 is a pull request"),
                 ({"b1": {"__typename": "Issue", "state": "CLOSED"}}, "--blocked-by 7 is closed")]
        for answer, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(self.Refusal, message):
                self.validated(**answer)

    def test_the_milestone_is_looked_up_page_by_page_until_found_or_exhausted(self):
        check, asked = self.n["milestone_is_open"], []
        def graphql(query, variables, missing=()):
            asked.append(variables["after"])
            return {"repository": {"m": pages.pop(0)}}
        first = {"nodes": [{"title": "x"}], "pageInfo": {"hasNextPage": True, "endCursor": "c1"}}
        pages = [{"nodes": [{"title": "y"}], "pageInfo": {"hasNextPage": True, "endCursor": "c2"}},
                 {"nodes": [{"title": "M1"}], "pageInfo": {"hasNextPage": False, "endCursor": None}}]
        with patch.object(self.status, "graphql", graphql):
            self.assertTrue(check(self.spec(), first))
            self.assertEqual(asked, ["c1", "c2"])
            pages[:] = [{"nodes": [], "pageInfo": {"hasNextPage": False}}]
            self.assertFalse(check(self.spec(), first))
            with self.assertRaisesRegex(self.status.Failure, "no cursor"):
                check(self.spec(), {"nodes": [], "pageInfo": {"hasNextPage": True, "endCursor": ""}})

    def test_capacity_placement_names_each_iteration_considered_with_its_count(self):
        room, offset = self.n["with_room"], self.n["at_offset"]
        caps, held = self.n["Caps"](15, 150), self.n["Held"]
        counts = lambda: {"MVP3": held(15, 150), "MVP4": held(3, 149)}
        self.assertEqual(room("what", 0, self.ordered, 1, caps, lambda: {}),
                         ("MVP1", "what (MVP1 Requirements 0/15, Tasks 0/150; 1 Task): MVP1"))
        title, rule = room("what", 2, self.ordered, 2, caps, counts)
        self.assertEqual((title, rule), ("MVP5", "what (MVP3 Requirements 15/15, Tasks 150/150 full, MVP4 Requirements 3/15, "
                                                 "Tasks 149/150 full, MVP5 Requirements 0/15, Tasks 0/150; 2 Tasks): MVP5"))
        none, rule = room("what", 2, self.ordered[:4], 2, caps, counts)
        self.assertEqual((none, rule.endswith("2 Tasks): backlog, no iteration at or after it has room")), (None, True))
        self.assertEqual(room("what", 9, self.ordered, 1, caps, lambda: self.fail("no read")),
                         (None, "what: no iteration is left to consider: backlog"))
        self.assertEqual(offset("Bug", 2, self.ordered, DAY, 1, caps, counts)[0], "MVP4")
        self.assertEqual(offset("Bug", 9, self.ordered, DAY, 1, caps, lambda: self.fail("no read")),
                         (None, "current (MVP1) + 9 is past the last defined iteration (MVP5): backlog"))
        with self.assertRaisesRegex(self.Refusal, "2027-06-01 is in no iteration"):
            offset("Bug", 1, self.ordered, datetime.date(2027, 6, 1), 1, caps, counts)

    def test_a_requirement_follows_its_features_iteration_unless_that_is_not_after_the_current_one(self):
        follow, parent = self.n["follow_feature"], self.n["Parent"]
        none, caps = lambda: {}, self.n["Caps"](15, 150)
        self.assertEqual(follow(parent(9, "Feature", None), self.ordered, DAY, 1, caps, none),
                         (None, "Requirement of Feature #9, which has no iteration: backlog"))
        title, rule = follow(parent(9, "Feature", "MVP4"), self.ordered, DAY, 1, caps, none)
        self.assertEqual(title, "MVP4")
        self.assertIn("Feature's iteration MVP4 (MVP4 Requirements 0/15, Tasks 0/150; 1 Task): MVP4", rule)
        title, rule = follow(parent(9, "Feature", "MVP1"), self.ordered, DAY, 1, caps, none)
        self.assertEqual(title, "MVP2")
        self.assertIn("MVP1 is not after the current one: current (MVP1) + 1", rule)
        with self.assertRaisesRegex(self.status.Failure, "no iteration 'Nope'"):
            follow(parent(9, "Feature", "Nope"), self.ordered, DAY, 1, caps, none)
        self.assertEqual(self.n["furthest_iteration"]([None, "MVP2", "MVP4", "MVP3"], self.ordered), "MVP4")
        self.assertIsNone(self.n["furthest_iteration"]([None], self.ordered))

    def test_current_and_ordered_iterations_follow_the_calendar_including_completed_ones(self):
        field = {"id": "F", "configuration": {"iterations": [iteration(2), iteration(1)], "completedIterations": [dict(iteration(0), startDate="2026-11-23")]}}
        ordered = self.n["iterations"](field)
        self.assertEqual([each["startDate"] for each in ordered], ["2026-11-23", "2026-12-07", "2026-12-21"])
        current = self.n["current_iteration"]
        self.assertEqual((current(ordered, DAY), current(ordered, datetime.date(2026, 12, 7)), current(ordered, datetime.date(2026, 12, 20))), (1, 1, 1))
        self.assertEqual(current(ordered, datetime.date(2026, 12, 21)), 2)
        self.assertTrue(self.n["is_current"]("MVP1", ordered, DAY))
        self.assertFalse(self.n["is_current"]("MVP2", ordered, DAY))
        self.assertFalse(self.n["is_current"]("MVP1", ordered, datetime.date(2030, 1, 1)))
        self.assertEqual(self.n["iteration_ids"](field, "MVP2"), ("F", "I2"))
        with self.assertRaisesRegex(self.status.Failure, "no iteration 'X'"):
            self.n["iteration_ids"](field, "X")
        self.assertIsInstance(self.n["today"](), datetime.date)

    def test_open_counts_read_every_page_and_count_only_open_requirements_bugs_and_tasks_with_an_iteration(self):
        counts, pages, held = self.n["open_counts"], [], self.n["Held"]
        def node(kind, title, state="OPEN", status="Todo"):
            return {"iteration": {"title": title} if title else None, "status": {"name": status} if status else None,
                    "content": {"issueType": {"name": kind}, "state": state} if kind else {"state": state}}
        def gh(*args):
            pages.append(args)
            return answers.pop(0)
        page = lambda nodes, more=False, cursor=None: {"data": {"organization": {"projectV2": {"items": {
            "nodes": nodes, "pageInfo": {"hasNextPage": more, "endCursor": cursor}}}}}}
        answers = [page([node("Task", "MVP1"), node("Bug", "MVP1"), node("Task", None), node(None, "MVP1"), node("Task", "MVP2"),
                         node("Feature", "MVP1"), node("Question", "MVP1", status="Asked"), node("Requirement", "MVP2")], True, "c"),
                   page([node("Task", "MVP1"), {"iteration": {"title": "MVP9"}, "status": None, "content": None},
                         node("Requirement", "MVP1", state="CLOSED"), node("Task", "MVP1", status="DONE"),
                         node("Requirement", "MVP1", status="Merged"), node("Task", "MVP2", state="CLOSED", status="In Progress")])]
        with patch.object(self.status, "gh", gh), patch.dict(self.n, done_status=lambda: "Done"):
            self.assertEqual(counts(), {"MVP1": held(2, 2), "MVP2": held(1, 1)})
        self.assertEqual(len(pages), 2)
        self.assertNotIn("after=c", pages[0])
        self.assertIn("after=c", pages[1])
        answers[:] = [page([], True, "")]
        with patch.object(self.status, "gh", gh), patch.dict(self.n, done_status=lambda: "Done"), \
                self.assertRaisesRegex(self.status.Failure, "no cursor"):
            counts()

    def test_read_back_reports_every_field_and_compare_names_each_difference_in_field_order(self):
        record = {"data": {"repository": {"issue": issue("Requirement", ["b", "a"], parent=4, blocked=[9, 8],
                                                         items=[item("Planned", "MVP2", 99), item("Todo", "MVP3")], body="x\r\ny \n")}}}
        with patch.object(self.status, "gh", return_value=record) as gh:
            actual = self.n["read_back"](12)
        self.assertEqual(actual, {"Type": "Requirement", "Labels": ["a", "b"], "Parent": 4, "Blocked-by": [8, 9], "Project": "7",
                                  "Iteration": "MVP3", "Milestone": "M1", "Body": "x\ny", "Status": "Todo"})
        self.assertIn("number=12", gh.call_args.args)
        bare = {"data": {"repository": {"issue": issue(None, items=[], milestone=None, body=None)}}}
        with patch.object(self.status, "gh", return_value=bare):
            empty = self.n["read_back"](12)
        self.assertEqual((empty["Type"], empty["Project"], empty["Iteration"], empty["Status"], empty["Body"], empty["Milestone"]),
                         (None,) * 6)
        foreign = {"data": {"repository": {"issue": dict(issue(), parent={"number": 4, "repository": {"nameWithOwner": "other/x"}})}}}
        with patch.object(self.status, "gh", return_value=foreign):
            with self.assertRaisesRegex(self.Refusal, "#12's direct parent cannot be verified"):
                self.n["read_back"](12, require_local_parent=True)
            self.assertEqual(self.n["read_back"](12)["Parent"], 4)
        expected = self.n["expected_fields"](self.spec(kind="Requirement", labels=["b", "a"], blockers=[9, 8], parent=4), "MVP3")
        expected["Body"], expected["Status"] = "x\ny", "Todo"
        self.assertEqual(self.n["compare"](expected, actual), [])
        changed = dict(actual, Labels=["a"], Iteration=None, Status="Planned")
        self.assertEqual([each[0] for each in self.n["compare"](expected, changed)], ["Labels", "Iteration", "Status"])

    def test_values_print_as_a_person_reads_them_and_a_matching_body_prints_as_a_match(self):
        show = self.n["show"]
        self.assertEqual([show("Iteration", None), show("Iteration", "MVP1"), show("Labels", []), show("Labels", ["a", "b"]),
                          show("Parent", 4), show("Parent", None), show("Blocked-by", [3, 4]), show("Body", "abc"),
                          show("Project", "7"), show("Status", None)],
                         ["none (backlog)", "MVP1", "none", "a, b", "#4", "none", "#3, #4", "3 characters", "7", "none"])
        actual = {field: "x" for field in self.n["FIELDS"]}
        actual.update(Labels=["l"], Parent=3, **{"Blocked-by": []})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.n["report"](5, actual, ("Body", "Parent", "Labels"), expected={"Body": "x"})
            self.n["report"](5, dict(actual, Body="y"), ("Body",), expected={"Body": "x"})
        self.assertEqual(out.getvalue().splitlines(), ["#5 Body: matches the body file", "#5 Parent: #3", "#5 Labels: l",
                                                       "#5 Body: 1 characters"])

    def test_a_new_issue_url_is_read_from_gh_and_a_failed_create_says_what_may_exist(self):
        create = self.n["create_issue"]
        url = "https://github.com/example/project/issues/42"
        def run(code, out="", err=""):
            return lambda args: subprocess.CompletedProcess(["gh"], code, out.encode(), err.encode())
        with patch.object(self.status, "run", run(0, url + "\n")) as _:
            self.assertEqual(create(self.spec()), (42, url))
        seen = []
        with patch.object(self.status, "run", lambda args: seen.append(args) or subprocess.CompletedProcess(["gh"], 0, url.encode(), b"")):
            create(self.spec())
        self.assertEqual(seen[0][:4], ["issue", "create", "--repo", "example/project"])
        self.assertEqual([seen[0][i + 1] for i, a in enumerate(seen[0]) if a in ("--label", "--parent", "--blocked-by")], ["a", "b", "5", "6", "7"])
        for runner, kind, text in ((run(1, "", "denied"), self.status.Failure, "gh issue create failed (exit 1): denied; an issue titled 'T' may exist"),
                                   (run(0, "nonsense"), self.status.Failure, "printed 'nonsense', not an issue URL in example/project"),
                                   (run(75, "", "gate"), self.status.RateLimited, "failed (exit 75)")):
            with self.subTest(text=text), patch.object(self.status, "run", runner), self.assertRaises(kind) as caught:
                create(self.spec())
            self.assertIn(text, str(caught.exception))
        with patch.object(self.status, "run", run(1, url, "boom")), self.assertRaises(self.n["PartialCreate"]) as caught:
            create(self.spec())
        self.assertEqual((caught.exception.number, caught.exception.url, caught.exception.limited), (42, url, False))
        with patch.object(self.status, "run", run(75, url, "x")), self.assertRaises(self.n["PartialCreate"]) as caught:
            create(self.spec())
        self.assertTrue(caught.exception.limited)
