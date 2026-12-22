"""Workers never write the journal: they submit changes, and one sequencer applies them in arrival order and appends once."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import copy
import random
import threading
import unittest
from concurrent.futures import wait

from kit.runtime.journal import Conflict
from kit.runtime.change_queue import ChangeQueue, QueueClosed


def store(count=8):
    from test_effects import MemoryStore
    memory = MemoryStore()
    memory.state.update(tasks={str(n): dict(log=[]) for n in range(count)})
    memory.appends = 0
    real = memory.append

    def counted(base, state):
        memory.appends += 1
        return real(base, state)
    memory.append = counted
    return memory


def add(value):
    def patch(live, key):
        live["tasks"][key]["log"].append(value)
    return patch


def never_checked(live, key):
    return None


class SequencerTests(unittest.TestCase):
    def queue(self, memory, **kw):
        queue = ChangeQueue(memory, window=kw.pop("window", 0.3), **kw)
        self.addCleanup(queue.close)
        return queue

    def test_eight_tasks_submitting_at_once_cost_one_append_in_submit_order_and_one_head(self):
        memory = store()
        queue = self.queue(memory)
        futures = [queue.submit(str(n), never_checked, add(n)) for n in range(8)]
        wait(futures, timeout=5)
        heads = {future.result() for future in futures}
        self.assertEqual((memory.appends, len(heads), heads), (1, 1, {memory.tip}))
        self.assertEqual([memory.state["tasks"][str(n)]["log"] for n in range(8)], [[n] for n in range(8)])

    def test_changes_to_one_task_land_in_the_order_they_were_submitted(self):
        memory = store(1)
        queue = self.queue(memory)
        wait([queue.submit("0", never_checked, add(n)) for n in range(20)], timeout=5)
        self.assertEqual(memory.state["tasks"]["0"]["log"], list(range(20)))

    def test_a_change_whose_precondition_no_longer_holds_fails_alone_and_the_other_seven_commit(self):
        memory = store()
        queue = self.queue(memory)

        def refuse(live, key):
            raise RuntimeError("the Task's record moved")
        futures = [queue.submit(str(n), refuse if n == 3 else never_checked, add(n)) for n in range(8)]
        wait(futures, timeout=5)
        with self.assertRaises(RuntimeError):
            futures[3].result()
        self.assertEqual([f.result() for i, f in enumerate(futures) if i != 3], [memory.tip] * 7)
        self.assertEqual(memory.state["tasks"]["3"]["log"], [])
        self.assertEqual(memory.state["tasks"]["4"]["log"], [4])

    def test_a_foreign_write_between_the_read_and_the_append_has_the_batch_applied_again_in_order_and_nothing_lost(self):
        memory = store()
        real = memory.append
        moved = []

        def foreign_then_append(base, state):
            if not moved:   # another process wrote after the sequencer read
                moved.append(1)
                other = copy.deepcopy(memory.state)
                other["tasks"]["0"]["foreign"] = True
                real(base, other)
            return real(base, state)
        memory.append = foreign_then_append
        queue = self.queue(memory)
        futures = [queue.submit(str(n), never_checked, add(n)) for n in range(4)]
        wait(futures, timeout=5)
        self.assertEqual([f.result() for f in futures], [memory.tip] * 4)
        self.assertTrue(memory.state["tasks"]["0"]["foreign"])
        self.assertEqual([memory.state["tasks"][str(n)]["log"] for n in range(4)], [[n] for n in range(4)])

    def test_a_precondition_is_asked_again_on_the_state_the_foreign_write_left(self):
        memory = store()
        real = memory.append
        moved = []

        def foreign_then_append(base, state):
            if not moved:
                moved.append(1)
                other = copy.deepcopy(memory.state)
                other["tasks"]["1"]["closed"] = True
                real(base, other)
            return real(base, state)
        memory.append = foreign_then_append
        queue = self.queue(memory)

        def open_only(live, key):
            if live["tasks"][key].get("closed"):
                raise RuntimeError("closed")
        first, second = queue.submit("0", open_only, add(0)), queue.submit("1", open_only, add(1))
        wait([first, second], timeout=5)
        self.assertEqual(first.result(), memory.tip)
        with self.assertRaises(RuntimeError):
            second.result()

    def test_a_conflict_that_never_clears_fails_every_change_loudly_after_its_bound(self):
        memory = store(2)

        def always(base, state):
            raise Conflict()
        memory.append = always
        queue = self.queue(memory, tries=3, pause=0)
        futures = [queue.submit(str(n), never_checked, add(n)) for n in range(2)]
        wait(futures, timeout=5)
        for future in futures:
            with self.assertRaises(Conflict):
                future.result()

    def test_a_sequencer_that_dies_fails_what_it_held_and_is_replaced_for_the_next_change(self):
        memory = store(2)
        queue = self.queue(memory)
        real, died = memory.read, []

        def dying():
            if not died:
                died.append(1)
                raise SystemExit("the sequencer thread was killed")
            return real()
        memory.read = dying
        first = queue.submit("0", never_checked, add(0))
        wait([first], timeout=5)
        self.assertTrue(first.done(), "a change held by a dead sequencer must not hang")
        with self.assertRaises(BaseException):
            first.result()
        second = queue.submit("1", never_checked, add(1))
        wait([second], timeout=5)
        self.assertEqual(second.result(), memory.tip)

    def test_closing_fails_what_is_still_queued_and_refuses_new_changes(self):
        memory = store(1)
        queue = ChangeQueue(memory, window=30)
        pending = queue.submit("0", never_checked, add(0))
        queue.close()
        self.assertTrue(pending.done() and (pending.exception() or pending.result()))
        with self.assertRaises(QueueClosed):
            queue.submit("0", never_checked, add(1))

    def test_no_change_is_acknowledged_before_the_append_succeeded(self):
        memory = store(1)
        gate, seen = threading.Event(), []
        real = memory.append

        def slow(base, state):
            gate.wait(5)
            return real(base, state)
        memory.append = slow
        queue = self.queue(memory, window=0.01)
        future = queue.submit("0", never_checked, add(0))
        threading.Event().wait(0.3)
        seen.append(future.done())
        gate.set()
        wait([future], timeout=5)
        self.assertEqual((seen, future.result()), ([False], memory.tip))

    def test_any_interleaving_of_submitters_gives_the_journal_the_same_serial_application_would(self):
        for seed in range(25):
            rng = random.Random(seed)
            memory = store(5)
            queue = ChangeQueue(memory, window=rng.choice([0, 0.001, 0.02]))
            plan = [(str(rng.randrange(5)), n) for n in range(rng.randrange(5, 40))]
            expected = {str(k): [] for k in range(5)}
            for key, n in plan:
                expected[key].append(n)
            futures = []
            for key, n in plan:
                futures.append(queue.submit(key, never_checked, add(n)))   # one submitter: submit order is the order
                if rng.random() < 0.3:
                    threading.Event().wait(rng.random() * 0.005)
            wait(futures, timeout=10)
            queue.close()
            self.assertEqual({k: v["log"] for k, v in memory.state["tasks"].items()}, expected, seed)


if __name__ == "__main__":
    unittest.main()
