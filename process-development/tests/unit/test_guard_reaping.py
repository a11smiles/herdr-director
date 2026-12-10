"""Worker container cleanup refuses ambiguity, remembers its epoch and never resurrects a cleared receipt."""
import json
import subprocess
import tempfile
import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.guard_sessions import cleanup_candidates, measured_container, reap_worker
from kit.runtime.journal import Conflict
from kit.runtime.worker_receipts import action_area
from test_effects_edges import ConflictingStore

RECEIPT = "a" * 64
IDENT = "b" * 64
OWNER = dict(machine="m", terminal="t1")


class GuardReapingTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cfg = dict(project="r", machine="m", checkoutRoot=folder.name, workerImage="sha256:" + "e" * 64)
        self.store = ConflictingStore()
        self.store.state.update(owner=OWNER, actions={RECEIPT: dict(epoch=1, status="settled")})
        self.containers = [IDENT]
        self.stops = []

    def docker(self, args, **kwargs):
        if args[1] == "ps":
            if "--format" in args:
                return subprocess.CompletedProcess(args, 0, "\n".join(self.listing) + "\n")
            return subprocess.CompletedProcess(args, 0, "".join(c + "\n" for c in self.containers))
        if args[1] == "inspect":
            mount = dict(Source=str(action_area(self.cfg, RECEIPT) / "grant"), Destination="/run/process-grant", RW=False)
            info = dict(Id=IDENT, Image=self.cfg["workerImage"], State={"Running": True}, Mounts=[mount],
                        Config={"Labels": {"process.worker": RECEIPT, "process.worker.project": "r"}})
            return subprocess.CompletedProcess(args, 0, json.dumps([info]))
        self.stops.append(args)
        if not self.stays:
            self.containers = []
        return subprocess.CompletedProcess(args, 0, "")

    def ledger(self, **row):
        self.store.state.setdefault("workerCleanup", {})[RECEIPT] = row

    stays = False
    listing = ()

    def reap(self, **kw):
        observed = dict(delivery="settled", herdr="absent")
        return reap_worker(self.cfg, self.store, OWNER, RECEIPT, observe=lambda *a: observed, run=self.docker, **kw)

    def test_candidates_include_settled_current_epoch_containers_and_pending_ledger_entries(self):
        state = self.store.state
        state["actions"].update({"c" * 64: dict(epoch=1, status="launched"), "d" * 64: dict(epoch=0, status="settled")})
        self.listing = [RECEIPT, "c" * 64, "d" * 64, "not-a-receipt", "e" * 64]
        state["workerCleanup"] = {"1" * 64: dict(state="pending", epoch=1), "2" * 64: dict(state="pending", epoch=0),
                                  "3" * 64: dict(state="clear", epoch=1)}
        self.assertEqual(cleanup_candidates(self.cfg, state, OWNER, self.docker), sorted([RECEIPT, "1" * 64]))
        for change in (dict(retirement=1), dict(owner=dict(machine="z", terminal="t1"))):
            with self.subTest(change=change), self.assertRaisesRegex(Refused, "requires current ownership"):
                cleanup_candidates(self.cfg, dict(state, **change), OWNER, self.docker)
        self.containers = [IDENT, "c" * 64]
        with self.assertRaisesRegex(Refused, "ambiguous worker container"):
            measured_container(self.cfg, RECEIPT, self.docker)
        self.containers = ["short"]
        with self.assertRaisesRegex(Refused, "ambiguous worker container"):
            measured_container(self.cfg, RECEIPT, self.docker)

    def test_each_ledger_state_decides_whether_a_container_may_be_stopped(self):
        with self.assertRaisesRegex(Refused, "paused"):
            self.reap(enabled=lambda: False)
        self.containers = []
        self.assertEqual(self.reap(), dict(state="clear"))
        self.ledger(state="pending", container=IDENT, epoch=1)
        self.assertEqual(self.reap()["state"], "clear")
        self.assertEqual(self.reap()["state"], "clear")
        self.containers = [IDENT]
        with self.assertRaisesRegex(Refused, "reappeared"):
            self.reap()
        self.ledger(state="pending", container="c" * 64, epoch=1)
        with self.assertRaisesRegex(Refused, "identity changed"):
            self.reap()
        self.ledger(state="pending", container=IDENT, epoch=0)
        with self.assertRaisesRegex(Refused, "identity changed"):
            self.reap()
        self.ledger(state="pending", container=IDENT, epoch=1)
        calls = iter([True, False])
        with self.assertRaisesRegex(Refused, "paused"):
            self.reap(enabled=lambda: next(calls))
        self.assertFalse(self.stops)
        self.stays = True
        with self.assertRaisesRegex(Refused, "stop remains unconfirmed"):
            self.reap()
        self.assertEqual(len(self.stops), 1)

    def test_journal_conflicts_are_retried_and_exhaustion_is_reported(self):
        self.store.conflicts = 1
        self.assertEqual(self.reap()["state"], "clear")
        self.assertEqual(len(self.stops), 1)  # the retry finds the container already gone
        self.store.state["workerCleanup"].clear()
        self.containers = [IDENT]
        self.store.conflicts = 50
        with self.assertRaisesRegex(Conflict, "cleanup journal changed"):
            self.reap()


if __name__ == "__main__":
    unittest.main()
