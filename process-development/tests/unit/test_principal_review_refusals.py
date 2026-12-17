import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from kit.runtime.config import project_binding
from kit.runtime.dispatch import Refused, new_state
from kit.runtime.principal_review import (admit_principal, principal_cause, principal_packet, registered_models)
from kit.runtime.pull_review import ReviewEvidenceChanged
from kit.runtime.train_source import git


class RegisteredModelTests(unittest.TestCase):
    def test_the_primary_model_comes_first_without_duplicates_and_blank_alternates_are_refused(self):
        self.assertEqual(registered_models(dict(model="big", alternateModels=["alt", "big", "alt"])), ["big", "alt"])
        self.assertEqual(registered_models(dict(alternateModels=["alt"])), ["alt"])
        self.assertEqual(registered_models(dict(model="")), [])
        # A registration with no principal model at all reviews with the shared defaults of its harness.
        shared = registered_models(dict(harness="claude"))
        self.assertGreaterEqual(len(shared), 2)
        self.assertEqual(len(set(shared)), len(shared))
        self.assertEqual(registered_models(dict(harness="codex")), [])
        self.assertEqual(registered_models(dict(harness="claude", model="big")), ["big"])
        for bad in ("alt", [" "], [3]):
            with self.subTest(bad=bad), self.assertRaisesRegex(Refused, "invalid registered alternate"):
                registered_models(dict(model="big", alternateModels=bad))


class PrincipalEvidenceRefusalTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        git(self.root, "init", "-qb", "main")
        git(self.root, "remote", "add", "origin", self.root.as_uri())
        git(self.root, "config", "user.name", "Fixture")
        git(self.root, "config", "user.email", "fixture@localhost")
        (self.root / ".process").mkdir()
        (self.root / ".process/project.json").write_text(json.dumps(dict(repository=dict(slug="o/r", defaultBranch="main"))))
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "base")
        self.base = git(self.root, "rev-parse", "HEAD")
        git(self.root, "checkout", "-qb", "train/test")
        (self.root / "selected").write_text("selected change")
        git(self.root, "add", "selected")
        git(self.root, "commit", "-qm", "selected")
        self.head = git(self.root, "rev-parse", "HEAD")
        git(self.root, "update-ref", "refs/pull/3/head", self.head)
        git(self.root, "update-ref", "refs/pull/17/head", self.head)
        git(self.root, "checkout", "-q", "main")
        self.binding = project_binding(self.root)
        self.train = dict(pr=17, head=self.head, base=self.base)
        self.selected = [dict(pr=3, head=self.head, risk="R2")]
        self.spec = dict(harness="claude", role="principal-security-architect", model="fixture-principal")
        self.storage = self.root / "matrix"

    def packet(self, *, body='<!-- pr-metadata:\n{"agents":[{"model":"fixture-author"}]}\n-->', number=3, errors=None,
               name="o/r", train=None, spec=None, selected=None):
        pr = dict(number=number, headRefOid=self.head, body=body)
        reply = dict(data=dict(repository=dict(nameWithOwner=name, p3=pr)))
        if errors:
            reply["errors"] = errors
        return principal_packet(self.binding, train or self.train, self.selected if selected is None else selected, spec or self.spec, self.storage,
                                read=Mock(return_value=reply))

    def test_registration_selection_and_hosted_attribution_are_checked_before_any_checkout(self):
        for label, kwargs, message in (
                ("harness", dict(spec=dict(self.spec, harness="other")), "registered principal"),
                ("role", dict(spec=dict(self.spec, role="reviewer")), "registered principal"),
                ("empty", dict(selected=[]), "invalid principal PR selection"),
                ("zero", dict(selected=[dict(pr=0, head="x")]), "invalid principal PR selection"),
                ("errors", dict(errors=[dict(message="x")]), "incomplete principal PR attribution"),
                ("repository", dict(name="other/repo"), "incomplete principal PR attribution")):
            with self.subTest(label), self.assertRaisesRegex(Refused, message):
                self.packet(**kwargs)
        self.assertFalse(self.storage.exists())

    def test_changed_membership_or_unmeasured_authors_refuse_the_independent_review(self):
        marker = lambda value: "<!-- pr-metadata:\n" + json.dumps(value) + "\n-->"
        for label, kwargs, error, message in (
                ("moved train", dict(train=dict(self.train, base="f" * 40)), ReviewEvidenceChanged, "changed"),
                ("other pull", dict(number=4), ReviewEvidenceChanged, "missing from the assembled train"),
                ("no metadata", dict(body="no block"), Refused, "measured PR agent metadata"),
                ("no agents", dict(body=marker(dict(agents="x"))), Refused, "measured PR agent metadata"),
                ("blank model", dict(body=marker(dict(agents=[dict(model=" ")]))), Refused, "unidentified model")):
            with self.subTest(label), self.assertRaisesRegex(error, message):
                self.packet(**kwargs)

    def test_admission_requires_the_measured_train_and_repeats_return_the_same_assignment(self):
        packet = self.packet()
        evidence = "e" * 64
        state = new_state("o/r")
        job = dict(state="reserved", job="train-promotion", promotion=dict(train=self.train),
                   preparation=dict(next="review-principal-evidence", principalEvidence=evidence))
        state.update(epoch=1, jobs={"slot": job})
        def admit(**changes):
            args = dict(slot="slot", evidence=evidence, packet=packet)
            args.update(changes)
            return admit_principal(state, 17, "principal-review", principal_cause(args["packet"]), 1, **args)
        first = admit()
        self.assertEqual((first["slot"], first["pr"], first["head"], first["evidence"]), ("slot", 17, self.head, evidence))
        self.assertEqual(admit()["id"], first["id"])
        job["state"] = "complete"
        with self.assertRaisesRegex(Refused, "does not match the measured train"):
            admit()
        job["state"] = "reserved"
        with self.assertRaisesRegex(Refused, "does not match the measured train"):
            admit(evidence="f" * 64)
        with self.assertRaisesRegex(Refused, "does not match the measured train"):
            admit_principal(state, 17, "principal-review", "principal/other", 1, slot="slot", evidence=evidence, packet=packet)


if __name__ == "__main__":
    unittest.main()
