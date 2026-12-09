import json
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch

from kit.runtime import settings


class RequirementScopeWriterTests(unittest.TestCase):
    def setUp(self):
        scripts = Path(settings.__file__).resolve().parents[1] / "scripts"
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.writer = runpy.run_path(str(scripts / "edit_issue.py"))
        self.before = {"title": "Two outcomes", "body": "First and second."}
        self.after = {"title": "First outcome", "body": "First."}
        self.change = json.dumps(dict(before=self.before, after=self.after))
        self.issue = dict(self.before, number=5, type={"name": "Requirement"})
        self.edits = []

    def tracker(self, *args, **kwargs):
        if args[0] == "api":
            return self.issue.copy()
        self.assertEqual(args[:3], ("issue", "edit", "5"))
        values = {"title": args[args.index("--title")+1],
                  "body": Path(args[args.index("--body-file")+1]).read_text()}
        self.edits.append(values)
        self.issue.update(values)

    def test_repeating_a_verified_scope_change_writes_the_requested_title_and_body_once(self):
        with patch.object(self.writer["set_status"], "gh", self.tracker), patch("builtins.print"):
            for _ in range(2):
                self.assertEqual(self.writer["set_scope"](5, self.change), 0)
        self.assertEqual(self.edits, [self.after])

    def test_an_intervening_owner_edit_survives_the_scope_change_request(self):
        self.issue["body"] = "Owner decision"
        with patch.object(self.writer["set_status"], "gh", self.tracker):
            with self.assertRaisesRegex(self.writer["new_issue"].Refusal, "changed before editing"):
                self.writer["set_scope"](5, self.change)
        self.assertEqual(self.edits, [])
        self.assertEqual(self.issue["body"], "Owner decision")

    def test_scope_is_only_confirmed_when_tracker_readback_contains_the_change(self):
        with patch.object(self.writer["set_status"], "gh", return_value=self.issue), patch("builtins.print") as output:
            with self.assertRaisesRegex(self.writer["set_status"].Failure, "readback"):
                self.writer["set_scope"](5, self.change)
        output.assert_not_called()
