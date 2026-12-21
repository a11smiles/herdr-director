import contextlib
import io
import unittest
from unittest.mock import Mock, patch

from kit.runtime import job_cli, metadata_assessment, train_cleanup

from test_train_landed import BINDING, host, pull

BRANCH = "train/2026-12-22-0130"
SLOT = "o/r/train-build/2026-12-21T23:17:00+00:00"
PENDING = "not ready this build: metadata pending"


def row(number, head="h%d", created="2026-12-21T10:00:00Z"):
    return dict(pr=number, head=head % number if "%" in head else head, created=created, issues=[number * 10])


def state(*numbers, branch=BRANCH):
    return dict(jobs={"o/r/train-build/2026-12-21T22:17:00+00:00": dict(
        job="train-build", state="complete", publication=dict(branch=branch, pr=930), candidates=[row(n) for n in numbers])})


def left_out(number, detail=PENDING, reason="metadata-out-of-compliance", head=None):
    return dict(issue=number * 10, pr=number, head=head or "h%d" % number, reason=reason, detail=detail)


def inventory(candidates=(), excluded=()):
    return dict(candidates=list(candidates), excluded=list(excluded), items=[], scanned=0)


class KeptMembersTests(unittest.TestCase):
    def setUp(self):
        train_cleanup.LOST_SAID.clear()
        self.addCleanup(train_cleanup.LOST_SAID.clear)

    def keep(self, observed, journal, *nodes):
        said = []
        found = train_cleanup.kept_members(journal, BINDING, SLOT, observed, read=host(*nodes), branch=BRANCH, log=said.append)
        return found, said

    def test_a_member_left_out_only_for_want_of_time_stays_on_its_train_and_is_named(self):
        draft = pull(930, BRANCH, 621, 706)
        found, said = self.keep(inventory(excluded=[left_out(706), left_out(621, "not ready this build: notes pending")]),
                                state(621, 706), draft)
        self.assertEqual([r["pr"] for r in found["candidates"]], [621, 706])
        self.assertEqual(found["excluded"], [])
        self.assertEqual(len(said), 2)
        self.assertTrue(all(line.startswith("Train fault: PR #") and "train #930" in line for line in said))

    def test_a_new_candidate_a_moved_head_and_a_real_failure_stay_out(self):
        draft = pull(930, BRANCH, 621)
        excluded = [left_out(929), left_out(621, head="moved"),
                    left_out(706, "assessments.risk.level R2 needs a completed security review", "security-review-owed")]
        found, said = self.keep(inventory(excluded=excluded), state(621, 706, 929), draft)
        self.assertEqual(found["candidates"], [])
        self.assertEqual(found["excluded"], excluded)
        self.assertEqual(said, [])

    def test_nothing_is_kept_without_an_open_draft_of_the_slot_or_a_published_build_of_it(self):
        observed = inventory(excluded=[left_out(621)])
        self.assertEqual(self.keep(observed, state(621))[0], observed)
        self.assertEqual(self.keep(observed, state(621, branch="train/other"), pull(930, BRANCH, 621))[0], observed)
        self.assertEqual(self.keep(observed, state(621), pull(930, BRANCH, 621, draft=False))[0], observed)
        self.assertEqual(train_cleanup.kept_members(state(621), BINDING, SLOT, observed, read=Mock(side_effect=OSError),
                                                    branch=BRANCH), observed)


class LossTests(unittest.TestCase):
    def setUp(self):
        train_cleanup.LOST_SAID.clear()
        self.addCleanup(train_cleanup.LOST_SAID.clear)

    def test_a_build_with_fewer_members_says_who_left_and_why_once(self):
        said = []
        read = host(pull(930, BRANCH, 621, 706, 916))
        observed = inventory([row(621)], [left_out(706, "gone", "head-moved")])
        line = train_cleanup.report_losses(BINDING, SLOT, observed, read=read, branch=BRANCH, log=said.append)
        self.assertIn("1 of 3 members", line)
        self.assertIn("PR #706 (gone)", line)
        self.assertIn("PR #916 (it left the Ready inventory)", line)
        train_cleanup.report_losses(BINDING, SLOT, observed, read=read, branch=BRANCH, log=said.append)
        self.assertEqual(len(said), 1)
        self.assertIsNone(train_cleanup.report_losses(BINDING, SLOT, inventory([row(621), row(706), row(916)]),
                                                      read=read, branch=BRANCH, log=said.append))


