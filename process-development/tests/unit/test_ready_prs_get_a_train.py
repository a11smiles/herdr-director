"""Ready pull requests get a train at the next hourly build: the build is started, recorded, and never held by a promotion
that has already merged, and a Ready place never names a build time that is past."""
import contextlib
import datetime
import io
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kit.runtime import broker_cli, job_detach, places
from kit.runtime.dispatch import Refused
from kit.runtime.train_slots import build_deferral
from test_broker_cli_main import Harness, setUpModule, tearDownModule  # noqa: F401
from test_effects import MemoryStore

AT = datetime.datetime(2026, 12, 22, 6, 17, 5, tzinfo=datetime.timezone.utc)
SLOT = "o/r/train-build/2026-12-22T06:17:00+00:00"


class WorkerOutlivesItsCaller(unittest.TestCase):
    """An installed entry point runs from a private snapshot of the release that it deletes when it exits. The detached
    worker of a train build runs on for minutes after the caller (which waits 20 s) has gone."""

    def test_the_detached_worker_is_not_launched_from_the_snapshot_its_caller_deletes_at_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            installed = home / ".process/bin/process-broker"
            installed.parent.mkdir(parents=True)
            installed.write_text("#!/usr/bin/env python3\n")
            snapshot = home / ".process/state/snapshots/7a41f4be56d91a7b-p46179-ff189727/kit"
            (snapshot / "bin").mkdir(parents=True)
            (snapshot / "bin/process-broker").write_text("#!/usr/bin/env python3\n")
            h = Harness()
            with patch.object(broker_cli, "__file__", str(snapshot / "runtime/broker_cli.py")), \
                    patch.object(Path, "home", return_value=home), \
                    patch("kit.runtime.job_detach.answer", return_value=[]) as answer:
                h.operate(["inventory-due", "--job", "train-build", "--since-ms", "2000"])
        argv = answer.call_args.args[2]
        script = str(argv[argv.index("inventory-due") - 1])
        self.assertNotIn("/state/snapshots/", script)
        self.assertEqual(script, str(installed))


class LostSlot(unittest.TestCase):
    """A worker that dies before it recorded anything left the slot unrecorded; the caller answered no rows, the
    scheduler moved its `checked` mark past the slot, and the build waited a whole hour more."""

    def test_a_worker_that_died_with_nothing_recorded_for_a_due_slot_is_a_failed_check_not_an_empty_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore()
            store.state["jobs"] = {}
            rt = SimpleNamespace(cfg=dict(cache=tmp), store=store)
            since = int((AT - datetime.timedelta(minutes=5)).timestamp() * 1000)
            args = SimpleNamespace(job="train-build", now=False, since_ms=since, slot=None, worker=None, config="c")
            dead = Mock(poll=Mock(return_value=1))
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(Refused):
                job_detach.answer(rt, args, ["x"], spawn=lambda *_: dead, sleep=lambda s: None, now=AT)


class CompletedPromotionStopsReserving(unittest.TestCase):
    TRAIN = dict(timeZone="America/New_York", promotions=["01:30", "13:30"], readyStatus="Ready")
    BINDING = dict(slug="o/r", project=dict(train=TRAIN))
    PROMOTION = "o/r/train-promotion/2026-12-22T06:30:00+00:00"

    def test_a_promotion_run_ahead_of_its_slot_that_has_merged_no_longer_defers_the_builds_before_that_slot(self):
        merged = dict(job="train-promotion", state="complete", manual=True,
                      promotion=dict(branch="train/2026-12-22-0130", train=dict(pr=967, merge="588a41b4fbd1")))
        early = "o/r/train-build/2026-12-22T05:17:00+00:00"
        self.assertIsNone(build_deferral(self.BINDING, {"jobs": {self.PROMOTION: merged}}, early))

    def test_a_promotion_still_at_work_keeps_its_slot_reserved(self):
        working = dict(job="train-promotion", state="reserved", manual=True)
        early = "o/r/train-build/2026-12-22T05:17:00+00:00"
        self.assertIn("has reserved its slot", build_deferral(self.BINDING, {"jobs": {self.PROMOTION: working}}, early))


class ReadyPlaceNamesAPastBuild(unittest.TestCase):
    BUILD = "o/r/train-build/2026-12-18T%s:17:00+00:00"
    APPROVED = 1797599025  # 2026-12-18 13:03:45 UTC

    def state(self):
        review = dict(issue=412, stage="delivery-review", status="settled", disposition="approved", pr=442, head="h",
                      settledAt=self.APPROVED)
        return dict(epoch=3, actions=dict(review=review), issueTeams={}, tasks={}, landedTasks={}, repairQueue=dict(slot="s", routes=[]),
                    migrationInventory={"412": dict(pr=442, head="h", next="resume-existing-pr",
                                                    completionCheck=dict(pr=442, head="h", status="Complete"))},
                    jobs={self.BUILD % "12": dict(job="train-build", state="complete")})

    def test_a_ready_pull_request_whose_next_build_time_has_passed_with_no_build_recorded_is_a_defect_naming_that_build(self):
        # Last recorded build 12:17; the approval at 13:03; it is 14:30 and no 13:17 or 14:17 build was recorded.
        now = datetime.datetime(2026, 12, 18, 14, 30, tzinfo=datetime.timezone.utc).timestamp()
        with patch("kit.runtime.places.time.time", return_value=now):
            place, detail, _ = places.task_place(self.state(), 412)
        self.assertEqual(place, "none")
        self.assertIn("14:17", detail)
        self.assertNotIn("waits for the next train build (13:17 UTC)", detail)


if __name__ == "__main__":
    unittest.main()
