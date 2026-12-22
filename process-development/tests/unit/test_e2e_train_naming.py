"""End to end: train naming through the entry the broker calls (job_cli.collect_now), against the GitHub stub.

Each test runs the real job function with the real `gh` boundary replaced by tests/github_stub.py (REST and GraphQL with
recorded shapes) and asserts the journal and the exact writes the host received."""
from datetime import datetime, timezone
import inspect
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from contextlib import redirect_stderr

from kit.runtime import train_cleanup, train_naming
from kit.runtime.job_cli import collect_now
from kit.runtime.config import project_binding
from tests.e2e_project import E2E, TRAIN, train_body

EARLY = datetime(2026, 12, 22, 3, 31, 12, tzinfo=timezone.utc)        # 22:31 on the 21st in New York
OLD, NEW = "train/2026-12-22-0130", "train/2026-12-21-2231"
PROMOTE = "o/r/train-promotion/2026-12-22T03:31:00+00:00"


# origin/fix/early-promotion-survives-stale-read (quote(old, safe='')) sends the slash-named branch percent-encoded and retries the stale read; on a
# kit without that fix the rename is sent raw and the defect test below is an expected failure (it passes once the fix is in).
FIXED = "quote(" in inspect.getsource(train_naming)


def rename_path(branch):
    return "repos/o/r/branches/%s/rename" % (branch.replace("/", "%2F") if FIXED else branch)


class EarlyPromotion(E2E):
    def setUp(self):
        super().setUp()
        if FIXED:
            self.gh.switch(slash_policy="encoded")      # a raw slash in the path is refused, as the host may well do

    def promote(self, now=EARLY):
        with self.quiet():
            return collect_now(self.cfg, self.store, now, "train-promotion", director_window=self.window)

    def test_early_promotion_renames_the_slash_named_branch_and_the_train_is_promoted_under_the_new_name(self):
        number = self.train_branch(OLD)
        row, = self.promote()
        self.assertEqual(self.writes(), [
            ("POST", rename_path(OLD), {"new_name": NEW}),
            ("PATCH", "repos/o/r/pulls/%d" % number, {"title": "[train] 2026-12-21-2231: 1 PRs",
                                                      "body": self.writes()[1][2]["body"]})])
        sent = self.writes()[1][2]["body"]
        self.assertEqual(sent.count('"train": "%s"' % NEW), 2)
        self.assertNotIn(OLD, sent)
        self.assertEqual((row["started"], row["state"], row["slot"]), (True, "reserved", PROMOTE))
        held = self.store.state["jobs"][PROMOTE]["promotion"]
        self.assertEqual((held["branch"], held["train"]["pr"]), (NEW, number))
        pull = self.gh.model()["pulls"][str(number)]
        self.assertEqual((pull["head"], pull["state"], pull["draft"]), (NEW, "open", True))

    def test_a_host_that_refuses_the_rename_starts_nothing_and_writes_no_description(self):
        self.train_branch(OLD)
        self.gh.fault(r"POST repos/o/r/branches/.*/rename", status=422,
                      body=dict(message="Validation Failed", errors=[dict(resource="Repository", field="new_name", code="invalid")]))
        row, = self.promote()
        self.assertFalse(row["started"])
        self.assertIn("could not be renamed to %s" % NEW, row["reason"])
        self.assertEqual(self.store.state.get("jobs", {}), {})
        self.assertEqual([(a[0], a[3]) for a in self.gh.attempted_writes()], [("POST", 422)])
        self.assertEqual(self.gh.model()["pulls"]["1001"]["head"], OLD)

    @(lambda test: test if FIXED else unittest.expectedFailure(test))
    def test_defect_a_read_that_is_stale_right_after_the_rename_is_retried_and_the_train_promotes_under_its_new_name(self):
        """DEFECT (reported): the stale read refuses the promotion after the rename was written; the owner's next request
        looks for a train of the coming slot, finds none, and the renamed train is stranded until the next build renames
        it back."""
        self.train_branch(OLD)
        self.gh.switch(eventual_consistency=True)
        first, = self.promote()
        second = first if first["started"] else self.promote()[0]     # the fix retries the read inside one request
        self.assertTrue(second["started"], second.get("reason"))


BUILD_AT = datetime(2026, 12, 22, 1, 12, 7, tzinfo=timezone.utc)        # 20:12 on the 21st in New York: next promotion 01:30
CLOSE_NOTE = "The hourly train build found no Ready pull request left for this draft train"


