import hashlib
import json
import subprocess
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime.migration import (Refused, existing_plan_gate, history_baseline, inspect_plan_records,
                                   linked_pull_inventory)

HEAD = "a" * 40


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout.strip()


def plan_record(issue, branch, text="plan"):
    digest = hashlib.sha256(text.encode()).hexdigest()
    return dict(schema=1, issue=issue, branch=branch,
                versions=[dict(version=1, text=text, sha256=digest, reviews=[dict(result="approved")])], approved=None)


def page(nodes, *, total, more=False, cursor=None, number=7, kind="Task", slug="Org/Repo", branch="main", node_id="I1"):
    return dict(data=dict(repository=dict(nameWithOwner=slug, defaultBranchRef=dict(name=branch),
                issue=dict(id=node_id, number=number, state="OPEN", issueType=dict(name=kind),
                           closedByPullRequestsReferences=dict(totalCount=total,
                           pageInfo=dict(hasNextPage=more, endCursor=cursor), nodes=nodes)))))


def pr(number, head=HEAD, state="OPEN", draft=False, merge=None):
    return dict(number=number, state=state, createdAt="2026-01-01", isDraft=draft, headRefOid=head, headRefName="work",
                baseRefName="main", headRepository=dict(nameWithOwner="org/repo"),
                baseRepository=dict(nameWithOwner="org/repo"), mergeCommit=merge)


class LinkedPullInventoryTests(unittest.TestCase):
    binding = dict(slug="org/repo", branch="main")

    def test_pages_are_merged_in_number_order_and_normalised(self):
        read = Mock(side_effect=[page([pr(9, merge=None), pr(8, state="MERGED", merge=dict(oid="m"))], total=3,
                                      more=True, cursor="c1"),
                                 page([pr(3, draft=True)], total=3)])
        result = linked_pull_inventory(self.binding, 7, read=read)
        self.assertEqual([p["pr"] for p in result["pulls"]], [3, 8, 9])
        self.assertEqual(result["pulls"][1]["merge"], "m")
        self.assertTrue(result["pulls"][0]["draft"])
        self.assertEqual((result["node"], result["state"], result["project"]), ("I1", "OPEN", "org/repo"))
        self.assertIn("cursor=c1", read.call_args_list[1].args[0])

    def test_inventory_refuses_ambiguous_or_incomplete_evidence(self):
        cases = {
            "issue number": (0, [], "positive"),
            "wrong repository": (7, [page([], total=0, slug="other/repo")], "confirm"),
            "wrong kind": (7, [page([], total=0, kind="Bug")], "confirm"),
            "wrong branch": (7, [page([], total=0, branch="dev")], "confirm"),
            "bad sha": (7, [page([pr(1, head="zz")], total=1)], "ambiguous"),
            "bad state": (7, [page([pr(1, state="WEIRD")], total=1)], "ambiguous"),
            "duplicate": (7, [page([pr(1), pr(1)], total=2)], "ambiguous"),
            "missing": (7, [page([pr(1)], total=2)], "missing"),
            "no cursor": (7, [page([pr(1)], total=2, more=True, cursor=None)], "pagination"),
            "repeated cursor": (7, [page([pr(1)], total=3, more=True, cursor="x"),
                                    page([pr(2)], total=3, more=True, cursor="x")], "pagination"),
            "total changed": (7, [page([pr(1)], total=3, more=True, cursor="x"),
                                  page([pr(2)], total=4)], "changed"),
            "graphql errors": (7, [dict(errors=[1], data={})], "confirm"),
        }
        for name, (issue, replies, message) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(Refused, message):
                linked_pull_inventory(self.binding, issue, read=Mock(side_effect=replies))


class PlanRecordInspectionTests(unittest.TestCase):
    def repository(self, tmp, files):
        root = Path(tmp) / "origin"
        root.mkdir()
        git(root, "init", "-q", "-b", "main")
        git(root, "config", "user.email", "t@example.com")
        git(root, "config", "user.name", "t")
        for name, data in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(data)
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", "plans")
        return root, git(root, "rev-parse", "HEAD")

    def test_reads_only_matching_committed_records_locally_or_through_the_remote(self):
        with tempfile.TemporaryDirectory() as tmp:
            record = json.dumps(plan_record(5, "work"))
            root, head = self.repository(tmp, {"plans/issue-5-a.json": record, "plans/issue-6-a.json": "{}",
                                               "plans/issue-5-note.txt": "x", "plans/nested/issue-5-b.json": record})
            binding = dict(root=str(root), branch="main", project=dict(legacyPlanDirectories=["plans"]))
            found = inspect_plan_records(binding, dict(head=head, pr=None, branch="work"), 5)
            self.assertEqual([r["path"] for r in found], ["plans/issue-5-a.json"])
            self.assertEqual(found[0]["sha256"], hashlib.sha256(record.encode()).hexdigest())
            self.assertEqual(found[0]["latestVersion"], 1)
            clone = Path(tmp) / "clone"
            clone.mkdir()
            git(clone, "init", "-q")
            git(clone, "remote", "add", "origin", str(root))
            remote = dict(binding, root=str(clone))
            fetched = inspect_plan_records(remote, dict(head=head), 5)
            self.assertEqual(fetched[0]["path"], "plans/issue-5-a.json")
            with self.assertRaisesRegex(Refused, "advanced"):
                inspect_plan_records(remote, dict(head="b" * 40), 5)
        self.assertEqual(inspect_plan_records(dict(project=dict(legacyPlanDirectories=[])), dict(head=HEAD), 5), [])

    def test_refuses_unsafe_locations_missing_branch_and_non_regular_files(self):
        for bad in (["/abs"], ["../up"], ["a/./b"], ["-x"], "plans", [""], ["a//b"]):
            with self.subTest(bad), self.assertRaisesRegex(Refused, "repository-relative"):
                inspect_plan_records(dict(root="/x", project=dict(legacyPlanDirectories=bad)), dict(head=HEAD), 5)
        with tempfile.TemporaryDirectory() as tmp:
            nobranch = dict(plan_record(5, "work"))
            nobranch["branch"] = ""
            root, head = self.repository(tmp, {"plans/issue-5-a.json": json.dumps(nobranch)})
            binding = dict(root=str(root), branch="main", project=dict(legacyPlanDirectories=["plans"]))
            with self.assertRaisesRegex(Refused, "no Task branch"):
                inspect_plan_records(binding, dict(head=head), 5)
            (root / "target").write_text("{}")
            link = root / "plans" / "issue-5-link.json"
            link.unlink(missing_ok=True)
            (root / "plans" / "issue-5-a.json").unlink()
            link.symlink_to("../target")
            git(root, "add", "-A")
            git(root, "commit", "-q", "-m", "link")
            with self.assertRaisesRegex(Refused, "regular file"):
                inspect_plan_records(binding, dict(head=git(root, "rev-parse", "HEAD")), 5)


