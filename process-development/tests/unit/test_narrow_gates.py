"""A head that carries the process's sealed narrow-correction record passes every gate that reads QA rows by head (the
QA gate script, the metadata validator, publication, completion and the delivery review), through the real entry points
with real temporary git repositories; any other head, and a forged or mismatched record, fails exactly as before.
Thread shapes are the ones GitHub answers (recorded read-only, anonymised)."""
import runtime_loaded  # noqa: F401
import copy
import io
import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_qa_gate_check as qg
from test_narrow_correction import Repo, packet, world, git, ENV
from kit.runtime import (delivery_publish, gate_findings, narrow_correction as nc, pull_review, review_threads, task_completion,
                         task_publication, workflow, worker_receipts)
from kit.runtime.dispatch import Refused

SCRIPTS = qg.SCRIPTS
COPILOT = "copilot-pull-request-reviewer"
# What GitHub answers for reviewThreads (recorded from a real repository, paths anonymised).
GITHUB = {"data": {"repository": {"pullRequest": {"headRefOid": "a" * 40, "state": "OPEN", "reviewThreads": {
    "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [
        {"id": "T-multi", "isResolved": False, "isOutdated": False, "diffSide": "RIGHT", "path": "a.py", "line": 70,
         "startLine": 69, "originalLine": 70, "comments": {"nodes": [{"author": {"login": COPILOT}, "body": "b"}]}},
        {"id": "T-outdated", "isResolved": False, "isOutdated": True, "diffSide": "RIGHT", "path": "a.py", "line": 50,
         "startLine": 50, "originalLine": 46, "comments": {"nodes": [{"author": {"login": COPILOT}, "body": "b"}]}},
        {"id": "T-gone", "isResolved": False, "isOutdated": True, "diffSide": "RIGHT", "path": "a.py", "line": None,
         "startLine": None, "originalLine": 25, "comments": {"nodes": [{"author": {"login": COPILOT}, "body": "b"}]}},
        {"id": "T-left", "isResolved": False, "isOutdated": False, "diffSide": "LEFT", "path": "a.py", "line": 10,
         "startLine": None, "originalLine": 10, "comments": {"nodes": [{"author": {"login": COPILOT}, "body": "b"}]}},
    ]}}}}}


def thread_node(args):
    """What GitHub answers when one thread is read again by its id: the recorded node itself, side and outdated included."""
    wanted = next(a for a in args if a.startswith("id=")).removeprefix("id=")
    nodes = GITHUB["data"]["repository"]["pullRequest"]["reviewThreads"]["nodes"]
    return {"data": {"node": next(node for node in nodes if node["id"] == wanted)}}


class ThreadShapes(unittest.TestCase):
    def packet(self):
        rows = review_threads.read_threads(dict(slug="o/r"), 5, read=lambda args: GITHUB)["threads"]
        return dict(gate="threads", checks=[], mapped=True, head="a" * 40,
                    threads=gate_findings.thread_comments(dict(slug="o/r"), rows, read=thread_node))

    def test_the_real_thread_shapes_cover_only_a_current_right_side_range(self):
        cover = nc.covers([self.packet()], "a" * 40)
        self.assertEqual(cover, {"a.py": [(66, 73, "T-multi")]})

    def test_the_queries_ask_for_the_side_and_the_range(self):
        for query in (review_threads.THREADS, pull_review.REVIEW):
            for name in ("diffSide", "isOutdated", "startLine", "originalLine"):
                self.assertIn(name, query)


