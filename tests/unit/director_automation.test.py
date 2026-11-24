# Tests for director/bin/director-automation: the flags that pick an automation's model and reasoning level.
# Run: python3 -I tests/unit/director_automation.test.py
import importlib.machinery, importlib.util, os, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, "..", "..", "director", "bin", "director-automation")
spec = importlib.util.spec_from_loader("director_automation", importlib.machinery.SourceFileLoader("director_automation", PATH))
M = importlib.util.module_from_spec(spec)
spec.loader.exec_module(M)
M.WINDOWS = True  # command() returns the bare argv (no login shell), so the tests see exactly what's run


def argv(agent, **extra):
    a = {"kind": "agent", "agent": agent, "prompt": "do the thing", "bypass": True, **extra}
    return M.command(a, "sess-1", None, None)


class Flags(unittest.TestCase):
    def test_nothing_set_adds_nothing(self):
        self.assertEqual(argv("codex"), ["codex", "exec", "--dangerously-bypass-approvals-and-sandbox", "do the thing"])
        self.assertEqual(argv("copilot"), ["copilot", "-p", "do the thing", "--allow-all"])
        self.assertEqual(argv("claude"), ["claude", "-p", "do the thing", "--session-id", "sess-1", "--dangerously-skip-permissions"])

    def test_codex(self):
        self.assertEqual(argv("codex", model="gpt-6.1-sol", reasoning="medium"),
                         ["codex", "exec", "-m", "gpt-6.1-sol", "-c", 'model_reasoning_effort="medium"', "--dangerously-bypass-approvals-and-sandbox", "do the thing"])

    def test_claude(self):
        self.assertEqual(argv("claude", model="claude-sonnet-5-5", reasoning="high"),
                         ["claude", "-p", "do the thing", "--session-id", "sess-1", "--model", "claude-sonnet-5-5", "--effort", "high", "--dangerously-skip-permissions"])

    def test_copilot(self):
        self.assertEqual(argv("copilot", model="gpt-6.1-sol", reasoning="low"),
                         ["copilot", "-p", "do the thing", "--model", "gpt-6.1-sol", "--reasoning-effort", "low", "--allow-all"])

    def test_only_one_of_them(self):
        self.assertEqual(argv("codex", model="gpt-6-luna")[2:4], ["-m", "gpt-6-luna"])
        self.assertNotIn("-c", argv("codex", model="gpt-6-luna"))
        self.assertEqual(argv("claude", reasoning="low").count("--model"), 0)
        self.assertIn("--effort", argv("claude", reasoning="low"))

    def test_empty_and_whitespace_mean_the_agents_default(self):
        self.assertEqual(argv("codex", model="  ", reasoning=""), argv("codex"))
        self.assertEqual(argv("claude", model=None, reasoning=None), argv("claude"))

    def test_the_level_is_lowercased_and_the_model_trimmed(self):
        self.assertIn('model_reasoning_effort="high"', argv("codex", reasoning="HIGH"))
        self.assertIn("gpt-6.1-sol", argv("codex", model=" gpt-6.1-sol "))

    def test_a_model_name_can_never_be_an_option_or_carry_shell_text(self):
        for bad in ["--dangerously-bypass-approvals-and-sandbox", "-m", "x; rm -rf ~", "a b", "$(id)", "x\ny", "", "a" * 90]:
            if bad == "":
                continue
            with self.assertRaises(ValueError, msg=bad):
                argv("codex", model=bad)
        for bad in ["high; id", "hi gh", "x", "--high", "12345"]:
            with self.assertRaises(ValueError, msg=bad):
                argv("claude", reasoning=bad)

    def test_provider_style_names_are_fine(self):
        for ok in ["gpt-6.1-sol", "claude-opus-5-5", "openai/gpt-oss-120b", "qwen3:8b", "o3[1m]", "claude-opus-5-5[1m]"]:
            self.assertIn(ok, argv("codex", model=ok))

    def test_scripts_ignore_them(self):
        a = {"kind": "script", "script": "echo hi", "model": "gpt-6-luna", "reasoning": "low"}
        self.assertEqual(M.command(a, None, None, None), ["bash", "-c", "echo hi"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
