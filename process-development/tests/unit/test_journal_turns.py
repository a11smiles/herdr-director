"""A loop that measures something slow between its journal read and its write lands on a journal that keeps moving."""
import ast
import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

import kit.runtime
from kit.runtime import alerts
from kit.runtime.alerts import advance_question, queue_question
from kit.runtime.journal import Conflict, turns
from kit.runtime.task_create import complete_create, create_task, marked
from test_effects import MemoryStore

# Every loop of the runtime that reads the journal, calls the tracker, Herdr or a container and then writes.
SLOW_LOOPS = (("alerts", "advance_question"), ("broker_cli", "attach_director"), ("carried_checks", "record_delivered"),
              ("coaching", "prepare_window"), ("coaching_publish", "publish_review"), ("director", "open_session"),
              ("effects", "reconcile_launch"), ("feature_filing", "run_feature_batch"),
              ("guard_sessions", "reap_worker"), ("herdr", "archive_session"), ("iteration_publication", "record_publication"),
              ("iteration_publication", "recover_observations"), ("monitor", "release_lost_send"),
              ("planning_filing", "run_task_batch"), ("promotion", "reopen_rejected"), ("refill", "recover_evidence"),
              ("requirement_split", "file_siblings"), ("review_repair", "save_inventory"),
              ("scope_reconciliation", "link_existing_owners"), ("scope_reconciliation", "reconcile_task"),
              ("scope_split", "route_split"), ("stall_watch", "tick"), ("task_create", "complete_create"),
              ("task_create", "create_task"), ("task_links", "link_task"))


class MovingStore(MemoryStore):
    """A journal another writer of this host moves during every slow call, unless that writer waits on the hold."""
    def __init__(self):
        super().__init__()
        self.held, self.holds, self.moves, self.limits = False, 0, 0, []

    @contextmanager
    def hold(self, limit=None):
        self.held = True
        self.limits.append(limit)
        self.holds += 1
        try:
            yield
        finally:
            self.held = False

    def slow(self, result=None):
        if not self.held:
            self.tip += 1
            self.moves += 1
        return result


class TurnsTests(unittest.TestCase):
    def test_the_hold_is_taken_from_the_third_lost_write_said_in_one_line_and_ends_however_the_loop_is_left(self):
        store, said = MovingStore(), []
        seen = [store.held for _ in turns(store, 5, out=said.append)]
        self.assertEqual((seen, store.holds, store.held, store.limits), ([False, False, False, True, True], 2, False, [20, 20]))
        self.assertEqual(len(said), 2)
        self.assertRegex(said[0], r"^Journal held for a retry: test_journal_turns\.test_the_hold_is_taken_\w+, try 4 of 5, "
                                  r"held 0\.0 s$")

        def left(how):
            for turn in turns(store, 8, out=said.append):
                if turn >= 3:
                    if how == "raise":
                        raise ValueError("refused")
                    if how == "return":
                        return store.held
                    break
            return store.held
        self.assertEqual((left("break"), store.held), (False, False))
        self.assertEqual((left("return"), store.held), (True, False))
        with self.assertRaises(ValueError):
            left("raise")
        self.assertEqual((store.held, len(said)), (False, 5))
        self.assertEqual(list(turns(MemoryStore(), 5)), [0, 1, 2, 3, 4], "a store with no hold takes its turns as before")

        class Unlimited(MovingStore):
            @contextmanager
            def hold(self):
                self.holds += 1
                yield
        plain = Unlimited()
        self.assertEqual((list(turns(plain, 5)), plain.holds), ([0, 1, 2, 3, 4], 0), "a hold that cannot be limited is not taken")

    def test_a_slow_call_that_hangs_under_the_hold_gives_the_journal_back_at_the_limit(self):
        import threading
        import time
        from types import SimpleNamespace
        from kit.runtime.journal import SignedJournal
        with tempfile.TemporaryDirectory() as tmp:
            journal = SimpleNamespace(witness=SimpleNamespace(path=Path(tmp) / "head"))
            store = SimpleNamespace(hold=lambda limit=None: SignedJournal.hold(journal, limit=limit))
            said, entered, waited = [], threading.Event(), []

            def hung():
                for turn in turns(store, 4, held=0.3, out=said.append):
                    if turn == 3:
                        entered.set()
                        time.sleep(1.5)     # the tracker, Herdr or a container does not answer

            def other_writer():
                entered.wait(5)
                started = time.monotonic()
                with SignedJournal.hold(journal):
                    waited.append(time.monotonic() - started)
            workers = [threading.Thread(target=hung), threading.Thread(target=other_writer)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(10)
            self.assertTrue(waited and 0.2 <= waited[0] < 1.0, waited)
            self.assertRegex(said[0], r"held 0\.3 s; the hold was given back at its limit of 0\.3 s with the turn still running, "
                                      r"which went on unheld$")

    def test_every_slow_loop_of_the_runtime_takes_its_turns_under_the_hold(self):
        root = Path(kit.runtime.__file__).parent
        for module, function in SLOW_LOOPS:
            with self.subTest(module=module, function=function):
                tree = ast.parse((root / (module + ".py")).read_text())
                found = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == function]
                self.assertTrue(any(isinstance(loop, ast.For) and isinstance(loop.iter, ast.Call)
                                    and getattr(loop.iter.func, "id", None) == "turns"
                                    for node in found for loop in ast.walk(node)))


