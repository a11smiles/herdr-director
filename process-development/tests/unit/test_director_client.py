import json
import subprocess
import unittest
from unittest.mock import patch

from kit.runtime import director_client
from kit.runtime.dispatch import Refused


class DirectorClientTests(unittest.TestCase):
    def test_session_lookup_returns_the_packaged_clients_receipt(self):
        receipt = {"project": "org/glory", "issue": 413, "stage": "qa", "terminal": "t4"}
        reply = subprocess.CompletedProcess([], 0, json.dumps(receipt), "")
        with patch.object(director_client.subprocess, "run", return_value=reply) as launch:
            self.assertEqual(director_client.request("session", "receipt"), receipt)
        command = launch.call_args.args[0]
        self.assertEqual(command[-3].name, "process-director")  # after the interpreter: a `#!` file is never exec'd
        self.assertEqual(command[-2:], ["session", "receipt"])

    def test_refused_request_surfaces_the_broker_reason_without_publishing_a_receipt(self):
        for stderr, stdout, expected in [
            ("stale epoch", "{}", "stale epoch"),
            ("", "owner changed", "owner changed"),
            ("", "", "Director refused the request"),
        ]:
            with self.subTest(reason=expected):
                reply = subprocess.CompletedProcess([], 3, stdout, stderr)
                with patch.object(director_client.subprocess, "run", return_value=reply):
                    with self.assertRaisesRegex(Refused, expected):
                        director_client.request("dispatch", 413)