class BuildTests(unittest.TestCase):
    def test_a_build_whose_members_are_all_pending_keeps_them_and_a_truly_failing_member_is_still_dropped(self):
        train_cleanup.LOST_SAID.clear()
        self.addCleanup(train_cleanup.LOST_SAID.clear)
        queue = Mock(return_value=inventory(excluded=[left_out(621), left_out(706), left_out(916, "R2 needs review", "security-review-owed")]))
        draft = pull(930, BRANCH, 621, 706, 916)
        with patch("kit.runtime.train_cleanup.open_trains", return_value=[dict(draft, instant=None)]), \
                patch("kit.runtime.train_cleanup.build_branch", return_value=BRANCH), contextlib.redirect_stderr(io.StringIO()) as said:
            found = job_cli.train_queue(state(621, 706, 916), BINDING, queue, lambda *_: {}, None, SLOT)
        self.assertEqual([r["pr"] for r in found["candidates"]], [621, 706])
        self.assertEqual([r["pr"] for r in found["excluded"]], [916])
        self.assertIn("Train fault: train #930 ends this build with 2 of 3 members: PR #916 (R2 needs review)", said.getvalue())

    def test_an_empty_build_keeps_the_train_open_for_a_pending_member_and_not_for_a_real_failure(self):
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            self.assertTrue(job_cli.keep_train_open(dict(excluded=[left_out(706)])))
            self.assertIn("Train fault: the build ended with no member and its train stays open: PR #706 " + PENDING, said.getvalue())
            self.assertFalse(job_cli.keep_train_open(dict(excluded=[left_out(706, "x", "head-moved")])))
            self.assertFalse(job_cli.keep_train_open(dict(excluded=[])))


class WhereTests(unittest.TestCase):
    def test_the_fault_line_says_where_a_comment_owed_for_a_member_is_on_its_trains_pull_request(self):
        from kit.runtime import train_fault, train_threads
        rows = train_threads.assign(
            BINDING, 930, [dict(pr=707)], files=lambda b, pr, read=None: {"a.sh"},
            read=Mock(return_value=dict(data=dict(repository=dict(pullRequest=dict(reviewThreads=dict(
                pageInfo=dict(hasNextPage=False), nodes=[dict(
                    id="PRRT_1", isResolved=False, path="a.sh", line=3, originalLine=3,
                    first=dict(nodes=[dict(fullDatabaseId=1, url="https://x/930#r1", body="b", author=dict(login="copilot"))]),
                    last=dict(nodes=[dict(body="b", author=dict(login="copilot"))]))])))))))[707]
        self.assertEqual(rows[0]["url"], "https://x/930#r1")
        line = train_fault.where(707, rows)
        self.assertEqual(line, "PR #930 thread PRRT_1 by copilot on a.sh https://x/930#r1")


class SweepOrderTests(unittest.TestCase):
    def test_the_trains_and_their_members_are_read_before_the_rest_and_all_in_one_cycle(self):
        rows = [dict(number=n, headRefOid="h%d" % n, headRefName="issue-%d" % n, baseRefName="main",
                     closingIssuesReferences=[dict(number=n)]) for n in (1, 2, 3, 4)]
        rows.append(dict(number=9, headRefOid="h9", headRefName="train/2026", baseRefName="main", isDraft=True,
                         closingIssuesReferences=[], body=pull(9, "t", 3, 4)["body"]))
        binding = dict(slug="o/n", branch="main", project=dict(train=dict(branchPrefix="train/")))
        found = metadata_assessment.open_pulls(binding, dict(tasks={}), read=Mock(return_value=rows))
        self.assertEqual([r[0] for r in found], [9, 3, 4, 1, 2])
        sweep = metadata_assessment.MetadataSweep(dict(), None, lambda: True, clock=lambda: 0, every=1800, batch=1)
        self.assertEqual([r[0] for r in sweep.due(found, found.leading)], [9, 3, 4, 1])


if __name__ == "__main__":
    unittest.main()