class Narrowness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Repo(self.tmp.name)

    def reason(self, packets):
        try:
            nc.measure(self.repo.root, self.repo.base, git(self.repo.root, "rev-parse", "HEAD"), packets)
        except nc.NotNarrow as error:
            return str(error)
        return "narrow"

    def test_a_comment_by_anyone_but_the_automated_reviewer_covers_nothing(self):
        self.repo.edit("a.py", 31)
        self.repo.commit("fix")
        self.assertEqual(self.reason([packet({})]), "narrow")
        for author, body in (("someone", "x"), ("a11smiles", "[R1] a finding"), (None, "x"), (COPILOT, "[R2] finding")):
            with self.subTest(author=author):
                self.assertIn("no review comment", self.reason([packet({"author": author, "body": body})]))

    def test_a_test_hunk_is_narrow_only_when_it_adds_lines_and_removes_none(self):
        self.repo.write("tests/test_a.py", (self.repo.root / "tests/test_a.py").read_text().replace("line 30\n", "pass  # noop 30\n"))
        self.repo.commit("swap")
        self.assertIn("test change", self.reason([packet({"path": "tests/test_a.py"})]))
        self.repo.write("tests/test_a.py", (self.repo.root / "tests/test_a.py").read_text() + "")
        again = Repo(tempfile.mkdtemp(dir=self.tmp.name))
        again.write("tests/test_a.py", (again.root / "tests/test_a.py").read_text().replace("line 30\n", "line 30\nextra\n"))
        again.commit("add")
        found = nc.measure(again.root, again.base, git(again.root, "rev-parse", "HEAD"), [packet({"path": "tests/test_a.py"})])
        self.assertEqual(found["lines"], 1)

    def test_a_path_is_read_literally_not_as_a_pathspec(self):
        self.repo.write(":(glob)z.py", "".join(f"l{i}\n" for i in range(60)))
        base = self.repo.commit("odd name")
        self.repo.write(":(glob)z.py", (self.repo.root / ":(glob)z.py").read_text().replace("l50\n", "changed\n"))
        head = self.repo.commit("far from the comment")
        with self.assertRaises(nc.NotNarrow) as caught:
            nc.measure(self.repo.root, base, head, [packet({"path": ":(glob)z.py", "line": 5})])
        self.assertIn("outside every comment's lines", str(caught.exception))


FIXTURE_POLICY = dict(repository={"slug": "o/r", "defaultBranch": "main"}, matrix=[{"id": "unit"}], gate=[{"id": "G1"}],
                      tracker={"completion": {"finished": ["Done"]}})


class GateOnNarrowHead(qg.Fixture):
    """The real qa-gate-check on a real repository whose PR head is a correction of the head QA approved."""

    def setUp(self):
        super().setUp()
        self.repo = qg.Git(self.base / "whole")
        self.repo.write(".process/project.json", json.dumps(FIXTURE_POLICY))
        self.repo.commit("project")
        self.repo.git("push", "-q", "origin", "main")
        self.repo.git("fetch", "-q", "origin")
        self.approved = self.repo.branch(**{"docs__x.md": "fine\n"})
        self.repo.write("docs/x.md", "fine, corrected\n")
        self.head = self.repo.commit("correction")
        self.repo.git("push", "-q", "origin", "HEAD:refs/heads/feature")
        self.root = str(self.repo.repo)
        self.pr = {"headRefOid": self.head, "body": qg.body(self.approved).replace("Head: " + self.approved, "Head: " + self.head),
                   "mergeable": "MERGEABLE", "baseRefName": "main", "closingIssuesReferences": [{"number": 12}]}

    def run_gate(self, env=None, verified=True):
        scanning = lambda number, slug, head, billing: []
        values = dict(gh=lambda *args: self.pr if args[:2] == ("pr", "view") else [], check_queue=lambda root, number, head: [],
                      check_scanning=scanning, check_blockers=lambda closed, slug, statuses: [],
                      narrow_verified=lambda slug, branch, number, head, named: verified)
        with self.patched(**values), patch.dict(os.environ, env or {}):
            os.environ.pop("PROCESS_QA_APPROVED_HEAD", None) if not env else None
            return self.m["check"]("5", [], self.root, delivery=False)

    def test_the_approved_heads_rows_pass_only_with_the_process_naming_that_head(self):
        _, problems = self.run_gate()
        self.assertTrue(any(line.startswith("G2: row") for line in problems), problems)
        self.assertEqual(self.run_gate(dict(PROCESS_QA_APPROVED_HEAD=self.approved))[1], [])

    def test_a_named_head_needs_the_signed_journal_not_only_the_variable_and_ancestry(self):
        # A contributor who can set the variable gains nothing: the script asks the signed journal for the record.
        with self.assertRaises(self.m["BadInput"]) as caught:
            self.run_gate(dict(PROCESS_QA_APPROVED_HEAD=self.approved), verified=False)
        self.assertIn("signed journal", str(caught.exception))

    def test_a_named_head_that_is_not_an_ancestor_or_not_a_sha_is_refused(self):
        for named in ("b" * 40, "short"):
            with self.subTest(named=named), self.assertRaises(self.m["BadInput"]):
                self.run_gate(dict(PROCESS_QA_APPROVED_HEAD=named))

    def test_the_delivery_review_gate_reads_the_same_rows_through_the_process_entry_point(self):
        def run(argv, cwd, env, **kw):
            out = io.StringIO()
            with patch.dict(os.environ, {k: v for k, v in env.items() if k == "PROCESS_QA_APPROVED_HEAD"}), patch.object(sys, "stdout", out), \
                    self.patched(gh=lambda *args: self.pr if args[:2] == ("pr", "view") else [], check_queue=lambda r, n, h: [],
                                 check_scanning=lambda number, slug, head, billing: [], check_blockers=lambda c, s, f: [], narrow_verified=lambda *a: True):
                code = self.m["checked"](argv[-4:], self.root)
            return subprocess.CompletedProcess(argv, code, out.getvalue(), "")
        binding = dict(project={"gate": [1]}, root=self.root)
        seen = []
        getattr(pull_review, "review_qa_gate")(binding, 5, self.head, run=lambda argv, **kw: seen.append(kw["env"]) or subprocess.CompletedProcess(argv, 0, "", ""))
        with patch.dict(os.environ, {"PROCESS_QA_APPROVED_HEAD": self.approved}):
            getattr(pull_review, "review_qa_gate")(binding, 5, self.head, run=lambda argv, **kw: seen.append(kw["env"]) or subprocess.CompletedProcess(argv, 0, "", ""))
        self.assertNotIn("PROCESS_QA_APPROVED_HEAD", seen[1], "the broker's own environment never names an approved head")
        plain = getattr(pull_review, "review_qa_gate")(binding, 5, self.head, run=run)
        named = getattr(pull_review, "review_qa_gate")(binding, 5, self.head, run=run, approved=self.approved)
        self.assertFalse(plain["passed"])
        self.assertTrue(named["passed"], named["report"])
        self.assertEqual(getattr(task_completion, "failed_completion_gates")(self.packet(plain)), ["qa"])
        self.assertEqual(getattr(task_completion, "failed_completion_gates")(self.packet(named)), [])

    def packet(self, qa):
        return dict(pull=dict(checkRollup="SUCCESS", unresolved=[], mergeable="MERGEABLE", reviewedHead=True, draft=False),
                    provenance=dict(required=False), task=dict(criterionProblems=[]), metadata=dict(current=True, valid=True),
                    qaGate=qa, trunk=dict(required=False), exemptions=dict(required=False))


