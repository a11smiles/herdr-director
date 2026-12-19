import contextlib
import io
import json
import unittest
from unittest.mock import Mock, patch

from kit.runtime import job_cli, metadata_assessment, train_cleanup
from kit.runtime.assembly_service import AssemblyService
from kit.runtime.dispatch import Refused


CONFIG = dict(branchPrefix="train/", timeZone="America/New_York", promotions=["01:30", "13:30"])
BINDING = dict(slug="o/r", branch="main", project=dict(train=dict(CONFIG, readyStatus="Ready")))
SLOT = "o/r/train-promotion/"
EARLIER, LATEST = SLOT + "2026-12-17T18:30:00+00:00", SLOT + "2026-12-18T06:30:00+00:00"


def record(*numbers):
    body = json.dumps(dict(train="t", included=[dict(pr=number, head="h") for number in numbers]), indent=2)
    return "## Included PRs\n\n<!-- train-record v1\n%s\n-->\n" % body


def pull(number, branch, *members, draft=True, head="t1", base="t0"):
    tree = lambda oid: dict(target=dict(tree=dict(oid=oid)))
    return dict(number=number, isDraft=draft, headRefName=branch, headRepository=dict(nameWithOwner="o/r"),
                body=record(*members) if members else "no record", headRef=tree(head), baseRef=tree(base))


def host(*nodes, **states):
    """Answer the open-train listing with `nodes` and a member read with each pull request's state."""
    def read(args):
        if "pullRequests(" in args[3]:
            return dict(data=dict(repository=dict(pullRequests=dict(nodes=list(nodes), pageInfo=dict(hasNextPage=False)))))
        asked = [name for name in states if name + ":pullRequest" in args[3]]
        return dict(data=dict(repository={name: dict(state=states[name]) for name in asked}))
    return Mock(side_effect=read)


def ended(**latest):
    return dict(jobs={EARLIER: dict(job="train-promotion", state="complete"),
                      LATEST: dict(dict(job="train-promotion", state="complete", result="empty-train"), **latest)})


class LandedTrainTests(unittest.TestCase):
    def test_a_description_names_the_pull_requests_its_record_includes(self):
        self.assertEqual(train_cleanup.members(record(435, 514)), [435, 514])
        for body in (None, "", "no record", "<!-- train-record v1\n{not json\n-->", "<!-- train-record v1\n{}\n-->"):
            self.assertEqual(train_cleanup.members(body), [])

    def test_the_ended_slots_draft_is_landed_once_every_member_merged_or_closed(self):
        orphan, next_draft = pull(513, "train/2026-12-18-0130", 435, 514), pull(606, "train/2026-12-18-1330", 587)
        read = host(orphan, next_draft, p435="MERGED", p514="CLOSED", p587="OPEN")
        self.assertEqual(train_cleanup.landed_trains(BINDING, ended(), read=read),
                         [(513, "2026-12-18 06:30 UTC", train_cleanup.CARRIED)])
        self.assertEqual(read.call_count, 2)
        still_open = host(orphan, p435="MERGED", p514="OPEN")
        self.assertEqual(train_cleanup.landed_trains(BINDING, ended(), read=still_open), [])
        for state in (ended(state="reserved"), dict(jobs={})):
            self.assertEqual(train_cleanup.landed_trains(BINDING, state, read=Mock(side_effect=AssertionError)), [])
        ready = pull(513, "train/2026-12-18-0130", 435, draft=False)
        self.assertEqual(train_cleanup.landed_trains(BINDING, ended(), read=host(ready, p435="MERGED")), [])

    def test_a_train_holding_the_default_branchs_own_files_has_nothing_left_to_deliver(self):
        same = pull(513, "train/2026-12-18-0130", head="t0")
        self.assertEqual(train_cleanup.landed(BINDING, same, read=Mock(side_effect=AssertionError)), train_cleanup.SAME_TREE)
        self.assertIsNone(train_cleanup.landed(BINDING, pull(513, "train/2026-12-18-0130"), read=Mock(side_effect=AssertionError)))
        with self.assertRaisesRegex(Refused, "incomplete list of train members"):
            train_cleanup.landed(BINDING, pull(513, "train/2026-12-18-0130", 435), read=host())

    def test_a_landed_draft_is_closed_with_its_reason_and_the_next_slots_draft_is_left(self):
        read = host(pull(513, "train/2026-12-18-0130", 435), pull(606, "train/2026-12-18-1330", 587),
                    pull(502, "train/2026-12-17-0130", 9), p435="MERGED", p587="OPEN")
        run = Mock(return_value=Mock(returncode=0, stderr=""))
        self.assertEqual(train_cleanup.close_superseded_trains(BINDING, ended(), read=read, run=run), [502, 513])
        note = run.call_args.args[0]
        self.assertEqual(note[:6], ["gh", "pr", "close", "513", "--repo", "o/r"])
        self.assertNotIn("--delete-branch", note)
        self.assertIn("Promotion slot 2026-12-18 06:30 UTC has ended and every pull request it carried has since "
                      "merged or closed", note[-1])


