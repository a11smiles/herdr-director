"""A slow admission still lands when other writers keep the journal moving."""
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from kit.runtime.effects import deliver
from kit.runtime.journal import Conflict, SignedJournal
from test_effects import MemoryStore


class HeldStore(MemoryStore):
    """A store with a rival that writes after an unheld read, a set number of times."""
    def __init__(self, rivals):
        super().__init__()
        self.rivals = rivals
        self.held = False
        self.holds = 0

    @contextmanager
    def hold(self):
        self.held = True
        self.holds += 1
        try:
            yield
        finally:
            self.held = False

    def read(self):
        tip, state = super().read()
        if not self.held and self.rivals:
            self.rivals -= 1
            self.tip += 1
        return tip, state


class SlowAdmissionTests(unittest.TestCase):
    def test_an_admission_that_always_loses_its_turn_is_written_while_it_holds_the_journal(self):
        store = HeldStore(1)
        action = deliver(store, 7, "development", "cause", 1, Mock(return_value="t1"))
        self.assertEqual((action["issue"], action["terminal"], store.holds), (7, "t1", 1))
        self.assertEqual(len(store.state["actions"]), 1)

    def test_a_store_without_a_hold_still_gives_up_after_eight_lost_turns(self):
        store = HeldStore(99)
        store.hold = None
        with self.assertRaisesRegex(Conflict, "journal busy"):
            deliver(store, 7, "development", "cause", 1, Mock())


class SettleTests(unittest.TestCase):
    def test_a_change_that_lost_its_turn_is_made_again_on_the_newer_journal_while_it_holds_it(self):
        from kit.runtime.journal import settle
        store = HeldStore(1)
        seen = []
        def change(state):
            seen.append(store.held)
            state["marks"] = state.get("marks", 0) + 1
        self.assertEqual(settle(store, change)["marks"], 1)
        self.assertEqual((seen, store.holds, store.state["marks"]), ([False, True], 1, 1))
        # an unrivalled change takes no hold, and one that declines writes nothing
        self.assertEqual(settle(store, change)["marks"], 2)
        self.assertIsNone(settle(store, lambda state: False))
        self.assertEqual((store.holds, store.state["marks"], store.tip), (1, 2, 3))
        store.rivals, store.hold = 99, None
        with self.assertRaisesRegex(Conflict, "lost every turn"):
            settle(store, change)


class WriterHoldTests(unittest.TestCase):
    def test_another_writer_waits_for_the_holder_and_the_holder_may_write_inside_its_hold(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SignedJournal(None, "r", None, witness=SimpleNamespace(path=Path(tmp)/"head"))
            order = []
            store._observation_order = lambda: store.__class__.hold(SimpleNamespace(witness=None))
            store._append_verified = lambda parent, state: order.append(state) or (state, None)
            def rival():
                store.append(0, "rival")
            with store.hold():
                thread = threading.Thread(target=rival)
                thread.start()
                time.sleep(0.3)
                self.assertEqual(order, [])
                self.assertEqual(store.append(0, "holder"), "holder")
            thread.join(5)
            self.assertEqual(order, ["holder", "rival"])
            # A writer that waited out a stuck holder goes on unheld.
            from unittest.mock import patch
            done = threading.Event()
            with store.hold(), patch("kit.runtime.journal.HOLD_WAIT", 0.2):
                late = threading.Thread(target=lambda: (store.append(0, "late"), done.set()))
                late.start()
                self.assertTrue(done.wait(5))
            late.join(5)
            unwitnessed = SignedJournal(None, "r", None)
            with unwitnessed.hold(), unwitnessed.hold():
                pass


if __name__ == "__main__":
    unittest.main()
