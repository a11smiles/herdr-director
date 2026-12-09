"""Check planner proposals with the installed issue writer before any board mutation."""
import json
from pathlib import Path
import tempfile
import unittest

from kit.runtime.config import project_binding
from kit.runtime.debt_filing import file_native
from kit.runtime.dispatch import Refused
from kit.runtime.planning_filing import atomic_item
from kit.runtime.requirement_context import native
from kit.runtime.requirement_split import sibling_scopes
from kit.runtime.train_source import git


class NativeAmendmentTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        root = Path(workspace.name)
        git(root, "init", "-q")
        (root / ".process").mkdir()
        (root / ".process/project.json").write_text(json.dumps({
            "repository": {"host": "github", "slug": "fixture/project", "defaultBranch": "main"},
            "tracker": {"ownerType": "User", "number": 1}
        }))
        self.binding = project_binding(root)
        self.fields = dict(milestone="MVP1", labels=["area:tooling", "stream:tools"])

    def test_planning_proposal_passes_native_task_template_before_writing(self):
        criterion = "Given an approved request, when the worker starts, then its status is recorded."
        qa_rule = ("The developer implements these criteria and does not tick them. QA ticks a box only after "
                   "independently validating that criterion; an unticked box means not validated.")
        body = (f"### Outcome\n\nRecord task status.\n\n### Acceptance criteria\n\n- [ ] 1. {criterion}\n\n"
                f"{qa_rule}\n\n### Area\n\ntooling\n\n### Context\n\n- Parent: #500\n- Lane: Standard\n")
        proposal = dict(title="Record task status", body=body)
        self.assertEqual(atomic_item(proposal), criterion)
        file_native(self.binding, "receipt", self.fields, "Task", 500, proposal, check_only=True, planning=True)
        with self.assertRaises(Refused):
            file_native(self.binding, "receipt", self.fields, "Task", 500,
                        dict(proposal, body=body.replace(qa_rule, "")), check_only=True, planning=True)

    def test_split_sibling_bodies_keep_the_original_criteria_in_the_native_requirement_template(self):
        criteria = ["Given a record, when read, then its value is returned.",
                    "Given an expired record, when processed, then the record is archived."]
        context = dict(requirement=dict(number=19, criteria=criteria))
        partition = dict(feature=500, groups=[dict(outcome="Return the value", criteria=[1], tasks=[20]),
                                              dict(outcome="Archive the record", criteria=[2], tasks=[21])])
        actual = []
        for sibling in sibling_scopes(context, partition):
            file_native(self.binding, "receipt", dict(self.fields, tasks=sibling["tasks"]), "Requirement",
                        500, sibling, check_only=True, planning=True)
            actual.extend(row["text"] for row in native("criteria.py")["parse"](sibling["body"]))
        self.assertEqual(actual, criteria)
