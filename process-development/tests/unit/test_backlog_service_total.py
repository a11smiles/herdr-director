"""One filing, Question or sweep slot that raises something unexpected (a TypeError from a malformed record) never stops
the others of the same pass: the Backlog service is total over its items."""
import contextlib
import io
import unittest

from test_debt_filing_native import DebtServiceTests as Base


class TotalTests(Base):
    def test_a_type_error_from_one_item_does_not_stop_the_next_items(self):
        state = self.store.state
        state["jobs"] = {"s1": dict(job="question-sweep", state="open"), "s2": dict(job="question-sweep", state="open")}
        state["productQuestions"] = {"q1": dict(status="open", issue=1), "q2": dict(status="open", issue=2)}
        state["incidentalFindings"] = {"i1": dict(status="ready-to-file"), "i2": dict(status="ready-to-file")}
        from kit.runtime.debt_filing import DebtService
        service = DebtService(self.cfg, self.store, lambda: True, "cap", session_enabled=lambda: True)
        with self.environment() as seen, contextlib.redirect_stderr(io.StringIO()):
            seen["sweep"].side_effect = [TypeError("x"), None]
            seen["question"].side_effect = [TypeError("x"), None]
            seen["advance"].side_effect = [TypeError("x"), None]
            service.advance()
        self.assertEqual((seen["sweep"].call_count, seen["question"].call_count, seen["advance"].call_count), (2, 2, 2))


del Base
if __name__ == "__main__":
    unittest.main()
