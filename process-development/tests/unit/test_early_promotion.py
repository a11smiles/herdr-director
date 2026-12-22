"""End to end: a promotion run by hand ahead of its slot survives a host that reads stale, a run that finds the train already
renamed, and a rename that applied only half; through the entry the broker calls (job_cli.collect_now) against the GitHub stub.

Each test asserts the receipt row, the journal and the exact writes the host received."""
from datetime import datetime, timedelta, timezone
from unittest import mock

from kit.runtime import job_cli
from kit.runtime import train_naming
from kit.runtime.job_cli import collect_now
from kit.runtime.promotion import observe_train
from tests.e2e_project import E2E, TRAIN, train_body

EARLY = datetime(2026, 12, 22, 3, 31, 12, tzinfo=timezone.utc)        # 22:31 on the 21st in New York; the slot is 01:30
OLD, NEW = "train/2026-12-22-0130", "train/2026-12-21-2231"
PROMOTE = "o/r/train-promotion/2026-12-22T03:31:00+00:00"
TITLE = "[train] 2026-12-21-2231: 1 PRs"
NEXT, LATER = "train/2026-12-21-2232", "o/r/train-promotion/2026-12-22T03:32:00+00:00"


class Early(E2E):
    def promote(self, now=EARLY, **kw):
        with self.quiet():
            return collect_now(self.cfg, self.store, now, "train-promotion", director_window=self.window, **kw)

    def kinds(self):
        return [(w[0], w[1].split("/")[-1] if w[0] == "PATCH" else w[1]) for w in self.writes()]


class StaleRead(Early):
    def test_two_stale_reads_in_a_row_after_the_rename_never_complete_the_slot_without_its_train(self):
        number = self.train_branch(OLD)
        seen = []

        def observe(binding, slot):
            found = observe_train(binding, slot)
            if not any(w[0] == "POST" for w in self.writes()):
                return found
            seen.append(slot)
            return dict(found, train=None) if len(seen) in (1, 2) or len(seen) >= 4 else found
        row, = self.promote(observe=observe)
        self.assertTrue(row["started"], row.get("reason"))
        held = self.store.state["jobs"][PROMOTE]
        self.assertEqual((held["promotion"]["train"] or {}).get("pr"), number)
        self.assertEqual(held["promotion"]["branch"], NEW)

    def test_a_read_that_is_stale_right_after_the_rename_does_not_fail_the_run(self):
        number = self.train_branch(OLD)
        self.gh.switch(eventual_consistency=True)
        row, = self.promote()
        self.assertTrue(row["started"], row.get("reason"))
        self.assertEqual(row["slot"], PROMOTE)
        self.assertEqual([w[0] for w in self.writes()], ["POST", "PATCH"])
        held = self.store.state["jobs"][PROMOTE]["promotion"]
        self.assertEqual((held["branch"], held["train"]["pr"]), (NEW, number))

    def test_a_host_that_stays_unreadable_refuses_with_the_state_it_was_left_in_and_the_next_run_adopts_the_train(self):
        number = self.train_branch(OLD)
        self.gh.fault(r"POST graphql", status=502, times=30, skip=2)
        with mock.patch.object(job_cli, "PAUSES", (0, 0, 0), create=True):
            first, = self.promote()
        self.assertFalse(first["started"])
        self.assertIn("renamed to %s" % NEW, first["reason"])
        self.assertIn("not readable", first["reason"])
        self.gh.edit(lambda s: s["faults"].clear())
        second, = self.promote(EARLY + timedelta(minutes=1))
        self.assertTrue(second["started"], second.get("reason"))
        self.assertEqual(second["slot"], LATER)
        self.assertEqual([w[0] for w in self.writes()], ["POST", "PATCH", "POST", "PATCH"])


