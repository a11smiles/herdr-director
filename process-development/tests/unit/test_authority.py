from pathlib import Path
import subprocess
import tempfile
import unittest
from kit.runtime.authority import Authority, InvalidSignature


class AuthorityTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.key = self.root / "principal"
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.key)],
            check=True,
        )
        trust = self.root / "allowed_signers"
        trust.write_text("owner " + self.key.with_suffix(".pub").read_text())
        self.authority = Authority(trust)
        self.event = {
            "project": "repo",
            "issue": 3016,
            "actor": "governor",
            "result": "resolved",
            "action": "abc",
        }

    def test_verify_independent_of_dictionary_order(self):
        signature = self.authority.sign(self.event, self.key)
        self.authority.verify(
            dict(reversed(list(self.event.items()))), signature, "owner"
        )

    def test_refuse_mutation_wrong_principal_and_malformed_signature(self):
        signature = self.authority.sign(self.event, self.key)
        for event, sig, actor in [
            (dict(self.event, project="different"), signature, "owner"),
            (self.event, signature, "worker"),
            (self.event, "bad", "owner"),
        ]:
            with self.assertRaises(InvalidSignature):
                self.authority.verify(event, sig, actor)

    def test_signature_size_and_encoding_are_refused_before_verification(self):
        for signature, message in [(None, "size"), (b"bytes", "size"), ("x" * 16385, "size"), ("caf\u00e9", "encoding")]:
            with self.subTest(signature=repr(signature)[:12]):
                with self.assertRaisesRegex(InvalidSignature, message):
                    self.authority.verify(self.event, signature, "owner")
