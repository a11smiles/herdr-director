"""A refused writer's reason is reported, never the command line or the usage that surrounds it.

Live shape: the registered issue writer prints its usage (a long line that names every option) beside the refusal, and a
failed step prints the command it ran. The process kept the first 300 characters of that text, so the line in the log
named the arguments or the tail of the usage and not why the filing was refused ("... needs readback (exit 2): on> --milestone <title> ...")."""
import unittest
from unittest.mock import Mock, patch

import runtime_loaded  # noqa: F401
from kit.runtime import debt_filing
from kit.runtime.dispatch import Refused

USAGE = ("usage: new-issue.sh <title> <body-file> <Todo|Planned|Asked> --kind <Feature|Requirement|Task|Bug|Question>"
         " --milestone <title> --label <name> [--label <name>]... [--parent <n>] [--blocked-by <n>]..."
         " [--tasks <n>] (the iteration is computed, never supplied; a parent and each blocker is a plain issue number"
         " of the registered repository; --tasks is the number of Tasks the new issue will hold, default 1)")
REASON = "new-issue: body must have exactly one Lane line on its own"
COMMAND = "gh issue create --title " + "T" * 200 + " --body-file /tmp/x/body.md --milestone Later"


class WriterReasonTests(unittest.TestCase):
    def refusal(self, stderr, code=2):
        run = lambda args, **options: Mock(returncode=code, stdout="", stderr=stderr)
        with patch.object(debt_filing, "registered_program", return_value="/bin/new-issue"), \
                patch.object(debt_filing.subprocess, "run", run):
            with self.assertRaises(Refused) as caught:
                debt_filing.file_native(dict(root="/tmp"), "id1", dict(milestone="Later", labels=["debt"], tasks=[1]),
                                        "Task", 2, dict(title="T", body="B"))
        return str(caught.exception)

    def test_the_reason_is_reported_when_the_usage_comes_first_or_a_command_line_precedes_it(self):
        for stderr in (USAGE + "\n" + REASON + "\n", COMMAND + "\n" + REASON + "\n", REASON + "\n" + USAGE + "\n"):
            said = self.refusal(stderr)
            self.assertIn("Lane line on its own", said)
            self.assertNotIn("--milestone", said)
            self.assertNotIn("TTTT", said)

    def test_a_reason_longer_than_the_limit_keeps_its_start_and_not_the_command(self):
        said = self.refusal(COMMAND + "\nnew-issue: " + "because " * 60 + "\n")
        self.assertIn("because because", said)
        self.assertNotIn("gh issue create", said)


if __name__ == "__main__":
    unittest.main()
