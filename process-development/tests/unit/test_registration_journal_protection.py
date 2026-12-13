import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import registration
from kit.runtime.dispatch import Refused

SLUG = "Org/Repo"
POLICY_CONDITIONS = {"ref_name": {"include": ["refs/heads/process-state"], "exclude": []}}


class FakeGitHub:
    """An in-memory GitHub rules API recording every call."""

    def __init__(self, rulesets=(), effective=(), details=None, fail_create=False):
        self.rulesets = list(rulesets)
        self.effective = list(effective)
        self.details = dict(details or {})
        self.fail_create = fail_create
        self.calls = []

    def __call__(self, path, body=None):
        self.calls.append((path, body))
        if body is not None:
            if self.fail_create:
                raise Refused("already exists")
            self.rulesets.append(dict(id=5, name=body["name"], source_type="Repository", source=SLUG))
            return {}
        if path.endswith("/rules/branches/process-state"):
            return list(self.effective)
        if path.endswith("/rulesets"):
            return list(self.rulesets)
        return self.details[int(path.rsplit("/", 1)[1])]


def journal_detail(**over):
    detail = dict(source=SLUG.lower(), target="branch", enforcement="active", bypass_actors=[],
                  conditions=POLICY_CONDITIONS, updated_at="2026-01-01")
    detail.update(over)
    return detail


def protection(*types, ruleset=5):
    return [dict(ruleset_id=ruleset, type=kind) for kind in types]


class JournalRulesApiTests(unittest.TestCase):
    def test_github_calls_use_pagination_only_for_listing_endpoints_and_surface_stderr_on_failure(self):
        def reply(stdout="{}", returncode=0, stderr=""):
            return Mock(returncode=returncode, stdout=stdout, stderr=stderr)
        with patch.object(registration.subprocess, "run", return_value=reply('[[{"a":1}],[{"b":2}]]')) as runner:
            self.assertEqual(registration.journal_rules_api("repos/o/r/rulesets"), [{"a": 1}, {"b": 2}])
            self.assertEqual(runner.call_args.args[0], ["gh", "api", "repos/o/r/rulesets", "--paginate", "--slurp"])
            self.assertIsNone(runner.call_args.kwargs["input"])
        for suffix in ("/rules/branches/process-state", "/keys"):
            with patch.object(registration.subprocess, "run", return_value=reply("[[]]")) as runner:
                self.assertEqual(registration.journal_rules_api("repos/o/r" + suffix), [])
                self.assertIn("--slurp", runner.call_args.args[0])
        with patch.object(registration.subprocess, "run", return_value=reply('{"id": 1}')) as runner:
            self.assertEqual(registration.journal_rules_api("repos/o/r/rulesets/1"), {"id": 1})
            self.assertEqual(runner.call_args.args[0], ["gh", "api", "repos/o/r/rulesets/1"])
            self.assertEqual(registration.journal_rules_api("repos/o/r/rulesets", {"name": "x"}), {"id": 1})
            self.assertEqual(runner.call_args.args[0], ["gh", "api", "repos/o/r/rulesets", "--method", "POST", "--input", "-"])
            self.assertEqual(json.loads(runner.call_args.kwargs["input"]), {"name": "x"})
        with patch.object(registration.subprocess, "run", return_value=reply(returncode=1, stderr=" denied \n")):
            with self.assertRaisesRegex(Refused, "unable to verify GitHub journal protection: denied"):
                registration.journal_rules_api("repos/o/r/rulesets")


