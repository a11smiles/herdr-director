"""Coaching publication: identity refusals, intent preparation races and PR readback defects."""
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_coaching_publish as published
from kit.runtime.authority import canonical
from kit.runtime.coaching_publish import prepare_publication, publish_review, publish_tree
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from kit.runtime.plans import save_bytes
from test_effects import MemoryStore


class IntentTests(unittest.TestCase):
    job = dict(end=7, reviewedTree="t", assessment="a", qaAssessment="q", lane="Standard")
    writer = dict(inputHead="b" * 40, settledAt=1800000060, target=dict(role="performance-coach", harness="codex"))
    report = dict(sources=[1], delivery=dict(files=["x.md"]))

    def test_the_publisher_identity_and_recorded_writer_are_required(self):
        account = dict(login="fixture", id=42)
        intent = prepare_publication("slot", self.job, self.writer, self.report, lambda args: account)
        self.assertEqual((intent["branch"], intent["author"], intent["attribution"]["agent"]["harness"],
                          intent["attribution"]["agent"]["model"]), ("performance-review-7", "fixture", "codex", "unknown"))
        for label, user in (("login", dict(login="bad login!", id=1)), ("id", dict(login="ok", id=0)),
                            ("type", dict(login="ok", id="7"))):
            with self.subTest(label), self.assertRaisesRegex(Refused, "authenticated GitHub account"):
                prepare_publication("slot", self.job, self.writer, self.report, lambda args, user=user: user)
        for label, writer in (("harness", dict(self.writer, target=dict(role="r", harness="other"))),
                              ("role", dict(self.writer, target=dict(harness="codex"))),
                              ("settled", {k: v for k, v in self.writer.items() if k != "settledAt"})):
            with self.subTest(label), self.assertRaisesRegex(Refused, "recorded writer assignment"):
                prepare_publication("slot", self.job, writer, self.report, lambda args: account)


class PublishReviewTests(unittest.TestCase):
    def test_a_revised_publication_records_its_intent_through_a_busy_journal_and_publishes_once(self):
        store = MemoryStore()
        owner = store.state["owner"] = dict(machine="m", terminal="t")
        store.state["epoch"] = 1
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(machine="m", project=store.state["project"], witness=str(Path(tmp) / "head"), worktree=tmp)
            archive = Path(tmp) / "head.coaching-evidence"
            report = dict(sources=[], delivery=dict(files=["x.md"], patch="p"))
            store.state["actions"]["writer"] = dict(inputHead="b" * 40, settledAt=1800000060,
                                                    target=dict(role="c", harness="claude", model="m"))
            store.state["jobs"] = {"w": dict(state="reviewed", end=3, reviewedTree="t", assessment=save_bytes(archive, canonical(report)),
                                             evidence=save_bytes(archive, canonical(dict(delivery=dict(files=["x.md"])))),
                                             qaAssessment="q", lane="High", action="writer", qaDisposition="approved",
                                             published=dict(pr=9, head="c" * 40, branch="performance-review-3", base="b" * 40))}
            director = SimpleNamespace(cfg=cfg, store=store)
            read = lambda args: dict(login="fixture", id=42)
            self.assertIsNone(publish_review(director, "w", lambda: False, read=read))
            append = store.append
            calls = []
            def busy(base, state):
                calls.append(base)
                if len(calls) == 1:
                    raise Conflict()
                return append(base, state)
            publish = Mock(return_value=dict(pr=9, head="d" * 40))
            with patch.object(store, "append", side_effect=busy), \
                    patch("kit.runtime.coaching_publish.project_binding", return_value=dict(slug=cfg["project"])):
                result = publish_review(director, "w", lambda: True, read=read, publish=publish)
            self.assertEqual(result, dict(pr=9, head="d" * 40))
            intent = publish.call_args.args[1]
            self.assertEqual(intent["previous"]["pr"], 9)
            self.assertEqual(store.state["jobs"]["w"]["state"], "checking-publication")
            self.assertEqual(store.state["jobs"]["w"]["publishedFiles"], ["x.md"])
            store.state["jobs"]["w"]["qaDisposition"] = "revision-required"
            store.state["jobs"]["w"]["state"] = "reviewed"
            with self.assertRaisesRegex(Refused, "requires independent approval"):
                publish_review(director, "w", lambda: True, read=read, publish=publish)
            self.assertEqual(owner["machine"], "m")


class PublishTreeTests(unittest.TestCase):
    setUp = published.CoachingPublicationTests.setUp
    git = published.CoachingPublicationTests.git
    api = published.CoachingPublicationTests.api
    publish = published.CoachingPublicationTests.publish

    def test_publication_identity_ancestry_foreign_branch_and_unreadable_listing_stop_publication(self):
        for base, branch in (("", self.intent["branch"]), (self.intent["base"], "performance-review-0"),
                             (self.intent["base"], "feature/other")):
            with self.subTest(base=base[:3], branch=branch), self.assertRaisesRegex(Refused, "invalid coaching publication identity"):
                publish_tree(self.binding, dict(self.intent, base=base, branch=branch), self.report, self.policy,
                             read=self.api, fence=lambda: None)
        for change in (dict(tree="0" * 40), dict(lane="High")):
            with self.subTest(change), self.assertRaisesRegex(Refused, "tree differs from the signed review"):
                publish_tree(self.binding, dict(self.intent, **change), self.report, self.policy,
                             read=self.api, fence=lambda: None)
        previous = dict(branch="performance-review-9", base=self.intent["base"], head="c" * 40, pr=3)
        with self.assertRaisesRegex(Refused, "does not belong to the original publication"):
            publish_tree(self.binding, dict(self.intent, previous=previous), self.report, self.policy,
                         read=self.api, fence=lambda: None)
        # Nothing was pushed above; now a foreign branch or an unreadable PR listing stops publication.
        self.git("push", "-q", "origin", "HEAD:refs/heads/" + self.intent["branch"])
        with self.assertRaisesRegex(Refused, "branch belongs to a different commit"):
            self.publish()
        self.git("push", "-q", "origin", ":refs/heads/" + self.intent["branch"])
        with self.assertRaisesRegex(Refused, "invalid coaching PR readback"):
            publish_tree(self.binding, self.intent, self.report, self.policy, read=lambda args: dict(rows=[]), fence=lambda: None)

    def test_a_created_pr_that_cannot_be_read_back_is_not_reported_as_published(self):
        posted = []
        def read(args):
            if "GET" in args:
                return []
            posted.append(args)
            return {}
        with self.assertRaisesRegex(Refused, "lacks a verified PR number"):
            publish_tree(self.binding, self.intent, self.report, self.policy, read=read, fence=lambda: None)
        self.assertEqual(len(posted), 1)
