"""Exercise a project forwarder against the installed release and a private Director mailbox."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


def project_suite(installed_case, entries):
    """Use a disposable recording client for checkout-only tests and the real suite for an installed release."""
    if any(os.path.lexists(path) for path in (Path("/run/process-kit/bin/process"), Path.home()/".process/bin/process")):
        return installed_case

    class ForwardingContract(unittest.TestCase):
        def test_forwards_arguments_and_exit_status(self):
            with tempfile.TemporaryDirectory() as home:
                client = Path(home) / ".process/bin/process"
                client.parent.mkdir(parents=True)
                client.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\nexit 23\n')
                client.chmod(0o700)
                for program, args in entries:
                    with self.subTest(program=program.name):
                        command = [sys.executable, "-IB", program] if program.suffix == ".py" else [program]
                        run = subprocess.run([*command, *args], env=dict(os.environ, HOME=home),
                                             capture_output=True, text=True, timeout=10)
                        self.assertEqual(run.stdout.splitlines(), ["entry", program.name, *args])
                        self.assertEqual(run.returncode, 23, run.stderr)
    return ForwardingContract


class ProjectMailbox(unittest.TestCase):
    def invoke(self, entry, args, expected, reply):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inbox, outbox = root / "in", root / "out"
            inbox.mkdir()
            outbox.mkdir()
            env = dict(os.environ, PROCESS_DIRECTOR_REQUESTS=str(inbox), PROCESS_DIRECTOR_REPLIES=str(outbox))
            program = Path(__file__).resolve().parents[1] / entry
            command = [sys.executable, "-IB", program] if entry.endswith(".py") else [program]
            with subprocess.Popen([*command, *args], cwd=root, env=env, text=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
                try:
                    request = inbox / "request"
                    deadline = time.monotonic() + 10
                    while not request.exists() and process.poll() is None and time.monotonic() < deadline:
                        time.sleep(0.01)
                    received = request.exists()
                    if received:
                        packet = json.loads(request.read_bytes())
                        nonce = packet.pop("nonce")
                        self.assertEqual(packet, expected)
                        request.unlink()
                        pending = outbox / "pending"
                        pending.write_text(json.dumps(dict(nonce=nonce, accepted=True, result=reply)))
                        pending.replace(outbox / "response")
                    stdout, stderr = process.communicate(timeout=3)
                    self.assertEqual(process.returncode, 0, stderr)
                    self.assertTrue(received, "project entry did not consult its Director")
                    return json.loads(stdout)
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.communicate()