class SlowSiteTests(unittest.TestCase):
    """The sites a live run ended on: each is driven with a journal that moves during every slow call."""
    def test_a_created_task_is_read_back_and_recorded_in_the_same_run(self):
        store = MovingStore()
        store.state["owner"] = dict(machine="m", terminal="t")
        record = dict(digest="d" * 64, token="t" * 48, author=5)
        store.state["pendingTaskCreates"] = {"9": record}
        result = complete_create(dict(machine="m"), store, dict(slug="r"), 9, lambda: True, lambda *_: store.slow(31))
        self.assertEqual((result["number"], store.state["pendingTaskCreates"], store.state["createdTasks"]["d" * 64]["number"]),
                         (31, {}, 31))
        self.assertEqual((store.moves, store.holds), (3, 1), "three writes were lost, the next turn was held")

    def test_a_task_is_reserved_sent_once_and_recorded_in_the_same_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = MovingStore()
            store.state["owner"] = dict(machine="m", terminal="t")
            spec = dict(title="one result", body="criteria", milestone="MVP", labels=["tools"], blockers=[])
            children, remote = [1], {}

            def send(binding, parent, fields, body):
                remote[body] = 12
                children.append(12)
            sent = Mock(side_effect=send)
            receipt = create_task(dict(machine="m", witness=tmp + "/head"), store, dict(slug="r"), 90, spec, lambda: True,
                                  measure=lambda b, p, *, adding: store.slow(dict(tasks=children, otherIteration=[], overLimit=False)),
                                  prepare=lambda *a: store.slow((123, {})), send=sent,
                                  observe=lambda b, p, r: store.slow(remote.get(marked(spec["body"], r["token"]))))
            self.assertEqual((receipt["number"], sent.call_count, store.state.get("pendingTaskCreates")), (12, 1, {}))
            self.assertEqual(store.state["createdTasks"][next(iter(store.state["createdTasks"]))]["number"], 12)

    def test_an_alert_is_launched_once_and_recorded_open_in_the_same_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            witness = Path(tmp) / "head"
            cfg = dict(project="r", machine="m", witness=str(witness), worktree="/project", installedHerdr="/herdr")
            store = MovingStore()
            store.state["owner"] = dict(machine="m", terminal="director")
            packet = dict(project="r", issue=7, action="implementation-choice", measurement="x", criteria=["Do it."],
                          options=["a", "b"], evidence="evidence", risk="high", category="implementation")
            key = queue_question(cfg, store, 1, packet, dict(route="owner"))

            def run(cmd, **kw):
                store.slow()
                text = " ".join(map(str, cmd))
                return Mock(returncode=0, stdout=json.dumps(dict(state="live")) if "get --json" in text else json.dumps(dict(address="a1")))
            launches = []
            with patch.object(alerts, "find_launch", side_effect=lambda *a: store.slow("a1") if launches else store.slow(None)), \
                    patch.object(alerts, "ask", return_value=["hc", "run", "--bg"]), \
                    patch.object(alerts, "launched", side_effect=launches.append):
                row = advance_question(cfg, store, key, run)
            self.assertEqual((row["state"], row["terminal"], len(launches)), ("open", "a1", 1))
            self.assertEqual((store.state["questions"][key]["state"], store.state["questions"][key]["terminal"]), ("open", "a1"))


if __name__ == "__main__":
    unittest.main()
