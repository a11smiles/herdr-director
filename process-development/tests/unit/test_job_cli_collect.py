import json
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import job_cli
from kit.runtime.dispatch import Refused

NOW = datetime(2026, 12, 2, 6, 30, tzinfo=timezone.utc)
HEAD = "a" * 40


def collect(job, **seams):
    names = dict(read_queue=Mock(), read_reviews=None, read_questions=None, read_progress=Mock(), observe=Mock())
    names.update(seams)
    binding = dict(slug="o/r", project=dict(train=dict(readyStatus="Ready")))
    cfg = dict(machine="m", witness="/w/witness")
    return job_cli.collect_job(cfg, "store", dict(epoch=3), binding, job, "slot", NOW, **names)


class CollectJobTests(unittest.TestCase):
    def test_session_jobs_are_handed_to_their_own_collectors_with_the_slot_and_epoch(self):
        with patch("kit.runtime.coaching.prepare_window", return_value="coached") as coach, \
                patch("kit.runtime.review_repair.collect", return_value="repaired") as repair, \
                patch("kit.runtime.stall_watch.policy", return_value=(60, 300)), \
                patch("kit.runtime.stall_watch.tick", return_value="ticked") as tick:
            self.assertEqual(collect("coaching"), "coached")
            coach.assert_called_once_with(dict(machine="m", witness="/w/witness"), "store", 3, "slot")
            self.assertEqual(collect("review-repair"), "repaired")
            self.assertEqual(repair.call_args.args[3:], ("slot", dict(slug="o/r", project=dict(train=dict(readyStatus="Ready"))),
                                                         NOW.date()))
            self.assertEqual(collect("stall-watchdog"), "ticked")
            self.assertEqual(tick.call_args.args[3:6], (int(NOW.timestamp()), 60, 300))
            self.assertEqual(tick.call_args.kwargs, dict(watchdog_slot="slot"))

    def test_progress_and_train_promotion_slots_record_their_observation_unless_already_complete(self):
        progress = Mock(return_value="progress record")
        read = Mock(return_value="inventory")
        with patch.object(job_cli, "collect_progress", progress):
            self.assertEqual(collect("progress", read_progress=read), "progress record")
        self.assertEqual(progress.call_args.args[1:5], ("m", 3, "slot", int(NOW.timestamp())))
        self.assertEqual(progress.call_args.args[5](), "inventory")
        observe = Mock(return_value="seen")
        stamp = Mock(return_value=dict(state="stamped"))
        with patch.object(job_cli, "start_slot", return_value=(None, dict(state="reserved"))), \
                patch.object(job_cli, "stamp_promotion", stamp):
            self.assertEqual(collect("train-promotion", observe=observe), dict(state="stamped"))
        self.assertEqual(stamp.call_args.args[1:], ("m", 3, "slot", "seen", None))
        with patch.object(job_cli, "start_slot", return_value=(None, dict(state="complete"))), \
                patch.object(job_cli, "stamp_promotion") as untouched:
            self.assertEqual(collect("train-promotion", observe=observe), dict(state="complete"))
        untouched.assert_not_called()
        observe.assert_called_once()

    def test_delivery_queues_are_read_from_the_source_their_job_names(self):
        loaded = []
        def deliver(store, machine, epoch, job, slot, load):
            loaded.append((job, load()))
            return job
        status = Mock(return_value=dict(items=[dict(issue=1)]))
        reassess = Mock(return_value=[dict(issue=1, repair=5), dict(issue=2, repair=6)])
        inventory = Mock(return_value="reviews")
        queue = Mock(return_value="ready")
        with patch.object(job_cli, "collect_delivery_queue", deliver), patch("kit.runtime.question_sweep.answered_board", status), \
                patch.object(job_cli, "review_inventory", inventory), \
                patch("kit.runtime.question_sweep.repair_candidates", reassess):
            collect("question-sweep", read_queue=queue)
            collect("question-sweep", read_queue=queue, read_questions=Mock(return_value="custom"))
            collect("completed-work-review", read_queue=queue)
            collect("completed-work-review", read_queue=queue, read_reviews=Mock(return_value="given"))
            collect("train-build", read_queue=queue)
        self.assertEqual(loaded, [("question-sweep", dict(items=[dict(issue=1), dict(issue=2, repair=6)])), ("question-sweep", "custom"),
                                  ("completed-work-review", "reviews"), ("completed-work-review", "given"),
                                  ("train-build", "ready")])
        self.assertEqual(status.call_args.args[1], "Answered")
        self.assertEqual(inventory.call_args.args[1], Path("/w/witness").with_suffix(".review-evidence"))
        self.assertEqual(queue.call_args.args[1], "Ready")


def queue_reply(rows, *, items=None, left=0, code=0):
    data = dict(items=rows, summary=dict(items=len(rows) if items is None else items, left=left))
    return Mock(returncode=code, stdout=json.dumps(data))


class ReviewInventoryTests(unittest.TestCase):
    def inventory(self, reply, archive=None):
        @contextmanager
        def checkout(binding):
            yield dict(root="/src")
        with patch.object(job_cli, "review_checkout", checkout), patch.object(job_cli.subprocess, "run", return_value=reply):
            return job_cli.review_inventory(dict(slug="o/r"), archive)

    def test_the_queue_reply_is_validated_and_each_row_becomes_a_candidate(self):
        waiting = dict(issue=1, pr=None, reason="no PR")
        row = dict(issue=2, pr=7, head=HEAD, mode="m", last="l", lastVerdict="v", findingsCount=0, legacy=False, merges=[],
                   claim=None, findings=[])
        result = self.inventory(queue_reply([waiting, row], left=4))
        self.assertEqual((result["scanned"], result["left"]), (2, 4))
        self.assertEqual(result["items"][0], waiting)
        self.assertNotIn("historyEvidence", result["items"][1])
        with patch.object(job_cli, "save_bytes", return_value="digest") as saved:
            archived = self.inventory(queue_reply([row]), archive=Path("/evidence"))
        self.assertEqual(archived["items"][0]["historyEvidence"], "digest")
        self.assertEqual(saved.call_args.args[0], Path("/evidence"))

    def test_an_unavailable_or_malformed_queue_is_refused(self):
        with self.assertRaisesRegex(Refused, "unavailable"):
            self.inventory(queue_reply([], code=1))
        for reply in (queue_reply([], items=1), queue_reply([], left=-1), queue_reply([], left="1")):
            with self.subTest(reply.stdout), self.assertRaisesRegex(Refused, "invalid review queue summary"):
                self.inventory(reply)
        for pr, head in ((0, HEAD), ("7", HEAD), (7, "short")):
            row = dict(issue=2, pr=pr, head=head)
            with self.subTest(pr), self.assertRaisesRegex(Refused, "invalid PR identity"):
                self.inventory(queue_reply([row]))


if __name__ == "__main__":
    unittest.main()
