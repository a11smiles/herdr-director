import json
import subprocess
import unittest

from kit.runtime.governor import invocation_failure, say_failure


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
            # What the provider answered is kept as a digest: answers of different content leave different failures, the
            # same content the same failure, and the text itself is never in the failure.
            def failure(text):
                error.answers = [text]
                return invocation_failure(error)
            self.assertNotEqual(failure("one"), failure("two"))
            self.assertEqual(failure("one"), failure("one"))
            self.assertNotIn("PRIVATE", json.dumps(failure("PRIVATE answer")))

    def test_a_refused_answer_is_told_apart_from_a_provider_that_did_not_answer(self):
        import contextlib
        import io
        from kit.runtime.dispatch import Refused
        packet = dict(action="stop/task/abc/2", issue=434)
        heard = io.StringIO()
        with contextlib.redirect_stderr(heard):
            say_failure(packet, invocation_failure(Refused("governor deciding evidence must quote the authenticated case")))
            say_failure(packet, invocation_failure(subprocess.TimeoutExpired(["governor", "private request"], 300)))
        refused, silent = heard.getvalue().splitlines()
        self.assertEqual(refused, "Governor case stop/task/abc/2 of #434 got no ruling: the provider's answer was refused: "
                         "governor deciding evidence must quote the authenticated case")
        self.assertEqual(silent, "Governor case stop/task/abc/2 of #434 got no ruling: the provider did not answer "
                         "(kind timeout, seconds 300)")
        self.assertNotIn("private", heard.getvalue())
