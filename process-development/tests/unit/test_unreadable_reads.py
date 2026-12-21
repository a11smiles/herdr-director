import json
import subprocess
import unittest
from unittest import mock


def reply(text, code=0):
    return subprocess.CompletedProcess(["x"], code, text, "")


class HerdrReadersNameAnUnusableAnswer(unittest.TestCase):
    """A listing that is empty, truncated, HTML, null, a list or an object without its keys is Unreadable, never a KeyError."""
    BAD = ["", "null", '{"terminals": [{"addr', "<html></html>", '[{"unrelated": true}]', '{"message": "Server Error"}',
           '{"terminals": [{}]}', '{"terminals": "3"}']

    def test_a_listing_of_the_launch_receipt_is_unreadable_for_every_unusable_answer(self):
        from kit.runtime.dispatch import Unreadable
        from kit.runtime.herdr import launch_info
        for body in self.BAD:
            with self.subTest(body=body):
                with self.assertRaises(Unreadable):
                    launch_info("a" * 64, "t1", "/x", lambda *a, **k: reply(body))

    def test_a_terminal_without_its_address_is_unreadable(self):
        from kit.runtime.dispatch import Unreadable
        from kit.runtime.herdr import verify_director_session
        for body in self.BAD:
            with self.subTest(body=body):
                with self.assertRaises(Unreadable):
                    verify_director_session("t1", "/x", lambda *a, **k: reply(body))

    def test_a_command_that_fails_to_run_is_unreadable_and_names_no_error_type(self):
        from kit.runtime.dispatch import Unreadable
        from kit.runtime.herdr import find_director
        def broken(*a, **k):
            raise subprocess.TimeoutExpired(["hc"], 15)
        with self.assertRaises(Unreadable) as caught:
            find_director("b" * 64, "/x", broken)
        self.assertNotIn("TimeoutExpired", str(caught.exception))


class TrackerReadIsUnreadableWhenTheTransportFails(unittest.TestCase):
    def test_a_failed_or_unusable_gh_answer_is_unreadable(self):
        from kit.runtime.dispatch import Unreadable
        from kit.runtime.tracker import query
        for run in (lambda *a, **k: reply("", 1), lambda *a, **k: reply(""), lambda *a, **k: reply("null"),
                    lambda *a, **k: reply("<html>"), mock.Mock(side_effect=RuntimeError("x"))):
            with mock.patch("subprocess.run", run), self.assertRaises(Unreadable):
                query(["api", "x"])

    def test_a_good_answer_is_returned(self):
        from kit.runtime.tracker import query
        with mock.patch("subprocess.run", lambda *a, **k: reply(json.dumps({"a": 1}))):
            self.assertEqual(query(["api", "x"]), {"a": 1})

    def test_a_board_page_without_its_shape_is_unreadable(self):
        from kit.runtime.dispatch import Unreadable
        from kit.runtime.tracker import project_items
        binding = dict(project=dict(tracker=dict(kind="github-project", number=1, owner="o", statusField="Status")), slug="o/r")
        with self.assertRaises(Unreadable):
            project_items(binding, "q", lambda args: {"id": "P"} if args[0] == "project" else {"data": {}})


class AFailedReadIsHeldForABoundAndCountsNothing(unittest.TestCase):
    def test_the_same_failure_standing_for_the_bound_is_said_once_and_a_success_resets_it(self):
        from kit.runtime.read_faults import clear, hold
        owner, said, now = type("O", (), {})(), [], [0]
        owner.cfg = dict(project="r")
        def tick(error, at, issue=7):
            now[0] = at
            return hold(owner, "Lead service", error, issue=issue, clock=lambda: now[0], out=said.append)
        self.assertTrue(tick(OSError("x"), 0))
        self.assertTrue(tick(OSError("x"), 240))
        self.assertFalse(tick(OSError("x"), 300))
        self.assertFalse(tick(OSError("x"), 600))
        self.assertEqual(len(said), 1)
        self.assertIn("Lead service of #7 process defect", said[0])
        clear(owner, "Lead service", 7)
        self.assertTrue(tick(OSError("x"), 700))
        self.assertTrue(tick(OSError("x"), 900, issue=8))

    def test_a_failure_with_other_words_starts_the_count_again(self):
        from kit.runtime.read_faults import hold
        owner = type("O", (), {})()
        owner.cfg = dict(project="r")
        self.assertTrue(hold(owner, "s", OSError("x"), clock=lambda: 0))
        self.assertTrue(hold(owner, "s", KeyError("k"), clock=lambda: 290))
        self.assertTrue(hold(owner, "s", KeyError("k"), clock=lambda: 580))
        self.assertFalse(hold(owner, "s", KeyError("k"), clock=lambda: 600, out=lambda text: None))

    def test_a_journal_conflict_is_never_the_transport_failing(self):
        from kit.runtime.dispatch import transient
        from kit.runtime.journal import Conflict
        self.assertFalse(transient(Conflict("moved")))
        self.assertTrue(transient(OSError("x")))
        self.assertFalse(transient(KeyError("x")))

    def test_a_lead_whose_wake_fails_is_retried_and_the_leads_after_it_are_served(self):
        from kit.runtime import issue_team
        channel = type("C", (), {})()
        channel.cfg = {"project": "r"}
        calls = []
        def wake(channel, area, state, lead):
            calls.append(lead["id"])
            raise subprocess.CalledProcessError(1, ["hc"])
        with mock.patch.object(issue_team, "reconcile_lead_exit", lambda *a, **k: False), \
                mock.patch.object(issue_team, "action_area", lambda *a: "/x"), \
                mock.patch.object(issue_team, "service_request", lambda *a: None), \
                mock.patch.object(issue_team, "wake_architect", wake), \
                mock.patch.object(issue_team, "_idle_check", lambda *a: None):
            for key in ("a", "b"):
                issue_team.service_lead(channel, {}, {"id": key, "issue": 7, "status": "acknowledged"})
        self.assertEqual(calls, ["a", "b"])


