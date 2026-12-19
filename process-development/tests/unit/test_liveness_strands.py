"""Liveness cases for strands the gate audit named: each runs the process's own code pass after pass with nobody
acting and fails while the Task (or what it waits on) can never move."""
from contextlib import nullcontext
from copy import deepcopy
import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime import analyst
from kit.runtime.authority import canonical
from kit.runtime.plans import save_bytes
from test_effects import MemoryStore


class RequirementReviewOfANewWrittenState(unittest.TestCase):
    """Requirement #32 as it stood: five answered reviews of five earlier written states, a Task delivered since,
    two Tasks the process filed in another iteration and no slot left for them. Passes with nobody acting."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        subprocess.run(["git", "init", "-q", self.root], check=True)
        subprocess.run(["git", "-C", self.root, "-c", "user.name=F", "-c", "user.email=f@example.invalid",
                        "commit", "--allow-empty", "-qm", "fixture"], check=True)
        self.store = MemoryStore()
        self.store.state.update(project="r", owner=dict(machine="m", terminal="t1"), epoch=1)
        self.cfg = dict(witness=str(self.root / "head"), project="r", machine="m",
                        targets={"requirement-review": dict(harness="codex", role="business-analyst", model="fixture-model")})
        self.context = dict(
            repository="r", requirement=dict(number=32, criteria=["Return the result."]), feature=dict(number=1), questions=[],
            tasks=[dict(number=n, state="open", criteria=["Implement."], dependencies=[]) for n in (601, 619)],
            size=dict(ready=False, proposedCount=2, otherIteration=[619], iteration="i"),
            capacity=dict(fits=False, availableSlots=0, additionalTasks=[619], durationDays=14))
        self.archive = self.root / "head.requirement-evidence"
        for turn in range(1, 6):
            key, digest = "a%d" % turn, "%064x" % turn
            self.seed(key, digest, turn, cause="requirement/" + digest + ("/after/a%d" % (turn - 1) if turn > 1 else ""),
                      assessment=self.report(digest))
        self.said = []

    def report(self, digest):
        return save_bytes(self.archive, canonical(dict(
            digest=digest, questions=[], gaps=[], outcomes=[dict(issue=n, results=["Return the result."]) for n in (32, 601, 619)],
            criteria=[dict(criterion=1, expected="The result is returned.", implementation=[dict(task=601, criterion=1)],
                           verification=[dict(task=619, criterion=1)], existing=dict(implementation=[], verification=[]))])))

    def seed(self, key, digest, ordinal, **row):
        self.store.state["actions"][key] = dict(
            dict(id=key, issue=32, stage="requirement-review", status="settled", disposition="approved", epoch=1, ordinal=ordinal,
                 contextDigest=digest, transport="send-claimed", terminal="t" + key, cause="requirement/" + digest + "/after/" + key,
                 evidence=save_bytes(self.archive, canonical(dict(context=dict(self.context, digest=digest), head="h")))), **row)
        self.store.state["stages"].setdefault("32/requirement-review", []).append(key)

    def observe(self, *_):
        return dict(deepcopy(self.context), digest=hashlib.sha256(canonical(self.context)).hexdigest())

    def passes(self, count=3):
        sent = []
        def send(cfg, store, enabled, source, head, spec, command, files, row, **how):
            sent.append(row["id"])
            return "t9"
        return [analyst.assess(self.cfg, self.store, dict(slug="r", root=str(self.root)), 32, lambda: True, lambda: (3, []),
                               observe=self.observe, checkout=lambda _: nullcontext(dict(root=str(self.root))), send=send,
                               comment=lambda issue, text: self.said.append((issue, text)))
                for _ in range(count)], sent

    def test_the_state_written_since_is_reviewed_and_its_size_is_said_once_and_holds_nothing(self):
        results, sent = self.passes()
        self.assertEqual([found["next"] for found in results], ["await-requirement-review"] * 3)
        self.assertIn("Requirement #32: its review %s is out" % sent[0][:12], results[0]["waits"])
        row = self.store.state["actions"][sent[0]]
        self.assertEqual((len(sent), row["ordinal"], row["contextDigest"]), (1, 1, self.observe()["digest"]))
        # The reviewer answers: no gap. What the process measures about size and placement is advice, said once.
        row.update(status="settled", disposition="approved", assessment=self.report(row["contextDigest"]))
        results, again = self.passes()
        self.assertEqual(([found["next"] for found in results], again), (["ready"] * 3, []))
        self.assertEqual([found["gaps"] for found in results], [[]] * 3)
        (issue, text), = self.said
        self.assertEqual(issue, 32)
        for words in ("Program manager: ", "Iteration has 0 available Task slots for 1 additional Tasks",
                      "Requirement sizing failed (2 Tasks, other iteration [619])", "splits, moves and closes none of them",
                      "<!-- process-requirement-advisory:"):
            self.assertIn(words, text)
        self.assertEqual(len(self.store.state["requirementAdvisories"]["32"]["lines"]), 2)

    def test_five_reviews_of_the_present_text_without_a_verdict_end_them_and_ask_the_owner_once(self):
        digest = self.observe()["digest"]
        for turn in range(1, 6):
            self.seed("b%d" % turn, digest, turn, disposition="interrupted")
        results, sent = self.passes()
        self.assertEqual(([found["next"] for found in results], sent), (["resolve-requirement-review"] * 3, []))
        self.assertIn("five reviews of its present text ended without a verdict; its owner is asked", results[0]["waits"])
        self.assertEqual([row["action"] for row in self.store.state["questions"].values()], ["requirement-review/32"])


