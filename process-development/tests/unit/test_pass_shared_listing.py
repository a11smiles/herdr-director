"""Siblings measured in one selection pass read their parent's sub-issues once, not once for each.

Every candidate's readiness check lists the Questions filed under its parent. Candidates of one Requirement share a
parent, so a pass over N siblings read the same list N times (about 0.8 s each on the live host). Inside a pass the
runtime gives the check a folder to keep that list in for a short time; outside a pass nothing is shared."""
import json
import os
import time
import unittest
from unittest.mock import patch

from test_ready_check import ReadyCheckBase, API, lane


class SharedParentListingTests(ReadyCheckBase):
    def setUp(self):
        super().setUp()
        # Every call of the stub host is written to a log before it is answered.
        real = self.root / "bin" / "gh"
        real.rename(self.root / "bin" / "gh_real")
        self.log = self.root / "calls.log"
        real.write_text("#!/bin/sh\necho \"$2\" >> \"%s\"\nexec \"%s\" \"$@\"\n" % (self.log, self.root / "bin" / "gh_real"))
        real.chmod(0o755)

    def siblings(self, numbers, parent=9):
        self.rest(str(parent), {"number": parent, "type": {"name": "Requirement"}, "labels": []})
        self.rest("%d/sub_issues" % parent, [{"number": 90, "state": "closed", "type": {"name": "Question"}, "url": API + "90"}])
        for number in numbers:
            self.rest(str(number), {"number": number, "type": {"name": "Task"}, "parent_issue_url": API + str(parent), **lane(), "labels": []})
            self.rest("%d/sub_issues" % number, [])
            self.rest("%d/dependencies/blocked_by" % number, [])

    def reads(self, share, numbers):
        self.log.write_text("")
        if share:
            os.makedirs(share, exist_ok=True)   # the runtime makes the pass's folder before any check runs
        env = {"PROCESS_PASS_READS": share} if share else {}
        with patch.dict(os.environ, env):
            if not share:
                os.environ.pop("PROCESS_PASS_READS", None)
            codes = [self.run_main(str(number))[0] for number in numbers]
        return codes, [line.partition("?")[0] for line in self.log.read_text().split()]

    def test_four_siblings_in_one_pass_read_the_parent_list_once(self):
        self.siblings([21, 22, 23, 24])
        share = str(self.root / "pass")
        codes, calls = self.reads(share, [21, 22, 23, 24])
        self.assertEqual(codes, [0, 0, 0, 0])
        self.assertEqual(calls.count("repos/o/r/issues/9/sub_issues"), 1)
        # each Task's own list and blockers are always read for it
        self.assertEqual([calls.count("repos/o/r/issues/%d/sub_issues" % n) for n in (21, 22, 23, 24)], [1, 1, 1, 1])
        self.assertEqual([calls.count("repos/o/r/issues/%d/dependencies/blocked_by" % n) for n in (21, 22, 23, 24)], [1, 1, 1, 1])

    def test_outside_a_pass_every_check_reads_the_parent_list(self):
        self.siblings([21, 22])
        codes, calls = self.reads(None, [21, 22])
        self.assertEqual(calls.count("repos/o/r/issues/9/sub_issues"), 2)

    def test_a_list_older_than_its_lifetime_is_read_again_and_a_changed_list_is_seen(self):
        self.siblings([21, 22])
        share = self.root / "pass"
        self.reads(str(share), [21])
        for entry in share.iterdir():
            record = json.loads(entry.read_text())
            record["at"] = time.time() - 3600
            entry.write_text(json.dumps(record))
        question = {"number": 91, "state": "open", "type": {"name": "Question"}, "url": API + "91"}
        self.rest("9/sub_issues", [question])
        self.rest("91/comments", [])
        codes, calls = self.reads(str(share), [22])
        self.assertEqual((codes, calls.count("repos/o/r/issues/9/sub_issues")), ([1], 1))

    def test_a_damaged_kept_list_is_read_again_not_trusted(self):
        self.siblings([21, 22])
        share = self.root / "pass"
        self.reads(str(share), [21])
        for entry in share.iterdir():
            entry.write_text("{not json")
        codes, calls = self.reads(str(share), [22])
        self.assertEqual((codes, calls.count("repos/o/r/issues/9/sub_issues")), ([0], 1))

    def test_two_parents_keep_their_own_lists(self):
        self.siblings([21], parent=9)
        self.siblings([31], parent=8)
        codes, calls = self.reads(str(self.root / "pass"), [21, 31])
        self.assertEqual((codes, calls.count("repos/o/r/issues/9/sub_issues"), calls.count("repos/o/r/issues/8/sub_issues")), ([0, 0], 1, 1))


class RuntimeGivesTheCheckItsFolderTests(unittest.TestCase):
    def env_seen(self, inside):
        import subprocess
        from kit.runtime import pass_reads, tracker
        seen = []
        def fake(argv, **kwargs):
            seen.append(kwargs["env"].get("PROCESS_PASS_READS"))
            return subprocess.CompletedProcess(argv, 1, b"Not ready: condition 6 failed.\n", b"")
        def measure():
            with patch.object(subprocess, "run", fake):
                try:
                    tracker.task_readiness("/nowhere", 5, assign=lambda *a: False)
                except Exception:
                    pass
        if inside:
            pass_reads.during(measure)()
        else:
            measure()
        return seen[0], pass_reads.share_folder()

    def test_inside_a_pass_the_check_gets_a_folder_that_is_gone_when_the_pass_ends(self):
        seen, after = self.env_seen(True)
        self.assertTrue(seen)
        self.assertFalse(os.path.exists(seen))
        self.assertIsNone(after)

    def test_outside_a_pass_the_check_gets_none(self):
        self.assertEqual(self.env_seen(False), (None, None))


if __name__ == "__main__":
    unittest.main()
