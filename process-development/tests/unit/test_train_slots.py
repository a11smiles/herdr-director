"""A build that cannot be reviewed before the next promotion slot, or that meets a reserved promotion, leaves the train alone."""
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timezone
from unittest.mock import Mock, patch

from kit.runtime import assembly_service as service_module, job_cli
from kit.runtime.assembly_service import AssemblyService
from kit.runtime.train_slots import build_deferral, next_promotion
from test_effects import MemoryStore

TRAIN = dict(timeZone="America/New_York", promotions=["01:30", "13:30"], readyStatus="Ready")
BINDING = dict(slug="o/r", project=dict(train=TRAIN))
SLOT = "o/r/train-build/2026-12-09T01:17:00+00:00"
PROMOTION = "o/r/train-promotion/2026-12-21T06:30:00+00:00"
READY = dict(scanned=1, items=[dict(issue=432)], candidates=[dict(pr=621, head="a" * 40, issues=[432])], excluded=[])


class SlotRuleTests(unittest.TestCase):
    def test_the_next_promotion_is_the_first_configured_local_time_at_or_after_the_instant(self):
        at = lambda h, m: datetime(2026, 12, 21, h, m, tzinfo=timezone.utc)
        self.assertEqual(next_promotion(BINDING, at(5, 17))[0], PROMOTION)
        self.assertEqual(next_promotion(BINDING, at(6, 30))[0], PROMOTION)
        self.assertEqual(next_promotion(BINDING, at(6, 31))[0], "o/r/train-promotion/2026-12-21T18:30:00+00:00")

    def test_a_build_inside_the_lead_or_after_a_reserved_promotion_is_deferred_and_an_early_one_is_not(self):
        late, early = "o/r/train-build/2026-12-21T06:17:00+00:00", "o/r/train-build/2026-12-21T01:17:00+00:00"
        self.assertIn("before the 06:30 UTC promotion", build_deferral(BINDING, {}, late))
        self.assertIsNone(build_deferral(BINDING, {}, early))
        self.assertIn("has reserved its slot", build_deferral(BINDING, {"jobs": {PROMOTION: {}}}, early))


class CollectionTests(unittest.TestCase):
    def collect(self, slot):
        store = MemoryStore()
        store.state.update(project="o/r", owner=dict(machine="m"), epoch=1)
        read, said = Mock(return_value=READY), io.StringIO()
        with patch.object(job_cli, "train_queue", read), patch.object(job_cli, "close_emptied_draft_train") as close, \
                contextlib.redirect_stderr(said):
            record = job_cli.collect_job(dict(machine="m", witness="/w"), store, store.state, BINDING, "train-build", slot,
                                         datetime(2026, 12, 21, 6, 17, tzinfo=timezone.utc), read_queue=Mock(),
                                         read_reviews=None, read_questions=None, read_progress=Mock(), observe=Mock())
        return record, read, said.getvalue(), close

    def test_a_build_at_17_before_a_30_slot_leaves_the_train_and_its_members_for_the_next_one(self):
        record, read, said, close = self.collect("o/r/train-build/2026-12-21T06:17:00+00:00")
        self.assertEqual((record["state"], record["result"]), ("complete", "deferred-for-promotion"))
        self.assertNotIn("candidates", record)
        close.assert_not_called()
        self.assertEqual(said.count("deferred"), 1)
        self.assertIn("for the next train", said)

    def test_a_build_hours_before_the_slot_takes_the_ready_inventory_as_before(self):
        record, read, said, _ = self.collect("o/r/train-build/2026-12-21T01:17:00+00:00")
        self.assertEqual((record["state"], record["candidates"]), ("reserved", READY["candidates"]))
        self.assertEqual(said, "")


class PublicationTests(unittest.TestCase):
    def test_a_build_cannot_publish_to_the_train_of_a_slot_whose_promotion_is_reserved(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        cfg = dict(machine="host", worktree=str(root), witness=str(root / "journal"), workerImage="image")
        store = MemoryStore()
        build = dict(job="train-build", state="reserved", next="publish-train", assembly="x", build="y",
                     candidates=[dict(pr=2, head="a" * 40)])
        store.state.update(project="o/r", owner=dict(machine="host"),
                           jobs={SLOT: build, "o/r/train-promotion/2026-12-09T06:30:00+00:00": dict(job="train-promotion", state="reserved")})
        service = AssemblyService(cfg, store, Mock(return_value=True))
        self.addCleanup(service.close)
        binding = dict(slug="o/r", root=str(root), project=dict(train=TRAIN))
        publish, said = Mock(), io.StringIO()
        packet = dict(branch="train/x", prior=None, prs=[dict(pr=2, head="a" * 40)], pages=[])
        with patch.object(service_module, "project_binding", return_value=binding), contextlib.redirect_stderr(said):
            service.advance(capture=Mock(return_value=packet), publish=publish, member_checks=lambda *_: {})
        publish.assert_not_called()
        job = store.state["jobs"][SLOT]
        self.assertEqual((job["state"], job["result"]), ("complete", "deferred-for-promotion"))
        self.assertIn("reserved its slot", said.getvalue())


class EndedSlotTests(unittest.TestCase):
    """A build that began long before its promotion and is still unpublished once that promotion has completed must not
    publish a train named for the slot that ended: a train's name is the promotion time it will actually merge at."""
    LATE = "o/r/train-build/2026-12-21T05:17:00+00:00"
    NEXT = "o/r/train-build/2026-12-21T07:17:00+00:00"
    DONE = {"jobs": {PROMOTION: dict(job="train-promotion", state="complete")}}
    BINDING = dict(slug="o/r", project=dict(train=dict(TRAIN, branchPrefix="train/", timeZone="UTC", promotions=["06:30", "18:30"])))

    def test_a_build_unpublished_after_its_promotion_completed_is_left_for_the_next_train(self):
        self.assertIn("06:30 UTC promotion has already run", build_deferral(self.BINDING, self.DONE, self.LATE))
        self.assertIsNone(build_deferral(self.BINDING, self.DONE, self.NEXT))

    def test_the_build_of_the_next_hour_feeds_the_next_promotion(self):
        self.assertEqual(next_promotion(self.BINDING, datetime(2026, 12, 21, 7, 17, tzinfo=timezone.utc))[0],
                         "o/r/train-promotion/2026-12-21T18:30:00+00:00")


if __name__ == "__main__":
    unittest.main()
