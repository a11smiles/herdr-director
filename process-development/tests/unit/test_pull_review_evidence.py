import hashlib
import json
import subprocess
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import pull_review
from kit.runtime.pull_review import (Refused, ReviewChecksPending, ReviewTargetChanged, hosted_checks_failed,
                                     pull_facts, review_checkout, review_inputs, review_packet, review_patch,
                                     review_provenance, review_trunk, task_evidence)

HEAD = "a" * 40
BASE = "b" * 40


from launched import past_interpreter  # noqa: E402


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout.strip()


def task_reply(*, slug="Org/Repo", number=7, kind="Task", total=1, head=HEAD, pr=4, base=BASE, errors=None,
               body="### Acceptance criteria\n- [ ] 1. The signal is kept.\n", link_repo="org/repo"):
    nodes = [] if total == 0 else [dict(number=pr, headRefOid=head, baseRefOid=base, baseRef=dict(target=dict(oid=base)),
                                       repository=dict(nameWithOwner=link_repo))] * min(total, 2)
    reply = dict(data=dict(repository=dict(nameWithOwner=slug, issue=dict(
        id="I1", number=number, body=body, issueType=dict(name=kind),
        closedByPullRequestsReferences=dict(totalCount=total, nodes=nodes)))))
    return dict(reply, errors=errors) if errors else reply


class TaskEvidenceTests(unittest.TestCase):
    binding = dict(slug="org/repo")

    def read(self, **changes):
        return task_evidence(self.binding, 7, 4, HEAD, read=Mock(return_value=task_reply(**changes)))

    def test_a_task_is_evidence_only_when_one_open_pull_closes_it_at_the_requested_head(self):
        evidence = self.read()
        self.assertEqual((evidence["issue"], evidence["node"], evidence["base"], evidence["pullBase"]), (7, "I1", BASE, BASE))
        self.assertEqual([row["number"] for row in evidence["criteria"]], [1])
        self.assertEqual(evidence["qaRecords"], {})
        cases = {
            "api errors": (dict(errors=[1]), Refused, "incomplete Task evidence"),
            "other repository": (dict(slug="other/repo"), Refused, "typed Task"),
            "other number": (dict(number=8), Refused, "typed Task"),
            "not a task": (dict(kind="Bug"), Refused, "typed Task"),
            "no pull": (dict(total=0), ReviewTargetChanged, "no longer has"),
            "two pulls": (dict(total=2), Refused, "one open PR"),
            "invalid oid": (dict(base="zz"), Refused, "exact base or head"),
            "foreign pull repository": (dict(link_repo="x/y"), ReviewTargetChanged, "another repository"),
            "other pull": (dict(pr=5), ReviewTargetChanged, "another repository, PR or head"),
            "moved head": (dict(head="c" * 40), ReviewTargetChanged, "another repository, PR or head"),
        }
        for name, (changes, error, message) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(error, message):
                self.read(**changes)
        for number in (0, "7", None):
            with self.subTest(number), self.assertRaisesRegex(Refused, "positive Task"):
                task_evidence(self.binding, number, 4, HEAD, read=Mock())


class ReviewCheckoutAndPatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.origin = root / "origin"
        self.origin.mkdir()
        git(self.origin, "init", "-q", "-b", "main")
        git(self.origin, "config", "user.email", "t@example.com")
        git(self.origin, "config", "user.name", "t")
        (self.origin / ".process").mkdir()
        (self.origin / ".process/project.json").write_text(json.dumps(dict(repository=dict(slug="org/repo",
                                                                                           defaultBranch="main"))))
        (self.origin / "a.txt").write_text("one\n")
        git(self.origin, "add", "-A")
        git(self.origin, "commit", "-qm", "base")
        self.base = git(self.origin, "rev-parse", "HEAD")
        git(self.origin, "checkout", "-qb", "feature")
        (self.origin / "a.txt").write_text("one\ntwo\n")
        (self.origin / "b.txt").write_text("new\n")
        git(self.origin, "add", "-A")
        git(self.origin, "commit", "-qm", "first")
        self.first = git(self.origin, "rev-parse", "HEAD")
        (self.origin / "a.txt").write_text("one\ntwo\nthree\n")
        git(self.origin, "commit", "-qam", "second")
        self.head = git(self.origin, "rev-parse", "HEAD")
        git(self.origin, "update-ref", "refs/pull/5/head", self.head)
        git(self.origin, "checkout", "-q", "main")
        self.clone = root / "clone"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.clone)], check=True)
        self.binding = dict(root=str(self.clone), slug="org/repo", branch="main")

    def test_the_review_checkout_is_a_private_clone_of_the_registered_default_branch(self):
        with review_checkout(self.binding) as source:
            path = Path(source["root"])
            self.assertEqual((source["slug"], source["branch"]), ("org/repo", "main"))
            self.assertNotEqual(path, self.clone)
            self.assertEqual(git(path, "rev-parse", "HEAD"), self.base)
            # the clone borrows the objects the owner's checkout holds and stores none of its own
            self.assertEqual((path/".git/objects/info/alternates").read_text().strip(), str((self.clone/".git/objects").resolve()))
            self.assertEqual(git(path, "count-objects", "-v").splitlines()[0], "count: 0")
        self.assertFalse(path.exists())
        with self.assertRaisesRegex(Refused, "cannot clone"), review_checkout(dict(self.binding, branch="missing")):
            pass
        (self.origin / ".process/project.json").write_text(json.dumps(dict(repository=dict(slug="org/other",
                                                                                           defaultBranch="main"))))
        git(self.origin, "commit", "-qam", "retarget")
        with self.assertRaisesRegex(Refused, "another repository or branch"), review_checkout(self.binding):
            pass

    def test_the_review_patch_covers_only_pull_owned_files_and_can_be_limited_to_a_delta(self):
        archived = []
        result = review_patch(self.clone, 5, self.head, self.base, None, lambda data: archived.append(data) or "digest")
        self.assertEqual((result["mergeBase"], result["fromCommit"], result["pathCount"], result["sha256"]),
                         (self.base, self.base, 2, "digest"))
        patch_text = archived[0].decode()
        self.assertIn("+three", patch_text)
        self.assertIn("b/b.txt", patch_text)
        self.assertEqual(result["bytes"], len(archived[0]))
        delta = review_patch(self.clone, 5, self.head, self.base, self.first, None)
        self.assertEqual((delta["pathCount"], delta["fromCommit"]), (1, self.first))
        self.assertEqual(len(delta["sha256"]), 64)
        with self.assertRaisesRegex(ReviewTargetChanged, "changed while fetching"):
            review_patch(self.clone, 5, self.first, self.base, None, None)


class QualityGateTests(unittest.TestCase):
    def test_trunk_and_provenance_reports_must_describe_the_requested_pull_and_agree_with_their_exit(self):
        binding = dict(root="/r", project=dict(review=dict(noStackSince="x"), codex=dict(reviewer="bot")))
        self.assertEqual(review_trunk(dict(root="/r", project={}), 7, 4, HEAD), dict(required=False))
        report = dict(pr=4, task=7, head=HEAD, details="x", result="ok")
        run = Mock(return_value=Mock(returncode=2, stdout=json.dumps(report)))
        result = review_trunk(binding, 7, 4, HEAD, run=run)
        self.assertEqual((result["passed"], result["exit"], "details" in result["report"]), (False, 2, False))
        for stdout, code, message in ((json.dumps(dict(report, pr=5)), 0, "another Task"), ("{}", 1, "exit 1")):
            with self.subTest(code), self.assertRaisesRegex(Refused, message):
                review_trunk(binding, 7, 4, HEAD, run=Mock(return_value=Mock(returncode=code, stdout=stdout)))
        body = "description"
        digest = hashlib.sha256(body.encode()).hexdigest()
        claims = [dict(verdict="VERIFIED"), dict(verdict="UNVERIFIABLE"), dict(verdict="FAILED")]
        proof = json.dumps(dict(pr=4, head=HEAD, body_sha256=digest, claims=claims))
        found = review_provenance(binding, 4, HEAD, body, run=Mock(return_value=Mock(returncode=2, stdout=proof)))
        self.assertEqual((found["counts"], found["manual"], found["exit"]),
                         (dict(VERIFIED=1, FAILED=1, UNVERIFIABLE=1), [2], 2))
        self.assertEqual(review_provenance(dict(root="/r", project={}), 4, HEAD, body), dict(required=False))
        with self.assertRaisesRegex(Refused, "disagree"):
            review_provenance(binding, 4, HEAD, body, run=Mock(return_value=Mock(returncode=0, stdout=proof)))
        with self.assertRaisesRegex(Refused, "unavailable"):
            review_provenance(binding, 4, HEAD, body, run=Mock(return_value=Mock(returncode=1, stdout=proof)))
        with self.assertRaises(pull_review.ReviewEvidenceChanged):
            review_provenance(binding, 4, HEAD, "other body", run=Mock(return_value=Mock(returncode=2, stdout=proof)))

    def test_hosted_failures_and_review_inputs_ignore_polling_time_and_history(self):
        self.assertTrue(hosted_checks_failed(dict(checkRollup="ERROR", verifiedBillingChecks=[1])))
        self.assertTrue(hosted_checks_failed(dict(checkRollup="FAILURE")))
        self.assertFalse(hosted_checks_failed(dict(checkRollup="FAILURE", verifiedBillingChecks=[1])))
        self.assertFalse(hosted_checks_failed(dict(checkRollup="SUCCESS")))
        self.assertEqual(pull_facts(dict(updatedAt="t", state="OPEN")), dict(state="OPEN"))
        one = review_inputs(dict(pull=dict(updatedAt="1", state="OPEN"), reviewHistory=[1], ownerReviewDependencies=[2]))
        two = review_inputs(dict(pull=dict(updatedAt="2", state="OPEN")))
        self.assertEqual(one, two)
        self.assertNotEqual(one, review_inputs(dict(pull=dict(state="CLOSED"))))


