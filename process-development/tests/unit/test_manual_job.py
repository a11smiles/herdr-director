import io
from contextlib import redirect_stderr
from datetime import datetime, timezone
import unittest
from unittest.mock import Mock, patch
from kit.runtime.job_cli import collect_now, slot_rows
from kit.runtime.scheduler import due
from kit.runtime.manual_job import in_flight, manual_slot, mark, said
from test_effects import MemoryStore

NOW = datetime.fromisoformat("2026-12-07T19:17:42+00:00")
WINDOW = dict(terminal="t1", sinceMs=int(NOW.replace(minute=0).timestamp() * 1000))
POLICY = dict(timezone="UTC", jobs={"train-build": dict(group="train", minutes=[17]),
                                    "train-promotion": dict(group="train", minutes=[0]),
                                    "progress": dict(group="session-timers", minutes=[17])})
BINDING = dict(slug="r", project=dict(train=dict(readyStatus="Ready")))


def owned(**cfg):
    store = MemoryStore()
    store.state["owner"] = dict(machine="m", terminal="t1")
    return store, dict(project="r", machine="m", worktree="/fixture", trainEnabled=True, **cfg)


def ask(store, cfg, job, **options):
    with patch("kit.runtime.job_cli.project_binding", return_value=BINDING), \
            patch("kit.runtime.job_cli.schedules", return_value=POLICY), \
            patch("kit.runtime.job_cli.close_emptied_draft_train"), redirect_stderr(io.StringIO()):
        options.setdefault("director_window", lambda *_: WINDOW)
        return collect_now(cfg, store, NOW, job, **options)


class ManualJobTests(unittest.TestCase):
    def test_a_manual_build_takes_its_own_slot_through_the_scheduled_path_and_is_marked(self):
        store, cfg = owned()
        read = Mock(return_value=dict(scanned=2, items=[dict(issue=1), dict(issue=2)], candidates=[], excluded=[]))
        row, = ask(store, cfg, "train-build", read_queue=read)
        self.assertEqual(row["slot"], "r/train-build/2026-12-07T19:17:42+00:00")
        self.assertEqual((row["state"], row["result"], row["manual"], row["started"]), ("complete", "empty-train", True, True))
        self.assertIn("nothing is eligible", row["summary"])
        self.assertIs(store.state["jobs"][row["slot"]]["manual"], True)
        # the schedule's own slot of the same minute is another slot: the tick takes it as before, once
        scheduled, = [slot for job, slot in due("r", NOW.replace(second=0), schedules=POLICY, train_enabled=True)
                      if job == "train-build"]
        self.assertEqual(scheduled, "r/train-build/2026-12-07T19:17:00+00:00")
        self.assertNotIn(scheduled, store.state["jobs"])
        self.assertEqual(len(store.state["jobs"]), 1)

    def test_a_request_while_a_slot_of_the_job_is_unfinished_starts_nothing_and_says_which(self):
        store, cfg = owned()
        slot = "r/train-build/2026-12-07T19:17:00+00:00"
        store.state["jobs"] = {slot: dict(job="train-build", slot=slot, state="reserved", epoch=1)}
        read = Mock()
        row, = ask(store, cfg, "train-build", read_queue=read)
        self.assertEqual((row["started"], row["manual"], row["slot"]), (False, True, slot))
        self.assertEqual(row["reason"], "already running: train-build 19:17 (reserved)")
        read.assert_not_called()
        self.assertEqual(list(store.state["jobs"]), [slot])

    def test_a_stopped_director_a_paused_group_and_a_build_that_would_be_deferred_start_nothing(self):
        store, cfg = owned()
        row, = ask(store, cfg, "train-build", director_window=lambda *_: None)
        self.assertEqual(row["reason"], "project Director is stopped")
        row, = ask(store, cfg, "progress")
        self.assertEqual(row["reason"], "managed delivery is paused for this project")
        with patch("kit.runtime.train_slots.build_deferral", return_value="the 20:00 promotion has reserved its slot"):
            row, = ask(store, cfg, "train-build", read_queue=Mock())
        self.assertIn("the 20:00 promotion has reserved its slot", row["reason"])
        self.assertFalse(row["started"])
        self.assertEqual(store.state.get("jobs", {}), {})

    def test_a_promotion_is_never_started_without_an_open_train_and_is_never_a_second_one(self):
        store, cfg = owned()
        observe = Mock(return_value=dict(branch="train/2026-12-07-2000", train=None))
        with patch("kit.runtime.train_slots.next_promotion", return_value=("r/train-promotion/2026-12-07T20:00:00+00:00",
                                                                           datetime.fromisoformat("2026-12-07T20:00:00+00:00"))):
            row, = ask(store, cfg, "train-promotion", observe=observe)
            self.assertIn("no train is open for the 20:00 promotion", row["reason"])
            self.assertEqual(store.state.get("jobs", {}), {})
            slot = "r/train-promotion/2026-12-07T20:00:00+00:00"
            store.state["jobs"] = {slot: dict(job="train-promotion", slot=slot, state="reserved", epoch=1)}
            row, = ask(store, cfg, "train-promotion", observe=observe)
        self.assertIn("already running: train-promotion 20:00", row["reason"])

    def test_a_refusal_of_the_service_is_a_row_in_words(self):
        from kit.runtime.dispatch import Refused
        store, cfg = owned(sessionTimersEnabled=True)
        with patch("kit.runtime.job_cli.collect_job", side_effect=Refused("progress report requires current project ownership")):
            row, = ask(store, cfg, "progress")
        self.assertEqual((row["started"], row["reason"]),
                         (False, "not started: progress report requires current project ownership"))

    def test_slots_and_words(self):
        slot = manual_slot("r", "progress", datetime.fromisoformat("2026-12-07T19:17:00+00:00"))
        self.assertEqual(slot, "r/progress/2026-12-07T19:17:01+00:00")
        self.assertEqual(manual_slot("r", "progress", NOW.replace(microsecond=5)), "r/progress/2026-12-07T19:17:42+00:00")
        self.assertIsNone(in_flight(dict(jobs={"a": dict(job="x", state="complete")}), "x"))
        self.assertEqual(said(dict(state="complete", result="deferred-for-promotion", reason="why")),
                         "the build was deferred for the promotion (why)")
        self.assertEqual(said(dict(state="reserved")), "started: the job is running")

    def test_a_slot_is_read_back_for_the_run_list(self):
        store, cfg = owned()
        slot = "r/train-build/2026-12-07T19:17:42+00:00"
        self.assertEqual(slot_rows(cfg, store, "train-build", slot), [])
        store.state["jobs"] = {slot: dict(job="train-build", slot=slot, state="reserved", epoch=1)}
        mark(store, 1, slot)
        row, = slot_rows(cfg, store, "train-build", slot)
        self.assertEqual((row["state"], row["manual"]), ("reserved", True))
        store.state["jobs"][slot].update(state="complete", result="empty-train")
        self.assertEqual(slot_rows(cfg, store, "train-build", slot)[0]["state"], "complete")
