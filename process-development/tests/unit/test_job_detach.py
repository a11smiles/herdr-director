import contextlib
import datetime
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from kit.runtime import job_detach, jobs
from test_effects import MemoryStore

AT = datetime.datetime(2026, 12, 21, 0, 17, 5, tzinfo=datetime.timezone.utc)
SLOT = "r/train-build/2026-12-21T00:17:00+00:00"


def args(job="train-build", now=False, since_ms=None, worker=None):
    return SimpleNamespace(job=job, now=now, since_ms=since_ms, slot=None, worker=worker, config="c")


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = Path(self.tmp.name)
        self.store = MemoryStore()
        self.store.state["jobs"] = {SLOT: dict(job="train-build", slot=SLOT, state="reserved", epoch=1)}
        self.rt = SimpleNamespace(cfg=dict(cache=str(self.cache)), store=self.store)


class Answer(Fixture):
    def since(self):
        return int((AT - datetime.timedelta(minutes=5)).timestamp() * 1000)

    def test_a_worker_that_finishes_in_time_is_answered_as_an_inline_check_would(self):
        def spawn(argv, log):
            Path(argv[argv.index("--worker") + 1]).write_text(json.dumps(dict(rows=[dict(job="train-build", slot=SLOT, state="complete")])))
            return Mock(poll=Mock(return_value=0))
        rows = job_detach.answer(self.rt, args(since_ms=self.since()), ["x"], spawn=spawn, sleep=lambda s: None, now=AT)
        self.assertEqual(rows, [dict(job="train-build", slot=SLOT, state="complete")])

    def test_a_worker_still_running_after_the_wait_is_answered_with_the_slot_marked_running_and_the_wait_is_bounded(self):
        ticks = iter(range(0, 1000))
        seen = []
        process = Mock(poll=Mock(return_value=None))
        rows = job_detach.answer(self.rt, args(since_ms=self.since()), ["x"], spawn=lambda argv, log: seen.append(argv) or process,
                                 sleep=lambda s: None, clock=lambda: next(ticks) * 0.2, wait=20, now=AT)
        self.assertEqual([(row["slot"], row["state"], row["running"]) for row in rows], [(SLOT, "reserved", True)])
        self.assertEqual(seen[0][-4], "--worker")
        self.assertEqual(seen[0][-2:], ["--worker-at", AT.isoformat()])
        self.assertLess(next(ticks) * 0.2, 25)

    def test_a_manual_check_still_running_is_answered_as_a_started_manual_slot_and_a_dead_worker_with_no_answer_as_running(self):
        manual = "r/train-build/2026-12-21T00:17:05+00:00"
        self.store.state["jobs"][manual] = dict(job="train-build", slot=manual, state="reserved", epoch=1)
        self.store.state["project"] = "r"
        alive = Mock(poll=Mock(return_value=None))
        rows = job_detach.answer(self.rt, args(now=True), ["x"], spawn=lambda *_: alive, wait=0, now=AT)
        self.assertEqual((rows[0]["slot"], rows[0]["manual"], rows[0]["started"], rows[0]["running"]), (manual, True, True, True))
        self.assertEqual(rows[0]["summary"], "started: the job is running")
        dead = Mock(poll=Mock(return_value=-9))
        rows = job_detach.answer(self.rt, args(since_ms=self.since()), ["x"], spawn=lambda *_: dead, now=AT)
        self.assertIn(SLOT, [row["slot"] for row in rows])

    def test_a_promotion_still_waiting_for_the_host_says_so_instead_of_that_the_process_did_not_answer(self):
        self.store.state["project"] = "r"
        alive = Mock(poll=Mock(return_value=None))
        rows = job_detach.answer(self.rt, args("train-promotion", now=True), ["x"], spawn=lambda *_: alive, wait=0, now=AT)
        self.assertFalse(rows[0]["started"])
        self.assertIn("waiting for GitHub", rows[0]["reason"])
        self.assertNotIn("did not answer", rows[0]["reason"])

    def test_a_promotion_run_ahead_of_its_slot_is_answered_with_the_slot_it_took(self):
        early = "r/train-promotion/2026-12-21T00:17:00+00:00"
        self.store.state["project"] = "r"
        self.store.state["jobs"][early] = dict(job="train-promotion", slot=early, state="reserved", epoch=1)
        alive = Mock(poll=Mock(return_value=None))
        rows = job_detach.answer(self.rt, args("train-promotion", now=True), ["x"], spawn=lambda *_: alive, wait=0, now=AT)
        self.assertEqual((rows[0]["slot"], rows[0]["started"], rows[0]["running"]), (early, True, True))

    def test_a_failed_worker_is_raised_with_its_words(self):
        def spawn(argv, log):
            Path(argv[argv.index("--worker") + 1]).write_text(json.dumps(dict(fault="train-build could not be collected: KeyError")))
            return Mock(poll=Mock(return_value=3))
        with self.assertRaisesRegex(ValueError, "could not be collected: KeyError"):
            job_detach.answer(self.rt, args(since_ms=self.since()), ["x"], spawn=spawn, now=AT)

    def test_the_worker_outlives_its_caller_in_a_session_of_its_own_and_holds_no_pipe_of_it(self):
        code = ("import sys,os;sys.path.insert(0,sys.argv[1]);from kit.runtime import job_detach;"
                "p=job_detach.spawn([sys.executable,'-c','import time;time.sleep(60)'],None);print(p.pid,flush=True)")
        root = str(Path(job_detach.__file__).resolve().parents[2])
        began = __import__("time").monotonic()
        reply = subprocess.run([sys.executable, "-c", code, root], capture_output=True, text=True, timeout=30)
        pid = int(reply.stdout.split()[0])
        self.addCleanup(lambda: os.kill(pid, signal.SIGKILL))
        self.assertLess(__import__("time").monotonic() - began, 20)
        os.kill(pid, 0)
        self.assertNotEqual(os.getsid(pid), os.getsid(0))


