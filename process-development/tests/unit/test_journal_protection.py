"""Registration must establish an append-only GitHub journal before its first signed write."""
import json
import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.registration import protect_journal


class JournalProtectionTests(unittest.TestCase):
    def setUp(self):
        self.rules = []
        self.created = []

    def api(self, path, body=None):
        if body is not None:
            self.created.append(body)
            result = dict(body, id=123, source_type="Repository", source="org/project")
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

    def test_policies_must_be_effective_for_the_exact_branch(self):
        def api(path, body=None):
            return [] if path.endswith("/rules/branches/process-state") else self.api(path, body)
        with self.assertRaises(Refused):
            protect_journal("org/project", api)
