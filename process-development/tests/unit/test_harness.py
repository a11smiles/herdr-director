import unittest
from kit.runtime.harness import launch_argv


class HarnessTests(unittest.TestCase):
    def test_harness_is_explicit_and_brief_one_argument(self):
        for name in ["codex", "copilot", "claude"]:
            args = launch_argv(name, "developer", "two words; $(literal)")
            self.assertEqual(args[0], name)
            self.assertEqual(
                args[-1], "Assigned role: developer\n\ntwo words; $(literal)"
            )
        self.assertIn("--no-daemon", launch_argv("codex", "qa", "task"))

    def test_governor_pin_and_missing_inputs(self):
        self.assertIn("gpt-6.2-astra", launch_argv("codex", "governor", "task"))
        for params in [
            ("unknown", "qa", "x"),
            ("copilot", "governor", "x"),
            ("codex", "governor", "x", "other"),
            ("codex", "qa", " "),
            ("codex", "", "task"),
            ("codex", "qa", "task", "--bad"),
        ]:
            with self.assertRaises(ValueError):
                launch_argv(*params)