class AlreadyRenamed(Early):
    def test_a_second_run_in_the_same_minute_adopts_the_train_named_for_that_minute(self):
        number = self.train_branch(NEW, body=train_body(NEW))
        row, = self.promote()
        self.assertTrue(row["started"], row.get("reason"))
        self.assertEqual(row["slot"], PROMOTE)
        self.assertEqual(self.writes(), [])
        self.assertEqual(self.store.state["jobs"][PROMOTE]["promotion"]["train"]["pr"], number)

    def test_a_retry_a_minute_later_adopts_it_and_names_it_for_the_minute_it_is_promoted(self):
        number = self.train_branch(NEW, body=train_body(NEW))
        row, = self.promote(EARLY + timedelta(minutes=1))
        self.assertTrue(row["started"], row.get("reason"))
        self.assertEqual(row["slot"], LATER)
        self.assertEqual([(w[0], w[1]) for w in self.writes()][0],
                         ("POST", "repos/o/r/branches/train%2F2026-12-21-2231/rename"))
        self.assertEqual(self.gh.model()["pulls"][str(number)]["head"], NEXT)
        self.assertEqual(self.store.state["jobs"][LATER]["promotion"]["branch"], NEXT)

    def test_a_train_named_for_a_minute_long_past_is_not_adopted(self):
        self.train_branch(NEW, body=train_body(NEW))
        row, = self.promote(EARLY + timedelta(hours=3))
        self.assertFalse(row["started"])
        self.assertIn(NEW, row["reason"])

    def test_no_train_open_is_refused_with_the_trains_that_are(self):
        self.train_branch("train/2026-12-22-0530")
        row, = self.promote()
        self.assertFalse(row["started"])
        self.assertIn("06:30", row["reason"])
        self.assertIn("train/2026-12-22-0530", row["reason"])

    def test_no_train_open_at_all_says_so(self):
        row, = self.promote()
        self.assertFalse(row["started"])
        self.assertIn("no train is open", row["reason"])
        self.assertIn("none", row["reason"])


class HalfApplied(Early):
    def test_a_title_that_could_not_be_written_is_written_by_the_next_run_and_the_branch_is_not_renamed_twice(self):
        number = self.train_branch(OLD)
        self.gh.fault(r"PATCH repos/o/r/pulls/.*", status=500)
        first, = self.promote()
        self.assertFalse(first["started"])
        self.assertIn("renamed to %s" % NEW, first["reason"])
        second, = self.promote()
        self.assertTrue(second["started"], second.get("reason"))
        self.assertEqual([(a[0], a[3]) for a in self.gh.attempted_writes()], [("POST", 201), ("PATCH", 500), ("PATCH", 200)])
        sent = self.writes()[1][2]
        self.assertEqual((sent["title"], sent["body"].count('"train": "%s"' % NEW)), (TITLE, 2))
        self.assertEqual(self.gh.model()["pulls"][str(number)]["head"], NEW)

    def test_a_title_that_could_not_be_written_is_completed_under_the_current_minutes_name_by_a_later_run(self):
        number = self.train_branch(OLD)
        self.gh.fault(r"PATCH repos/o/r/pulls/.*", status=500)
        self.promote()
        row, = self.promote(EARLY + timedelta(minutes=1))
        self.assertTrue(row["started"], row.get("reason"))
        self.assertEqual([(a[0], a[3]) for a in self.gh.attempted_writes()],
                         [("POST", 201), ("PATCH", 500), ("POST", 201), ("PATCH", 200)])
        sent = self.writes()[-1][2]
        self.assertEqual((sent["title"], sent["body"].count('"train": "%s"' % NEXT)), ("[train] 2026-12-21-2232: 1 PRs", 2))
        self.assertEqual(self.gh.model()["pulls"][str(number)]["head"], NEXT)


class RemovedTime(Early):
    train = dict(TRAIN, promotions=["02:00", "05:30", "09:30"])

    def test_a_draft_named_for_a_time_the_schedule_dropped_is_named_for_the_minute_it_is_promoted(self):
        number = self.train_branch(OLD)                                            # 01:30 is no longer scheduled
        at = datetime(2026, 12, 22, 6, 40, 9, tzinfo=timezone.utc)                  # 01:40 in New York
        row, = self.promote(at)
        self.assertTrue(row["started"], row.get("reason"))
        self.assertEqual(row["slot"], "o/r/train-promotion/2026-12-22T06:40:00+00:00")
        self.assertEqual(self.gh.model()["pulls"][str(number)]["head"], "train/2026-12-22-0140")
        self.assertEqual(self.store.state["jobs"][row["slot"]]["promotion"]["branch"], "train/2026-12-22-0140")


class Faults(Early):
    def test_a_failure_that_is_not_a_refusal_while_looking_for_a_renamed_train_is_reported_in_its_words(self):
        with mock.patch.object(train_naming, "open_trains", side_effect=OSError("disk gone")):
            row, = self.promote()
        self.assertFalse(row["started"])
        self.assertIn("disk gone", row["reason"])


class SlashName(Early):
    def test_a_branch_with_a_slash_is_sent_percent_encoded(self):
        self.train_branch(OLD)
        self.promote()
        self.assertEqual(self.writes()[0][:2], ("POST", "repos/o/r/branches/train%2F2026-12-22-0130/rename"))
