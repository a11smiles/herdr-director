"""Transfer of retirement archives between owner-private project directories."""
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime.dispatch import Refused, new_state
from kit.runtime.handoff_transport import addresses, incoming, project_key, receive, restore_retirement, transmit


class HandoffTransportTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.key = project_key("o/r")
        self.payload = b"archive bytes"
        self.digest = hashlib.sha256(self.payload).hexdigest()

    def test_addresses_and_receipts_accept_only_exact_identifiers_lengths_and_digests(self):
        for project, digest in (("short", self.digest), (self.key, "XYZ"), (self.key, self.digest.upper())):
            with self.subTest(project=project), self.assertRaisesRegex(Refused, "project identifier and archive digest"):
                addresses(project, digest)
        for size in (0, -1, True, "5", None):
            with self.subTest(size=size), self.assertRaisesRegex(Refused, "positive archive size"):
                receive(self.root, self.key, self.digest, size, io.BytesIO(self.payload))
        refusals = (("truncated", io.BytesIO(self.payload[:-1]), len(self.payload)),
                    ("length or digest", io.BytesIO(self.payload + b"x"), len(self.payload)),
                    ("length or digest", io.BytesIO(b"X" + self.payload[1:]), len(self.payload)))
        for message, stream, size in refusals:
            with self.subTest(message=message), self.assertRaisesRegex(Refused, message):
                receive(self.root, self.key, self.digest, size, stream)
        folder = incoming(self.root, self.key, self.digest).parent
        self.assertEqual(os.listdir(folder), [])
        target = receive(self.root, self.key, self.digest, len(self.payload), io.BytesIO(self.payload))
        self.assertEqual(target.read_bytes(), self.payload)
        self.assertEqual(os.listdir(folder), [self.digest])

    def test_a_registered_projects_archive_is_streamed_only_for_its_own_identifier(self):
        brokers = self.root / "brokers"
        brokers.mkdir()
        witness = self.root / "witness"
        archive = witness.with_suffix(".handoffs")
        archive.mkdir()
        (archive / self.digest).write_bytes(self.payload)
        config = brokers / (self.key + ".json")
        config.write_text(json.dumps(dict(project="o/r", witness=str(witness))))
        config.chmod(0o600)
        out = io.BytesIO()
        transmit(self.root, self.key, self.digest, out)
        self.assertEqual(out.getvalue(), self.payload)
        other = brokers / (project_key("x/y") + ".json")
        other.write_text(json.dumps(dict(project="o/r", witness=str(witness))))
        other.chmod(0o600)
        with self.assertRaisesRegex(Refused, "another registered project"):
            transmit(self.root, project_key("x/y"), self.digest, io.BytesIO())
        with self.assertRaisesRegex(Refused, "project identifier"):
            transmit(self.root, "bad", self.digest, io.BytesIO())

    def test_a_missing_local_archive_needs_a_valid_peer_and_a_complete_ssh_transfer(self):
        cfg = dict(project="o/r", machine="second", witness=str(self.root / "second"))
        state = new_state("o/r")
        state["retirement"] = dict(owner=dict(machine="first"), successor="second")
        record = dict(sha256=self.digest, size=len(self.payload))
        for peer in ("-oProxyCommand=x", "a b", "", 5):
            with self.subTest(peer=peer), self.assertRaisesRegex(Refused, "no SSH destination"):
                restore_retirement(dict(cfg, handoffPeers={"first": peer}), state, record, home=self.root)
        def ssh(content, code):
            def run(argv, **kwargs):
                kwargs["stdout"].write(content)
                return Mock(returncode=code)
            return run
        for content, code in ((self.payload, 3), (self.payload[:-1], 0)):
            with self.subTest(content=content, code=code), \
                    patch("kit.runtime.handoff_transport.subprocess.run", side_effect=ssh(content, code)), \
                    self.assertRaisesRegex(Refused, "archive is unavailable"):
                restore_retirement(cfg, state, record, home=self.root)
        self.assertFalse(incoming(self.root, self.key, self.digest).exists())