class Measuring(unittest.TestCase):
    A, B = "a" * 40, "b" * 40

    def state(self, record):
        state = world(self.A)
        state["tasks"]["7"]["narrow"] = record
        return state

    def test_only_a_valid_record_binds_the_measure_to_the_approved_head(self):
        calls = []
        measure = lambda *args, **kw: calls.append(kw) or kw
        good = Record_narrow(self.A, self.B)
        self.assertEqual(nc.measuring(self.state(good), 7, self.B, measure)(1), {"approved": self.A})
        forged = copy.deepcopy(good)
        forged["entries"][0]["lines"] = 1
        self.assertIs(nc.measuring(self.state(forged), 7, self.B, measure), measure)
        self.assertIs(nc.measuring(self.state(good), 7, "c" * 40, measure), measure)
        self.assertIs(nc.measuring(world(self.A), 7, self.B, measure), measure)

    def test_the_hourly_review_prepares_a_narrow_head_with_the_approved_heads_rows(self):
        from kit.runtime import scheduled_review
        state = self.state(Record_narrow(self.A, self.B))
        state["project"] = "o/r"
        seen, packets = [], []
        review = scheduled_review.ScheduledReview({"worktree": "w", "witness": "/tmp/x"}, None, lambda: True)
        review.prepare = lambda binding, row, observe, inventory, exempt=None: packets.append(observe) or dict(next="superseded")
        review.record = lambda *args: None
        row = dict(issue=7, pr=5, head=self.B, reason=None)
        with patch.object(scheduled_review, "project_binding", lambda worktree: dict(slug="o/r")):
            review.prepare_row(state, "s", {}, row, None, ("s", 7), lambda *args, **kw: seen.append(kw) or kw, None)
        self.assertEqual(packets[0](1), {"approved": self.A})


def Record_narrow(base, head):
    entry = dict(prior=base, start=base, head=head, lines=2, files=["a.py"], hunks=[["a.py", 31, 1, 31, 1]], threads=["T1"], action="d1")
    entry["digest"] = nc.seal(entry)
    return dict(base=base, head=head, rounds=1, lines=2, entries=[entry])


METADATA = SCRIPTS / "pr-metadata.py"


