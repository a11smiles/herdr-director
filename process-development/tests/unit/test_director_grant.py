import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime.broker_cli import prepare_start, write_director_grant
from kit.runtime.cli import director_packet
from kit.runtime.dispatch import Refused
from test_effects import MemoryStore


class DirectorGrantTests(unittest.TestCase):
    def test_an_uncommissioned_project_cannot_issue_a_start_grant(self):
        store = Mock()
        store.read.return_value = (None, None)
        authority = Mock()
        with patch("kit.runtime.broker_cli.verify_director_session"), self.assertRaisesRegex(Refused, "commission project"):
            prepare_start(Path("broker.json"), {"worktree": "/project"}, store, authority, "t42")
        authority.sign.assert_not_called()
        store.append.assert_not_called()

    def test_another_live_directors_owner_cannot_be_displaced_by_preparing_a_grant(self):
        store = MemoryStore()
        owner = dict(machine="first", terminal="t1")
        store.state["owner"] = owner
        authority = Mock()
        cfg = dict(machine="second", worktree="/project")
        with patch("kit.runtime.broker_cli.verify_director_session"), self.assertRaisesRegex(Refused, "existing Director"):
            prepare_start(Path("broker.json"), cfg, store, authority, "t42")
        authority.sign.assert_not_called()
        self.assertEqual((store.tip, store.state["owner"]), (0, owner))

    def test_fresh_start_and_context_recovery_are_bound_to_the_same_registered_terminal(self):
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch)/"broker.json"
            cfg = dict(project="r", worktree=scratch, machine="m", directorSigningKey="fixture")
            store = MemoryStore()
            authority = Mock()
            authority.sign.return_value = "signature"
            with patch("kit.runtime.broker_cli.verify_director_session") as verify, \
                    patch("kit.runtime.broker_cli.time.time", return_value=1000):
                result = prepare_start(path, cfg, store, authority, "t42")
            verify.assert_called_once_with("t42", scratch)
            self.assertEqual(result, dict(terminal="t42", revision=0, expires=1300))
            self.assertIsNone(store.state["owner"])
            filename = hashlib.sha256(b"t42").hexdigest()+".json"
            for operation in ("start", "resume"):
                grant = path.with_suffix("."+operation+"s")/filename
                saved = json.loads(grant.read_text())
                event = saved["request"]
                self.assertEqual((event["operation"],event["terminal"],event["project"],event["machine"]),
                                 (operation,"t42","r","m"))
                authority.verify.assert_any_call(event, "signature", "process-owner")
                self.assertEqual(grant.stat().st_mode & 0o077, 0)
                with patch.dict(os.environ, HC_TERMINAL_ID="t42"), patch("kit.runtime.cli.broker_config", return_value=path):
                    self.assertEqual(director_packet("r", operation), grant.read_bytes())

    def test_the_owner_grant_is_never_written_to_a_shared_directory(self):
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch)/"broker.json"
            public = path.with_suffix(".starts")
            public.mkdir()
            public.chmod(0o755)
            with self.assertRaisesRegex(Refused, "owner-private"):
                write_director_grant(path, dict(directorSigningKey="fixture"), Mock(),
                                     dict(operation="start", terminal="t42"))
            self.assertEqual(list(public.iterdir()), [])