class ExistingPlanGateTests(unittest.TestCase):
    def pull(self, **extra):
        return dict(pr=4, head=HEAD, branch="work", delivery=dict(base="b" * 40),
                    planRecords=[dict(path="p.json", sha256="s", storedApproval={"version": 1})], **extra)

    def gate(self, pull, *, revs, run):
        @contextmanager
        def checkout(_binding):
            yield dict(root="/trusted")
        with patch("kit.runtime.migration.review_checkout", checkout), \
                patch("kit.runtime.migration.registered_program", return_value=Path("/prog")), \
                patch("kit.runtime.migration.source_git", side_effect=revs) as source, \
                patch("kit.runtime.migration.subprocess.run", run):
            try:
                return existing_plan_gate({}, 3, pull), source
            except Refused as error:
                return error, source

    def test_records_without_a_unique_stored_approval_never_reach_the_verifier(self):
        run = Mock()
        for records, reason in (([], "no-unique-record"), ([1, 2], "no-unique-record"),
                                ([dict(storedApproval=None)], "latest-version-lacks-approval")):
            with self.subTest(reason):
                result = existing_plan_gate({}, 3, dict(planRecords=records))
                self.assertEqual((result["reason"], result["approved"], result["conforms"]), (reason, False, False))
        run.assert_not_called()

    def test_gate_verifies_the_pinned_pull_with_the_native_program(self):
        outputs = ["b" * 40, "", HEAD, "", ""]
        run = Mock(return_value=Mock(returncode=0, stdout='{"approved": true}'))
        result, source = self.gate(self.pull(), revs=outputs, run=run)
        self.assertEqual(result, {"approved": True})
        request = json.loads(run.call_args.kwargs["input"])
        self.assertEqual((request["operation"], request["issue"], request["record"], request["sha256"]),
                         ("verify-existing", 3, "p.json", "s"))
        worktree = [c.args for c in source.call_args_list if c.args[1] == "worktree"][0]
        self.assertEqual(worktree[-1], HEAD)
        failed = Mock(return_value=Mock(returncode=1, stdout=""))
        self.assertIn("could not be verified", str(self.gate(self.pull(), revs=outputs, run=failed)[0]))
        self.assertIn("base moved", str(self.gate(self.pull(), revs=["c" * 40], run=run)[0]))
        self.assertIn("head moved", str(self.gate(self.pull(), revs=["b" * 40, "", "d" * 40], run=run)[0]))


class HistoryBaselineTests(unittest.TestCase):
    def test_new_task_and_partial_histories_freeze_remaining_turns_and_disposition(self):
        new = history_baseline({"newTask": True})
        self.assertEqual(set(new["remaining"].values()), {5})
        row = dict(receipts=["a", "b", "a"], complete=True, stopped=False, lastRejected=True)
        old = history_baseline({"plan": row, "delivery-review": dict(receipts=["x"], complete=False, stopped=False)})
        self.assertEqual((old["remaining"]["plan"], old["remaining"]["delivery-review"]), (3, 0))
        self.assertEqual(old["lastRejected"], ["plan"])
        self.assertEqual(len(old["evidence"]), 64)

    def test_malformed_history_is_refused(self):
        good = dict(receipts=["a"], complete=True, stopped=False)
        for name, history in {"not dict": [], "unknown stage": {"nope": good},
                              "bad row": {"plan": dict(receipts=[], complete=True)},
                              "bad complete": {"plan": dict(receipts=[], complete="y", stopped=False)},
                              "bad receipts": {"plan": dict(receipts="a", complete=True, stopped=False)},
                              "missing disposition": {"plan": good}}.items():
            with self.subTest(name), self.assertRaises(Refused):
                history_baseline(history)


if __name__ == "__main__":
    unittest.main()
