import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import worker_identity
from kit.runtime.worker_identity import (IdentityUnavailable, bind, current, director_environment, resolve, say,
                                         selection, session_variables, signed_in, supervisor_variables)


class Store:
    def __init__(self, terminal="t1"):
        self.terminal = terminal

    def read(self):
        return "tip", {"owner": {"terminal": self.terminal}}


def herdr(tmp, repos, identities):
    home = Path(tmp)/"herdr"
    (home/"director").mkdir(parents=True, exist_ok=True)
    (home/"director/config.json").write_text(json.dumps({"repos": repos, "identities": identities}))
    return {"project": "Owner/App", "installedHerdr": str(home)}


def account(tmp, name="account"):
    folder = Path(tmp)/name
    folder.mkdir()
    (folder/".claude.json").write_text(json.dumps({"oauthAccount": {"emailAddress": "a@example.test"}}))
    return str(folder)


def terminal(argv):
    def run(args, **_):
        return subprocess.CompletedProcess(args, 0, json.dumps({"argv": argv}), "")
    return run


class SelectionTests(unittest.TestCase):
    def test_the_repository_selection_resolves_to_its_identity_folder_whatever_the_case_of_its_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = herdr(tmp, [{"repo": "other/one"}, {"repo": "owner/app", "identity": "second"}],
                        [{"key": "second", "name": "Second", "configDir": "~/.claude-second"}])
            key, folder = selection(cfg)
            self.assertEqual((key, folder), ("second", str(Path.home()/".claude-second")))

    def test_a_repository_with_no_selection_or_no_entry_is_the_default_account(self):
        with tempfile.TemporaryDirectory() as tmp:
            identities = [{"key": "second", "configDir": "/x"}]
            self.assertEqual(selection(herdr(tmp, [{"repo": "Owner/App"}], identities)), (None, None))
            self.assertEqual(selection(herdr(tmp, [{"repo": "other/one", "identity": "second"}], identities)), (None, None))

    def test_a_selected_identity_the_configuration_does_not_define_is_unavailable_and_a_bad_file_is_unreadable(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = herdr(tmp, [{"repo": "Owner/App", "identity": "gone"}], [{"key": "second", "configDir": "/x"}])
            with self.assertRaisesRegex(IdentityUnavailable, "'gone'"):
                selection(cfg)
            (Path(cfg["installedHerdr"])/"director/config.json").write_text("{")
            with self.assertRaises(ValueError) as caught:
                selection(cfg)
            self.assertNotIsInstance(caught.exception, IdentityUnavailable)


class ObservationTests(unittest.TestCase):
    def test_the_director_terminal_shows_the_account_it_was_started_as(self):
        argv = ["/bin/zsh", "-lic", '"$@"', "env", "CLAUDE_CONFIG_DIR=/a/b", "DIRECTOR_IDENTITY=second", "claude"]
        self.assertEqual(director_environment({}, Store(), run=terminal(argv)), ("second", "/a/b"))
        self.assertEqual(director_environment({}, Store(), run=terminal(["claude"])), (None, None))

    def test_an_unreadable_director_terminal_tells_nothing(self):
        def broken(args, **_):
            raise subprocess.CalledProcessError(1, args)
        self.assertIsNone(director_environment({}, Store(), run=broken))
        self.assertIsNone(director_environment({}, Store(None), run=terminal(["claude"])))
        self.assertIsNone(director_environment({}, None, run=terminal(["claude"])))

    def test_a_folder_is_signed_in_by_its_account_record_its_credential_file_or_its_keychain_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []
            def keychain(args, **_):
                calls.append(args)
                return subprocess.CompletedProcess(args, 0 if args[-1].endswith(found) else 44, b"", b"")
            found = "-none"
            self.assertTrue(signed_in(account(tmp), run=keychain, platform="darwin"))
            bare = Path(tmp)/"bare"
            bare.mkdir()
            self.assertFalse(signed_in(str(bare), run=keychain, platform="darwin"))
            self.assertFalse(signed_in(str(bare), run=keychain, platform="linux"))
            self.assertFalse(signed_in(str(Path(tmp)/"missing"), run=keychain, platform="darwin"))
            self.assertFalse(signed_in("relative", run=keychain, platform="darwin"))
            found = calls[-1][-1][-8:]
            self.assertTrue(signed_in(str(bare), run=keychain, platform="darwin"))
            self.assertNotIn("-w", calls[-1])
            (bare/".credentials.json").write_text("{}")
            self.assertTrue(signed_in(str(bare), run=keychain, platform="linux"))


class ResolveTests(unittest.TestCase):
    def setUp(self):
        worker_identity._said.clear()
        self.addCleanup(bind, None)

    def test_the_configuration_decides_and_a_changed_selection_reaches_the_next_launch(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = account(tmp)
            cfg = herdr(tmp, [{"repo": "Owner/App", "identity": "second"}], [{"key": "second", "configDir": folder}])
            wrong = terminal(["env", "CLAUDE_CONFIG_DIR=/elsewhere", "claude"])
            self.assertEqual(resolve(cfg, Store(), run=wrong), ("second", folder))
            herdr(tmp, [{"repo": "Owner/App"}], [{"key": "second", "configDir": folder}])
            self.assertEqual(resolve(cfg, Store(), run=wrong), (None, None))

    def test_a_selected_account_that_is_not_signed_in_stops_the_launch_and_no_other_account_stands_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = herdr(tmp, [{"repo": "Owner/App", "identity": "second"}],
                        [{"key": "second", "configDir": str(Path(tmp)/"missing")}])
            with self.assertRaisesRegex(IdentityUnavailable, "not a signed-in Claude config folder"):
                resolve(cfg, Store(), run=terminal(["claude"]), check=lambda folder: False)
            bind(cfg, Store())
            log = io.StringIO()
            with patch("sys.stderr", log):
                for _ in range(2):
                    with self.assertRaises(IdentityUnavailable):
                        current(check=lambda folder: False)
            self.assertEqual(log.getvalue().count("Claude worker launch refused"), 1)

    def test_an_unreadable_configuration_falls_back_to_the_director_terminal_then_to_the_inherited_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = account(tmp)
            cfg = {"project": "Owner/App", "installedHerdr": str(Path(tmp)/"absent")}
            seen = terminal(["env", "CLAUDE_CONFIG_DIR="+folder, "DIRECTOR_IDENTITY=second", "claude"])
            self.assertEqual(resolve(cfg, Store(), run=seen), ("second", folder))
            self.assertEqual(resolve(cfg, Store(), run=terminal(["claude"])), (None, None))
            log = io.StringIO()
            with patch("sys.stderr", log):
                self.assertIsNone(resolve(cfg, None, run=seen))
            self.assertIn("unknown", log.getvalue())


class VariableTests(unittest.TestCase):
    def setUp(self):
        worker_identity._said.clear()
        self.addCleanup(bind, None)

    def test_a_claude_supervisor_starts_in_the_selected_credential_scope_and_other_harnesses_are_left_alone(self):
        chosen = lambda: ("second", "/a/b")
        self.assertEqual(supervisor_variables("claude", found=chosen),
                         ["CLAUDE_CONFIG_DIR=/a/b", "CLAUDE_SECURESTORAGE_CONFIG_DIR=/a/b", "DIRECTOR_IDENTITY=second"])
        self.assertEqual(supervisor_variables("claude", found=lambda: (None, None)), ["CLAUDE_SECURESTORAGE_CONFIG_DIR="])
        self.assertEqual(supervisor_variables("claude", found=lambda: None), [])
        self.assertEqual(supervisor_variables("codex", found=chosen), [])

    def test_a_direct_claude_call_runs_in_the_selected_config_folder(self):
        self.assertEqual(session_variables("claude", found=lambda: ("second", "/a/b")),
                         {"CLAUDE_CONFIG_DIR": "/a/b", "DIRECTOR_IDENTITY": "second"})
        self.assertEqual(session_variables("claude", found=lambda: (None, None)), {})
        self.assertEqual(session_variables("claude", found=lambda: None), {})
        self.assertEqual(session_variables("codex", found=lambda: ("second", "/a/b")), {})

    def test_an_unbound_process_adds_nothing_and_a_bound_one_follows_its_project(self):
        self.assertIsNone(current())
        with tempfile.TemporaryDirectory() as tmp:
            folder = account(tmp)
            bind(herdr(tmp, [{"repo": "Owner/App", "identity": "second"}], [{"key": "second", "configDir": folder}]))
            self.assertEqual(current(), ("second", folder))
            bind(None)
            self.assertIsNone(current())

    def test_a_hosted_claude_launch_carries_the_selected_account_and_a_codex_launch_does_not(self):
        from kit.runtime.hosted_worker import governed_command
        from kit.runtime.update import export_worker_payload
        from kit.runtime.worker import worker_argv
        image = "sha256:"+"a"*64
        with tempfile.TemporaryDirectory() as tmp:
            folder = account(tmp)
            bind(herdr(tmp, [{"repo": "Owner/App", "identity": "second"}], [{"key": "second", "configDir": folder}]))
            kit = export_worker_payload(Path(worker_identity.__file__).resolve().parents[1], Path(tmp)/"worker-kit")
            grant = Path(tmp)/"grant"
            grant.mkdir()
            for harness in ("claude", "codex"):
                worker = worker_argv(image, [harness, "--", "Brief"], terminal=True)
                pos = worker.index(image)
                worker[pos:pos] = ["--mount", f"type=bind,source={kit},target=/run/process-kit,readonly"]
                (grant/"hosted-brief.txt").unlink(missing_ok=True)
                command = governed_command({"harness": harness, "hostedWorker": True}, worker, image, grant)
                if harness == "claude":
                    self.assertEqual(command[:4], ["/usr/bin/env", "CLAUDE_CONFIG_DIR="+folder,
                                                   "CLAUDE_SECURESTORAGE_CONFIG_DIR="+folder, "DIRECTOR_IDENTITY=second"])
                    self.assertTrue(Path(command[6]).samefile(kit/"runtime/hosted_worker.py"))
                else:
                    self.assertNotIn("CLAUDE_SECURESTORAGE_CONFIG_DIR="+folder, command)

    def test_one_reason_is_said_once_until_ten_minutes_pass(self):
        out, now = io.StringIO(), [100.0]
        self.assertTrue(say("reason", clock=lambda: now[0], out=out))
        self.assertFalse(say("reason", clock=lambda: now[0], out=out))
        now[0] += 601
        self.assertTrue(say("reason", clock=lambda: now[0], out=out))
        self.assertEqual(out.getvalue().count("reason"), 2)


if __name__ == "__main__":
    unittest.main()
