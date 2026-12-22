"""The second independent review of the narrow-correction rule: only a current right-side comment covers lines; a pure
insertion or a base refresh is not a correction of the flagged lines; the signed journal's proof is the runtime's own
validation (a reopened or disputed approval voids it); an unreadable journal is an error, not a failed check; and the
whole path runs against a real signed journal. Everything goes through the real entry points."""
import runtime_loaded  # noqa: F401
import copy
import hashlib
import json
import os
import runpy
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import test_qa_gate_check as qg
import test_narrow_gates as gates
from test_narrow_correction import Repo, packet, world, git
from kit.runtime import metadata_assessment as assessment, narrow_correction as nc, pull_review, review_threads, gate_findings
from tests import github_stub

COPILOT = gates.COPILOT
METADATA = qg.SCRIPTS / "pr-metadata.py"
A, B = "a" * 40, "b" * 40


class SideOfAThread(unittest.TestCase):
    """`covers` counts a thread only when its row says it is on the right side: a stored row from before the side was
    recorded, a LEFT row and an unlabelled row cover nothing."""

    def covered(self, **row):
        try:
            return nc.covers([packet(row)], A)
        except nc.NotNarrow as error:
            return str(error)

    def test_only_a_row_that_says_right_covers_lines(self):
        self.assertEqual(self.covered(side="RIGHT"), {"a.py": [(27, 33, "T1")]})
        self.assertIn("no review comment", self.covered(side="LEFT"))

    def test_a_stored_row_with_neither_side_nor_left_covers_nothing(self):
        self.assertIn("no review comment", self.covered())

    def test_every_read_of_a_thread_records_its_side(self):
        rows = review_threads.read_threads(dict(slug="o/r"), 5, read=lambda args: gates.GITHUB)["threads"]
        self.assertEqual({row["thread"]: row.get("side") for row in rows},
                         {"T-multi": "RIGHT", "T-outdated": "RIGHT", "T-gone": "RIGHT", "T-left": "LEFT"})
        node = lambda args: {"data": {"node": {"isResolved": False, "comments": {"nodes": [{"author": {"login": COPILOT}, "body": "b"}]}}}}
        copied = gate_findings.thread_comments(dict(slug="o/r"), rows, read=node)
        self.assertEqual([row.get("side") for row in copied], ["RIGHT", "RIGHT", "RIGHT", "LEFT"])


class OnlyTheFlaggedLines(unittest.TestCase):
    """The owner approved a correction that changes only the lines a comment flagged: a block of new lines beside a
    one-line comment, and a correction that starts on the process's own base refresh, are not that."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Repo(self.tmp.name)

    def reason(self, added):
        rows = (self.repo.root / "a.py").read_text().splitlines(True)
        rows[30:30] = [f"new {i}\n" for i in range(added)]
        self.repo.write("a.py", "".join(rows))
        head = self.repo.commit("insert")
        try:
            nc.measure(self.repo.root, self.repo.base, head, [packet({"side": "RIGHT"})])
        except nc.NotNarrow as error:
            return str(error)
        return "narrow"

    def test_a_pure_insertion_of_forty_lines_beside_a_one_line_comment_is_not_narrow(self):
        self.assertIn("added lines", self.reason(40))

    def test_the_insertion_allowed_is_the_flagged_range_plus_five_lines(self):
        self.assertEqual(self.reason(6), "narrow")
        self.assertIn("added lines", self.reason(7))

    def test_a_correction_that_starts_on_the_base_refresh_is_full_review(self):
        head = self.repo.base
        state = world(head)
        task = state["tasks"]["7"]
        git(self.repo.root, "checkout", "-q", "-b", "main2", head)
        self.repo.edit("b.py", 1, "from main")
        main = self.repo.commit("main moves")
        git(self.repo.root, "checkout", "-q", "-b", "task", head)
        git(self.repo.root, "merge", "-q", "--no-ff", "-m", "refresh", main)
        merge = git(self.repo.root, "rev-parse", "HEAD")
        task["baseRefreshed"] = dict(head=head, merge=merge)
        self.repo.edit("a.py", 31, "fix")
        fixed = self.repo.commit("fix")
        action = dict(id="d1", issue=7, stage="development", disposition="approved", gateEvidence="g", inputHead=merge, head=fixed)
        entry, line = nc.decide(state, 7, task, action, self.repo.root, [packet({"side": "RIGHT"}, head=head)], fixed)
        self.assertIsNone(entry)
        self.assertIn("starts on a base refresh", line)


def signed_state(approved=A, head=B, **task):
    """The journal a project would sign: the approvals of `approved`, the Task's narrow record and its publication."""
    state = world(approved, narrow=gates.Record_narrow(approved, head), publication=dict(pr=5, head=head), **task)
    return state