class ScheduleChange(E2E):
    def setUp(self):
        super().setUp()
        if FIXED:
            self.gh.switch(slash_policy="encoded")

    def build(self, at=BUILD_AT):
        empty = lambda binding, status: dict(scanned=0, items=[], candidates=[], excluded=[])
        if True:
            return collect_now(self.cfg, self.store, at, "train-build", director_window=self.window, read_queue=empty,
                               read_riders=lambda binding, state: {})

    def said(self, run):
        buffer = io.StringIO()
        with redirect_stderr(buffer):
            run()
        return buffer.getvalue()

    def test_a_draft_named_for_a_time_the_schedule_no_longer_has_is_renamed_before_the_build_reads_the_inventory(self):
        number = self.train_branch("train/2026-12-22-0200")
        with self.quiet():
            row, = self.build()
        writes = self.writes()
        self.assertEqual([(w[0], w[1]) for w in writes[:2]], [("POST", rename_path("train/2026-12-22-0200")),
                                                              ("PATCH", "repos/o/r/pulls/%d" % number)])
        self.assertEqual(writes[0][2], {"new_name": "train/2026-12-22-0130"})
        self.assertEqual(writes[1][2]["title"], "[train] 2026-12-22-0130: 1 PRs")
        self.assertEqual(writes[1][2]["body"].count('"train": "train/2026-12-22-0130"'), 2)
        # the build found nothing to carry, so it then closes the draft it owns: under the new name, with its comment
        self.assertEqual([w[0] for w in writes[2:]], ["PR CLOSE"])
        self.assertIn(CLOSE_NOTE, writes[2][1])
        self.assertEqual((row["result"], row["started"]), ("empty-train", True))
        pull = self.gh.model()["pulls"][str(number)]
        self.assertEqual((pull["head"], pull["state"]), ("train/2026-12-22-0130", "closed"))

    def test_a_host_that_refuses_the_rename_closes_the_draft_so_the_next_build_carries_its_members(self):
        number = self.train_branch("train/2026-12-22-0200")
        self.gh.fault(r"POST repos/o/r/branches/.*/rename", status=422,
                      body=dict(message="Validation Failed", errors=[dict(resource="Repository", field="new_name", code="already_exists")]))
        said = self.said(self.build)
        self.assertIn("Train fault: train #%d is named train/2026-12-22-0200 but 02:00 is on no promotion schedule; not renamed" % number, said)
        self.assertIn("closed so that the next build carries its members under the right name", said)
        self.assertEqual([(a[0], a[3]) for a in self.gh.attempted_writes()][:2], [("POST", 422), ("PR CLOSE", 200)])
        self.assertEqual(self.gh.model()["pulls"][str(number)]["state"], "closed")

    def test_a_scheduled_train_a_later_slot_already_follows_and_a_train_out_of_draft_are_left_as_they_are(self):
        self.train_branch("train/2026-12-22-0130")
        self.train_branch("train/2026-12-22-0200", draft=False)
        said = self.said(self.build)
        self.assertIn("it is out of draft and is left as it is", said)
        self.assertEqual([w for w in self.writes() if w[0] in ("POST", "PATCH")], [])


class AssemblyOff(E2E):
    train = dict(branchPrefix="train/", timeZone="America/New_York", promotions=["01:30"])       # no generatedFiles: assembly is off

    def test_a_project_whose_train_assembly_is_off_names_nothing_and_writes_nothing(self):
        self.train_branch("train/2026-12-22-0200")
        with self.quiet():
            rows = collect_now(self.cfg, self.store, BUILD_AT, "train-build", director_window=self.window,
                               read_queue=lambda binding, status: dict(scanned=0, items=[], candidates=[], excluded=[]),
                               read_riders=lambda binding, state: {})
        self.assertEqual(self.writes(), [])
        self.assertEqual(self.gh.model()["pulls"]["1001"]["head"], "train/2026-12-22-0200")
        self.assertEqual(len(rows), 1)


class AfterTheRename(E2E):
    def test_the_off_schedule_name_is_read_back_as_its_own_slot_and_its_description_still_reads_as_a_train_record(self):
        number = self.train_branch(OLD)
        with self.quiet():
            collect_now(self.cfg, self.store, EARLY, "train-promotion", director_window=self.window)
        binding = project_binding(self.cfg["worktree"])
        rows = train_cleanup.open_trains(binding)
        self.assertEqual([(r["number"], r["headRefName"]) for r in rows], [(number, NEW)])
        self.assertEqual(rows[0]["instant"].astimezone(timezone.utc), datetime(2026, 12, 22, 3, 31, tzinfo=timezone.utc))
        self.assertEqual(train_cleanup.members(rows[0]["body"]), [7])
        read = subprocess.run([sys.executable, "-B", str(Path(train_cleanup.__file__).parents[1] / "scripts/train-record.py"),
                               "read", str(number), "--json"], cwd=self.root, capture_output=True, text=True,
                              env=dict(os.environ, PROCESS_PROJECT_ROOT=str(self.root)))
        self.assertEqual(read.returncode, 0, read.stderr)
        self.assertEqual(json.loads(read.stdout)["train"], NEW)


if __name__ == "__main__":
    unittest.main()
