"""Registration must establish an append-only GitHub journal before its first signed write."""
import unittest
from pathlib import Path
import runpy

from kit.runtime.dispatch import Refused
from kit.runtime.registration import protect_journal


class JournalProtectionTests(unittest.TestCase):
    def setUp(self):
        self.rules = []
        self.created = []

    def api(self, path, body=None):
        if body is not None:
            self.created.append(body)
            result = dict(body, id=123, source_type="Repository", source="org/project",
                          updated_at="2026-01-01T12:34:56.789Z")
            self.rules.append(result)
            return result
        if path.endswith("/rules/branches/process-state"):
            return [dict(rule, ruleset_id=r["id"]) for r in self.rules for rule in r["rules"]]
        if path.endswith("/rulesets/123"):
            return self.rules[0]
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

    def test_existing_policy_with_bypass_or_unreadable_exemptions_is_refused_without_editing_it(self):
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

    def test_an_existing_effective_project_policy_can_cover_other_branches(self):
        previous = protect_journal("org/project", self.api)
        self.rules[0].update(name="Project branch integrity", conditions={"ref_name":{"include":["~ALL"],"exclude":[]}})
        self.assertEqual(protect_journal("org/project", self.api), previous)
        self.assertEqual(len(self.created), 1)

    def test_repeat_registration_with_a_signed_binding_needs_only_read_access(self):
        previous = protect_journal("org/project", self.api)
        def read_only(path, body=None):
            self.assertIsNone(body)
            result = self.api(path)
            if isinstance(result, dict):
                return {key: value for key, value in result.items() if key != "bypass_actors"}
            return result
        self.assertEqual(protect_journal("org/project", read_only, previous=previous), previous)

    def test_policies_must_be_effective_for_the_exact_branch(self):
        def api(path, body=None):
            return [] if path.endswith("/rules/branches/process-state") else self.api(path, body)
        with self.assertRaises(Refused):
            protect_journal("org/project", api)

    def test_hosted_validation_requires_the_same_effective_policy_the_signer_verified(self):
        tool = runpy.run_path(str(Path(__file__).resolve().parents[2] / "kit/scripts/pr-metadata.py"))
        check = tool["verify_journal_protection"]
        proof = protect_journal("org/project", self.api)
        def read(*args):
            result = self.api(args[-1])
            if isinstance(result, dict):
                return {k:v for k,v in result.items() if k != "bypass_actors"}
            return result
        check("org/project", proof, read)
        check("org/project", dict(proof, updatedAt="2026-01-01T07:34:56.789-05:00"), read)
        for recorded in (None, dict(proof, updatedAt="older")):
            with self.subTest(recorded=recorded), self.assertRaises(ValueError):
                check("org/project", recorded, read)
        self.rules[0]["rules"] = [{"type":"deletion"}]
        with self.assertRaises(ValueError):
            check("org/project", proof, read)
