"""A connection the remote refused is tried again, the journal head is shared, and a serving broker waits."""
import json
from pathlib import Path
import runpy
import subprocess
import tempfile
import types
import unittest
from unittest.mock import patch

from kit.runtime import broker_cli, journal, remote_retry, train_source
from kit.runtime.dispatch import Refused


METADATA = Path(journal.__file__).resolve().parents[1]/"scripts"/"pr-metadata.py"
REFUSED = "fatal: unable to access 'https://github.com/o/r/': Failed to connect to github.com port 443 after 40 ms: Couldn't connect to server"
OID = "a"*40


def done(code, stderr="", stdout=""):
    return types.SimpleNamespace(returncode=code, stderr=stderr, stdout=stdout)


class RetryTests(unittest.TestCase):
    def test_a_refused_connection_is_tried_again_until_the_remote_answers(self):
        replies, waits = [done(128, REFUSED), done(128, REFUSED.encode()), done(0, stdout="ok")], []
        result = remote_retry.run(["git"], sleep=waits.append, runner=lambda *a, **k: replies.pop(0))
        self.assertEqual((result.stdout, waits), ("ok", [1, 2]))

    def test_a_refusal_the_remote_itself_gave_is_returned_at_once(self):
        calls = []
        result = remote_retry.run(["git"], sleep=self.fail, runner=lambda *a, **k: calls.append(a) or done(1, "! [rejected] stale info"))
        self.assertEqual((result.returncode, len(calls)), (1, 1))

    def test_a_remote_that_never_answers_is_reported_after_six_tries_over_thirty_seconds(self):
        waits, calls = [], []
        result = remote_retry.run(["git"], sleep=waits.append, runner=lambda *a, **k: calls.append(a) or done(128, REFUSED))
        self.assertEqual((result.returncode, len(calls), sum(waits)), (128, 6, 30))
        self.assertTrue(remote_retry.unreachable(REFUSED))
        self.assertFalse(remote_retry.unreachable("fatal: couldn't find remote ref refs/heads/x"))


    def test_a_connection_that_hangs_is_tried_again_only_as_often_as_allowed(self):
        hung = subprocess.TimeoutExpired(["git"], 15)
        def runner(replies):
            def run(*a, **k):
                reply = replies.pop(0)
                if isinstance(reply, Exception):
                    raise reply
                return reply
            return run
        self.assertEqual(remote_retry.run(["git"], timeouts=2, sleep=lambda _: None, runner=runner([hung, hung, done(0)])).returncode, 0)
        with self.assertRaises(subprocess.TimeoutExpired):
            remote_retry.run(["git"], sleep=lambda _: None, runner=runner([hung, hung, done(0)]))


    def test_a_checked_command_raises_only_after_the_tries_and_odd_error_output_is_not_a_connection(self):
        replies = [done(128, REFUSED), done(1, "fatal: bad revision")]
        with self.assertRaises(subprocess.CalledProcessError) as caught:
            remote_retry.run(["git"], check=True, sleep=lambda _: None, runner=lambda *a, **k: replies.pop(0))
        self.assertEqual((caught.exception.returncode, replies), (1, []))
        self.assertFalse(remote_retry.unreachable(object()))
        self.assertFalse(remote_retry.unreachable(None))


class SharedGitTests(unittest.TestCase):
    def test_an_unreachable_remote_is_not_reported_as_an_unverifiable_source(self):
        with patch.object(remote_retry, "run", return_value=done(128, REFUSED)):
            with self.assertRaisesRegex(train_source.Unreachable, "could not be reached; nothing was decided"):
                train_source.git("/x", "ls-remote", "origin")
        with patch.object(remote_retry, "run", return_value=done(128, "fatal: bad object")):
            with self.assertRaises(Refused) as caught:
                train_source.git("/x", "show", "x")
        self.assertNotIsInstance(caught.exception, train_source.Unreachable)


