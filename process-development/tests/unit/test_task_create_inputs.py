"""creation_inputs and create_remote: the repository facts a Task creation is bound to."""
import json
import subprocess
import unittest
from unittest.mock import patch

from kit.runtime import task_create as tc
from kit.runtime.dispatch import Refused


class CreationInputTests(unittest.TestCase):
    def setUp(self):
        self.binding = dict(slug="o/r")
        self.spec = dict(title="[x] Do it", milestone="M1", labels=["bug"])
        self.type_pages = [dict(data=dict(viewer=dict(databaseId=42), repository=dict(
            id="R", nameWithOwner="O/R", issueTypes=dict(nodes=[dict(id="T0", name="Bug")],
                                                         pageInfo=dict(hasNextPage=True, endCursor="c1")))))
            , dict(data=dict(viewer=dict(databaseId=42), repository=dict(
                id="R", nameWithOwner="O/R", issueTypes=dict(nodes=[dict(id="T1", name="Task")],
                                                             pageInfo=dict(hasNextPage=False, endCursor=None)))))]
        self.requirement = dict(number=5, state="open", type=dict(name="Requirement"), node_id="REQ")
        self.milestones = [[dict(title="M1", node_id="MS"), dict(title="M2", node_id="MX")]]
        self.label = dict(name="bug", node_id="LB")

    def reader(self, **over):
        pages = list(over.get("pages", self.type_pages))
        calls = []

        def read(args):
            calls.append(args)
            if "graphql" in args:
                return pages.pop(0)
            if "--paginate" in args:
                return over.get("milestones", self.milestones)
            if "/labels/" in args[1]:
                return over.get("label", self.label)
            return over.get("requirement", self.requirement)
        read.calls = calls
        return read

    def test_the_task_type_milestone_and_labels_are_resolved_to_one_attachment(self):
        read = self.reader()
        viewer, fields = tc.creation_inputs(self.binding, 5, self.spec, read)
        self.assertEqual(viewer, 42)
        self.assertEqual(fields, dict(repositoryId="R", parentIssueId="REQ", labelIds=["LB"], issueTypeId="T1",
                                      milestoneId="MS", title="[x] Do it"))
        self.assertIn("after=c1", read.calls[1])
        self.assertIn("repos/o/r/labels/bug", read.calls[-1][1])

    def test_ambiguous_or_changed_repository_facts_are_refused_before_any_creation(self):
        page = self.type_pages[1]
        def dup(nodes, nxt=False, cursor=None):
            data = json.loads(json.dumps(page))
            data["data"]["repository"]["issueTypes"] = dict(nodes=nodes, pageInfo=dict(hasNextPage=nxt, endCursor=cursor))
            return data
        cases = {
            "wrong repository": (dict(pages=[dict(data=dict(page["data"], repository=dict(page["data"]["repository"],
                                                                                           nameWithOwner="x/y")))]), "identify Task issue type"),
            "graphql errors": (dict(pages=[dict(page, errors=[1])]), "identify Task issue type"),
            "duplicate type": (dict(pages=[dup([dict(id="a", name="Task"), dict(id="b", name="Task")])]), "unique Task issue type"),
            "no type": (dict(pages=[dup([])]), "unique Task issue type"),
            "cursor loop": (dict(pages=[dup([], True, "c"), dup([], True, "c")]), "unique Task issue type"),
            "closed parent": (dict(requirement=dict(self.requirement, state="closed")), "requires an open Requirement"),
            "wrong parent type": (dict(requirement=dict(self.requirement, type=dict(name="Task"))), "requires an open Requirement"),
            "milestone": (dict(milestones=[[dict(title="other", node_id="x")]]), "one open milestone"),
            "label": (dict(label=dict(name="renamed", node_id="x")), "label changed"),
        }
        for name, (over, text) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(Refused, text):
                tc.creation_inputs(self.binding, 5, self.spec, self.reader(**over))

    def test_the_created_issue_must_come_back_attached_to_the_parent_with_the_right_type(self):
        def reply(parent=5, kind="Task", repo="O/R", rc=0, errors=None):
            body = dict(data=dict(createIssue=dict(issue=dict(number=9, parent=dict(number=parent),
                        issueType=dict(name=kind), repository=dict(nameWithOwner=repo)))), errors=errors)
            return subprocess.CompletedProcess([], rc, json.dumps(body), "")
        sent = []

        def run(cmd, **kw):
            sent.append((cmd, json.loads(kw["input"])))
            return self.next
        with patch.object(tc.subprocess, "run", run):
            self.next = reply()
            tc.create_remote(self.binding, 5, dict(title="t"), "body")
            self.assertEqual(sent[0][1]["variables"]["input"], dict(title="t", body="body"))
            for name, bad, text in (("exit", reply(rc=1), "hosted readback"), ("parent", reply(parent=6), "unexpected attachment"),
                                    ("type", reply(kind="Bug"), "unexpected attachment"),
                                    ("repo", reply(repo="x/y"), "unexpected attachment"),
                                    ("errors", reply(errors=[1]), "unexpected attachment")):
                with self.subTest(name):
                    self.next = bad
                    with self.assertRaisesRegex(Refused, text):
                        tc.create_remote(self.binding, 5, dict(title="t"), "body")
