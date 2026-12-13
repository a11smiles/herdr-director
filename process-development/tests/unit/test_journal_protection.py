"""Registration must establish an append-only GitHub journal before its first signed write."""
import unittest
from pathlib import Path
import runpy
import tempfile
from unittest.mock import patch

from kit.runtime.dispatch import Refused
from kit.runtime.journal import Journal
from kit.runtime.registration import install_journal_writer, protect_journal, protect_writer


class JournalProtectionTests(unittest.TestCase):
    def test_journal_protection_is_append_only_effective_for_the_exact_branch_and_verified_by_the_hosted_check(self):
        with self.subTest('github fast forward requires the broker writer and keeps append-only policy'):
            proof = protect_journal("org/project", self.api)
            writer = protect_writer("org/project", self.api)
            self.assertEqual(self.created[0]["bypass_actors"], [])
            self.assertEqual(self.created[1]["rules"], [{"type":"update"}])
            self.assertEqual(self.created[1]["conditions"], self.created[0]["conditions"])
            self.assertEqual(self.created[1]["bypass_actors"],
                             [{"actor_id":None, "actor_type":"DeployKey", "bypass_mode":"always"}])
            self.assertNotEqual(proof["ruleset"], writer["ruleset"])
            self.assertEqual(protect_writer("org/project", self.api), writer)
            check = runpy.run_path(str(Path(__file__).resolve().parents[2] / "kit/scripts/pr-metadata.py"))["verify_journal_protection"]
            check("org/project", dict(proof, writer=writer), self.api)
            self.rules[1]["bypass_actors"].append({"actor_type":"RepositoryRole","actor_id":5,"bypass_mode":"always"})
            with self.assertRaises(Refused):
                protect_writer("org/project", self.api)
            with self.assertRaises(ValueError):
                check("org/project", dict(proof, writer=writer), self.api)
        with self.subTest('an existing policy with bypass or unreadable exemptions is refused without editing it'):
            self.setUp()
            protect_journal("org/project", self.api)
            for bypass in ([{"actor_type": "RepositoryRole"}], None):
                with self.subTest(bypass=bypass):
                    if bypass is None:
                        self.rules[0].pop("bypass_actors", None)
                    else:
                        self.rules[0]["bypass_actors"] = bypass
                    with self.assertRaises(Refused):
                        protect_journal("org/project", self.api)
            self.assertEqual(len(self.created), 1)
        with self.subTest('an existing effective project policy can cover other branches'):
            self.setUp()
            previous = protect_journal("org/project", self.api)
            self.rules[0].update(name="Project branch integrity", conditions={"ref_name":{"include":["~ALL"],"exclude":[]}})
            self.assertEqual(protect_journal("org/project", self.api), previous)
            self.assertEqual(len(self.created), 1)
        with self.subTest('a repeat registration with a signed binding needs only read access'):
            self.setUp()
            previous = protect_journal("org/project", self.api)
            def read_only(path, body=None):
                self.assertIsNone(body)
                result = self.api(path)
                if isinstance(result, dict):
                    return {key: value for key, value in result.items() if key != "bypass_actors"}
                return result
            self.assertEqual(protect_journal("org/project", read_only, previous=previous), previous)
        with self.subTest('policies must be effective for the exact branch'):
            self.setUp()
            def api(path, body=None):
                return [] if path.endswith("/rules/branches/process-state") else self.api(path, body)
            with self.assertRaises(Refused):
                protect_journal("org/project", api)

    def test_enrollment_keeps_other_deploy_credentials_out_of_the_writer_role(self):
        keys = []
        def api(path, body=None):
            if path == "meta":
                return {"ssh_keys": ["ssh-ed25519 fixture"]}
            self.assertEqual(path, "repos/org/project/keys")
            if body:
                keys.append(body)
            return keys
        with tempfile.TemporaryDirectory() as directory:
            journal = Journal(Path(directory)/"path with spaces", "https://github.com/org/project.git")
            self.assertEqual(journal.writer_transport(), (journal.remote, None))
            local = Journal(Path(directory)/"local cache", directory)
            with self.assertRaisesRegex(ValueError, "requires a GitHub repository"):
                local.writer_transport(commissioning=True)
            with patch.object(journal, "_run") as probe:
                allowed = install_journal_writer(journal, "org/project", [], api)
                self.assertEqual(install_journal_writer(journal, "org/project", allowed, api), allowed)
                self.assertEqual(len(keys), 1)
                address, env = journal.writer_transport()
                self.assertEqual(address, "ssh://git@ssh.github.com:443/org/project.git")
                self.assertIn("IdentityAgent=none", env["GIT_SSH_COMMAND"])
                probe.assert_called_with("ls-remote", address, "HEAD", env=env)
                keys.append({"key":"ssh-ed25519 second-writer", "read_only":False})
                keys.append({"key":"ssh-ed25519 reader", "read_only":True})
                writers = install_journal_writer(journal, "org/project", allowed, api)
                self.assertEqual(len(writers), 2)
                self.assertTrue(set(allowed).issubset(writers))
                keys.pop(1)
                self.assertEqual(install_journal_writer(journal, "org/project", writers, api), allowed)

    def test_legacy_proof_requires_the_legacy_trusted_anchor(self):
        proof = protect_journal("org/project", self.api)
        tool = runpy.run_path(str(Path(__file__).resolve().parents[2] / "kit/scripts/pr-metadata.py"))
        check = tool["verify_journal_protection"]
        with self.assertRaisesRegex(ValueError, "writer"):
            check("org/project", proof, self.api)
        check("org/project", proof, self.api, require_writer=False)

    def test_first_writer_is_not_enabled_if_the_repository_only_confirms_read_access(self):
        keys = []
        def api(path, body=None):
            self.assertEqual(path, "repos/org/project/keys")
            if body:
                keys.append(dict(body, read_only=True))
            return keys
        with tempfile.TemporaryDirectory() as directory:
            journal = Journal(directory, "https://github.com/org/project.git")
            with patch.object(journal, "_run") as probe, self.assertRaisesRegex(Refused, "write credential"):
                install_journal_writer(journal, "org/project", [], api)
            probe.assert_not_called()
            self.assertFalse((journal.cache/"process-writer/enabled").exists())

    def setUp(self):
        self.rules = []
        self.created = []

    def api(self, path, body=None):
        if body is not None:
            self.created.append(body)
            result = dict(body, id=123 + len(self.rules), source_type="Repository", source="org/project",
                          updated_at="2026-01-01T12:34:56.789Z")
            self.rules.append(result)
            return result
        if path.endswith("/rules/branches/process-state"):
            return [dict(rule, ruleset_id=r["id"]) for r in self.rules for rule in r["rules"]]
        if "/rulesets/" in path:
            return next(rule for rule in self.rules if rule["id"] == int(path.split("/")[-1]))
        return list(self.rules)

    def test_first_registration_protects_only_the_journal_and_reuses_the_verified_rule(self):
        protect_journal("org/project", self.api)
        protect_journal("org/project", self.api)
        self.assertEqual(len(self.created), 1)
        rule = self.created[0]
        self.assertEqual(rule["conditions"], {"ref_name": {"include": ["refs/heads/process-state"], "exclude": []}})
        self.assertEqual(rule["enforcement"], "active")
        self.assertEqual(rule["bypass_actors"], [])
        self.assertEqual({row["type"] for row in rule["rules"]}, {"non_fast_forward", "deletion"})

    def test_hosted_validation_requires_the_same_effective_policy_the_signer_verified(self):
        tool = runpy.run_path(str(Path(__file__).resolve().parents[2] / "kit/scripts/pr-metadata.py"))
        check = tool["verify_journal_protection"]
        proof = protect_journal("org/project", self.api)
        def read(*args):
            result = self.api(args[-1])
            if isinstance(result, dict):
                return {k:v for k,v in result.items() if k != "bypass_actors"}
            return result
        check("org/project", proof, read, require_writer=False)
        check("org/project", dict(proof, updatedAt="2026-01-01T07:34:56.789-05:00"), read, require_writer=False)
        for recorded in (None, dict(proof, updatedAt="older")):
            with self.subTest(recorded=recorded), self.assertRaises(ValueError):
                check("org/project", recorded, read)
        self.rules[0]["rules"] = [{"type":"deletion"}]
        with self.assertRaises(ValueError):
            check("org/project", proof, read)