class MetadataRows(unittest.TestCase):
    """pr-metadata's QA-row evidence for a head the process recorded as a narrow correction: the block is a claim; the
    project's signed journal is the proof."""
    A, B = "a" * 40, "b" * 40

    def setUp(self):
        self.m = runpy.run_path(str(METADATA))
        self.g = self.m["qa_rows"].__globals__
        self.digest = Record_narrow(self.A, self.B)["entries"][0]["digest"]

    def pr(self, record=None, number=5):
        rows = ["| Row | Command | Head | Exit | Summary | Result |", "|---|---|---|---|---|---|",
                f"| unit | run | {self.A} | 0 | ok | PASS |"]
        block = {"narrowCorrection": record} if record else {}
        body = "\n".join(rows) + "\n<!-- pr-metadata:\n" + json.dumps(block) + "\n-->\n"
        return dict(number=number, body=body, comments=dict(nodes=[]), reviews=dict(nodes=[]))

    def journal(self, **change):
        record = Record_narrow(self.A, self.B)
        record.update(change)
        return world(self.A, narrow=record, publication=dict(pr=5, head=self.A))

    def rows(self, pr, journal, head=None):
        def reader(slug, branch):
            if journal is None:
                raise self.m["BadInput"]("journal unreadable")
            return "c" * 40, journal
        with patch.dict(self.g, is_ancestor=lambda commit, descendant, number: True, signed_project_state=reader):
            return self.m["qa_rows"](pr, head or self.B, "o/r", "main")

    def test_a_hand_written_block_gains_nothing_without_the_signed_journals_record(self):
        record = dict(base=self.A, head=self.B, digest=self.digest)
        self.assertEqual(self.rows(self.pr(record), self.journal()), {"unit": "passed"})
        for name, journal in (("no journal record", dict(tasks={})), ("unreadable journal", None),
                              ("another head", self.journal(head="c" * 40)), ("another base", self.journal(base="c" * 40)),
                              ("another digest", self.journal(entries=[dict(digest="e" * 64)])),
                              ("another pull request", dict(tasks={"7": dict(narrow=self.journal()["tasks"]["7"]["narrow"],
                                                                              publication=dict(pr=9))}))):
            with self.subTest(name):
                self.assertEqual(self.rows(self.pr(record), journal), {})
        self.assertEqual(self.rows(self.pr(), self.journal()), {})

    def evidence(self, described, commented):
        """A PR whose description holds `described` QA rows on B and whose one comment holds `commented` rows on A."""
        def table(head, rows):
            return "\n".join(["| Row | Command | Head | Exit | Summary | Result |", "|---|---|---|---|---|---|"] +
                              [f"| {row} | run | {head} | 0 | s | {result} |" for row, result in rows]) + "\n"
        pr = self.pr(dict(base=self.A, head=self.B, digest=self.digest))
        pr["body"] = table(self.B, described) + pr["body"].split("\n", 3)[3]
        pr["comments"] = dict(nodes=[dict(createdAt="2026-01-01T00:00:00Z", body=table(self.A, commented))])
        return pr

    def test_inherited_rows_only_fill_row_ids_without_current_head_evidence(self):
        pr = self.evidence([("unit", "FAIL"), ("lint", "PASS")], [("unit", "PASS"), ("lint", "FAIL"), ("e2e", "PASS")])
        self.assertEqual(self.rows(pr, self.journal()), {"unit": "failed", "lint": "passed", "e2e": "passed"})

    def test_a_hand_written_block_on_a_wide_head_gains_the_old_rows_today(self):
        # The hole: an author writes the block by hand, naming any ancestor that once had QA rows.
        record = dict(base=self.A, head=self.B, digest=self.digest)
        with patch.dict(self.g, is_ancestor=lambda commit, descendant, number: True):
            self.assertEqual(self.m["qa_rows"](self.pr(record), self.B), {})

    def test_the_process_written_assessment_is_trusted_at_once_and_a_stale_one_is_not(self):
        record = dict(base=self.A, head=self.B, digest=self.digest)
        pr = dict(self.pr(), narrowCorrection=record)
        self.assertEqual(self.rows(pr, None), {"unit": "passed"})
        self.assertEqual(self.rows(pr, None, head="c" * 40), {})

    def test_the_assessment_file_accepts_a_well_formed_record_only(self):
        good = dict(base=self.A, head=self.B, digest=self.digest)
        with tempfile.TemporaryDirectory() as tmp:
            for record, ok in ((good, True), (dict(good, digest="x"), False), (dict(good, extra=1), False), ("no", False)):
                path = Path(tmp) / "a.json"
                path.write_text(json.dumps(dict(narrowCorrection=record)))
                if ok:
                    self.assertEqual(self.m["read_assessment"](str(path))["narrowCorrection"], good)
                else:
                    with self.assertRaises(self.m["BadInput"]):
                        self.m["read_assessment"](str(path))


if __name__ == "__main__":
    unittest.main()
