"""Onboarding security review: journal reservations, PR identity, signer anchors and configuration checks."""
import copy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import onboarding_security as security
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict

KEY = "process-journal ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAbc"
OTHER = "process-journal ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIXyz"


class JournalTests(unittest.TestCase):
    def test_signers_reservations_and_journal_races_refuse_unsafe_states(self):
        self.assertEqual(security.signer_rules(KEY + " comment\n" + OTHER), {KEY, OTHER})
        for text, message in (("not a signer", "invalid onboarding journal signer"), ("", "missing onboarding journal signer")):
            with self.subTest(text), self.assertRaisesRegex(Refused, message):
                security.signer_rules(text)
        class Store:
            def __init__(self, state, conflicts=0):
                self.state, self.conflicts, self.writes = state, conflicts, 0
            def read(self):
                return 1, copy.deepcopy(self.state)
            def append(self, parent, state):
                if self.conflicts:
                    self.conflicts -= 1
                    raise Conflict()
                self.state, self.writes = state, self.writes + 1
        with self.assertRaisesRegex(Refused, "requires a commissioned project journal"):
            security.record(Store(None), lambda state: None)
        store = Store(dict(value=0), conflicts=2)
        security.record(store, lambda state: state.update(value=7))
        self.assertEqual((store.state["value"], store.writes), (7, 1))
        with self.assertRaisesRegex(Refused, "changed during onboarding review"):
            security.record(Store(dict(value=0), conflicts=9), lambda state: None)
        state = dict(actions={"done": dict(slot="onboarding/4/base/h1")}, onboardingReviewAttempts={
            "old": dict(machine="m", turns=2, running=False)})
        with self.assertRaisesRegex(Refused, "already exists"):
            security.book(state, "done", "m")
        security.book(state, "k1", "m", budget_key="onboarding/9")
        self.assertEqual(state["onboardingReviewAttempts"]["onboarding/9"]["turns"], 3)
        with self.assertRaisesRegex(Refused, "prior onboarding review is still running"):
            security.book(dict(state, onboardingReviewAttempts={"old": dict(machine="m", turns=2, running=True)}),
                          "k2", "m", budget_key="onboarding/9")
        work = state["onboardingReviewAttempts"]["onboarding/9"]
        with self.assertRaisesRegex(Refused, "another machine owns"):
            security.book(state, "k3", "other", budget_key="onboarding/9")
        work.update(running=False, turns=5)
        with self.assertRaisesRegex(Refused, "five-turn limit"):
            security.book(state, "k4", "m", budget_key="onboarding/9")


class PullTests(unittest.TestCase):
    binding = dict(slug="o/r", branch="main")

    def pull(self, **changes):
        base = dict(number=7, state="open", merged=False, head=dict(sha="h" * 40, repo=dict(full_name="O/R")),
                    base=dict(ref="main", repo=dict(full_name="o/r")), body="")
        return dict(base, **changes)

    def test_only_the_current_open_same_repository_pr_and_unmoved_task_base_are_accepted(self):
        reads = []
        def read(args):
            reads.append(args)
            return dict(object=dict(sha="b" * 40)) if "git/ref" in args[-1] else self.pull()
        self.assertEqual(security.target(self.binding, 7, "h" * 40, read)["number"], 7)
        pulled = security.target(self.binding, 7, "h" * 40, read, base="b" * 40)
        self.assertEqual(pulled["base"]["sha"], "b" * 40)
        with self.assertRaisesRegex(Refused, "base has moved"):
            security.target(self.binding, 7, "h" * 40, read, base="c" * 40)
        for label, change in (("number", dict(number=8)), ("closed", dict(state="closed")), ("merged", dict(merged=True)),
                              ("head", dict(head=dict(sha="x", repo=dict(full_name="o/r")))),
                              ("branch", dict(base=dict(ref="other", repo=dict(full_name="o/r")))),
                              ("fork", dict(head=dict(sha="h" * 40, repo=dict(full_name="fork/r"))))):
            with self.subTest(label), self.assertRaisesRegex(Refused, "current open same-repository PR"):
                security.target(self.binding, 7, "h" * 40, lambda args, change=change: self.pull(**change))
        with patch.object(security.runpy, "run_path", return_value=dict(referenced_task_scope=lambda *a: None)), \
                self.assertRaisesRegex(Refused, "must reference the named open Task"):
            security.task_scope(self.binding, 3, "body", lambda args: {})


class AnchorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        (self.repo / "README").write_text("x")
        self.git("add", "-A")
        self.git("-c", "user.name=F", "-c", "user.email=f@localhost", "commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD")
        self.allowed = self.root / "allowed"
        self.allowed.write_text(KEY + "\n")
        self.cfg = dict(allowedSigners=str(self.allowed))
        self.binding = dict(slug="o/r")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.repo, *args], text=True).strip()

    def commit(self, files, remove=()):
        for name, text in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.git("add", "-A")
        self.git("-c", "user.name=F", "-c", "user.email=f@localhost", "commit", "-qm", "head")
        return self.git("rev-parse", "HEAD")

    def test_task_reviews_need_the_registered_signer_on_both_base_and_head(self):
        head = self.commit({".process/journal.allowed-signers": OTHER + "\n"})
        with self.assertRaisesRegex(Refused, "established project journal signer"):
            security.check_task_anchor(self.repo, self.cfg, self.base, head)
        with self.assertRaisesRegex(Refused, "registered signer on base and head"):
            security.check_task_anchor(self.repo, self.cfg, head, head)
        good = self.commit({".process/journal.allowed-signers": KEY + " renamed\n"})
        security.check_task_anchor(self.repo, self.cfg, good, good)

    def test_onboarding_must_add_exactly_the_signer_anchor_and_a_matching_project_configuration(self):
        config = json.dumps(dict(repository=dict(slug="O/R")))
        anchor = ".process/journal.allowed-signers"
        none = self.commit({"README": "y"})
        with self.assertRaisesRegex(Refused, "must introduce its project journal trust anchor"):
            security.check_install(self.repo, self.binding, self.cfg, self.base, none)
        extra = self.commit({anchor: KEY + "\n", ".process/project.json": config, ".process/extra": "x"})
        with self.assertRaisesRegex(Refused, "two regular project configuration files"):
            security.check_install(self.repo, self.binding, self.cfg, self.base, extra)
        self.git("rm", "-q", ".process/extra")
        self.git("-c", "user.name=F", "-c", "user.email=f@localhost", "commit", "-qm", "tidy")
        self.git("reset", "-q", "--hard", self.base)
        wrong = self.commit({anchor: OTHER + "\n", ".process/project.json": config})
        with self.assertRaisesRegex(Refused, "differs from the registered authority"):
            security.check_install(self.repo, self.binding, self.cfg, self.base, wrong)
        self.git("reset", "-q", "--hard", self.base)
        foreign = self.commit({anchor: KEY + "\n", ".process/project.json": json.dumps(dict(repository=dict(slug="x/y")))})
        with self.assertRaisesRegex(Refused, "names a different repository"):
            security.check_install(self.repo, self.binding, self.cfg, self.base, foreign)
        self.git("reset", "-q", "--hard", self.base)
        head = self.commit({anchor: KEY + "\n", ".process/project.json": config})
        self.assertIsNone(security.check_install(self.repo, self.binding, self.cfg, self.base, head))