class TransientFailuresOfTheJournalAreMadeAgain(unittest.TestCase):
    def test_a_send_claim_whose_journal_write_failed_once_is_made_again_and_nothing_was_sent(self):
        from test_effects import MemoryStore
        from kit.runtime.dispatch import new_state
        from kit.runtime.effects import send_reserved
        store = MemoryStore()
        store.state = dict(new_state("r"), epoch=1)
        store.state["actions"]["W"] = dict(id="W", issue=7, stage="development", epoch=1, status="reserved", transport="not-sent",
                                           ordinal=1)
        real, failures = store.append, [OSError(5, "io")]
        def append(tip, state):
            if failures:
                raise failures.pop()
            return real(tip, state)
        store.append = append
        sent = []
        with mock.patch("kit.runtime.directions.require_released", lambda *a, **k: None), \
                mock.patch("kit.runtime.effects.record_launch", lambda *a, **k: None):
            send_reserved(store, "W", 1, lambda row: sent.append(row["id"]) or "t1")
        self.assertEqual(sent, ["W"])

    def test_a_plan_file_that_cannot_be_read_is_unreadable_not_refused(self):
        import hashlib
        import tempfile
        from kit.runtime.dispatch import Unreadable
        from kit.runtime.plans import read_plan
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(FileNotFoundError):
                read_plan(root, hashlib.sha256(b"x").hexdigest())
            digest = hashlib.sha256(b"x").hexdigest()
            open(root + "/" + digest, "wb").write(b"y")
            with self.assertRaises(Unreadable):
                read_plan(root, digest)

    def test_a_step_repeats_its_line_only_when_the_words_change(self):
        from kit.runtime import monitor
        watch = monitor.DeliveryWatch(dict(project="r"), None, lambda: True, lambda *a: None)
        said = []
        def failing():
            raise subprocess.CalledProcessError(1, ["hc", "ls"])
        for _ in range(3):
            watch.step("Task recovery", failing, out=said.append)
        self.assertEqual(len(said), 1)


class AnIdleMinuteWritesNothing(unittest.TestCase):
    def test_sixty_idle_stall_checks_append_to_the_journal_only_while_something_changed(self):
        from test_effects import MemoryStore
        from kit.runtime.dispatch import reserve
        from kit.runtime.stall_watch import tick
        store = MemoryStore()
        store.state["owner"] = {"machine": "m", "terminal": "t1"}
        reserve(store.state, 8, "development", "work", 1)
        cfg = {"project": store.state["project"], "machine": "m"}
        writes = []
        real = store.append
        store.append = lambda tip, state: writes.append(1) or real(tip, state)
        seen = mock.Mock(return_value={"terminal": "t2", "screenSha256": "a" * 64})
        for minute in range(1, 61):
            tick(cfg, store, 1, minute * 60, 60, 1800, observe=seen)
        first = len(writes)
        self.assertLessEqual(first, 3)
        for minute in range(61, 121):
            tick(cfg, store, 1, minute * 60, 60, 1800, observe=seen)
        self.assertEqual(len(writes), first)


