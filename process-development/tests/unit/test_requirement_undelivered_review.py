"""A Requirement's plain review whose turn no worker delivered is sent again after a growing wait, from a loop that runs at least
every minute, never starts its Tasks unreviewed, and counts only delivered turns toward its five."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
from contextlib import nullcontext
import hashlib
import io
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from kit.runtime import idle_worker, lingering_sessions, requirement_drive as drive, wait_faults
from kit.runtime.analyst import assess
from kit.runtime.authority import canonical
from test_effects import MemoryStore

HOURS = 3
BINDING = dict(slug="r", root="/x", project=dict(tracker=dict(requirementCoverage=True)))


class ReviewCase(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.store = MemoryStore()
        self.store.state.update(owner=dict(machine="m", terminal="t1"), project="r", epoch=1)
        self.cfg = dict(witness=scratch.name + "/head", project="r", machine="m", checkoutRoot="/x", workerImage="f",
                        targets={"requirement-review": dict(harness="codex", role="business-analyst", model="m")})
        ctx = dict(repository="r", requirement=dict(number=2, criteria=["Return the result."]), feature=dict(number=1),
                   tasks=[dict(number=3, state="open", criteria=["Implement the result."], dependencies=[])], questions=[],
                   size=dict(ready=True, proposedCount=1, otherIteration=[]))
        ctx["digest"] = hashlib.sha256(canonical(ctx)).hexdigest()
        self.ctx, self.launches, self.now = ctx, [], 1000
        patcher = patch("kit.runtime.prior_work.clock", lambda: self.now, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def review(self, *_):
        def send(cfg, store, enabled, source, head, spec, command, files, action, *, writable):
            self.launches.append(action["id"])
            return "t2"
        with patch("kit.runtime.analyst.git", return_value="a" * 40):
            return assess(self.cfg, self.store, dict(slug="r", root="/x"), 2, lambda: True, lambda: (3, ["t1"]),
                          observe=lambda *_: dict(self.ctx), checkout=lambda _: nullcontext(dict(root="/x")), send=send)

    def stop(self, how="idle"):
        """The worker of the open turn stopped; the process ends the turn."""
        row = self.store.state["actions"][self.launches[-1]]
        if row["status"] == "settled":
            return False
        row.update(status="acknowledged", terminal="t2")
        if how == "idle":
            idle_worker.end_turn(self.store.state, row, self.now, False)
        else:
            lingering_sessions.end_turn(self.store.state, row, self.now, "its receipt was refused 3 times")
        return True

    def deliver_nothing(self):
        """The worker settled the open turn with nothing usable (a delivered turn, counted)."""
        row = self.store.state["actions"][self.launches[-1]]
        row.update(status="settled", disposition="revision-required", settledAt=self.now)

    def faults(self):
        return [f for f in wait_faults.faults(self.store.state, [], self.now) if f["issue"] == 2 and "delivering" in f["text"]]


class ReviewTests(ReviewCase):
    def test_three_hours_of_stopped_workers_follow_the_backoff_and_the_tasks_stay_held_with_a_fault_from_the_third(self):
        start, launches, stops = self.now, [], 0
        while self.now - start < HOURS * 3600:
            sent = len(self.launches)
            held = self.review()
            self.assertFalse(held.get("ready"))
            self.assertNotEqual(held.get("next"), "ready")
            if len(self.launches) != sent:
                launches.append(self.now - start)
            if self.stop():
                stops += 1
            found = self.faults()
            self.assertEqual(len(found), 1 if stops >= 3 else 0, f"after {stops} stopped turns")
            if stops >= 3:
                self.assertIn(f"{stops} turns", found[0]["text"])
                self.assertIn("Requirement #2", found[0]["text"])
            self.now += 10
        self.assertEqual(launches, [0, 10, 70, 190, 430, 910, 1870, 3670, 5470, 7270, 9070])

    def test_a_requirement_whose_text_changes_after_every_stopped_turn_follows_the_same_backoff_and_fault(self):
        start, launches, stops = self.now, [], 0
        while self.now - start < HOURS * 3600:
            sent = len(self.launches)
            held = self.review()
            self.assertFalse(held.get("ready"))
            if len(self.launches) != sent:
                launches.append(self.now - start)
            if self.stop():
                stops += 1
                self.ctx["requirement"]["criteria"] = ["Return the result %d." % stops]
                self.ctx["digest"] = hashlib.sha256(canonical({k: v for k, v in self.ctx.items() if k != "digest"})).hexdigest()
            self.assertEqual(len(self.faults()), 1 if stops >= 3 else 0, f"after {stops} stopped turns")
            self.now += 10
        self.assertEqual(launches, [0, 10, 70, 190, 430, 910, 1870, 3670, 5470, 7270, 9070])

    def test_a_delivered_turn_ends_the_fault_and_a_stopped_one_after_it_is_sent_at_once(self):
        for _ in range(4):
            self.review()
            self.stop()
            self.now += 1000
        self.assertEqual(len(self.faults()), 1)
        self.review()
        self.deliver_nothing()
        self.review()
        self.assertEqual(self.faults(), [])
        self.stop()
        self.review()
        self.stop()
        self.review()
        self.assertEqual(len(self.launches), 7)

    def test_delivered_turns_alone_count_toward_the_five_the_stopped_ones_between_them_do_not(self):
        for kind in ("stopped", "useless", "useless", "useless", "useless"):
            self.review()
            self.stop() if kind == "stopped" else self.deliver_nothing()
            self.now += 1000
        self.assertEqual(self.review()["next"], "await-requirement-review")
        self.assertEqual(len(self.launches), 6)
        self.deliver_nothing()
        self.now += 1000
        self.assertEqual(self.review().get("next"), "ready")
        self.assertEqual(len(self.launches), 6)

    def test_four_delivered_then_a_stopped_turn_is_sent_again_and_the_fifth_delivered_ends_the_bound(self):
        for _ in range(4):
            self.review()
            self.deliver_nothing()
        self.review()
        self.stop("refused")
        self.now += 1000
        self.review()
        self.assertEqual(len(self.launches), 6)
        self.deliver_nothing()
        self.assertEqual(self.review().get("next"), "ready")
        self.assertEqual(len(self.launches), 6)


class ReviewDriveTests(ReviewCase):
    def test_the_backlog_drive_carries_a_plain_review_whose_turn_no_worker_delivered_at_every_bound_of_its_loop(self):
        memory, start, launches = {}, self.now, []
        while self.now - start < HOURS * 3600:
            sent = len(self.launches)
            if not self.launches:
                self.review()
            else:
                drive.drive(self.cfg, self.store, BINDING, lambda: True, None, memory=memory, review=self.review,
                            clock=lambda: self.now, out=io.StringIO(), step=lambda *a: None)
            if len(self.launches) != sent:
                launches.append(self.now - start)
            self.stop()
            self.now += 15
        self.assertEqual(launches, [0, 15, 75, 195, 435, 915, 1875, 3675, 5475, 7275, 9075])


class OwedRequirementTests(ReviewCase):
    def owe(self, stops=4, gap=1000, final=1000):
        for number in range(stops):
            self.review()
            self.stop()
            self.now += gap if number < stops - 1 else final
        self.assertEqual(len(self.faults()), 1)

    def drive_for(self, seconds, read, memory=None):
        memory = {} if memory is None else memory
        seen, end = [], self.now + seconds
        with patch("kit.runtime.tracker.query", read):
            while self.now < end:
                drive.drive(self.cfg, self.store, BINDING, lambda: True, None, memory=memory, review=lambda *a: seen.append(self.now),
                            clock=lambda: self.now, out=io.StringIO(), step=lambda *a: None)
                self.now += 15
        return seen

    def test_a_requirement_that_is_closed_is_dropped_its_turn_is_not_driven_again_and_its_wait_fault_clears(self):
        self.owe()
        reads = []
        def read(args):
            reads.append(args[-1])
            return dict(state="closed")
        self.assertEqual(self.drive_for(1800, read), [])
        self.assertEqual(self.faults(), [])
        self.assertEqual(len(self.launches), 4)
        self.assertLessEqual(len(reads), 2)

    def test_a_requirement_with_no_open_task_left_is_dropped_the_same_way(self):
        self.owe()
        read = lambda args: dict(state="open" if args[-1].endswith("/issues/2") else "closed")
        self.assertEqual(self.drive_for(1800, read), [])
        self.assertEqual(self.faults(), [])

    def test_a_requirement_with_an_open_task_is_still_driven_when_its_wait_is_up(self):
        self.owe()
        seen = self.drive_for(1800, lambda args: dict(state="open"))
        self.assertTrue(seen)
        self.assertEqual(len(self.faults()), 1)

    def test_an_owed_requirement_costs_one_evidence_read_for_each_attempt_not_one_for_each_pass(self):
        self.owe(final=0)   # the fifth attempt is due 480 seconds after the fourth stopped
        from kit.runtime import plans
        counted = []
        real = plans.read_plan
        def counting(*a, **k):
            counted.append(a[1])
            return real(*a, **k)
        with patch("kit.runtime.plans.read_plan", counting):
            self.drive_for(450, lambda args: dict(state="open"))
        self.assertLessEqual(len(counted), 2, "30 passes of 15 seconds while one attempt is owed")

    def test_the_cleared_line_claims_nothing_a_dropped_or_delivered_turn_does_not_both_satisfy(self):
        self.owe()
        line = self.faults()[0]["cleared"]
        self.assertNotIn("was delivered", line)
        self.assertIn("no longer waits on a worker", line)


if __name__ == "__main__":
    unittest.main()
