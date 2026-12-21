"""The review comments on the process's own validator update pull request are answered, never offered to the owner open."""
import json
import tempfile
import unittest
from pathlib import Path

from kit.runtime import defects, hosted_validator, validator_threads

RELEASE = "a" * 64
BLOCK = "Lane: High\n<!-- pr-metadata:\n" + json.dumps(dict(assessments=dict(
    confidence=dict(level="C2", assessor="architect"), risk=dict(level="R2", assessor="architect")))) + "\n-->"
GOOD, STALE = validator_threads.blob(b"kit file\n"), "1" * 40


class Host:
    """A fake GitHub: the update pull request #50 with its review threads, and every write made to them."""
    def __init__(self, threads, held=GOOD):
        self.threads, self.held, self.writes, self.body = threads, held, [], "Lane: High"

    def read(self, args):
        if args == ["api", "user"]:
            return dict(login="writer", id=7)
        if args[:3] == ["api", "--method", "GET"] and args[3].endswith("/pulls"):
            return [dict(number=50, head=dict(ref="process/validator-abc", sha="h" * 40, repo=dict(full_name="o/r")), user=dict(login="writer"),
                         body=self.body)]
        if args[:3] == ["api", "--method", "GET"]:
            return dict(sha=self.held)
        if args[:3] == ["api", "--method", "POST"]:
            self.writes.append(("reply", args[3], args[-1]))
            return {}
        if "resolveReviewThread" in args[3]:
            self.writes.append(("resolve", args[-1]))
            for row in self.threads:
                if "id=" + row["id"] == args[-1]:
                    row["isResolved"] = True
            return {}
        nodes = [dict(row, first=dict(nodes=[dict(fullDatabaseId=7)]), last=dict(nodes=[dict(body="finding", author=dict(login="copilot"))]))
                 for row in self.threads]
        return dict(data=dict(repository=dict(pullRequest=dict(headRefOid="h" * 40, state="OPEN",
                    reviewThreads=dict(pageInfo=dict(hasNextPage=False, endCursor=None), nodes=nodes)))))


def thread(name, outdated=False, path=".github/process-validator/agent_logs.py", line=609):
    return dict(id=name, isResolved=False, isOutdated=outdated, path=path, line=line, originalLine=line)


class ValidatorThreads(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cfg = dict(witness=str(Path(folder.name) / "head"))
        self.binding = dict(slug="o/r", branch="main", root=folder.name, project=dict(hostedValidator=dict(processUpdates=True)))
        self.seen, self.said, self.now = {}, [], [1000.0]
        record = defects.folder(self.cfg)
        record.mkdir(parents=True)
        (record / (hosted_validator.KEY + ".json")).write_text(json.dumps(dict(key=hosted_validator.KEY, step="hosted validator",
                                                                               names=[".github/process-validator/agent_logs.py"], text="x")))

    def run_pass(self, host, **extra):
        self.now[0] += 1000
        return validator_threads.advance(self.cfg, self.binding, self.seen, release=RELEASE, read=host.read, out=self.said.append,
                                         clock=lambda: self.now[0], blobs=lambda: {".github/process-validator/agent_logs.py": GOOD}, **extra)

    def words(self):
        return json.loads((defects.folder(self.cfg) / (hosted_validator.KEY + ".json")).read_text())["text"]

    def test_an_outdated_thread_is_answered_with_the_fixing_commit_and_resolved_and_a_pass_writes_at_most_three(self):
        host = Host([thread("t1", True), thread("t2", True), thread("t3", True), thread("t4", True)])
        self.assertEqual(self.run_pass(host), 1)
        self.assertEqual([w[0] for w in host.writes], ["reply", "resolve"] * 3)
        self.assertIn("Fixed in " + "h" * 40, host.writes[0][2])
        self.assertIn("kit release aaaaaaaaaaaa", host.writes[0][2])
        self.assertIn("1 review comment is being answered", self.words())
        self.assertEqual(self.run_pass(host), 0)
        self.assertEqual(len(host.writes), 8)
        self.assertNotIn("being answered", self.words())

    def test_a_thread_on_code_the_kit_still_delivers_is_one_fault_line_and_is_never_resolved(self):
        host = Host([thread("t1"), thread("t2", True)])
        self.assertEqual(self.run_pass(host), 1)
        self.assertEqual(host.writes, [("reply", "repos/o/r/pulls/50/comments/7/replies", host.writes[0][2]), ("resolve", "id=t2")])
        fault = next(defects.folder(self.cfg).glob(validator_threads.FAULT + "*.json"))
        said = "Validator update PR #50: a review finding is still present in the kit release aaaaaaaaaaaa: " \
               ".github/process-validator/agent_logs.py:609 — needs a kit fix"
        self.assertEqual((json.loads(fault.read_text())["text"], self.said.count(said)), (said, 1))
        self.run_pass(host)
        self.assertEqual((self.said.count(said), len(host.writes), "being answered" in self.words()), (1, 2, True))
        host.threads[0]["isOutdated"] = True
        self.assertEqual(self.run_pass(host), 0)
        self.assertEqual(list(defects.folder(self.cfg).glob(validator_threads.FAULT + "*.json")), [])

    def test_with_no_unresolved_thread_the_pull_request_may_wait_on_the_owner_and_a_stale_head_waits_for_the_update(self):
        host = Host([])
        self.assertEqual(self.run_pass(host), 0)
        self.assertIn("its metadata is not assessed yet", self.words())
        self.assertNotIn("merged by the project's own review", self.words())
        host.body = BLOCK
        self.assertEqual(self.run_pass(host), 0)
        self.assertIn("no train carries it yet", self.words())
        self.assertEqual(host.writes, [])
        host.threads.append(thread("t1"))
        host.held = STALE  # the pull request head is not the kit's current file yet: the update pass owns it
        self.assertEqual(self.run_pass(host), 1)
        self.assertEqual((host.writes, list(defects.folder(self.cfg).glob(validator_threads.FAULT + "*.json"))), ([], []))
        self.assertIn("1 review comment is being answered", self.words())
        self.seen["threadsAt"] = self.now[0]
        self.assertIsNone(validator_threads.advance(self.cfg, self.binding, self.seen, read=host.read, clock=lambda: self.now[0] + 1))
