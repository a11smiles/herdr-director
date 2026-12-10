import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime.dispatch import Refused
from kit.runtime.issue_ownership import check_ownership

SLUG = "org/repo"
API = "https://api.github.com/repos/" + SLUG
CRITERION = "Given a stored reason, when queried, then return that reason."
PROPOSAL = dict(title="Return the stored reason",
                body="### Outcome\nRead the reason.\n\n### Acceptance criteria\n- [ ] 1. " + CRITERION)


class FakeGitHub:
    """Answers the exact gh api calls the ownership search makes and records them."""

    def __init__(self):
        self.calls = []
        self.pages = {}
        self.issue = {}
        self.parent = {}

    def row(self, number, kind="Task"):
        return dict(PROPOSAL, number=number, type=dict(name=kind), state="open", url=f"{API}/issues/{number}", repository_url=API)

    def run(self, argv, **_):
        args = argv[1:]
        self.calls.append(args)
        if "search/issues" in args:
            page = next(int(a.split("=")[1]) for a in args if a.startswith("page="))
            return SimpleNamespace(returncode=0, stdout=json.dumps(self.pages[page]))
        path = args[-1]
        if path.endswith("/parent"):
            answer = self.parent.get(path)
        else:
            answer = self.issue.get(path)
        if answer is None:
            return SimpleNamespace(returncode=1, stdout="")
        return SimpleNamespace(returncode=0, stdout=json.dumps(answer))

    def check(self, proposal=PROPOSAL, parent=3):
        with patch("kit.runtime.tracker.subprocess.run", self.run):
            return check_ownership(dict(slug=SLUG), "Task", parent, proposal)


class OwnershipSearchTests(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()

    def test_a_multi_page_search_reads_every_page_and_ignores_matches_of_another_issue_type(self):
        filler = [dict(self.gh.row(n), title="unrelated", body="nothing") for n in range(1, 101)]
        self.gh.pages = {1: dict(total_count=101, incomplete_results=False, items=filler),
                         2: dict(total_count=101, incomplete_results=False, items=[self.gh.row(101)])}
        self.gh.issue[f"repos/{SLUG}/issues/101"] = self.gh.row(101, kind="Requirement")
        self.assertIsNone(self.gh.check(dict(PROPOSAL, body=PROPOSAL["body"] + "\n- [ ] 2. !!!")))
        pages = [next(a for a in call if a.startswith("page=")) for call in self.gh.calls if "search/issues" in call]
        self.assertEqual(set(pages), {"page=1", "page=2"})
        self.assertEqual(len([c for c in self.gh.calls if c[-1].endswith("/issues/101")]), 1)
        self.assertFalse(any(c[-1].endswith("/parent") for c in self.gh.calls))

    def test_an_unverifiable_matching_issue_blocks_filing_instead_of_being_ignored(self):
        self.gh.pages = {1: dict(total_count=1, incomplete_results=False, items=[self.gh.row(17)])}
        path = f"repos/{SLUG}/issues/17"
        with self.assertRaisesRegex(Refused, "needs a written criterion"):
            self.gh.check(dict(title="t", body="no criteria here"))
        self.gh.issue[path] = dict(self.gh.row(17), url="https://api.github.com/repos/other/repo/issues/17")
        with self.assertRaisesRegex(Refused, "belongs to another repository"):
            self.gh.check()
        self.gh.issue[path] = self.gh.row(17)
        with self.assertRaisesRegex(Refused, "Task #17 needs a verified native parent"):
            self.gh.check()
        self.gh.parent[path + "/parent"] = dict(number=0, url=API + "/issues/0")
        with self.assertRaisesRegex(Refused, "cannot verify the matching issue's native parent"):
            self.gh.check()
        self.gh.parent[path + "/parent"] = dict(number=7, url=API + "/issues/7")
        with self.assertRaisesRegex(Refused, "#17 under #7"):
            self.gh.check()
        self.assertIsNone(self.gh.check(parent=7))


if __name__ == "__main__":
    unittest.main()