class JournalHeadTests(unittest.TestCase):
    def journal(self, tmp, replies):
        with patch.object(journal.Journal, "_run", return_value=done(0)):
            book = journal.Journal(Path(tmp)/"cache", "https://github.com/o/r")
        asked = []
        def run(*args, **options):
            asked.append(args[0])
            return replies.pop(0)
        book._run = run
        return book, asked

    def test_readers_of_one_cache_share_a_head_instead_of_asking_the_remote(self):
        with tempfile.TemporaryDirectory() as tmp:
            book, asked = self.journal(tmp, [done(0, stdout=OID+"\trefs/heads/process-state\n")])
            other, other_asked = self.journal(tmp, [])
            self.assertEqual([book.head(), book.head(), other.head()], [OID]*3)
            self.assertEqual((asked, other_asked), (["ls-remote"], []))

    def test_a_shared_head_ends_with_its_time_a_fresh_read_or_another_remote(self):
        with tempfile.TemporaryDirectory() as tmp:
            line = done(0, stdout=OID+"\tr\n")
            book, asked = self.journal(tmp, [line]*4)
            book.head()
            book.head(fresh=True)
            book.forget_head()
            book.head()
            with patch.object(journal.time, "time", return_value=journal.time.time()+journal.SHARE_HEAD+1):
                book.head()
            self.assertEqual(len(asked), 4)
            record = json.loads((Path(tmp)/"cache"/journal.HEAD_RECORD).read_text())
            self.assertEqual(record["remote"], "https://github.com/o/r")
            book.remote = "https://github.com/o/other"
            self.assertIsNone(book._known_head())

    def test_a_local_journal_always_asks_and_an_unreachable_remote_has_its_own_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            book, asked = self.journal(tmp, [done(128, REFUSED)])
            with self.assertRaisesRegex(journal.RemoteUnavailable, "journal remote unavailable"):
                book.head()
            self.assertEqual(journal.Journal(Path(tmp)/"local", str(Path(tmp)/"remote.git")).share_head, 0)

    def test_only_operations_that_reach_the_remote_are_tried_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = journal.Journal(Path(tmp)/"local", str(Path(tmp)/"remote.git"))
            with patch.object(remote_retry, "run", return_value=done(2)) as again:
                self.assertEqual(book._run("ls-remote", "--exit-code", book.remote, journal.REF, check=False).returncode, 2)
                book._run("rev-parse", "--git-dir")
            self.assertEqual(again.call_count, 1)


class BrokerStartTests(unittest.TestCase):
    def test_a_serving_broker_waits_for_its_remote_and_other_operations_report_it(self):
        failures, waits = [journal.RemoteUnavailable("journal remote unavailable")]*2, []
        def serve(rt, args):
            if failures:
                raise failures.pop()
            return "served"
        with patch.object(broker_cli, "BrokerRuntime", lambda args: None), \
                patch.dict(broker_cli.HANDLERS, {"serve": serve, "state": serve}):
            served = broker_cli._run_operation(types.SimpleNamespace(operation="serve"), sleep=waits.append)
            self.assertEqual((served, waits), ("served", [broker_cli.REMOTE_WAIT]*2))
            failures.append(journal.RemoteUnavailable("journal remote unavailable"))
            with self.assertRaises(journal.RemoteUnavailable):
                broker_cli._run_operation(types.SimpleNamespace(operation="state"), sleep=self.fail)


class HostedReadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.script = runpy.run_path(str(METADATA))

    def test_a_read_the_brokers_write_overtook_is_taken_again(self):
        read, script = self.script["signed_project_state"], self.script
        def moved():
            try:
                raise script["JournalMoved"]("journal head changed during hosted validation")
            except ValueError as error:
                raise script["BadInput"]("authenticated principal evidence unavailable or invalid") from error
        outcomes = [moved, moved, lambda: ("b"*40, {"jobs": {}})]
        self.assertEqual(read("o/r", "main", attempt=lambda *_: outcomes.pop(0)(), sleep=lambda _: None), ("b"*40, {"jobs": {}}))

    def test_an_invalid_journal_or_a_journal_that_never_settles_is_still_refused(self):
        read, script = self.script["signed_project_state"], self.script
        calls = []
        def invalid(*_):
            calls.append(1)
            try:
                raise ValueError("invalid journal provenance")
            except ValueError as error:
                raise script["BadInput"]("authenticated principal evidence unavailable or invalid") from error
        with self.assertRaises(script["BadInput"]):
            read("o/r", "main", attempt=invalid, sleep=self.fail)
        self.assertEqual(len(calls), 1)
        def moved(*_):
            calls.append(1)
            try:
                raise script["JournalMoved"]("moved")
            except ValueError as error:
                raise script["BadInput"]("x") from error
        with self.assertRaises(script["BadInput"]):
            read("o/r", "main", attempt=moved, sleep=lambda _: None)
        self.assertEqual(len(calls), 1+script["MOVED_TRIES"])

    def test_gh_and_git_try_a_refused_connection_again(self):
        replies = [done(1, REFUSED.encode()), done(0, b"", b"{}")]
        with patch.object(subprocess, "run", side_effect=lambda *a, **k: replies.pop(0)), \
                patch.object(self.script["time"], "sleep") as wait:
            self.assertEqual(self.script["gh"]("api", "x"), {})
        self.assertEqual(wait.call_count, 1)
