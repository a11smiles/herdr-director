"""train_provenance.draft_provenance and admit_provenance refusals."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import train_provenance as tp
from kit.runtime.dispatch import Refused, new_state
from kit.runtime.plans import read_plan, save_bytes
from kit.runtime.pull_review import ReviewEvidenceChanged

HEAD = "a" * 40


from launched import past_interpreter  # noqa: E402


class SettleHistoryTests(unittest.TestCase):
    def test_superseded_heads_in_the_signed_record_pass_and_current_heads_keep_the_checker_verdict(self):
        old, dropped, member, stray = "b" * 40, "c" * 40, "d" * 40, "e" * 40
        record = dict(head=HEAD, base="f" * 40, included=[dict(pr=2, head=member)],
                      dropped=[dict(pr=3, head=dropped)], runs=[dict(run="r1", head=old), dict(run="r2", head=HEAD),
                                                                dict(run="m", head=member)])
        def claim(text, verdict="FAILED", kind="sha"):
            return dict(kind=kind, text=text, verdict=verdict, reason="no such commit", location=None)
        claims = [claim(old[:12]), claim(dropped), claim(HEAD[:12]), claim(member), claim(stray[:12]),
                  claim("#3", kind="ref"), claim("x", "UNVERIFIABLE", "quote"), claim(old, "VERIFIED")]
        settled = tp.settle_history(dict(required=True, claims=claims, counts={}, manual=[7], exit=2), record)
        self.assertEqual([row["verdict"] for row in settled["claims"]],
                         ["VERIFIED", "VERIFIED", "FAILED", "FAILED", "FAILED", "FAILED", "UNVERIFIABLE", "VERIFIED"])
        self.assertEqual((settled["claims"][0]["location"], settled["claims"][0]["reason"]), ("train record history", None))
        self.assertEqual((settled["counts"], settled["exit"], settled["manual"]),
                         (dict(VERIFIED=3, FAILED=4, UNVERIFIABLE=1), 2, [7]))
        clean = tp.settle_history(dict(claims=claims[:2], counts={}, manual=[], exit=2), record)
        self.assertEqual((clean["exit"], clean["counts"]["FAILED"], clean["manual"]), (0, 0, []))
        bare = dict(required=True, exit=0, manual=[], counts={})
        self.assertIs(tp.settle_history(bare, {"train": "t"}), bare)


class DraftProvenanceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.storage = Path(folder.name)
        meta, record = {"prs": [1]}, {"train": "t"}
        self.body = ("intro\n<!-- train-metadata:\n" + json.dumps(meta) + "\n-->\n<!-- train-record v1\n"
                     + json.dumps(record) + "\n-->\n")
        self.publication = dict(pr=9, branch="train/x", head=HEAD, record=save_bytes(self.storage, json.dumps(record).encode()))
        self.metadata = save_bytes(self.storage, json.dumps(meta).encode())
        self.bodies = [self.body, self.body]
        self.fetched = HEAD
        self.locator = Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))

    def draft(self, publication=None, env=None):
        bodies = iter(self.bodies)
        read = Mock(side_effect=lambda args: dict(number=9, state="open", draft=True, body=next(bodies),
                    head=dict(ref="train/x", sha=HEAD, repo=dict(full_name="o/r")),
                    base=dict(ref="main", repo=dict(full_name="o/r"))))
        def review(source, number, head, body, run, required):
            run(["/x/provenance-check", "--pr", str(number)], cwd="/c")
            return dict(required=True, exit=0, manual=[], counts={})
        def run(argv, **options):
            if Path(past_interpreter(argv)[0]).name == "provenance-locate":
                return self.locator(argv, **options)
            return subprocess.CompletedProcess(argv, 0, "ok", "")
        checkout = Mock()
        checkout.return_value.__enter__ = Mock(return_value=dict(root="/trusted"))
        checkout.return_value.__exit__ = Mock(return_value=False)
        with patch.object(tp, "review_checkout", checkout), patch.object(tp, "review_provenance", side_effect=review), \
                patch.object(tp, "git", side_effect=lambda root, *a: self.fetched if a[0] == "rev-parse" else ""), \
                patch.dict(tp.os.environ, env or {}, clear=False):
            if env is None:
                tp.os.environ.pop("PROVENANCE_LLM_URL", None)
            return tp.draft_provenance(dict(slug="o/r", branch="main"), publication or self.publication, self.metadata,
                                       self.storage, read=read, run=run)

    def test_measured_checker_output_is_saved_and_an_unavailable_locator_is_recorded_as_not_run(self):
        packet = self.draft()
        self.assertEqual((packet["pr"], packet["head"], packet["candidates"]), (9, HEAD, []))
        self.assertEqual(packet["commands"]["provenance-locate"]["status"], "NOT-RUN")
        self.assertEqual(packet["commands"]["provenance-check"]["exit"], 0)
        self.assertEqual(read_plan(self.storage, packet["body"]).decode(), self.body)
        self.assertEqual(read_plan(self.storage, packet["commands"]["provenance-check"]["stdout"]), b"ok")
        self.locator.assert_not_called()

    def test_a_configured_locator_adds_numbered_candidate_spans_for_its_own_train_only(self):
        found = dict(pr=9, sentences=[dict(id="s1", text="Claim.", candidates=[dict(path="a.py"), dict(path="b.py")])])
        self.locator.return_value = subprocess.CompletedProcess([], 0, json.dumps(found), "")
        packet = self.draft(env={"PROVENANCE_LLM_URL": "http://llm.invalid"})
        self.assertEqual([c["id"] for c in packet["candidates"]], ["s1/1", "s1/2"])
        self.assertEqual(packet["candidates"][0]["sentence"], "Claim.")
        self.assertEqual(packet["commands"]["provenance-locate"]["exit"], 0)
        self.locator.return_value = subprocess.CompletedProcess([], 1, "", "no")
        self.assertEqual(self.draft(env={"PROVENANCE_LLM_URL": "http://llm.invalid"})["candidates"], [])
        self.locator.return_value = subprocess.CompletedProcess([], 0, json.dumps(dict(found, pr=10)), "")
        self.bodies = [self.body, self.body]
        with self.assertRaisesRegex(Refused, "different train"):
            self.draft(env={"PROVENANCE_LLM_URL": "http://llm.invalid"})

    def test_changed_blocks_heads_or_descriptions_invalidate_the_measurement(self):
        self.fetched = "0" * 40
        with self.assertRaisesRegex(ReviewEvidenceChanged, "head changed before provenance"):
            self.draft()
        self.fetched = HEAD
        self.bodies = [self.body, self.body + "edited"]
        with self.assertRaisesRegex(ReviewEvidenceChanged, "changed during provenance verification"):
            self.draft()
        other = save_bytes(self.storage, b'{"x": 1}')
        self.bodies = [self.body, self.body]
        with self.assertRaisesRegex(ReviewEvidenceChanged, "different train-record"):
            self.draft(dict(self.publication, record=other))
        self.bodies = [self.body, self.body]
        self.metadata = other
        with self.assertRaisesRegex(ReviewEvidenceChanged, "different train-metadata"):
            self.draft()

    def test_admission_requires_the_published_pr_stage_and_measured_claims(self):
        state = new_state("o/r")
        packet = dict(pr=9, branch="train/x", head=HEAD, body="b" * 64, report=dict(exit=0, manual=[]))
        job = dict(publication=dict(pr=9, head=HEAD, branch="train/x"), job="train-build", next="assess-train-provenance",
                   state="reserved", provenance="c" * 64)
        state.update(epoch=1, jobs={"slot": job})
        cause = tp.provenance_cause(packet)
        def admit(number=9, stage="train-provenance", cause=cause, **kw):
            return tp.admit_provenance(state, number, stage, cause, 1, slot="slot", evidence="c" * 64, packet=packet)
        self.assertEqual(admit()["evidence"], "c" * 64)
        promotion = dict(job, job="train-promotion", preparation=dict(job))
        state["jobs"]["slot"] = promotion
        self.assertEqual(admit(stage="promotion-provenance")["slot"], "slot")
        for name, change in (("wrong number", dict(number=8)), ("wrong stage", dict(stage="other")),
                             ("wrong cause", dict(cause="train-provenance/x"))):
            with self.subTest(name), self.assertRaisesRegex(Refused, "must identify its published PR"):
                admit(**dict(dict(stage="promotion-provenance"), **change))
        state["jobs"]["slot"] = dict(job, state="complete")
        with self.assertRaisesRegex(Refused, "must identify"):
            admit()