class SignedRecordIsTheRuntimesOwn(unittest.TestCase):
    """The hosted check counts the approved head's QA rows only while the runtime's own validation of the record holds."""

    def proven(self, state, digest=None):
        meta = runpy.run_path(str(METADATA))
        return meta["signed_narrow"]("o/r", "main", 5, B, A, digest, read=lambda slug, branch: ("c" * 40, state))

    def test_a_standing_record_is_proven(self):
        state = signed_state()
        self.assertTrue(self.proven(state, state["tasks"]["7"]["narrow"]["entries"][-1]["digest"]))

    def test_an_approval_the_owner_reopened_or_a_disputed_review_voids_it(self):
        reopened = signed_state(ownerReopened=["qa-aaa"])
        disputed = signed_state(disputedReview=True)
        self.assertFalse(self.proven(reopened))
        self.assertFalse(self.proven(disputed))

    def test_a_record_whose_chain_or_caps_do_not_hold_is_not_proven(self):
        forged = signed_state()
        forged["tasks"]["7"]["narrow"]["entries"][0]["lines"] = 1
        wide = signed_state()
        wide["tasks"]["7"]["narrow"]["lines"] = 101
        self.assertFalse(self.proven(forged))
        self.assertFalse(self.proven(wide))


class UnreadableIsNotAbsent(unittest.TestCase):
    """GitHub failing three reads of the journal is an error the check is run again for; a journal that reads and does
    not hold the record, or whose signature is wrong, fails the check."""

    def call(self, error):
        meta = runpy.run_path(str(METADATA))
        def read(slug, branch):
            raise error
        return meta["signed_narrow"]("o/r", "main", 5, B, A, None, read=read), meta

    def test_three_failed_reads_raise_the_error_that_exits_three(self):
        meta = runpy.run_path(str(METADATA))
        cause = meta["Failure"]("gh api failed (exit 1)")
        refusal = meta["BadInput"]("authenticated principal evidence unavailable or invalid: GitHub failed three reads")
        refusal.__cause__ = cause
        with self.assertRaises(meta["Failure"]):
            meta["signed_narrow"]("o/r", "main", 5, B, A, None, read=Mock(side_effect=refusal))

    def test_a_journal_that_does_not_verify_or_lacks_the_record_is_false(self):
        meta = runpy.run_path(str(METADATA))
        refusal = meta["BadInput"]("the signed project journal does not verify")
        self.assertFalse(meta["signed_narrow"]("o/r", "main", 5, B, A, None, read=Mock(side_effect=refusal)))
        self.assertFalse(meta["signed_narrow"]("o/r", "main", 5, B, A, None, read=lambda slug, branch: ("c" * 40, dict(tasks={}))))

    def test_the_gate_script_turns_an_unreadable_journal_into_its_error_not_a_trace(self):
        gate = runpy.run_path(str(qg.SCRIPTS / "qa-gate-check.py"))

        class Failure(Exception):
            pass
        fake = {"signed_narrow": Mock(side_effect=Failure("gh api failed"))}
        with patch("runpy.run_path", return_value=fake):
            with self.assertRaises(gate["BadInput"]):
                gate["narrow_verified"]("o/r", "main", "5", B, A)