class ReviewPacketTests(unittest.TestCase):
    def setUp(self):
        self.binding = dict(slug="org/repo", branch="main", root="/r", project={})
        self.task = dict(base=BASE, issue=7)
        self.pull = dict(state="OPEN", base="main", pendingChecks=[], body="body", updatedAt="1")
        self.calls = []

    def packet(self, *, task=None, pulls=None, base=BASE, checkout_project=None, since=None, pr=4, head=HEAD):
        @contextmanager
        def checkout(_binding):
            yield dict(root="/tmp/source", project=checkout_project or {})
        pulls = iter(pulls or [self.pull, dict(self.pull, updatedAt="2")])
        tasks = iter(task or [self.task, self.task])
        patches = [patch.object(pull_review, "task_evidence", side_effect=lambda *a, **k: next(tasks)),
                   patch.object(pull_review, "inspect_pull", side_effect=lambda *a, **k: next(pulls)),
                   patch.object(pull_review, "review_checkout", checkout),
                   patch.object(pull_review.subprocess, "check_output", return_value=base + "\n"),
                   patch.object(pull_review, "review_patch", return_value=dict(sha256="p")),
                   patch.object(pull_review, "_read_metadata", return_value=dict(valid=True)),
                   patch.object(pull_review, "review_exemptions", return_value=[], create=True),
                   patch.object(pull_review, "review_qa_gate", return_value=dict(required=False)),
                   patch.object(pull_review, "review_trunk", return_value=dict(required=False)),
                   patch.object(pull_review, "review_provenance", return_value=dict(required=False)),
                   patch.object(pull_review, "owner_review_dependencies", return_value=[9])]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return review_packet(self.binding, 7, pr, head, since)

    def test_the_packet_collects_measured_inputs_and_refuses_when_the_pull_moves_underneath_it(self):
        packet = self.packet()
        self.assertEqual((packet["task"], packet["patch"], packet["ownerReviewDependencies"], packet["scope"]),
                         (self.task, dict(sha256="p"), [9], None))
        self.assertEqual((packet["pull"], packet["previousHead"]), (self.pull, None))
        for kwargs, error, message in (
                (dict(pr=0), Refused, "positive PR number"), (dict(head="short"), Refused, "positive PR number"),
                (dict(since="short"), Refused, "previously reviewed head"),
                (dict(pulls=[dict(self.pull, pendingChecks=["QA"])]), ReviewChecksPending, None),
                (dict(pulls=[dict(self.pull, state="MERGED")]), ReviewTargetChanged, "no longer open"),
                (dict(pulls=[dict(self.pull, base="other")]), ReviewTargetChanged, "no longer open"),
                (dict(base="c" * 40), Refused, "base moved"),
                (dict(task=[self.task, dict(self.task, extra=1)]), Refused, "changed during preparation"),
                (dict(pulls=[self.pull, dict(self.pull, state="CLOSED")]), Refused, "changed during preparation")):
            with self.subTest(kwargs):
                if message:
                    with self.assertRaisesRegex(error, message):
                        self.packet(**kwargs)
                else:
                    with self.assertRaises(error):
                        self.packet(**kwargs)

    def test_a_scoped_project_adds_the_review_scope_for_exactly_this_pull_and_delta(self):
        scope = dict(pr=4, head=HEAD, since=BASE, details="x", files=["a"])
        reply = Mock(returncode=2, stdout=json.dumps(scope))
        with patch.object(pull_review.subprocess, "run", return_value=reply) as run:
            packet = self.packet(checkout_project=dict(review=dict(scopes=[])), since=BASE)
        self.assertEqual(packet["scope"], dict(pr=4, head=HEAD, since=BASE, files=["a"]))
        self.assertEqual(past_interpreter(run.call_args.args[0])[1:], ["4", "--json", "--since", BASE])
        for reply, message in ((Mock(returncode=1, stdout="{}"), "unavailable"),
                               (Mock(returncode=0, stdout=json.dumps(dict(scope, pr=9))), "another PR")):
            with self.subTest(message), patch.object(pull_review.subprocess, "run", return_value=reply), \
                    self.assertRaisesRegex(Refused, message):
                self.packet(checkout_project=dict(review=dict(scopes=[])), since=BASE)


if __name__ == "__main__":
    unittest.main()
