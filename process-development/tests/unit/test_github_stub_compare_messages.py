"""The stub's compare answer lists each commit with the message it was made with (`commits[].commit.message`,
https://docs.github.com/en/rest/commits/commits#compare-two-commits), which is where a developer's numbered answers are read."""
import json
import subprocess
import tempfile
import unittest

from kit.runtime import security_threads
from kit.runtime.config import project_binding
from tests import github_stub
from tests.e2e_project import E2E, FILE


class CompareMessages(E2E):
    def test_each_commit_of_a_compare_carries_its_message_and_the_numbered_answers_are_read_from_them(self):
        self.gh.branch("m1")
        base = self.gh.commit("m1", "member", files=[FILE])
        head = self.gh.commit("m1", "fix\n\nThread 1: corrected - removed the note\nThread 2: not an issue - generated", files=[FILE])
        done = subprocess.run(["gh", "api", f"repos/o/r/compare/{base}...{head}"], capture_output=True, text=True, env=self.gh.env())
        commit, = json.loads(done.stdout)["commits"]
        self.assertEqual(commit["commit"]["message"], "fix\n\nThread 1: corrected - removed the note\nThread 2: not an issue - generated")
        self.assertEqual(security_threads.developer_answers(project_binding(self.root), base, head),
                         {1: "corrected - removed the note", 2: "not an issue - generated"})


if __name__ == "__main__":
    unittest.main()