class ProtectJournalTests(unittest.TestCase):
    def test_a_previous_proof_is_kept_only_while_the_hosted_verifier_still_accepts_it(self):
        verifier = Mock(return_value=None)
        loaded = {"verify_journal_protection": verifier}
        proof = dict(ruleset=5, updatedAt="x")
        with patch.object(registration.runpy, "run_path", return_value=loaded) as loader:
            self.assertEqual(registration.protect_journal(SLUG, FakeGitHub(), previous=proof), proof)
        self.assertTrue(loader.call_args.args[0].endswith("scripts/pr-metadata.py"))
        verifier.assert_called_once()
        self.assertEqual(verifier.call_args.kwargs, dict(require_writer=False))
        verifier.side_effect = ValueError("changed")
        api = FakeGitHub(effective=protection("non_fast_forward", "deletion"), details={5: journal_detail()})
        api.rulesets = []
        with patch.object(registration.runpy, "run_path", return_value=loaded):
            self.assertEqual(registration.protect_journal(SLUG, api, previous=proof),
                             dict(ruleset=5, updatedAt="2026-01-01"))

    def test_an_existing_ruleset_is_adopted_created_or_refused_and_a_previous_proof_is_kept_only_while_verified(self):
        with self.subTest('an existing effective ruleset is adopted'):
            api = FakeGitHub(effective=protection("deletion", ruleset=9) + protection("non_fast_forward", "deletion"),
                             details={5: journal_detail()})
            self.assertEqual(registration.protect_journal(SLUG, api), dict(ruleset=5, updatedAt="2026-01-01"))
            self.assertFalse(any(body for _, body in api.calls))
            # an effective ruleset that is not repository-owned, not active or bypassable is not trusted
            api = FakeGitHub(effective=protection("non_fast_forward", "deletion"), details={5: journal_detail(source="other/repo")})
            api.effective = protection("non_fast_forward", "deletion")
            self.assertEqual(registration.protect_journal(SLUG, api)["ruleset"], 5)
            self.assertEqual(sum(1 for _, body in api.calls if body), 1)  # a foreign ruleset is never adopted
            for name, detail in (("target", journal_detail(target="tag")),
                                 ("enforcement", journal_detail(enforcement="evaluate")),
                                 ("bypass", journal_detail(bypass_actors=[1])), ("stamp", journal_detail(updated_at=""))):
                with self.subTest(name):
                    api = FakeGitHub(effective=protection("non_fast_forward", "deletion"), details={5: detail})
                    with self.assertRaises(Refused):
                        registration.protect_journal(SLUG, api)
                    self.assertEqual(sum(1 for _, body in api.calls if body), 1)
            # a missing ruleset is created with the append-only rules, then its details and effect are verified
            api = FakeGitHub(details={5: journal_detail()})
            original = api.__call__
            def apply(path, body=None):
                result = original(path, body)
                if body is not None:
                    api.effective = protection("non_fast_forward", "deletion")
                return result
            self.assertEqual(registration.protect_journal(SLUG, apply), dict(ruleset=5, updatedAt="2026-01-01"))
            created = next(body for _, body in api.calls if body)
            self.assertEqual(created["rules"], [{"type": "non_fast_forward"}, {"type": "deletion"}])
            self.assertEqual((created["bypass_actors"], created["conditions"]), ([], POLICY_CONDITIONS))
        with self.subTest('unverifiable or ambiguous'):
            existing = lambda ident, **over: dict(id=ident, name="Herdr process journal", source_type="Repository", source=SLUG, **over)
            cases = (
                ("race lost", FakeGitHub(fail_create=True), "already exists"),
                ("ambiguous", FakeGitHub(rulesets=[existing(5), existing(6)]), "one identifiable"),
                ("drift", FakeGitHub(rulesets=[existing(5)], details={5: journal_detail(enforcement="disabled")}),
                 "active, branch-specific"),
                ("not applied", FakeGitHub(rulesets=[existing(5)], details={5: journal_detail()}), "has not applied"),
                ("no revision", FakeGitHub(rulesets=[existing(5)], effective=protection("non_fast_forward", "deletion"),
                                           details={5: journal_detail(updated_at=None)}), "did not identify"),
            )
            for name, api, message in cases:
                with self.subTest(name), self.assertRaisesRegex(Refused, message):
                    registration.protect_journal(SLUG, api)
            # a concurrent creator is accepted when the rule now exists
            racing = FakeGitHub(rulesets=[], effective=protection("non_fast_forward", "deletion"), details={5: journal_detail()})
            def create(path, body=None):
                if body is not None:
                    racing.rulesets.append(existing(5))
                    raise Refused("created elsewhere")
                return racing(path, body)
            self.assertEqual(registration.protect_journal(SLUG, create)["ruleset"], 5)


