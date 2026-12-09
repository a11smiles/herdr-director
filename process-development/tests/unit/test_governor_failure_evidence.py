import json
import subprocess
import unittest

from kit.runtime.governor import invocation_failure


class GovernorFailureEvidenceTests(unittest.TestCase):
    def test_provider_timeout_retains_duration_without_the_request_or_partial_response(self):
        error = subprocess.TimeoutExpired(["governor", "private request"], 30, output=b"private response")
        self.assertEqual(invocation_failure(error), {"kind": "timeout", "seconds": 30})

    def test_provider_exit_retains_only_the_status_and_omits_the_command_and_output(self):
        error = subprocess.CalledProcessError(7, ["governor", "private request"], stderr=b"private failure")
        self.assertEqual(invocation_failure(error), {"kind": "command-exit", "code": 7})

    def test_malformed_provider_json_is_classified_without_copying_provider_content(self):
        try:
            json.loads("private response")
        except json.JSONDecodeError as error:
            self.assertEqual(invocation_failure(error), {"kind": "invalid-response", "boundary": None})
