"""The PR opener waits for GitHub to list a new pull request's closing references before it judges them."""
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

from test_set_status_project import SCRIPTS, project


def opener():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / ".process").mkdir()
        (root / ".process/project.json").write_text(json.dumps(project()))
        with patch.dict(os.environ, PROCESS_PROJECT_ROOT=str(root)):
            return runpy.run_path(str(SCRIPTS / "open_pr.py"))


def reference(number):
    return dict(number=number, repository=dict(name="project", owner=dict(login="example")))


class ReadbackTests(unittest.TestCase):
    def setUp(self):
        self.script = opener()
        self.naps = []

    def settle(self, replies, closed=(160,), refusal=None):
        replies = iter(replies)
        read = lambda url: dict(number=586, closingIssuesReferences=next(replies))
        return self.script["settled_pr"]("u", list(closed), read=read, refusal=refusal or (lambda closed, pr: "differs"),
                                         sleep=self.naps.append)

    def test_a_new_pull_request_is_read_again_until_its_closing_reference_is_listed(self):
        pr = self.settle([[], [], [reference(160)]])
        self.assertEqual((pr["closingIssuesReferences"], self.naps), ([reference(160)], [2, 4]))

    def test_the_wait_is_bounded_and_skipped_when_nothing_is_owed(self):
        waits = list(self.script["READBACK_WAITS"])
        self.assertEqual(self.settle([[]] * (len(waits) + 1))["closingIssuesReferences"], [])
        self.assertEqual((self.naps, sum(waits) <= 30), (waits, True))
        for name, options in (("the body closes nothing", dict(closed=())),
                              ("a pull request queued on another needs no reference", dict(refusal=lambda closed, pr: None)),
                              ("a wrong reference is judged at once", dict(replies=[[reference(9)]]))):
            with self.subTest(name):
                del self.naps[:]
                self.settle(options.pop("replies", [[]]), **options)
                self.assertEqual(self.naps, [])


if __name__ == "__main__":
    unittest.main()
