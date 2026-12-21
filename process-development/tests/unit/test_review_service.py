"""ReviewService: one governed adjudication pass, the Alert advance in its finally clause, and its polling."""
import unittest
from unittest.mock import Mock, patch

from kit.runtime import adjudication as adj
from test_effects import MemoryStore


class ReviewServiceTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.state.update(owner=dict(machine="m"), reviewAssignments={"r1": {}, "r2": {}},
                                questions={"q-open": dict(state="open"), "q-pending": dict(state="pending"),
                                           "q-done": dict(state="answered", released=True)},
                                tasks={"7": {}}, planHistory={"8": []}, planLimitHandoffs={"7": dict(status="complete")})
        self.cfg = dict(machine="m", governorScratch="/tmp", governorSigningKey=b"k", installedHerdr="/h", worktree="/w")
        self.calls = []

    def patches(self, **over):
        names = ["deliver_review_assignment", "overdue_review", "handle_choices", "deliver_branches", "adjudicate_one",
                 "advance_question"]
        mocks = {n: Mock(side_effect=lambda *a, _n=n, **k: self.calls.append((_n, a[2] if _n in ("advance_question",) else None)))
                 for n in names}
        mocks.update(over)
        return mocks

    def run_service(self, mocks, enabled=True, cfg=None):
        service = adj.ReviewService(cfg or self.cfg, self.store, "auth", lambda: enabled)
        self.addCleanup(service.close)
        with patch.multiple(adj, **mocks):
            service.run()
        return service

    def test_one_pass_delivers_reviews_adjudicates_and_advances_pending_alerts_last(self):
        mocks = self.patches()
        with patch("kit.runtime.config.project_binding", return_value=dict(slug="o/r")), \
                patch("kit.runtime.plan_limit.owed", return_value=None), patch("kit.runtime.plan_limit.liftable", return_value=False):
            self.run_service(mocks)
        order = [name for name, _ in self.calls]
        self.assertEqual(order, ["deliver_review_assignment", "overdue_review"] * 2 +
                         ["handle_choices", "deliver_branches", "adjudicate_one", "advance_question", "advance_question"])
        # Alerts that are still open are advanced before pending ones; released rows are skipped
        self.assertEqual([arg for name, arg in self.calls if name == "advance_question"], ["q-open", "q-pending"])
        # a disabled service does nothing
        self.calls.clear()
        self.run_service(self.patches(), enabled=False)
        self.assertEqual(self.calls, [])

    def test_stopped_plan_reviews_publish_their_limit_handoff_and_report_a_failed_publication(self):
        publish = Mock(side_effect=[None, RuntimeError("down")])
        mocks = self.patches()
        with patch("kit.runtime.config.project_binding", return_value=dict(slug="o/r")), \
                patch("kit.runtime.plan_limit.owed", return_value=dict(stopped=1)), \
                patch("kit.runtime.plan_limit.publish_limit", publish), patch.object(adj.sys, "stderr") as err:
            self.store.state["planLimitHandoffs"] = {}
            self.run_service(mocks)
        self.assertEqual([c.args[3] for c in publish.call_args_list], [7, 8])
        self.assertIn("Plan review handoff pending", "".join(c.args[0] for c in err.write.call_args_list))
        # an Alert failure is reported and does not stop the remaining Alerts
        failing = self.patches(advance_question=Mock(side_effect=[OSError("x"), None]))
        with patch.object(adj.sys, "stderr") as err:
            self.run_service(failing, cfg=dict(self.cfg, worktree=None))
        self.assertEqual(failing["advance_question"].call_count, 2)
        self.assertIn("Owner Alert pending", "".join(c.args[0] for c in err.write.call_args_list))

    def test_a_dirty_plan_history_row_cannot_abort_the_plan_handoff_pass(self):
        publish = Mock()
        mocks = self.patches()
        with patch("kit.runtime.config.project_binding", return_value=dict(slug="o/r")), \
                patch("kit.runtime.plan_limit.owed", side_effect=[TypeError("dirty row"), dict(stopped=1)]), \
                patch("kit.runtime.plan_limit.publish_limit", publish), patch.object(adj.sys, "stderr") as err:
            self.store.state["planLimitHandoffs"] = {}
            self.run_service(mocks)
        self.assertEqual([c.args[3] for c in publish.call_args_list], [8])
        self.assertIn("Plan review handoff check pending", "".join(c.args[0] for c in err.write.call_args_list))

    def test_polling_waits_for_the_signing_key_and_interval_and_reports_failures_once(self):
        service = adj.ReviewService(dict(self.cfg), self.store, "auth", lambda: True)
        self.addCleanup(service.close)
        service.run = Mock(side_effect=RuntimeError("bad"))
        del service.cfg["governorSigningKey"]
        service.poll()
        self.assertIsNone(service.future)
        service.cfg["governorSigningKey"] = b"k"
        service.poll()
        first = service.future
        first.exception()
        service.poll()                  # still inside the interval
        self.assertIs(service.future, first)
        service.next_at = 0
        with patch.object(adj.sys, "stderr") as err:
            service.poll()
        service.future.exception()
        self.assertIn("Review adjudication pending RuntimeError", "".join(c.args[0] for c in err.write.call_args_list))
        self.assertEqual(service.run.call_count, 2)
