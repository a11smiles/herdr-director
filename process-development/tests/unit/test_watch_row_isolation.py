from unittest.mock import patch

from kit.runtime import monitor
from test_delivery_watch_advance import WatchFixture


class OneOddActionRow(WatchFixture):
    def test_a_row_that_fails_with_any_error_does_not_end_the_rows_or_steps_after_it(self):
        self.action("a", stage="plan", status="launched", issue=1)
        self.action("b", stage="plan", status="launched", issue=2)
        with patch.object(monitor, "observe_missing_verdict", side_effect=[KeyError("terminal"), None]) as seen:
            out = self.advance(self.watch())
        self.assertEqual(seen.call_count, 2)
        self.assertIn("Action inspection pending", out)
