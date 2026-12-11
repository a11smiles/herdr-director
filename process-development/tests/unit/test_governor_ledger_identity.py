import json
import unittest
from unittest.mock import Mock, patch

from kit.runtime.governor import record_session_hint


class GovernorLedgerIdentityTests(unittest.TestCase):
    def test_conflicting_session_ids_do_not_attribute_usage_to_either_session(self):
        events = [{"type": "thread.started", "thread_id": name} for name in ("one", "two")]
        transcript = "\n".join(map(json.dumps, events))
        update = Mock()
        with patch("kit.runtime.governor.runpy.run_path", return_value={"update_hint": update}):
            record_session_hint(transcript, "codex")
        update.assert_not_called()