class RealSignedJournal(unittest.TestCase):
    """A journal signed with a real key, its allowed-signers on the default branch and its ruleset protection, served at
    the `gh api` boundary; the real pr-metadata reader verifies the signature."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.key = self.folder / "journal"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.key)], check=True)

    def serve(self, state, fail=None):
        slug, base, journal, updated = "o/r", "d" * 40, "e" * 40, "2026-01-01T00:00:00Z"
        canonical = lambda obj: json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        state = dict(state, project=slug, journalProtection={"ruleset": 23, "updatedAt": updated,
                                                             "writer": {"ruleset": 24, "updatedAt": updated}})
        event = {"purpose": "project-state", "version": 1, "project": slug, "parent": None, "state": state}
        signature = subprocess.run(["ssh-keygen", "-Y", "sign", "-n", "herdr-process-event-v1", "-f", str(self.key), "-"],
                                   input=canonical(event), capture_output=True, check=True).stdout.decode()
        anchor = b"process-journal " + self.key.with_suffix(".pub").read_bytes()
        api = {"git/ref/heads/main": {"object": {"type": "commit", "sha": base}},
               "rulesets/23": {"id": 23, "source": slug, "enforcement": "active", "updated_at": updated},
               "rulesets/24": {"id": 24, "source": slug, "enforcement": "active", "updated_at": updated,
                               "bypass_actors": [{"actor_id": None, "actor_type": "DeployKey", "bypass_mode": "always"}]},
               "rules/branches/process-state": [[{"ruleset_id": 23, "type": kind} for kind in ("non_fast_forward", "deletion")]
                                                 + [{"ruleset_id": 24, "type": "update"}]],
               "git/ref/heads/process-state": {"object": {"type": "commit", "sha": journal}},
               f"contents/state.json?ref={journal}": json.dumps({"event": event, "signature": signature}).encode(),
               f"git/commits/{journal}": {"parents": []},
               f"contents/.process?ref={base}": [{"path": ".process/journal.allowed-signers"}],
               f"contents/.process/journal.allowed-signers?ref={base}": anchor}
        real = subprocess.run

        def run(argv, *args, **kw):
            if isinstance(argv, list) and argv[:2] == ["gh", "api"]:
                if fail:
                    return subprocess.CompletedProcess(argv, 1, b"", b"HTTP 502")
                path = argv[-1].removeprefix(f"repos/{slug}/")
                found = api[path]
                data = found if isinstance(found, bytes) else json.dumps(found).encode()
                return subprocess.CompletedProcess(argv, 0, data, b"")
            return real(argv, *args, **kw)
        return patch("subprocess.run", run)

    def gate(self, state, fail=None, named=A):
        gate = runpy.run_path(str(qg.SCRIPTS / "qa-gate-check.py"))
        with self.serve(state, fail), patch.dict(os.environ, {"TMPDIR": str(self.folder)}), patch("time.sleep"):
            return gate["narrow_verified"]("o/r", "main", "5", B, named)

    def test_the_gate_scripts_hop_into_pr_metadata_reads_and_verifies_the_signed_journal(self):
        self.assertTrue(self.gate(signed_state()))

    def test_a_signed_journal_whose_approval_was_reopened_does_not_prove_it(self):
        self.assertFalse(self.gate(signed_state(ownerReopened=["qa-aaa"])))
        self.assertFalse(self.gate(signed_state(), named="c" * 40))

    def test_three_failed_github_reads_are_an_error_and_not_a_missing_record(self):
        with self.assertRaises(Exception) as caught:
            self.gate(signed_state(), fail=True)
        self.assertIn("could not be read", str(caught.exception))


class AssessingAnExistingBlock(unittest.TestCase):
    """The recorded narrow correction is written into a hosted block that already has its assessments."""

    def test_a_block_without_the_record_needs_writing_and_one_with_it_does_not(self):
        measurement = dict(valid=True, current=True, evidence={}, validationReport="", attributionReport="")
        record = dict(base=A, head=B, rounds=1, lines=2, digest="d" * 64)
        assess = dict(risk=dict(assessor=dict(id="reviewer"), rationale="why"), confidence=dict(assessor=dict(id="qa")),
                      narrowCorrection=record)
        block = lambda extra: "<!-- pr-metadata:\n" + json.dumps(dict(assessments=dict(
            risk=dict(level="R1", assessor="reviewer", rationale="why"), confidence=dict(level="C1", assessor="qa")), **extra)) + "\n-->\n"
        self.assertTrue(assessment.needs_writing(measurement, assess, block({})))
        self.assertTrue(assessment.needs_writing(measurement, assess, block(dict(narrowCorrection=dict(record, lines=9)))))
        self.assertFalse(assessment.needs_writing(measurement, assess, block(dict(narrowCorrection=record))))
