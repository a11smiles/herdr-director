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
