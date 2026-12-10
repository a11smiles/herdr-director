import subprocess
import unittest
from unittest.mock import patch

from tests.integration.provider_fixture import stop_private_core


class FixtureTeardownTests(unittest.TestCase):
    def test_removal_failure_still_closes_the_remaining_private_terminals(self):
        env = {"HC_SOCKET": "/tmp/test-fixture.sock"}
        commands = []
        error = subprocess.CalledProcessError(1, ["hc", "rm", "t1"])

        def run(command, **kwargs):
            self.assertIs(kwargs["env"], env)
            commands.append(command[1:])
            if command[1] == "ls":
                return '{"terminals":[{"address":"t1"},{"address":"t2"}]}'
            if command[1:] == ["rm", "t1"]:
                raise error
            return ""

        with patch("pathlib.Path.is_socket", return_value=True), \
             patch("subprocess.check_output", side_effect=run), patch("subprocess.run", side_effect=run):
            with self.assertRaises(subprocess.CalledProcessError) as raised:
                stop_private_core(env)

        self.assertIs(raised.exception, error)
        self.assertEqual(commands, [
            ["ls", "--all", "--json"], ["kill", "t1"], ["rm", "t1"],
            ["kill", "t2"], ["rm", "t2"], ["server", "stop"],
        ])
