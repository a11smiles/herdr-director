"""Callers see a refusal for failed or oversized exchanges and the server polls between requests."""
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from unittest.mock import Mock

from kit.runtime.transport import AgentChannel, MAX_PACKET, Refused, submit

PACKET = {"request": {"operation": "ack"}, "signature": "proof"}


class SubmitTests(unittest.TestCase):
    def serve(self, directory, reply, *, once=True):
        path = Path(directory) / "peer"
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(listener.close)
        listener.bind(str(path))
        listener.listen(1)

        def answer():
            conn, _ = listener.accept()
            with conn:
                conn.makefile("rb").readline()
                conn.sendall(reply)
        thread = threading.Thread(target=answer, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        return path

    def test_oversized_incomplete_or_refused_exchanges_raise_a_refusal(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get("PROCESS_TEST_SHORT")) as tmp:
            with self.assertRaisesRegex(Refused, "request too large"):
                submit(Path(tmp) / "none", {"request": {"operation": "ack"}, "signature": "x" * (MAX_PACKET + 1)})
            with self.assertRaisesRegex(Refused, "reply incomplete"):
                submit(self.serve(tmp, b'{"accepted":true}'), PACKET)
            second = tempfile.mkdtemp(dir=tmp)
            with self.assertRaisesRegex(Refused, "refused signed request"):
                submit(self.serve(second, b'{"accepted":false}\n'), PACKET)
            third = tempfile.mkdtemp(dir=tmp)
            self.assertEqual(submit(self.serve(third, b'{"accepted":true,"result":{"n":1}}\n'), PACKET), {"n": 1})
            with self.assertRaises(ValueError):
                submit(Path(tmp) / "none", {"request": float("nan"), "signature": "x"})


class AgentChannelTests(unittest.TestCase):
    def test_failed_requests_report_not_accepted_and_the_poll_runs_between_requests(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get("PROCESS_TEST_SHORT")) as tmp:
            path = Path(tmp) / "agent"
            polled = []
            failing = Mock(side_effect=OSError("disk"))
            with AgentChannel(path, failing, poll=lambda: polled.append(1)) as server:
                server.service_actions()
                thread = threading.Thread(target=server.handle_request)
                thread.start()
                with self.assertRaisesRegex(Refused, "refused signed request"):
                    submit(path, PACKET)
                thread.join(5)
            failing.assert_called_once_with(PACKET["request"], "proof")
            self.assertEqual(polled, [1])
            self.assertFalse(path.exists())
            quiet = AgentChannel(Path(tmp) / "quiet", failing)
            self.addCleanup(quiet.server_close)
            self.assertIsNone(quiet.service_actions())
            shared = Path(tmp) / "open"
            shared.mkdir(mode=0o755)
            os.chmod(shared, 0o755)
            with self.assertRaisesRegex(Refused, "private supervisor directory"):
                AgentChannel(shared / "agent", failing)
            (Path(tmp) / "plain").write_text("x")
            Path(str(Path(tmp) / "plain") + ".lock").write_text("0/0")
            with self.assertRaisesRegex(Refused, "already occupied"):
                AgentChannel(Path(tmp) / "plain", failing)

    def test_restart_with_another_device_number(self):
        """The socket a broker left behind is taken over after a machine restart changed the device number."""
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            os.chmod(tmp, 0o700)
            path = Path(tmp) / "agent"
            dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            dead.bind(str(path))
            dead.close()
            info = path.lstat()
            Path(str(path) + ".lock").write_text(f"{info.st_dev - 1}/{info.st_ino}")
            server = AgentChannel(path, Mock())
            self.addCleanup(server.server_close)
            self.assertNotEqual(path.lstat().st_ino, 0)
            self.assertEqual(Path(str(path) + ".lock").read_text(), f"{server.identity.st_dev}/{server.identity.st_ino}")
            other = Path(tmp) / "other"
            foreign = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            foreign.bind(str(other))
            foreign.close()
            Path(str(other) + ".lock").write_text(f"{info.st_dev}/{other.lstat().st_ino + 1}")
            with self.assertRaisesRegex(Refused, "already occupied"):
                AgentChannel(other, Mock())


if __name__ == "__main__":
    unittest.main()
