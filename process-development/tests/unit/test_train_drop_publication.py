import unittest
from unittest.mock import patch

from kit.runtime.assembly_publish import append_build_drops, check_drop_heads
from kit.runtime.dispatch import Refused


class TrainDropPublicationTests(unittest.TestCase):
    def test_resuming_an_hourly_train_records_the_failed_member_once_per_head_and_run(self):
        previous = dict(pr=19, head="a"*40, run="previous", reason="conflict")
        failed = dict(pr=19, head="b"*40)
        saved = {"buildDrops": {"19": failed}}
        record = {"dropped": [previous]}
        first = append_build_drops(record, saved, "current", "08:00")
        replay = append_build_drops(first, saved, "current", "08:02")
        self.assertEqual(replay, first)
        self.assertEqual(record["dropped"], [previous])
        self.assertEqual(first["dropped"][1], dict(**failed, reason="build", files=[], against_pr=None,
                                                    run="current", at="08:00"))

    def test_train_refuses_to_reject_a_new_pr_head_using_an_old_failure(self):
        record = {"dropped": [dict(pr=19, head="a"*40, run="current", reason="build")]}
        with patch("kit.runtime.assembly_publish.git", return_value="b"*40+"\trefs/pull/19/head") as read:
            with self.assertRaisesRegex(Refused, "changed before publication"):
                check_drop_heads({"root": "/project"}, record, "current")
            read.assert_called_once_with("/project", "ls-remote", "--refs", "origin", "refs/pull/19/head")

    def test_rejection_checks_only_heads_dropped_in_the_current_run(self):
        record = {"dropped": [dict(pr=12, head="b"*40, run="previous", reason="conflict"),
                              dict(pr=19, head="a"*40, run="current", reason="conflict")]}
        with patch("kit.runtime.assembly_publish.git", return_value="a"*40+"\trefs/pull/19/head") as read:
            check_drop_heads({"root": "/project"}, record, "current")
            read.assert_called_once_with("/project", "ls-remote", "--refs", "origin", "refs/pull/19/head")
