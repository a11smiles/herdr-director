"""A turn no worker delivered is no turn of a stage's five, and a turn ended as moot is no turn at all.

Live shape: a Task's description rewrite turns stop with no receipt on the Task's `requirement-review` stage; a text correction
of the same Task shares that stage. A stopped turn must not raise the text subject's bound, and a drive that reads an undelivered
turn must not mark a fresh turn launched meanwhile."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
from contextlib import contextmanager
from functools import partial
import io
from unittest.mock import patch

from kit.runtime import prior_work, requirement_drive as drive
from test_description_rewrite import REVISION
from test_description_undelivered import StoppedCase
from test_requirement_undelivered_review import BINDING, ReviewCase

KEY = "480/requirement-review"


class DirectCase(StoppedCase):
    def review(self, subject, digest="d"):
        @contextmanager
        def checkout(binding):
            yield dict(root="/src")
        packet = {subject: 480, "digest": digest * 64, "revision": REVISION, "issues": []}
        with patch("kit.runtime.prior_work.git", return_value=REVISION), \
                patch("kit.runtime.harness.launch_argv", side_effect=lambda harness, role, brief, model: [harness, role, brief]):
            return prior_work.planning_review(self.cfg, self.store, self.binding, packet, lambda: True, lambda: (3, set()),
                                              subject=subject, stage="requirement-review", archive_name="requirement-evidence",
                                              brief="b", report_fields=("bodies", "current"), checkout=checkout, send=self.launch)

    def deliver(self):
        row = self.store.state["actions"][self.store.state["stages"][KEY][-1]]
        row.update(status="settled", disposition="revision-required", settledAt=self.now)


class TextAfterStoppedTurnsTests(DirectCase):
    def test_five_stopped_description_turns_do_not_resolve_a_text_correction_unsent(self):
        for _ in range(5):
            self.pass_()
            self.stop()
            self.now += 1000
        sent = len(self.sent)
        self.assertEqual(self.review("text")["next"], "await-task-text-review")
        self.assertEqual(len(self.sent), sent + 1)


class MootTurnTests(DirectCase):
    def test_a_moot_turn_counts_neither_as_delivered_nor_as_undelivered(self):
        for number in range(5):
            self.review("description", str(number))
            self.stop() if number == 1 else self.deliver()
            self.now += 1000
        self.store.state["actions"][self.store.state["stages"][KEY][1]]["moot"] = "its Requirement is closed"
        self.assertEqual(self.review("description", "5")["next"], "await-task-description-review")
        self.assertEqual(len(self.sent), 6)


class DropTests(ReviewCase):
    def owe(self):
        for _ in range(4):
            self.review()
            self.stop()
            self.now += 1000

    def test_a_drive_marks_only_the_undelivered_turn_it_read_not_a_fresh_one_launched_meanwhile(self):
        self.owe()
        key = "2/requirement-review"
        old = self.store.state["stages"][key][-1]
        self.now += 5000
        self.review()
        fresh = self.store.state["stages"][key][-1]
        self.assertNotEqual(old, fresh)
        drive.drop(self.cfg, self.store, BINDING, lambda: True, key, old)
        actions = self.store.state["actions"]
        self.assertEqual((actions[old].get("moot"), actions[fresh].get("moot")), (None, None))