class RidingTests(unittest.TestCase):
    def test_a_pull_request_rides_a_train_out_of_draft_or_one_its_slot_may_still_merge(self):
        under_test = pull(503, "train/2026-12-17-1330", 435, 436, draft=False)
        latest = pull(513, "train/2026-12-18-0130", 514)
        future = pull(606, "train/2026-12-18-1330", 587)
        nodes = (under_test, latest, future)
        self.assertEqual(train_cleanup.riding(BINDING, ended(), read=host(*nodes)), {435: 503, 436: 503})
        for live in (dict(state="reserved"), dict(result="rejected-train", rejectionRetries=2)):
            self.assertEqual(train_cleanup.riding(BINDING, ended(**live), read=host(*nodes)), {435: 503, 436: 503, 514: 513})
        spent = ended(result="rejected-train", rejectionRetries=3)
        self.assertEqual(train_cleanup.riding(BINDING, spent, read=host(latest, future)), {})
        self.assertEqual(train_cleanup.riding(BINDING, dict(jobs={}), read=host(future)), {})

    def test_the_hourly_build_leaves_out_what_already_rides_another_train(self):
        rows = [dict(pr=435, head="a", issues=[415]), dict(pr=587, head="b", issues=[159])]
        queue = Mock(return_value=dict(items=[], candidates=rows, excluded=[]))
        riders = Mock(return_value={435: 503})
        found = job_cli.train_queue(dict(tasks={}), BINDING, queue, riders)
        self.assertEqual(found["candidates"], [rows[1]])
        self.assertEqual(found["excluded"], [dict(issue=415, pr=435, head="a", reason="rides-train-503")])
        self.assertEqual(job_cli.train_queue(dict(tasks={}), BINDING, queue)["candidates"], rows)
        empty = Mock(return_value=dict(items=[], candidates=[], excluded=[]))
        self.assertEqual(job_cli.train_queue(dict(tasks={}), BINDING, empty, Mock(side_effect=AssertionError))["candidates"], [])

    def test_an_unreadable_train_list_says_so_and_holds_nothing_back(self):
        with patch.object(train_cleanup, "riding", side_effect=Refused("GitHub returned an incomplete list of open trains")), \
                patch("sys.stderr") as err:
            self.assertEqual(job_cli.riding_trains(BINDING, dict(jobs={})), {})
        self.assertIn("Open train read pending", "".join(str(call.args[0]) for call in err.write.call_args_list))


