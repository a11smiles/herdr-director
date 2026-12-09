import unittest

from kit.runtime.inference import provider_settings


class LocalInferenceHarnessSettingsTests(unittest.TestCase):
    def test_claude_connects_to_the_worker_local_anthropic_endpoint(self):
        settings, args = provider_settings("claude", "assigned", "fixture-token")
        self.assertEqual(settings["ANTHROPIC_BASE_URL"], "http://127.0.0.1:8000")
        self.assertEqual(settings["ANTHROPIC_API_KEY"], "fixture-token")
        self.assertEqual(settings["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"], "1")
        self.assertEqual(args, [])

    def test_copilot_sends_the_assigned_model_on_its_local_responses_connection(self):
        settings, args = provider_settings("copilot", "assigned", "fixture-token")
        self.assertEqual(settings["COPILOT_PROVIDER_BASE_URL"], "http://127.0.0.1:8000/v1")
        self.assertEqual(settings["COPILOT_PROVIDER_WIRE_API"], "responses")
        self.assertEqual(settings["COPILOT_PROVIDER_MODEL_ID"], "assigned")
        self.assertEqual(settings["COPILOT_PROVIDER_WIRE_MODEL"], "assigned")
        self.assertEqual(settings["COPILOT_PROVIDER_API_KEY"], "fixture-token")
        self.assertEqual(args, [])

    def test_codex_references_the_worker_token_by_environment_name(self):
        settings, args = provider_settings("codex", "assigned", "fixture-token")
        self.assertEqual(settings, {"PROCESS_INFERENCE_TOKEN": "fixture-token"})
        self.assertIn('model_provider="process_local"', args)
        self.assertIn('model_providers.process_local.env_key="PROCESS_INFERENCE_TOKEN"', args)
        self.assertIn('model_providers.process_local.wire_api="responses"', args)
        self.assertFalse(any("fixture-token" in arg for arg in args))
