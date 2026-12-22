import contextlib
import io
from datetime import datetime, timezone
import unittest
from unittest.mock import Mock, patch

from kit.runtime import broker_cli, job_cli, job_detach
from test_broker_cli_main import Harness, setUpModule, tearDownModule  # noqa: F401
from test_manual_job import BINDING, POLICY, owned

LATE = datetime(2026, 12, 21, 0, 40, 30, tzinfo=timezone.utc)
STALE = "r/train-build/2026-12-21T00:17:00+00:00"
WINDOW = dict(terminal="t1", sinceMs=int(datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc).timestamp() * 1000))
EMPTY = dict(scanned=0, items=[], candidates=[], excluded=[])


def tick(store, cfg, **options):
    since = datetime(2026, 12, 21, 0, 30, tzinfo=timezone.utc)
    with patch("kit.runtime.job_cli.project_binding", return_value=BINDING), \
            patch("kit.runtime.job_cli.schedules", return_value=POLICY), \
            patch("kit.runtime.job_cli.close_emptied_draft_train"), contextlib.redirect_stderr(io.StringIO()):
        return job_cli.collect_due(cfg, store, LATE, job_name="train-build", since=since,
                                   director_window=lambda *_: WINDOW, **options)


class TickResumes(unittest.TestCase):
    def reserved(self):
        store, cfg = owned()
        store.state["jobs"] = {STALE: dict(job="train-build", slot=STALE, state="reserved", epoch=1)}
        return store, cfg

    def test_a_detached_tick_collects_the_slot_a_dead_worker_left_reserved_and_an_inline_tick_does_not(self):
        store, cfg = self.reserved()
        self.assertEqual(tick(store, cfg, read_queue=Mock(return_value=EMPTY)), [])
        rows = tick(store, cfg, read_queue=Mock(return_value=EMPTY), resume=True)
        self.assertEqual([(row["slot"], row["state"], row["result"]) for row in rows], [(STALE, "complete", "empty-train")])

    def test_a_slot_that_fails_is_named_to_the_fault_hook_and_the_failure_still_reaches_the_caller(self):
        store, cfg = self.reserved()
        seen = []
        with self.assertRaises(KeyError):
            tick(store, cfg, read_queue=Mock(side_effect=KeyError("head")), resume=True,
                 on_fault=lambda error, slot: seen.append((type(error).__name__, slot)))
        self.assertEqual(seen, [("KeyError", STALE)])


class Dispatch(unittest.TestCase):
    def test_a_long_job_check_is_answered_by_a_detached_worker_and_the_worker_runs_the_collection_with_resume(self):
        h = Harness()
        with patch("kit.runtime.job_detach.answer", return_value=[dict(state="reserved", running=True)]) as answer:
            result = h.operate(["inventory-due", "--job", "train-build", "--since-ms", "2000"])
        self.assertEqual(result, [dict(state="reserved", running=True)])
        argv = answer.call_args.args[2]
        self.assertIn("--since-ms", argv)
        h = Harness()
        with patch("kit.runtime.job_detach.work") as work, patch.object(broker_cli, "collect_due", return_value=[]) as due:
            result = h.operate(["inventory-due", "--job", "train-build", "--since-ms", "2000",
                                "--worker", "/tmp/out", "--worker-at", "2026-12-21T00:17:05+00:00"])
            work.call_args.args[2](Mock())
        self.assertIs(result, broker_cli._PRINTED)
        self.assertEqual((due.call_args.kwargs["resume"], due.call_args.args[2].isoformat()),
                         (True, "2026-12-21T00:17:05+00:00"))

    def test_progress_and_slot_reads_stay_inline_and_worker_options_need_a_job_and_both_halves(self):
        for argv in (["inventory-due", "--job", "progress", "--since-ms", "2000"],):
            h = Harness()
            with patch.object(broker_cli, "collect_due", return_value=["inline"]), patch("kit.runtime.job_detach.answer") as answer:
                self.assertEqual(h.operate(argv), ["inline"])
            answer.assert_not_called()
        for argv in (["inventory-due", "--job", "train-build", "--since-ms", "1", "--worker", "/x"],
                     ["inventory-due", "--job", "train-build", "--slot", "s", "--worker", "/x", "--worker-at", "t"],
                     ["state", "--worker", "/x", "--worker-at", "t"]):
            code, _, error = Harness().run(argv)
            self.assertEqual(code, 2, argv)
            self.assertIn("--worker", error)
