"""`start` on a backlog whose records have gaps: the shipped programs still open three issue teams.

Each case damages the rehearsal board in one way a real project shows, types `start`, and waits for the architects.
"""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import kit
from rehearsal_fixture import Rehearsal

SOURCE = Path(list(kit.__path__)[0])
START = SOURCE.parent / "director/bin/director-start"
LATER = dict(issue=99, since="2027-01-01T00:00:00+00:00")


def tasks(board):
    return [row for row in board["issues"] if row["type"] == "Task"]


def todo(board):
    for row in tasks(board):
        row["status"] = "Todo"


def no_lane(board):
    for row in tasks(board):
        row["body"] = row["body"].replace("\nLane: Standard\n", "")


def unreadable(board):
    """One Task with no acceptance criteria and one with no Requirement, on a Todo board."""
    todo(board)
    next(row for row in tasks(board) if row["number"] == 21)["body"] = "No criteria were written."
    next(row for row in tasks(board) if row["number"] == 11)["parent"] = None


class DirtyStart(unittest.TestCase):
    def start(self, **options):
        temp = tempfile.TemporaryDirectory(dir="/tmp", ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        rh = Rehearsal(temp.name, SOURCE).install(managed=True, **options)
        rh.serve()
        self.addCleanup(rh.stop)
        reply = rh.run([START, "--claude-prompt"], {}, cwd=rh.project, input=json.dumps(dict(prompt="start", cwd=str(rh.project))))
        self.assertEqual(reply.returncode, 0, reply.stderr)
        state = rh.wait(lambda s: sum(a["stage"] == "issue-team" and a["status"] == "launched" for a in s["actions"].values()) == 3 and s,
                        "three launched architects", 400)
        return rh, sorted(a["issue"] for a in state["actions"].values() if a["stage"] == "issue-team")

    def board(self, rh):
        return {row["number"]: row for row in json.loads(rh.gh_file.read_text())["issues"]}

    def test_tasks_without_a_lane_start_with_the_default_and_a_note(self):
        rh, teams = self.start(dirty=no_lane)
        for number in teams:
            row = self.board(rh)[number]
            self.assertIn("Lane: Standard", row["body"])
            self.assertIn("Program manager", row["comments"][0])

    def test_tasks_that_cannot_be_read_are_passed_over_and_the_rest_start(self):
        _, teams = self.start(dirty=unreadable, cutoff=LATER)
        self.assertEqual(set(teams) & {11, 21}, set())
        self.assertEqual(len(teams), 3)


if __name__ == "__main__":
    unittest.main()
