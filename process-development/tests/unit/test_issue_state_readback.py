import io
import runpy
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import call, patch

from kit.runtime import tracker


class IssueStateReadbackTests(unittest.TestCase):
    def setUp(self):
        script = Path(tracker.__file__).resolve().parents[1] / "scripts/edit_issue.py"
        with patch.object(sys, "path", sys.path.copy()):
            writer = runpy.run_path(str(script))
        self.set_state = writer["set_state"]
        self.set_milestone = writer["set_milestone"]
        self.refusal = writer["new_issue"].Refusal
        self.api = writer["set_status"]

    def test_close_and_reopen_confirm_the_selected_issue_in_its_project(self):
        with patch.object(self.api, "REPOSITORY", "fixture/project"):
            for verb, state in (("close", "closed"), ("reopen", "open")):
                with self.subTest(verb=verb), patch.object(self.api, "gh", side_effect=[None, {"state": state}]) as gh:
                    with redirect_stdout(io.StringIO()):
                        self.assertEqual(self.set_state(7, state), 0)
                    self.assertEqual(gh.call_args_list, [
                        call("issue", verb, "7", "--repo", "fixture/project", parse=False),
                        call("api", "repos/fixture/project/issues/7"),
                    ])

    def test_close_with_an_open_readback_never_reports_success(self):
        with patch.object(self.api, "REPOSITORY", "fixture/project"), \
                patch.object(self.api, "gh", side_effect=[None, {"state": "open"}]), \
                redirect_stdout(io.StringIO()) as output, self.assertRaises(self.api.Failure):
            self.set_state(7, "closed")
        self.assertEqual(output.getvalue(), "")

    def test_closed_milestone_is_rejected_before_the_issue_is_edited(self):
        with patch.object(self.api, "REPOSITORY", "fixture/project"), \
                patch.object(self.api, "api_listing", return_value=[{"title": "MVP1", "state": "closed"}]), \
                patch.object(self.api, "gh") as edit, self.assertRaises(self.refusal):
            self.set_milestone(7, "MVP1")
        edit.assert_not_called()

    def test_open_milestone_assignment_requires_the_matching_title_in_readback(self):
        with patch.object(self.api, "REPOSITORY", "fixture/project"), \
                patch.object(self.api, "api_listing", return_value=[{"title": "MVP2", "state": "open"}]), \
                patch.object(self.api, "gh", side_effect=[None, {"milestone": {"title": "MVP1"}}]) as gh, \
                self.assertRaises(self.api.Failure):
            self.set_milestone(7, "MVP2")
        self.assertEqual(gh.call_args_list, [call("issue", "edit", "7", "--repo", "fixture/project",
                                                "--milestone", "MVP2", parse=False),
                                           call("api", "repos/fixture/project/issues/7")])

    def test_removing_a_milestone_requires_an_empty_assignment_in_readback(self):
        with patch.object(self.api, "REPOSITORY", "fixture/project"), \
                patch.object(self.api, "gh", side_effect=[None, {"milestone": None}]) as gh, \
                redirect_stdout(io.StringIO()):
            self.assertEqual(self.set_milestone(7, "none"), 0)
        self.assertEqual(gh.call_args_list, [call("issue", "edit", "7", "--repo", "fixture/project",
                                                "--remove-milestone", parse=False),
                                           call("api", "repos/fixture/project/issues/7")])
