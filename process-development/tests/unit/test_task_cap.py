from pathlib import Path
import runpy
import sys
import os
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
    CAP = runpy.run_path(str(SCRIPTS / "task_cap.py"))
Failure = CAP["Failure"]
CONFIG = {"repository": {"slug": "Org/Repo"}, "tracker": {"number": 4, "owner": "org", "statusField": "Status"}}


def page(nodes, more=False, cursor=None):
    return {"data": {"node": {"items": {"pageInfo": {"hasNextPage": more, "endCursor": cursor}, "nodes": nodes}}}}


def row(identifier, number=1, status="In Progress", kind="Task", typename="Issue", repo="org/repo", archived=False):
    return {"id": identifier, "isArchived": archived, "status": None if status is None else {"name": status},
            "content": {"__typename": typename, "number": number, "title": "t%d" % number,
                        "issueType": None if kind is None else {"name": kind},
                        "repository": {"nameWithOwner": repo}}}


class Gh:
    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def __call__(self, *args, timeout=None):
        self.calls.append((args, timeout))
        return self.responses.pop(0)


class TaskCapTests(unittest.TestCase):
    def limit(self, *responses):
        gh = Gh(*responses)
        return CAP["TaskLimit"](CONFIG, gh), gh

    def test_board_is_read_once_and_must_have_an_id(self):
        limit, gh = self.limit({"id": "P1"})
        self.assertEqual((limit.board(5), limit.board(5)), ("P1", "P1"))
        self.assertEqual(gh.calls, [(("project", "view", "4", "--owner", "org", "--format", "json"), 5)])
        for bad in ({}, {"id": ""}, {"id": 3}):
            with self.subTest(bad=bad), self.assertRaises(Failure):
                self.limit(bad)[0].board(None)

    def test_rows_page_through_the_inventory_and_refuse_incomplete_or_invalid_pages(self):
        def collect(*responses):
            limit, gh = self.limit(*responses)
            return [r["id"] for r in limit.rows("Q", {"project": "P1", "n": 3}, ("node", "items"), 9)], gh

        ids, gh = collect(page([row("a"), row("x", archived=True)], True, "c1"), page([row("b")]))
        self.assertEqual(ids, ["a", "b"])
        first, second = gh.calls[0][0], gh.calls[1][0]
        self.assertEqual(first, ("api", "graphql", "-f", "query=Q", "-f", "field=Status", "-f", "project=P1",
                                 "-F", "n=3"))
        self.assertEqual(second[-2:], ("-f", "cursor=c1"))
        bad = [
            ({"errors": [{}]}, "partial task-cap inventory"),
            (page("nope"), "missing task-cap page"),
            (page([row("")]), "invalid task-cap inventory"),
            (page([row("a"), row("a")]), "invalid task-cap inventory"),
            (page([dict(row("a"), isArchived="no")]), "invalid task-cap inventory"),
            (page([], "maybe", "c"), "incomplete task-cap inventory"),
            (page([], True, None), "incomplete task-cap inventory"),
            (page([], True, ""), "incomplete task-cap inventory"),
        ]
        for response, text in bad:
            with self.subTest(text=text, response=str(response)[:40]), self.assertRaises(Failure) as caught:
                collect(response)
            self.assertEqual(str(caught.exception), text)
        with self.assertRaises(Failure) as caught:
            collect(page([row("a")], True, "c1"), page([row("b")], True, "c1"))
        self.assertEqual(str(caught.exception), "incomplete task-cap inventory")

    def test_in_progress_tasks_keep_only_in_progress_issues_of_type_task_sorted_by_number(self):
        rows = [row("a", 9, repo="o/b"), row("b", 3, repo="o/a"), row("c", 3, repo="o/Z"), row("d", 4, status="Todo"),
                row("e", 5, kind="Bug"), row("f", 6, kind=None), row("g", 7, typename="PullRequest"),
                row("h", 8, status=None)]
        limit, gh = self.limit({"id": "P1"}, page(rows))
        self.assertEqual(limit.in_progress_tasks(), [("o/Z", 3, "t3"), ("o/a", 3, "t3"), ("o/b", 9, "t9")])
        self.assertIn('filter="Status":"In Progress"', gh.calls[1][0])
        limit, _ = self.limit({"id": "P1"}, page([dict(row("a"), content=None)]))
        with self.assertRaises(Failure) as caught:
            limit.in_progress_tasks()
        self.assertEqual(str(caught.exception), "unreadable In Progress item")

    def test_cap_and_start_refusals_apply_only_to_unstarted_tasks_with_ten_others_in_progress(self):
        others = [row("r%d" % n, n + 10) for n in range(10)]
        busy = page(others + [row("me", 1, repo="ORG/REPO")])
        limit, _ = self.limit({"id": "P"}, busy)
        message = limit.cap_refusal(1)
        self.assertTrue(message.startswith("Refused: #1 can't start: 10 Tasks are In Progress (cap 10); "))
        self.assertIn('#10 "t10", #11 "t11"', message)
        self.assertTrue(message.endswith("; nothing was changed."))
        limit, _ = self.limit({"id": "P"}, page(others[:9] + [row("me", 1, repo="Org/Repo")]))
        self.assertIsNone(limit.cap_refusal(1))
        # Tasks of this repository the broker names as parked hold no seat and are left out of the count; the cap stays
        mine = [row("r%d" % n, n + 10, repo="ORG/REPO") for n in range(10)]
        with patch.dict(os.environ, {"PROCESS_PARKED_TASKS": "10,13,x"}):
            limit, _ = self.limit({"id": "P"}, page(mine))
            self.assertIsNone(limit.cap_refusal(1))
            limit, _ = self.limit({"id": "P"}, page(mine + [row("a", 30, repo="ORG/REPO"), row("b", 31, repo="ORG/REPO")]))
            message = limit.cap_refusal(1)
            self.assertTrue(message.startswith('Refused: #1 can\'t start: 10 Tasks are In Progress (cap 10); the first 10 by number: #11 "t11"'))
            self.assertIn("; 2 more are In Progress, parked for the owner or held by the process, and not counted: #10, #13; nothing was changed.", message)
            limit, _ = self.limit({"id": "P"}, page([row("r%d" % n, n + 10, repo="other/x") for n in range(10)]))
            self.assertIn("10 Tasks are In Progress", limit.cap_refusal(1), "the same numbers in another repository are counted")

        def start(issue, items, number=1):
            project = {"id": "P"}
            responses = [issue]
            if items is not None:
                responses += [project, {"data": {"repository": {"issue": {"projectItems": {
                    "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": items}}}}}]
                responses += [busy]
            limit, gh = self.limit(*responses)
            return limit.start_refusal(number), gh

        def item(status, project="P", identifier="i1"):
            return {"id": identifier, "isArchived": False, "project": {"id": project},
                    "status": None if status is None else {"name": status}}

        self.assertIsNone(start({"type": None}, None)[0])
        self.assertIsNone(start({"type": {"name": "Bug"}}, None)[0])
        for status in ("Todo", "Planned", None):
            with self.subTest(status=status):
                self.assertIn("Refused: #1 can't start", start({"type": {"name": "Task"}}, [item(status)])[0])
        self.assertIn("Refused", start({"type": {"name": "Task"}}, [item("Todo", project="other")])[0])
        self.assertIsNone(start({"type": {"name": "Task"}}, [item("In Progress")])[0])
        for kind in ("Task", 3, {"name": 3}):
            with self.subTest(kind=kind), self.assertRaises(Failure):
                start({"type": kind}, None)