class QuietTests(unittest.TestCase):
    def test_the_metadata_sweep_leaves_a_draft_train_none_of_whose_members_is_open(self):
        train = dict(number=513, isDraft=True, body=record(435, 514))
        self.assertTrue(metadata_assessment.spent_train(train, [train, dict(number=587)]))
        self.assertFalse(metadata_assessment.spent_train(train, [train, dict(number=514)]))
        self.assertFalse(metadata_assessment.spent_train(dict(train, isDraft=False), [train]))
        self.assertFalse(metadata_assessment.spent_train(dict(number=1, isDraft=True, body="no record"), []))
        self.assertFalse(metadata_assessment.spent_train(dict(number=1), []))

    def test_a_build_failure_that_repeats_is_said_once_until_it_changes(self):
        service = AssemblyService(dict(), None, lambda: True)
        self.addCleanup(service.close)
        said = []
        def failing(words):
            future = Mock()
            future.done.return_value = True
            future.result.side_effect = Refused(words)
            return future
        with patch("kit.runtime.assembly_service.print", lambda *words, **_: said.append(words[2]), create=True):
            for words in ("no image", "no image", "no branch"):
                service.future, service.next_at = failing(words), 0
                service.poll()
        self.assertEqual(said, ["no image", "no branch"])


if __name__ == "__main__":
    unittest.main()


class HeldByOtherTrainsTests(unittest.TestCase):
    def test_a_rebuild_leaves_to_a_later_or_promoted_train_what_that_train_carries(self):
        pending = pull(671, "train/2026-12-18-0130", 1, 2)
        later = pull(737, "train/2026-12-18-1330", 2, 3)
        promoted = pull(700, "train/2026-12-17-1330", 4, draft=False)
        stale = pull(600, "train/2026-12-17-0130", 5)
        read = host(pending, later, promoted, stale)
        self.assertEqual(train_cleanup.held_by_other_trains(BINDING, 671, "train/2026-12-18-0130", read=read), {2: 737, 3: 737, 4: 700})
        # the later draft yields to nothing that is still only an earlier draft
        self.assertEqual(train_cleanup.held_by_other_trains(BINDING, 737, "train/2026-12-18-1330", read=read), {4: 700})
        # a train this one cannot be placed against holds back only the trains already taken out of draft
        self.assertEqual(train_cleanup.held_by_other_trains(BINDING, 671, "feature/x", read=read), {4: 700})


class EmptiedDraftTests(unittest.TestCase):
    def test_an_hourly_build_with_nothing_left_closes_the_draft_it_owns_whose_members_merged_or_were_held_off(self):
        draft = pull(737, "train/2026-12-20-0130", 725, 621)
        other = pull(900, "train/2026-12-20-1330", 5)
        read = host(draft, other)
        run = Mock(return_value=Mock(returncode=0, stderr=""))
        slot = "o/r/train-build/2026-12-19T22:17:00+00:00"
        self.assertEqual(train_cleanup.close_emptied_draft(BINDING, slot, read=read, run=run, branch="train/2026-12-20-0130"), 737)
        self.assertEqual(run.call_args.args[0][:3], ["gh", "pr", "close"])
        self.assertEqual(run.call_args.args[0][3], "737")
        run.reset_mock()
        promoted = pull(737, "train/2026-12-20-0130", 725, draft=False)
        self.assertIsNone(train_cleanup.close_emptied_draft(BINDING, slot, read=host(promoted, other), run=run, branch="train/2026-12-20-0130"))
        self.assertIsNone(train_cleanup.close_emptied_draft(BINDING, slot, read=host(other), run=run, branch="train/2026-12-20-0130"))
        run.assert_not_called()

    def test_the_job_that_records_an_empty_train_closes_the_draft_and_a_failure_is_said_and_kept(self):
        record = dict(state="complete", result="empty-train")
        said = io.StringIO()
        with patch("kit.runtime.train_cleanup.close_emptied_draft", return_value=737) as close, contextlib.redirect_stderr(said):
            self.assertEqual(job_cli.close_emptied_draft_train(BINDING, "o/r/train-build/x"), 737)
        close.assert_called_once()
        self.assertIn("Train PR #737 closed", said.getvalue())
        said = io.StringIO()
        with patch("kit.runtime.train_cleanup.close_emptied_draft", side_effect=Refused("no")), contextlib.redirect_stderr(said):
            self.assertIsNone(job_cli.close_emptied_draft_train(BINDING, "o/r/train-build/x"))
        self.assertIn("Empty train close pending Refused", said.getvalue())
