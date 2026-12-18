import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from kit.runtime import kit_refresh


def release(root, **files):
    folder = Path(root)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "release-manifest.json").write_text(json.dumps(dict(format=1, files={name: dict(mode=420, sha256=digest)
                                                                                  for name, digest in files.items()})))
    return folder


def journal(**extra):
    lead = dict(id="lead", issue=432, stage="issue-team", status="acknowledged", epoch=3, terminal="t1", acknowledgedAt=10)
    return dict(epoch=3, owner=dict(machine="m", terminal="t0"), issueTeams={"432": "lead"}, actions=dict({"lead": lead}, **extra))


class Store:
    def __init__(self, state):
        self.state, self.writes = state, 0

    def read(self):
        return self.writes, json.loads(json.dumps(self.state))

    def append(self, tip, state):
        self.state, self.writes = state, self.writes + 1


IDLE = lambda *row: dict(state="live", address="t1", status=dict(state="idle"), status_ms=100_000_000)


class StaleTests(unittest.TestCase):
    def test_a_kit_is_stale_only_when_a_file_the_lead_uses_changed(self):
        with tempfile.TemporaryDirectory() as root:
            area = Path(root) / "area"
            release(area / "worker-kit", **{"bin/process-director": "a", "runtime/broker.py": "a", "roles/architect.md": "a"})
            same = release(Path(root) / "same", **{"bin/process-director": "a", "runtime/broker.py": "b", "roles/architect.md": "a"})
            newer = release(Path(root) / "newer", **{"bin/process-director": "b", "runtime/broker.py": "b", "roles/architect.md": "a",
                                                     "guide/director.md": "c"})
            self.assertIsNone(kit_refresh.stale(area, same))
            self.assertEqual(kit_refresh.stale(area, newer)[2], ["bin/process-director", "guide/director.md"])
            self.assertIsNone(kit_refresh.stale(area, area / "worker-kit"))
            self.assertIsNone(kit_refresh.stale(Path(root) / "no-kit", newer))

    def test_a_turn_of_the_task_still_out_counts_and_a_backlog_filing_or_another_task_does_not(self):
        out = dict(id="qa", issue=432, stage="qa", status="acknowledged", epoch=3)
        self.assertTrue(kit_refresh.turn_out(journal(qa=out), journal()["actions"]["lead"]))
        for row in (dict(out, status="settled"), dict(out, stage="backlog-filing"), dict(out, issue=9), dict(out, epoch=2),
                    dict(out, receiptRefusal=dict(reason="developer changes exceed the approved plan scope: a", count=3))):
            self.assertFalse(kit_refresh.turn_out(journal(qa=row), journal()["actions"]["lead"]))


class ReplaceTests(unittest.TestCase):
    def run_case(self, root, state, *, observe=IDLE, waiting=lambda area: False, now=100_100):
        area = Path(root) / "area"
        if not area.exists():
            release(area / "worker-kit", **{"bin/process-director": "a"})
            release(Path(root) / "newer", **{"bin/process-director": "b"})
        store, said, closed = Store(state), [], Mock()
        channel = SimpleNamespace(store=store, enabled=lambda: True, cfg=dict(worktree="."))
        done = kit_refresh.replace_stale_lead(channel, area, state, state["actions"]["lead"], clock=lambda: now, observe=observe,
                                              waiting=waiting, close=closed, release=Path(root) / "newer", out=said.append)
        return done, store, said, closed

    def test_an_idle_lead_on_an_old_kit_is_settled_interrupted_closed_and_said_once(self):
        with tempfile.TemporaryDirectory() as root:
            done, store, said, closed = self.run_case(root, journal())
            lead = store.state["actions"]["lead"]
            self.assertEqual((done, store.writes, lead["status"], lead["disposition"]), (True, 1, "settled", "interrupted"))
            self.assertEqual(lead["kitReplaced"]["changed"], ["bin/process-director"])
            self.assertEqual(len(said), 1)
            self.assertIn("of #432 replaced at its idle point", said[0])
            closed.assert_called_once()

    def test_a_lead_is_never_replaced_mid_turn_while_working_or_while_it_waits_on_the_broker(self):
        with tempfile.TemporaryDirectory() as root:
            busy = journal(dev=dict(id="dev", issue=432, stage="development", status="acknowledged", epoch=3))
            working = lambda *row: dict(state="live", address="t1", status=dict(state="working"), status_ms=100_000_000)
            for kwargs, state in ((dict(), busy), (dict(observe=working), journal()), (dict(waiting=lambda area: True), journal()),
                                  (dict(now=100_030), journal())):
                done, store, said, closed = self.run_case(root, state, **kwargs)
                self.assertEqual((done, store.writes, said), (False, 0, []))
                closed.assert_not_called()

    def test_a_lead_on_the_current_kit_is_left_alone(self):
        with tempfile.TemporaryDirectory() as root:
            area = Path(root) / "area"
            release(area / "worker-kit", **{"bin/process-director": "b"})
            release(Path(root) / "newer", **{"bin/process-director": "b", "runtime/x.py": "z"})
            done, store, said, _ = self.run_case(root, journal())
            self.assertEqual((done, store.writes), (False, 0))


if __name__ == "__main__":
    unittest.main()
