import unittest
from unittest.mock import Mock

from kit.runtime import train_cleanup
from kit.runtime.dispatch import Refused


CONFIG = dict(branchPrefix="train/", timeZone="America/New_York", promotions=["01:30", "13:30"])
BINDING = dict(slug="o/r", branch="main", project=dict(train=CONFIG))
SLOT = "o/r/train-promotion/"


def pull(number, branch, draft=True, owner="o/r"):
    return dict(number=number, isDraft=draft, headRefName=branch, headRepository=dict(nameWithOwner=owner))


def page(*nodes, more=False, cursor=None):
    return dict(data=dict(repository=dict(pullRequests=dict(nodes=list(nodes), pageInfo=dict(hasNextPage=more, endCursor=cursor)))))


class TrainCleanupTests(unittest.TestCase):
    STATE = dict(jobs={SLOT + "2026-12-17T06:30:00+00:00": dict(job="train-promotion", state="complete", result="rejected-train"),
                       SLOT + "2026-12-17T18:30:00+00:00": dict(job="train-promotion", state="complete"),
                       "o/r/train-build/2026-12-18T03:17:00+00:00": dict(job="train-build", state="complete")})

    def test_a_train_branch_names_its_promotion_slot(self):
        instant = train_cleanup.slot_instant(CONFIG, "train/2026-12-17-1330")
        self.assertEqual(instant.isoformat(), "2026-12-17T13:30:00-05:00")
        for branch in ("feature/2026-12-17-1330", "train/latest", "train/2026-13-40-0130"):
            self.assertIsNone(train_cleanup.slot_instant(CONFIG, branch))
        # A train renamed for a promotion run ahead of its schedule is named for that minute and is still recognised.
        self.assertEqual(train_cleanup.slot_instant(CONFIG, "train/2026-12-17-1400").isoformat(), "2026-12-17T14:00:00-05:00")

    def test_only_drafts_of_slots_a_later_slot_followed_are_superseded(self):
        read = Mock(side_effect=[page(pull(477, "train/2026-12-08-0130"), pull(502, "train/2026-12-17-0130"),
                                      pull(503, "train/2026-12-17-1330"), more=True, cursor="c1"),
                                 page(pull(513, "train/2026-12-18-0130"), pull(9, "train/2026-12-09-0130", draft=False),
                                      pull(8, "train/2026-12-09-1330", owner="fork/r"), pull(7, "fix/thing"))])
        self.assertEqual(train_cleanup.superseded_trains(BINDING, self.STATE, read=read),
                         [(477, "2026-12-08 06:30 UTC", "has no promotion result on record"),
                          (502, "2026-12-17 06:30 UTC", "was rejected")])
        self.assertIn("after=c1", read.call_args_list[1].args[0])
        running = dict(jobs=dict(self.STATE["jobs"], **{SLOT + "2026-12-17T06:30:00+00:00": dict(job="train-promotion", state="reserved")}))
        self.assertEqual(train_cleanup.superseded_trains(BINDING, running, read=Mock(return_value=page(pull(502, "train/2026-12-17-0130")))), [])
        self.assertEqual(train_cleanup.superseded_trains(BINDING, dict(jobs={}), read=Mock(side_effect=AssertionError)), [])
        with self.assertRaisesRegex(Refused, "incomplete list"):
            train_cleanup.superseded_trains(BINDING, self.STATE, read=Mock(return_value=dict(errors=[1])))

    def test_a_draft_named_for_an_unscheduled_minute_is_recognised_and_superseded_like_any_other(self):
        draft = dict(pull(9, "train/2026-12-16-2231"), instant=train_cleanup.slot_instant(CONFIG, "train/2026-12-16-2231"))
        found = train_cleanup.superseded_trains(BINDING, self.STATE, trains=[draft])
        self.assertEqual([number for number, _, _ in found], [9])
        self.assertEqual(train_cleanup.open_trains(BINDING, read=Mock(return_value=page(pull(9, "train/2026-12-16-2231"))))[0]["number"], 9)

    def test_an_empty_draft_is_closed_with_its_reason_and_a_refused_close_is_raised(self):
        run = Mock(return_value=Mock(returncode=0, stderr=""))
        self.assertEqual(train_cleanup.close_empty_train(BINDING, 671, run=run), 671)
        argv = run.call_args.args[0]
        self.assertEqual(argv[:4], ["gh", "pr", "close", "671"])
        self.assertIn("every pull request it carried left the Ready inventory", argv[-1])
        with self.assertRaisesRegex(train_cleanup.Refused, "empty train #671 could not be closed: denied"):
            train_cleanup.close_empty_train(BINDING, 671, run=Mock(return_value=Mock(returncode=1, stderr="denied")))

    def test_each_superseded_draft_is_closed_with_one_comment_and_nothing_is_deleted(self):
        read = Mock(return_value=page(pull(502, "train/2026-12-17-0130")))
        run = Mock(return_value=Mock(returncode=0, stderr=""))
        self.assertEqual(train_cleanup.close_superseded_trains(BINDING, self.STATE, read=read, run=run), [502])
        argv = run.call_args.args[0]
        self.assertEqual(argv[:6], ["gh", "pr", "close", "502", "--repo", "o/r"])
        self.assertNotIn("--delete-branch", argv)
        self.assertIn("Promotion slot 2026-12-17 06:30 UTC was rejected, and a later slot has followed it", argv[-1])
        with self.assertRaisesRegex(Refused, "#502 could not be closed: denied"):
            train_cleanup.close_superseded_trains(BINDING, self.STATE, read=read, run=Mock(return_value=Mock(returncode=1, stderr="denied")))


if __name__ == "__main__":
    unittest.main()