class ProtectWriterTests(unittest.TestCase):
    bypass = [{"actor_type": "DeployKey", "actor_id": None, "bypass_mode": "always"}]

    def detail(self, **over):
        detail = dict(target="branch", enforcement="active", conditions=POLICY_CONDITIONS, bypass_actors=self.bypass,
                      updated_at="2026-02-02")
        detail.update(over)
        return detail

    def existing(self, ident=5):
        return dict(id=ident, name="Herdr process journal writer", source_type="Repository", source=SLUG.lower())

    def test_the_writer_ruleset_is_created_once_and_must_restrict_updates_to_deploy_keys(self):
        api = FakeGitHub(rulesets=[self.existing()], effective=protection("update"), details={5: self.detail()})
        self.assertEqual(registration.protect_writer(SLUG, api), dict(ruleset=5, updatedAt="2026-02-02"))
        self.assertFalse(any(body for _, body in api.calls))
        api = FakeGitHub(effective=protection("update"), details={5: self.detail()})
        self.assertEqual(registration.protect_writer(SLUG, api)["ruleset"], 5)
        created = next(body for _, body in api.calls if body)
        self.assertEqual((created["rules"], created["bypass_actors"]), ([{"type": "update"}], self.bypass))

    def test_a_drifting_duplicate_or_ineffective_writer_ruleset_is_refused(self):
        for name, api, message in (
                ("duplicate", FakeGitHub(rulesets=[self.existing(5), self.existing(6)]), "expected one"),
                ("lost race", FakeGitHub(fail_create=True), "already exists"),
                ("bypass", FakeGitHub(rulesets=[self.existing()], effective=protection("update"),
                                      details={5: self.detail(bypass_actors=[])}), "restricted to its broker"),
                ("scope", FakeGitHub(rulesets=[self.existing()], effective=protection("update"),
                                     details={5: self.detail(conditions={})}), "restricted to its broker"),
                ("stamp", FakeGitHub(rulesets=[self.existing()], effective=protection("update"),
                                     details={5: self.detail(updated_at="")}), "restricted to its broker"),
                ("not effective", FakeGitHub(rulesets=[self.existing()], effective=protection("deletion"),
                                             details={5: self.detail()}), "restricted to its broker")):
            with self.subTest(name), self.assertRaisesRegex(Refused, message):
                registration.protect_writer(SLUG, api)
        api = FakeGitHub(effective=protection("update"), details={5: self.detail()})
        def racing(path, body=None):
            if body is not None:
                api.rulesets.append(self.existing())
                raise Refused("exists")
            return api(path, body)
        self.assertEqual(registration.protect_writer(SLUG, racing)["ruleset"], 5)


class InstallJournalWriterTests(unittest.TestCase):
    def test_the_machine_key_is_generated_registered_and_proved_writable_through_a_git_probe(self):
        with tempfile.TemporaryDirectory() as scratch:
            cache = Path(scratch) / "cache"
            cache.mkdir()
            journal = Mock(cache=cache)
            journal.writer_transport.return_value = ("ssh://remote", {"E": "1"})
            public = "ssh-ed25519 AAAA comment"
            digest = hashlib.sha256(b"ssh-ed25519 AAAA").hexdigest()
            keys = []
            posted = []
            def api(path, body=None):
                if body is not None:
                    posted.append(body)
                    keys.append(dict(key=body["key"], read_only=False))
                    return {}
                if path.endswith("/keys"):
                    return keys + [dict(key="ssh-rsa BBBB other", read_only=True)]
                return dict(ssh_keys=["ssh-ed25519 HOSTKEY"])
            with patch.object(registration.subprocess, "run") as generate, \
                    patch.object(registration.subprocess, "check_output", return_value=public + "\n"):
                self.assertEqual(registration.install_journal_writer(journal, SLUG, [], api), [digest])
            self.assertEqual(generate.call_args.args[0][:4], ["ssh-keygen", "-q", "-t", "ed25519"])
            self.assertEqual(posted, [dict(title="Herdr journal " + digest[:16], key="ssh-ed25519 AAAA", read_only=False)])
            folder = cache / "process-writer"
            self.assertEqual((folder / "known_hosts").read_text(), "github.com ssh-ed25519 HOSTKEY\n")
            self.assertTrue((folder / "enabled").exists())
            self.assertEqual(folder.stat().st_mode & 0o077, 0)
            journal.writer_transport.assert_called_once_with(commissioning=True)
            journal._run.assert_called_once_with("ls-remote", "ssh://remote", "HEAD", env={"E": "1"})
            # an identity that already exists and is registered is neither regenerated nor registered twice
            (folder / "identity").write_text("key")
            posted.clear()
            with patch.object(registration.subprocess, "run") as generate, \
                    patch.object(registration.subprocess, "check_output", return_value=public):
                registration.install_journal_writer(journal, SLUG, [], api)
            generate.assert_not_called()
            self.assertEqual(posted, [])
            # GitHub accepting the call without listing the key as writable is a refusal
            with patch.object(registration.subprocess, "check_output", return_value="ssh-ed25519 ZZZZ"):
                with self.assertRaisesRegex(Refused, "was not registered by GitHub"):
                    registration.install_journal_writer(journal, SLUG, [], lambda path, body=None: [] if path.endswith("/keys") else {})


if __name__ == "__main__":
    unittest.main()
