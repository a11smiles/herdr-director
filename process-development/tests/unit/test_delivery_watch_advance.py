import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import io
import time
import unittest
from contextlib import redirect_stderr
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kit.runtime import monitor
from kit.runtime.dispatch import Refused
from kit.runtime.monitor import DeliveryWatch
from test_effects import MemoryStore


class WatchFixture(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.state["owner"] = dict(machine="m", terminal="t")
        self.cfg = dict(machine="m", project="r", worktree="/wt", witness="/w")
        self.errors = io.StringIO()

    def action(self, name, **fields):
        self.store.state["actions"][name] = dict(dict(epoch=1, stage="development", status="launched", issue=1), **fields)

    def watch(self, *, director=None, cfg=None, **kw):
        cfg = dict(self.cfg, **(cfg or {}))
        return DeliveryWatch(cfg, self.store, lambda: True, {"development": Mock()}, director=director, **kw)

    def advance(self, watch):
        try:
            with redirect_stderr(self.errors):
                watch.advance()
        finally:
            watch.close()
        return self.errors.getvalue()


class AdvanceInspectionTests(WatchFixture):
    def test_the_stall_chain_runs_only_for_the_owner_when_the_project_schedules_it(self):
        binding = dict(slug="r")
        with patch("kit.runtime.config.project_binding", return_value=binding), \
                patch("kit.runtime.job_cli.schedules", return_value=dict(jobs=["stall-watchdog"])) as plan, \
                patch("kit.runtime.stall_watch.policy", return_value=(1, 2)), \
                patch("kit.runtime.stall_watch.tick") as tick:
            self.advance(self.watch(session_timers=lambda: True))
            tick.assert_called_once()
            self.assertEqual(tick.call_args.args[2:4], (1, tick.call_args.args[3]))
            self.assertEqual(tick.call_args.args[4:], (1, 2))
            tick.reset_mock()
            self.advance(self.watch(session_timers=lambda: False))
            plan.return_value = dict(jobs=["coaching"])
            self.advance(self.watch(session_timers=lambda: True))
            self.store.state["retirement"] = True
            self.advance(self.watch(session_timers=lambda: True))
            self.store.state.pop("retirement")
            self.store.state["owner"] = dict(machine="other")
            self.advance(self.watch(session_timers=lambda: True))
            tick.assert_not_called()
        with patch("kit.runtime.config.project_binding", return_value=dict(slug="other")), \
                patch("kit.runtime.job_cli.schedules", return_value=dict(jobs=[])):
            self.store.state["owner"] = dict(machine="m")
            with self.assertRaisesRegex(Refused, "project binding changed"):
                self.advance(self.watch(session_timers=lambda: True))

    def test_settled_worker_sessions_are_reaped_only_when_herdr_no_longer_holds_them(self):
        self.action("done", status="settled")
        director = SimpleNamespace(cfg=self.cfg, enabled=lambda: True, store=self.store)
        cfg = dict(automaticSources=True)
        with patch("kit.runtime.guard_sessions.cleanup_candidates", return_value=["a", "b", "c"]), \
                patch("kit.runtime.herdr.owned_session", side_effect=[dict(herdr="absent"), dict(herdr="live"),
                                                                       dict(herdr="finished")]), \
                patch("kit.runtime.guard_sessions.reap_worker") as reap, \
                patch.object(monitor, "release_rate_holds"), \
                patch("kit.runtime.refill.needs_exit_observation", return_value=False), \
                patch("kit.runtime.refill.dependency_waits", return_value=[]), \
                patch("kit.runtime.task_recovery.reconcile_task_actions"):
            self.advance(self.watch(director=director, cfg=cfg))
            self.assertEqual([c.args[2:] for c in reap.call_args_list], [(self.store.state["owner"], "a"),
                                                                        (self.store.state["owner"], "c")])
        failing = patch("kit.runtime.guard_sessions.cleanup_candidates", side_effect=OSError("boom"))
        watch = self.watch(director=director, cfg=cfg)
        with failing, patch("kit.runtime.refill.needs_exit_observation", return_value=False), \
                patch("kit.runtime.refill.dependency_waits", return_value=[]), \
                patch("kit.runtime.task_recovery.reconcile_task_actions"):
            self.assertIn("Worker cleanup pending OSError", self.advance(watch))
        self.assertIsNone(self.watch(director=director).director)

    def test_each_worker_is_routed_to_the_inspection_its_stage_and_state_require(self):
        now = int(time.time())
        self.action("held", status="acknowledged", rateHolds={"d": dict(wakeAt=now + 600)})
        self.action("wakes", status="acknowledged", rateHolds={"d": dict(wakeAt=now - 5)})
        self.action("qa", stage="qa", status="settled", missingVerdict=dict(exitedTest=dict(run="x")))
        self.action("review", stage="plan", status="launched", reservedAt=now)
        self.action("late", stage="development", status="reserved", reservedAt=now - 1000)
        self.action("gov", stage="governor", status="reserved", reservedAt=now - 1000)
        self.action("old", epoch=0, status="reserved", reservedAt=now - 1000)
        watch = self.watch(cfg=dict(acknowledgmentDeadlineSeconds=10))
        with patch.object(monitor, "release_rate_holds") as release, \
                patch("kit.runtime.qa_progress.release_stalled_qa", side_effect=OSError("down")) as stalled, \
                patch.object(monitor, "observe_missing_verdict", side_effect=RuntimeError("view")) as observe, \
                patch.object(monitor, "reconcile_ack", side_effect=ValueError("late")) as reconcile:
            output = self.advance(watch)
        self.assertEqual([c.args[2] for c in release.call_args_list], ["held", "wakes"])
        stalled.assert_called_once()
        self.assertEqual([c.args[2] for c in observe.call_args_list], ["review"])
        self.assertEqual([c.args[2] for c in reconcile.call_args_list], ["late"])
        for message in ("QA worker retirement pending qa OSError", "Reviewer readback pending review RuntimeError",
                        "Worker acknowledgment reconciliation pending late ValueError"):
            self.assertIn(message, output)


class DirectorDutiesTests(WatchFixture):
    def test_an_attached_director_observes_exits_dependencies_refills_recovery_and_repairs(self):
        director = SimpleNamespace(cfg=self.cfg, enabled=lambda: True, store=self.store)
        self.action("exited", status="settled")
        state = self.store.state
        state.update(workerRefills={"r1": dict(next="select-replacement"), "r2": dict(next="done")},
                     directorLaunch=dict(state="launched", id="L1"), repairQueue=[1])
        watch = self.watch(director=director, cfg=dict(automaticSources=True), session_timers=lambda: True)
        watch.next_stall_check = float("inf")
        with patch("kit.runtime.refill.needs_exit_observation", side_effect=[True]) as needs, \
                patch("kit.runtime.refill.observe_release", side_effect=OSError("gone")) as observe, \
                patch("kit.runtime.refill.dependency_waits", return_value=["w1", "w2"]), \
                patch("kit.runtime.refill.check_dependency_wait", side_effect=[None, RuntimeError("late")]) as wait, \
                patch("kit.runtime.refill.refill") as refill, \
                patch("kit.runtime.director_channel.mailbox", return_value="box") as mailbox, \
                patch("kit.runtime.herdr.find_director", return_value="t") as find, \
                patch("kit.runtime.task_recovery.reconcile_task_actions") as recover, \
                patch("kit.runtime.review_repair.route_existing") as repair, \
                patch("kit.runtime.guard_sessions.cleanup_candidates", return_value=[]), \
                patch.object(watch, "advance_coaching") as coaching:
            state["jobs"] = {"c1": dict(job="coaching", state="reserved"), "x": dict(job="other", state="reserved")}
            coaching.side_effect = RuntimeError("window")
            output = self.advance(watch)
        self.assertEqual(observe.call_args.args[2], "exited")
        self.assertEqual([c.args[1] for c in wait.call_args_list], ["w1", "w2"])
        refill.assert_called_once()
        self.assertEqual((refill.call_args.args[1:3], find.call_args.args), (("box", "r1"), ("L1", "/wt")))
        mailbox.assert_called_once_with(self.cfg | dict(automaticSources=True), "L1")
        recover.assert_called_once_with(director)
        repair.assert_called_once_with(director)
        coaching.assert_called_once_with("c1", state["jobs"]["c1"])
        for message in ("Worker release observation pending exited OSError", "Dependency readback pending w2 RuntimeError",
                        "Coaching window pending c1 RuntimeError"):
            self.assertIn(message, output)
        with patch("kit.runtime.refill.needs_exit_observation", return_value=False), \
                patch("kit.runtime.refill.dependency_waits", return_value=[]), \
                patch("kit.runtime.herdr.find_director", return_value="elsewhere"), \
                patch("kit.runtime.refill.refill") as skipped, \
                patch("kit.runtime.task_recovery.reconcile_task_actions"), \
                patch("kit.runtime.review_repair.route_existing") as quiet:
            self.advance(self.watch(director=director, cfg=dict(automaticSources=True), session_timers=lambda: False))
        skipped.assert_not_called()
        quiet.assert_not_called()

    def test_a_coaching_window_that_raises_anything_stops_no_other_window_and_is_said_once(self):
        director = SimpleNamespace(cfg=self.cfg, enabled=lambda: True, store=self.store)
        self.store.state["jobs"] = {"c1": dict(job="coaching", state="reserved"), "c2": dict(job="coaching", state="reserved")}
        watch = self.watch(director=director, cfg=dict(automaticSources=True), session_timers=lambda: True)
        watch.next_stall_check = float("inf")
        with patch("kit.runtime.refill.needs_exit_observation", return_value=False), \
                patch("kit.runtime.refill.dependency_waits", return_value=[]), \
                patch("kit.runtime.refill.refill"), patch("kit.runtime.director_channel.mailbox", return_value="box"), \
                patch("kit.runtime.herdr.find_director", return_value="t"), \
                patch("kit.runtime.task_recovery.reconcile_task_actions"), patch("kit.runtime.review_repair.route_existing"), \
                patch("kit.runtime.guard_sessions.cleanup_candidates", return_value=[]), \
                patch.object(watch, "advance_coaching", side_effect=[KeyError("assessment"), None] * 3) as coaching:
            try:
                with redirect_stderr(self.errors):
                    for _ in range(3):
                        watch.advance()
            finally:
                watch.close()
        self.assertEqual(coaching.call_count, 6)
        self.assertEqual(self.errors.getvalue().count("Coaching window pending c1 KeyError"), 1)

    def test_coaching_windows_advance_only_through_the_step_their_state_allows(self):
        director = SimpleNamespace(cfg=self.cfg, enabled=lambda: True, store=self.store)
        watch = self.watch(director=director, cfg=dict(automaticSources=True), session_timers=lambda: True)
        try:
            with patch("kit.runtime.coaching.launch_window") as window, patch("kit.runtime.coaching.launch_coaching_qa") as qa, \
                    patch("kit.runtime.coaching_publish.publish_review") as publish, \
                    patch("kit.runtime.coaching_metadata.check_publication") as check:
                steps = {"window": window, "qa": qa, "publish": publish, "check": check}
                cases = [(dict(state="reserved"), "window"), (dict(state="correction-required", action="a"), "window"),
                         (dict(state="reserved", action="a"), None), (dict(state="awaiting-qa"), "qa"),
                         (dict(state="awaiting-qa", qaAction="q"), None), (dict(state="reviewed"), "publish"),
                         (dict(state="checking-publication"), "check"), (dict(state="complete"), None)]
                for job, expected in cases:
                    for mock in steps.values():
                        mock.reset_mock()
                    watch.advance_coaching("slot", job)
                    with self.subTest(job):
                        self.assertEqual([name for name, mock in steps.items() if mock.called],
                                         [expected] if expected else [])
                self.assertEqual(window.call_args_list, [])
                watch.advance_coaching("slot", dict(state="reserved"))
                self.assertEqual(window.call_args.args[:2], (director, "slot"))
                watch.advance_coaching("slot", dict(state="reviewed"))
                self.assertTrue(publish.call_args.args[2]())
        finally:
            watch.close()