class ASelectionPassWhoseHostReadFailsIsRetriedNextPass(unittest.TestCase):
    def test_an_unreachable_terminal_host_ends_only_this_pass_of_the_selection(self):
        from kit.runtime.director_channel import DirectorChannel
        channel = type("C", (), {})()
        channel.boot_check_at = 99
        said = []
        channel.say_no_selection = said.append
        def broken(now):
            raise subprocess.CalledProcessError(1, ["hc", "ls"])
        channel.run_scheduled_bootstrap = broken
        DirectorChannel.scheduled_bootstrap(channel, 10)
        self.assertEqual(channel.boot_check_at, 0)
        self.assertEqual(len(said), 1)

    def test_a_program_error_is_not_swallowed(self):
        from kit.runtime.director_channel import DirectorChannel
        channel = type("C", (), {})()
        def broken(now):
            raise KeyError("x")
        channel.run_scheduled_bootstrap = broken
        with self.assertRaises(KeyError):
            DirectorChannel.scheduled_bootstrap(channel, 10)


class EverySiteThatRetriesAReadStopsAtItsBound(unittest.TestCase):
    def clocked(self, now):
        return mock.patch("time.monotonic", lambda: now[0])

    def test_a_selection_that_fails_the_same_way_for_five_minutes_raises_as_it_did_before(self):
        from kit.runtime.director_channel import DirectorChannel
        channel = type("C", (), {})()
        channel.cfg = dict(project="r")
        channel.say_no_selection = lambda text: None
        def broken(now):
            raise OSError("host")
        channel.run_scheduled_bootstrap = broken
        now = [1000.0]
        with self.clocked(now):
            DirectorChannel.scheduled_bootstrap(channel, 10)
            now[0] += 301
            with self.assertRaises(OSError):
                DirectorChannel.scheduled_bootstrap(channel, 70)

    def test_a_publication_step_that_fails_the_same_way_is_said_once_as_a_process_defect(self):
        from kit.runtime.task_publication import TaskPublication
        service = type("S", (), {})()
        service.cfg, service.held = dict(project="r"), {}
        now, said = [1000.0], io_lines()
        with self.clocked(now), mock.patch("sys.stderr", said):
            for _ in range(3):
                TaskPublication._task_fault(service, "413", OSError("gh"))
                now[0] += 200
        self.assertEqual(said.getvalue().count("Publication step of #413 process defect"), 1)

    def test_a_check_sweep_that_fails_the_same_way_is_said_once_as_a_process_defect(self):
        from kit.runtime import check_never_started
        state = {"owner": {"machine": "m"}, "tasks": {"9": {"publication": {"pr": 5, "head": "h"}}}}
        store = type("S", (), {"read": lambda self: ("t", state)})()
        now, said = [1000.0], io_lines()
        def broken(*a, **k):
            raise OSError("gh")
        with self.clocked(now), mock.patch("sys.stderr", said), \
                mock.patch.object(check_never_started, "candidates", lambda s: list(s["tasks"].items())), \
                mock.patch.object(check_never_started, "evaluate", broken):
            for _ in range(3):
                with self.assertRaises(OSError):
                    check_never_started.sweep(dict(machine="m", project="q"), store, dict(slug="o/r", branch="main"), "/x",
                                              reopen=None)
                now[0] += 200
        self.assertEqual(said.getvalue().count("Check sweep of #9 process defect"), 1)

    def test_a_stall_check_of_one_worker_that_fails_the_same_way_is_said_once(self):
        from test_effects import MemoryStore
        from kit.runtime.dispatch import reserve
        from kit.runtime import stall_watch
        from kit.runtime.stall_watch import tick
        stall_watch._UNCHANGED.clear()
        store = MemoryStore()
        store.state["owner"] = {"machine": "m", "terminal": "t1"}
        reserve(store.state, 8, "development", "work", 1)
        cfg = {"project": store.state["project"], "machine": "m"}
        now, said = [1000.0], io_lines()
        broken = mock.Mock(side_effect=OSError("hc"))
        with self.clocked(now), mock.patch("sys.stderr", said):
            for minute in range(1, 8):
                tick(cfg, store, 1, minute * 60, 60, 1800, observe=broken)
                now[0] += 60
        self.assertEqual(said.getvalue().count("Stall check of #8 process defect"), 1)


def io_lines():
    import io
    return io.StringIO()


class AMonitorStepAndTheHostRefusalSweepStopAtTheirBound(unittest.TestCase):
    def test_a_monitor_step_that_fails_the_same_way_is_said_once_as_a_process_defect(self):
        from kit.runtime.monitor import DeliveryWatch
        watch = DeliveryWatch.__new__(DeliveryWatch)
        watch.cfg = dict(project="r")
        said, now = [], [1000.0]
        def broken():
            raise OSError("hc")
        with mock.patch("time.monotonic", lambda: now[0]):
            for _ in range(4):
                watch.step("Worker refill", broken, out=said.append)
                now[0] += 120
        self.assertEqual(sum("Monitor step Worker refill process defect" in line for line in said), 1)
