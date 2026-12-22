"""The process lane's records against the real signed journal, through the real advance(): the sequencer's fallback to one change at a
time when other writers keep moving the head, and an append that landed whose acknowledgement was lost."""
import runtime_loaded  # noqa: F401
import contextlib
import io
import threading
import unittest
from unittest.mock import patch

from kit.runtime import change_queue, task_publication as tp
from kit.runtime.journal import Conflict

from test_change_queue_live import Fixture

HEAD, OLD = "2" * 40, "e" * 40
KEYS = ("1", "2", "3", "4")


class Proxy:
    """The serving process's store, with the journal's real answers, whose appends can be interfered with."""
    def __init__(self, inner, rival):
        self.inner, self.rival, self.moves, self.lost, self.appends = inner, rival, 0, 0, 0

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def append(self, tip, state):
        self.appends += 1
        if self.moves:
            self.moves -= 1
            tip_now, live = self.rival.read_fresh()
            live["foreign"] = live.get("foreign", 0)+1
            self.rival.append(tip_now, live)   # another process wrote: the head the batch read is no longer the head
        head = self.inner.append(tip, state)
        if self.lost:
            self.lost -= 1
            raise Conflict("journal parent changed")   # the commit landed; its acknowledgement did not reach the writer
        return head


class ChangeQueueAdvance(unittest.TestCase):
    def setUp(self):
        self.fixture = Fixture()
        self.addCleanup(self.fixture.cleanup)
        self.rival = self.fixture.rival
        tip, state = self.rival.read_fresh()
        state.update(owner=dict(machine="m"), tasks={k: dict(stage="verify-task-completion", active=None,
                     publication=dict(pr=800+int(k), head=HEAD), completionCheck=dict(head=OLD, next="complete", pr=800+int(k)))
                     for k in KEYS})
        self.rival.append(tip, state)
        d = self.fixture.root
        self.cfg = dict(machine="m", witness=str(d/"witness"), worktree=str(d), targets={})
        for p in (patch.object(tp, "project_binding", return_value=dict(slug="fixture")), patch.object(tp, "advance_migrations"),
                  patch.object(tp.gate_findings, "resolve_threads", return_value=None)):
            p.start()
            self.addCleanup(p.stop)
        self.store = Proxy(self.fixture.serving, self.rival)

    def run_lane(self):
        gate = threading.Barrier(len(KEYS), timeout=10)

        def complete(binding, state, issue, storage, qa_storage, fence):
            gate.wait()   # every measurement ends, and records, at once
            return dict(next="await-task-checks", head=HEAD, pr=800+issue, checks=["pr-metadata"])
        job = tp.TaskPublication(self.cfg, self.store, lambda: True, lane="steps")
        self.addCleanup(job.close)
        with contextlib.redirect_stderr(io.StringIO()):
            job.advance(complete=complete)
        return self.rival.read_fresh()[1]

    def test_a_batch_the_foreign_writers_keep_moving_falls_back_to_one_change_at_a_time_and_loses_none(self):
        self.store.moves = 2
        with patch.object(change_queue, "TRIES", 2):
            final = self.run_lane()
        self.assertEqual([final["tasks"][k]["completionCheck"]["head"] for k in KEYS], [HEAD]*len(KEYS))
        self.assertEqual(final["foreign"], 2)
        self.assertGreater(self.store.appends, 3, "after the batch's tries, each change was appended on its own")

    def test_an_append_that_landed_but_was_never_acknowledged_is_neither_lost_nor_written_twice(self):
        self.store.lost = 1
        final = self.run_lane()
        self.assertEqual([final["tasks"][k]["completionCheck"]["head"] for k in KEYS], [HEAD]*len(KEYS))
        self.assertFalse(any(final["tasks"][k].get("publicationError") for k in KEYS))
        self.assertEqual(self.store.appends, 1, "the landed batch was not appended again")


if __name__ == "__main__":
    unittest.main()
