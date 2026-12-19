import io
import json
import socket
from pathlib import Path
import os
import tempfile
import threading
import unittest
from unittest.mock import Mock

from kit.runtime.transport import AgentChannel, MAX_PACKET, Refused, handle_packet, submit


class TransportTests(unittest.TestCase):
    def test_channel_excludes_privileged_operations_and_rejects_incomplete_packets(self):
        apply = Mock()
        for op in ("retire", "state", "serve", "commission-enroll"):
            raw = json.dumps({"request":{"operation":op}, "signature":"sig"}).encode() + b"\n"
            with self.assertRaises(Refused):
                handle_packet(io.BytesIO(raw), apply)
        for raw in (b'{}', b"a" * (MAX_PACKET + 2), b"[]\n"):
            with self.assertRaises(Refused):
                handle_packet(io.BytesIO(raw), apply)
        apply.assert_not_called()

    def test_signed_packet_crosses_socket_and_second_listener_cannot_replace_it(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get("PROCESS_TEST_SHORT")) as tmp:
            path = Path(tmp)/"agent"
            packet = {"request":{"operation":"ack"}, "signature":"proof"}
            apply = Mock(return_value={"receipt":"test"})
            with AgentChannel(path, apply) as server:
                with self.assertRaises(OSError):
                    AgentChannel(path, apply)
                thread = threading.Thread(target=server.handle_request)
                thread.start()
                self.assertEqual(submit(path, packet), {"receipt":"test"})
                thread.join(5)
                apply.assert_called_once_with(packet["request"], "proof")
            self.assertFalse(path.exists())

    def test_only_own_abandoned_socket_can_be_reclaimed(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get("PROCESS_TEST_SHORT")) as tmp:
            path = Path(tmp)/"agent"
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as old:
                old.bind(str(path))
            with self.assertRaises(Refused):
                AgentChannel(path, Mock())
            info = path.stat()
            Path(str(path)+".lock").write_text(f"{info.st_dev}/{info.st_ino}")
            with AgentChannel(path, Mock()):
                self.assertTrue(path.is_socket())
