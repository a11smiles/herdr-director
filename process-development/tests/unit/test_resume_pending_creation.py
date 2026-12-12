import unittest
from unittest.mock import Mock, patch

from kit.runtime.resume_sources import observe_creations


class ResumePendingCreationTests(unittest.TestCase):
    def setUp(self):
        self.state = {"epoch": 1, "owner": {"terminal": "own"}, "pendingTaskCreates": {"7": {"title": "Task"}}}
        self.store = Mock()
        self.store.read.return_value = ("commit", self.state)

    def test_resuming_owner_reconciles_the_existing_creation_receipt_or_leaves_verification_pending(self):
        with patch("kit.runtime.task_create.complete_create", return_value={"number": 23}) as finish:
            decision = observe_creations({}, self.store, {}, self.state, lambda: True)
        self.assertEqual(decision["7"]["issue"], 23)
        self.assertEqual(finish.call_args.args[3], 7)
        self.assertTrue(finish.call_args.args[4]())
        # An unavailable creation receipt leaves verification pending.
        with patch("kit.runtime.task_create.complete_create", side_effect=OSError("unavailable")):
            decision = observe_creations({}, self.store, {}, self.state, lambda: True)
        self.assertEqual(decision, {"7": {"next": "verify-creation"}})

    def test_superseded_or_disabled_director_only_observes_pending_creation(self):
        for current, enabled in ((dict(self.state, epoch=2), True), (self.state, False)):
            with self.subTest(enabled=enabled), patch("kit.runtime.task_create.complete_create") as finish, \
                    patch("kit.runtime.task_create.observed", return_value=23):
                self.store.read.return_value = ("commit", current)
                decision = observe_creations({}, self.store, {}, self.state, lambda: enabled)
                self.assertEqual(decision, {"7": {"next": "verify-creation", "observed": 23}})
                finish.assert_not_called()
