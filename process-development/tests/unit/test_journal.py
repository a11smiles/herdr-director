from pathlib import Path
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from kit.runtime.journal import Journal, Conflict


class JournalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.remote = self.dir / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", str(self.remote)], check=True)
        self.first = Journal(self.dir / "one", str(self.remote))
        self.second = Journal(self.dir / "two", str(self.remote))

    def test_losing_writer_cannot_replace_winning_state(self):
        self.assertEqual(self.first.read(), (None, None))
        initial = self.first.append(None, {"version": 1, "count": 0})
        self.assertEqual(self.second.read(), (initial, {"count": 0, "version": 1}))
        with patch.object(self.second,"_run",wraps=self.second._run) as git:
            self.assertEqual(self.second.read()[0],initial)
            operations=[c.args[0] for c in git.call_args_list]
            self.assertIn("ls-remote",operations)
            self.assertNotIn("fetch",operations)
        winning = self.first.append(initial, {"count": 1, "version": 1})
        with self.assertRaises(Conflict):
            self.second.append(initial, {"count": 2, "version": 1})
        self.assertEqual(self.second.read(), (winning, {"count": 1, "version": 1}))

    def test_broker_cache_under_explicit_only_bare_repository_policy(self):
        with patch.dict(os.environ, GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="safe.bareRepository",
                        GIT_CONFIG_VALUE_0="explicit"):
            journal=Journal(self.dir/"explicit",str(self.remote))
            head=journal.append(None,{"count":1})
            self.assertEqual((head,{"count":1}),journal.read())

    def test_racing_initialization(self):
        self.first.append(None, {"version": 1})
        with self.assertRaises(Conflict):
            self.second.append(None, {"version": 1, "other": True})

    def test_identical_proposals_have_a_single_winner(self):
        initial = self.first.append(None, {"count": 0})
        self.second.read()
        self.first.append(initial, {"count": 1})
        with self.assertRaises(Conflict):
            self.second.append(initial, {"count": 1})

    def test_bad_revision_and_unavailable_store(self):
        with self.assertRaises(ValueError):
            self.first.append("-bad", {})
        with self.assertRaises(RuntimeError):
            Journal(self.dir / "third", str(self.dir / "absent")).read()