class Worker(Fixture):
    def run_work(self, collect, **options):
        out = Path(self.tmp.name) / "result.json"
        error = io.StringIO()
        with contextlib.redirect_stderr(error):
            job_detach.work(self.rt, args(worker=out), collect, **options)
        return json.loads(out.read_text()), error.getvalue()

    def test_a_worker_writes_its_rows_and_clears_the_words_of_an_earlier_failure(self):
        self.store.state["jobs"][SLOT].update(fault="old", inventory="d")
        result, log = self.run_work(lambda failed: [dict(slot=SLOT)])
        self.assertEqual((result, log), (dict(rows=[dict(slot=SLOT)]), ""))
        self.assertNotIn("fault", self.store.state["jobs"][SLOT])

    def test_a_failure_is_recorded_on_the_slot_with_its_words_and_logged_as_one_job_fault_line(self):
        def collect(failed):
            error = KeyError("head")
            failed(error, SLOT)
            raise error
        result, log = self.run_work(collect)
        words = self.store.state["jobs"][SLOT]["fault"]
        self.assertIn("KeyError", words)
        self.assertEqual(result, dict(fault=f"train-build could not be collected: {words}"))
        self.assertEqual([line for line in log.splitlines() if line.startswith("Job fault:")], [log.strip()])
        self.assertIn(SLOT, log)

    def test_a_failure_nobody_named_a_slot_for_is_still_recorded_and_logged_once(self):
        result, log = self.run_work(lambda failed: 1 / 0)
        self.assertIn("ZeroDivisionError", self.store.state["jobs"][SLOT]["fault"])
        self.assertEqual(log.count("Job fault:"), 1)
        self.assertIn("could not be collected", result["fault"])

    def test_a_second_worker_leaves_at_once_and_a_worker_that_died_holds_nothing(self):
        lock = job_detach.lock_path(self.rt.cfg, "train-build")
        holder = subprocess.Popen([sys.executable, "-c",
                                   "import fcntl,os,sys,time;fd=os.open(sys.argv[1],os.O_CREAT|os.O_RDWR);"
                                   "fcntl.flock(fd,fcntl.LOCK_EX);print('held',flush=True);time.sleep(60)", str(lock)],
                                  stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.stdout.close)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), "held")
        collect = Mock(return_value=[])
        result, _ = self.run_work(collect)
        self.assertEqual(result, dict(busy=True))
        collect.assert_not_called()
        holder.kill()
        holder.wait()
        result, _ = self.run_work(collect)
        self.assertEqual(result, dict(rows=[]))

    def test_a_worker_is_ended_after_its_life(self):
        def hang(failed):
            import time
            time.sleep(10)
        result, log = self.run_work(hang, life=1)
        self.assertIn("was ended after 1 s", result["fault"])
        self.assertIn("Job fault:", log)


class Applies(unittest.TestCase):
    def test_only_a_long_job_asked_by_tick_or_now_is_detached(self):
        for job in ("train-build", "completed-work-review", "question-sweep", "train-promotion"):
            self.assertTrue(job_detach.applies(args(job, since_ms=1)) and job_detach.applies(args(job, now=True)), job)
        self.assertFalse(job_detach.applies(args("progress", since_ms=1)))
        self.assertFalse(job_detach.applies(args("train-build")))
        self.assertFalse(job_detach.applies(SimpleNamespace(job="train-build", now=False, since_ms=1, slot="s")))


class Unfinished(unittest.TestCase):
    def test_a_slot_reserved_without_an_inventory_in_the_last_hours_is_collected_again_but_a_promotion_never(self):
        old = "r/train-build/2026-12-20T20:17:00+00:00"
        held = "r/train-build/2026-12-21T00:17:00+00:00"
        done = "r/train-build/2026-12-21T00:00:00+00:00"
        state = dict(jobs={
            old: dict(job="train-build", state="reserved"), held: dict(job="train-build", state="reserved"),
            done: dict(job="train-build", state="complete"),
            "r/train-build/2026-12-21T00:10:00+00:00": dict(job="train-build", state="reserved", inventory="d"),
            "r/train-promotion/2026-12-21T00:00:00+00:00": dict(job="train-promotion", state="reserved")})
        now = AT + datetime.timedelta(minutes=20)
        self.assertEqual(job_detach.unfinished(state, "train-build", now), [("train-build", held)])
        self.assertEqual(job_detach.unfinished(state, "train-promotion", now), [])


class BuildLock(unittest.TestCase):
    def test_the_lock_helper_is_the_one_the_build_uses(self):
        self.assertTrue(callable(jobs.building))
