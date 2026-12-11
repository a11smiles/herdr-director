"""Herdr session observation refuses ambiguous receipts and unfinished archive intents."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import herdr
from kit.runtime.herdr import Refused
from test_effects import MemoryStore

RECEIPT = "a" * 64


class Hc:
    """A scripted Herdr CLI: listing rows and per-terminal detail are plain data."""

    def __init__(self, rows=(), info=None, remove=0):
        self.rows, self.info, self.remove, self.calls = list(rows), dict(info or {}), remove, []

    def __call__(self, args, **kwargs):
        self.calls.append(args)
        verb = args[1]
        if verb == "ls":
            value = dict(terminals=[dict(address=a) for a in self.rows])
        elif verb == "get":
            value = self.info
        else:
            self.rows = [] if not self.remove else self.rows
            return subprocess.CompletedProcess(args, self.remove, "{}")
        return subprocess.CompletedProcess(args, 0, json.dumps(value))


class LaunchInfoTests(unittest.TestCase):
    def test_a_receipt_must_name_exactly_one_terminal_owned_by_the_director_and_checkout(self):
        cwd = tempfile.mkdtemp()
        self.addCleanup(Path(cwd).rmdir)
        good = dict(address="t2", parent="t1", state="live", cwd=cwd, labels={"process.action": RECEIPT})
        self.assertIsNone(herdr.launch_info(RECEIPT, "t1", cwd, Hc()))
        self.assertEqual(herdr.launch_info(RECEIPT, "t1", cwd, Hc(["t2"], good))["address"], "t2")
        self.assertIsNone(herdr.find_launch(RECEIPT, "t1", cwd, Hc()))
        self.assertEqual(herdr.find_launch(RECEIPT, "t1", cwd, Hc(["t2"], good)), "t2")
        with self.assertRaisesRegex(Refused, "invalid action receipt"):
            herdr.launch_info("short", "t1", cwd)
        with self.assertRaisesRegex(Refused, "multiple Herdr receipts"):
            herdr.launch_info(RECEIPT, "t1", cwd, Hc(["t2", "t3"], good))
        hidden = lambda args, **kw: subprocess.CompletedProcess(args, 0, '{"terminals":[],"hidden_finished":1}')
        with self.assertRaisesRegex(Refused, "incomplete Herdr delivery"):
            herdr.launch_info(RECEIPT, "t1", cwd, hidden)
        for field, value in (("address", "t9"), ("parent", "t7"), ("labels", {}), ("cwd", "/elsewhere")):
            with self.subTest(field=field), self.assertRaisesRegex(Refused, "does not match owning session"):
                herdr.launch_info(RECEIPT, "t1", cwd, Hc(["t2"], dict(good, **{field: value})))


class DirectorSessionTests(unittest.TestCase):
    def test_a_director_is_found_only_by_one_live_receipt_in_the_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            sub = root / "sub"
            sub.mkdir()
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            live = dict(address="t5", state="live", cwd=str(root), labels={"herdr.space": "s", "herdr.tab": "t", "process.director": RECEIPT})
            self.assertIsNone(herdr.find_director(RECEIPT, root, Hc()))
            self.assertEqual(herdr.find_director(RECEIPT, root, Hc(["t5"], live)), "t5")
            with self.assertRaisesRegex(Refused, "invalid Director launch receipt"):
                herdr.find_director("x", root)
            with self.assertRaisesRegex(Refused, "ambiguous receipts"):
                herdr.find_director(RECEIPT, root, Hc(["t5", "t6"], live))
            with self.assertRaisesRegex(Refused, "no longer holds"):
                herdr.find_director(RECEIPT, root, Hc(["t5"], dict(live, labels=dict(live["labels"], **{"process.director": "b" * 64}))))
            for change in (dict(state="finished"), dict(address="t6"), dict(labels={}), dict(cwd=tmp + "-other")):
                with self.subTest(change=change), self.assertRaisesRegex(Refused, "not a live Herdr project session"):
                    herdr.verify_director_session("t5", root, Hc(["t5"], dict(live, **change)))
            self.assertTrue(herdr.director_checkout(root, root))
            self.assertTrue(herdr.director_checkout(sub, root))
            self.assertFalse(herdr.director_checkout(tmp + "-other", root))
            nested = root.parent / (root.name + "x")
            self.assertFalse(herdr.director_checkout(nested, root))


class OwnedSessionTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.owner = dict(machine="m", terminal="t1")
        self.cfg = dict(machine="m", project="r", worktree="/repo")
        self.store.state.update(owner=self.owner, actions={RECEIPT: dict(epoch=1, issue=77, stage="qa", terminal=None, status="settled")})
        self.info = dict(address="t2", parent="t1", state="finished", cwd="/repo", labels={"process.action": RECEIPT})

    def archive(self, hc):
        return herdr.archive_session(self.cfg, self.store, self.owner, RECEIPT, hc)

    def test_workers_are_observed_only_for_the_current_owned_epoch(self):
        state = self.store.state
        self.assertEqual(herdr.worker_launch_parent(state, RECEIPT), "t1")
        state["workerLaunchParents"] = {RECEIPT: "t0"}
        self.assertEqual(herdr.worker_launch_parent(state, RECEIPT), "t0")
        state["workerLaunchParents"] = {}
        absent = herdr.owned_session(self.cfg, state, self.owner, RECEIPT, Hc())
        self.assertEqual((absent["terminal"], absent["herdr"], absent["delivery"]), (None, "absent", "settled"))
        seen = herdr.owned_session(self.cfg, state, self.owner, RECEIPT, Hc(["t2"], self.info))
        self.assertEqual((seen["terminal"], seen["herdr"], seen["issue"]), ("t2", "finished", 77))
        state["actions"][RECEIPT]["terminal"] = "t9"
        with self.assertRaisesRegex(Refused, "differs from its delivery receipt"):
            herdr.owned_session(self.cfg, state, self.owner, RECEIPT, Hc(["t2"], self.info))
        state["actions"][RECEIPT]["terminal"] = None
        for mutate in (lambda s: s.update(project="other"), lambda s: s.update(retirement=1), lambda s: s["actions"].clear(),
                       lambda s: s["actions"][RECEIPT].update(epoch=9), lambda s: s.update(owner=dict(machine="z", terminal="t1"))):
            changed = json.loads(json.dumps(state))
            mutate(changed)
            with self.subTest(), self.assertRaisesRegex(Refused, "current project receipt"):
                herdr.owned_session(self.cfg, changed, self.owner, RECEIPT, Hc())

    def test_archive_needs_a_finished_terminal_and_a_matching_recorded_intent(self):
        with self.assertRaisesRegex(Refused, "no finished worker terminal"):
            self.archive(Hc())
        live = Hc(["t2"], dict(self.info, state="live"))
        with self.assertRaisesRegex(Refused, "settled action and a finished terminal"):
            self.archive(live)
        finished = Hc(["t2"], self.info, remove=1)
        archives = self.store.state.setdefault("archivedWorkers", {})
        archives[RECEIPT] = dict(state="pending", terminal="t3", epoch=1)
        with self.assertRaisesRegex(Refused, "another terminal or epoch"):
            self.archive(finished)
        archives[RECEIPT] = dict(state="pending", terminal="t2", epoch=1)
        with self.assertRaisesRegex(Refused, "could not archive"):
            self.archive(finished)
        archives[RECEIPT] = dict(state="archived", terminal="t2", epoch=1)
        with self.assertRaisesRegex(Refused, "still identifies a terminal"):
            self.archive(finished)

    def test_a_pending_intent_whose_terminal_vanished_is_archived_and_lost_removals_are_refused(self):
        self.store.state["archivedWorkers"] = {RECEIPT: dict(state="pending", terminal="t2", epoch=1)}
        gone = self.archive(Hc())
        self.assertEqual(gone, dict(state="archived", terminal="t2", epoch=1))
        self.assertEqual(self.store.state["archivedWorkers"][RECEIPT]["state"], "archived")
        self.assertEqual(self.archive(Hc()), gone)
        self.store.state["archivedWorkers"] = {RECEIPT: dict(state="pending", terminal="t2", epoch=1)}
        stuck = Hc(["t2"], self.info)
        stuck.remove = 0
        original = stuck.__call__

        def keeps_terminal(args, **kwargs):
            reply = original(args, **kwargs)
            stuck.rows = ["t2"]
            return reply
        with self.assertRaisesRegex(Refused, "not confirmed removal"):
            self.archive(keeps_terminal)


class PendingTerminalTests(unittest.TestCase):
    def test_a_send_claimed_reservation_adopts_its_single_unregistered_terminal(self):
        state = dict(epoch=2, actions={
            RECEIPT: dict(transport="send-claimed", status="reserved", epoch=2, issue=5),
            "b" * 64: dict(transport="send-claimed", status="reserved", epoch=1, issue=5),
            "c" * 64: dict(transport="send-claimed", status="reserved", epoch=2, issue="x")})
        calls = []

        def run(args, **kwargs):
            calls.append(args[-1])
            rows = [dict(address="t4")] if args[-1] == "process.action=" + RECEIPT else [dict(address="t8")]
            if args[-1].startswith("process.project="):
                rows = [dict(address="t4"), dict(address="m/t6")]
            return subprocess.CompletedProcess(args, 0, json.dumps(dict(terminals=rows)))
        local = herdr.live_terminals("o/r", run, state=state)
        self.assertEqual(set(local), {"t4"})
        self.assertEqual(local.pending_by_receipt, {RECEIPT: "t4"})
        self.assertEqual(calls, ["process.project=o/r", "process.action=" + RECEIPT])
        bad = lambda args, **kw: subprocess.CompletedProcess(args, 0, '{"terminals":"nope"}')
        with self.assertRaisesRegex(Refused, "incomplete terminal listing"):
            herdr.live_terminals("o/r", bad)


if __name__ == "__main__":
    unittest.main()
