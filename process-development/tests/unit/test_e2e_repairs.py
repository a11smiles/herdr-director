"""End to end: a description that holds a local path is mended through the host (runtime/body_repair.py repair, reading the
pull request and writing it back through task_publication.update_description), and a plan is drafted on the default branch
as it is now (runtime/fresh_source.py current, with real git repositories)."""
import io
import json
import subprocess
import unittest
from contextlib import redirect_stderr

from kit.runtime import body_repair, fresh_source
from tests.e2e_project import E2E, git

REPORT = "QA report: ran /Users/someone/work/run.log kept word for word"
HEAD = "h"


class DescriptionMended(E2E):
    def setUp(self):
        super().setUp()
        self.head = self.gh.branch("work")
        self.body = "Summary: see /tmp/scratch/notes.txt and `/Users/someone/proj/file.py`.\n\n" + REPORT + "\n"
        self.pr = self.gh.pull("work", title="t", body=self.body)
        self.problems = ["the body holds a local path: /tmp/scratch/notes.txt"]
        self.state = dict(tasks={"5": dict(publication=dict(pr=self.pr, head=self.head), qaReceipt="qa")},
                          actions={"qa": dict(assessment="x")})
        self.binding = dict(slug="o/r")

    def repair(self, *, head=None):
        out = io.StringIO()
        with redirect_stderr(out):
            changes = body_repair.repair(self.binding, self.state, 5, self.tmp / "witness", dict(head=head or self.head, problems=self.problems),
                                         load=lambda storage, name: json.dumps(dict(report=REPORT)))
        return changes, out.getvalue()

    def test_the_directories_come_off_every_path_outside_the_qa_report_and_the_report_stays_word_for_word(self):
        changes, said = self.repair()
        self.assertEqual(changes, dict(bodyRepaired=[self.head]))
        (write,) = self.writes()
        self.assertEqual(write[:2], ("PATCH", "repos/o/r/pulls/%d" % self.pr))
        self.assertEqual(set(write[2]), {"body"})
        self.assertEqual(write[2]["body"], "Summary: see notes.txt and `file.py`.\n\n" + REPORT + "\n")
        self.assertEqual(self.gh.model()["pulls"][str(self.pr)]["body"], write[2]["body"])
        self.assertIn("description held 1 local path(s)", said)

    def test_a_head_already_mended_a_moved_head_a_closed_pull_request_and_a_refusing_host_write_nothing_more(self):
        self.state["tasks"]["5"]["bodyRepaired"] = [self.head]
        self.assertIsNone(self.repair()[0])
        self.state["tasks"]["5"]["bodyRepaired"] = []
        self.gh.commit("work", "moved")
        self.assertIsNone(self.repair()[0])                                    # the pull request's head is not the measured one
        self.assertEqual(self.writes(), [])
        self.state["tasks"]["5"]["publication"]["head"] = self.gh.model()["branches"]["work"]["sha"]
        self.gh.fault(r"PATCH repos/o/r/pulls/", status=503, body={"message": "Server Error", "status": "503"})
        changes, said = self.repair(head=self.gh.model()["branches"]["work"]["sha"])
        self.assertIsNone(changes)
        self.assertIn("not corrected by the process", said)
        self.assertEqual(self.gh.model()["pulls"][str(self.pr)]["body"], self.body)


class FreshCheckout(E2E):
    def setUp(self):
        super().setUp()
        self.origin = self.tmp / "fresh-origin.git"
        work = self.tmp / "fresh-work"
        subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
        (work / "a").write_text("1")
        git(work, "add", "a")
        git(work, "commit", "-qm", "c1")
        self.c1 = git(work, "rev-parse", "HEAD")
        subprocess.run(["git", "clone", "-q", "--bare", str(work), str(self.origin)], check=True)
        git(work, "remote", "add", "origin", str(self.origin))
        self.work = work
        self.cfg = dict(remote=str(self.origin), worktree=str(work), witness=str(self.tmp / "witness"))
        self.state = dict(tasks={"5": dict(launchAdmission=dict(source=dict(ref="refs/heads/main", revision=self.c1)))})
        self.plain = dict(repository=str(self.origin), revision=self.c1)

    def advance(self, text="2"):
        (self.work / "a").write_text(text)
        git(self.work, "commit", "-qam", "next")
        git(self.work, "push", "-q", "origin", "main")
        return git(self.work, "rev-parse", "HEAD")

    def current(self, stage="plan"):
        out = io.StringIO()
        with redirect_stderr(out):
            return fresh_source.current(self.cfg, self.state, 5, self.plain, stage), out.getvalue()

    def test_a_plan_is_drafted_on_the_default_branch_head_when_it_contains_the_admitted_commit(self):
        c2 = self.advance()
        found, said = self.current()
        self.assertEqual(found["revision"], c2)
        self.assertEqual(git(found["repository"], "rev-parse", "--verify", "refs/process/task-sources/" + c2 + "^{commit}"), c2)
        self.assertIn("plan checkout brought up from %s to main %s" % (self.c1[:12], c2[:12]), said)
        self.assertEqual(self.current("development")[0], self.plain)           # only the drafting stages

    def test_a_rewritten_default_branch_that_lacks_the_admitted_commit_and_a_remote_that_is_gone_keep_the_admitted_base(self):
        git(self.work, "checkout", "-q", "--orphan", "other")
        (self.work / "a").write_text("unrelated")
        git(self.work, "add", "a")
        git(self.work, "commit", "-qm", "unrelated")
        git(self.work, "push", "-q", "--force", "origin", "other:main")
        self.assertEqual(self.current()[0], self.plain)
        self.cfg["remote"] = str(self.tmp / "nowhere.git")
        found, said = self.current()
        self.assertEqual(found, self.plain)
        self.assertIn("starts on its admitted base", said)


if __name__ == "__main__":
    unittest.main()
