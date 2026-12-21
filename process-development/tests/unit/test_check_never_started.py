import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from kit.runtime import check_never_started as started
from kit.runtime.promotion_record import train_checks_wait

HEAD = "a" * 40
RULES = [dict(type="required_status_checks", parameters=dict(required_status_checks=[dict(context="verify")]))]


def reader(runs, rules=RULES):
    def read(argv):
        if "rules/branches" in argv[1]:
            return rules
        return [dict(check_runs=[dict(name=name, status=status) for name, status in runs.items()])]
    return read


class NeverStartedTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        started._required.clear()
        self.opened = []

    def look(self, runs, now, **kw):
        return started.evaluate("o/r", "main", 456, HEAD, self.dir.name, reopen=lambda: self.opened.append(now),
                                read=reader(runs), now=now, **kw)

    def test_running_only_when_a_required_check_is_queued_or_in_progress(self):
        self.assertTrue(started.running(["verify"], {"verify": "in_progress"}))
        self.assertFalse(started.running(["verify"], {"validate": "in_progress", "verify": "completed"}))

    def test_a_check_that_never_starts_is_named_restarted_twice_then_asked_once(self):
        self.assertIn("required check `verify` never started on aaaaaaa", self.look({"validate": "completed"}, 1000))
        self.look({"validate": "completed"}, 1500)
        self.assertEqual(self.opened, [])
        self.look({"validate": "completed"}, 1700)
        self.look({"validate": "completed"}, 2300)
        self.look({"validate": "completed"}, 2900)
        self.assertEqual(self.opened, [1700, 2300])
        rec = json.loads(next(Path(self.dir.name).glob("never-started/*.json")).read_text())
        self.assertEqual((rec["tries"], bool(rec.get("due"))), (2, True))

    def test_a_check_that_started_clears_the_condition(self):
        self.look({}, 1000)
        self.assertIsNone(self.look({"verify": "in_progress"}, 1100))
        rec = json.loads(next(Path(self.dir.name).glob("never-started/*.json")).read_text())
        self.assertEqual(rec["clearedAt"], 1100)

    def test_the_train_says_still_running_only_of_a_run_and_otherwise_names_the_check(self):
        binding = dict(slug="o/r", branch="main")
        train = dict(pr=789, head=HEAD)
        wait = lambda runs: train_checks_wait(binding, train, {}, self.dir.name, read=reader(runs), now=5000)
        self.assertIn("required check `verify` never started", wait({}))
        self.assertEqual(wait({"verify": "queued"}), "the train's hosted checks are still running")

    def test_a_train_closed_by_the_process_is_opened_again_not_left_abandoned(self):
        with mock.patch("kit.runtime.gate_findings.reopen_pull", side_effect=started.Refused("cannot open")):
            with self.assertRaises(started.Refused):
                started.train_reopen("o/r", 789, self.dir.name)
        opened = []
        with mock.patch("kit.runtime.gate_findings.open_pull", side_effect=lambda *a: opened.append(a)):
            self.assertTrue(started.finish_reopen("o/r", 789, self.dir.name, query=lambda argv: dict(state="closed")))
        self.assertEqual(opened, [("o/r", 789)])
        self.assertFalse(started.finish_reopen("o/r", 789, self.dir.name, query=lambda argv: dict(state="open")))


class FakeStore:
    def __init__(self, state):
        self.state = state

    def read(self):
        import copy
        return 1, copy.deepcopy(self.state)

    def append(self, tip, state):
        self.state = state


class SweepTests(unittest.TestCase):
    def test_one_alert_is_raised_for_the_check_and_withdrawn_when_it_starts(self):
        with tempfile.TemporaryDirectory() as temp:
            started._required.clear()
            task = dict(publication=dict(pr=456, head=HEAD), completionCheck=dict(next="await-task-checks", head=HEAD))
            store = FakeStore(dict(owner=dict(machine="m"), epoch=1, tasks={"123": task}))
            cfg, binding, queued = dict(machine="m"), dict(slug="o/r", branch="main"), []
            queue = lambda *a, **k: queued.append(a[3]["action"]) or "key1"
            run = lambda runs, now: started.sweep(cfg, store, binding, temp, reopen=lambda key, t: None, queue=queue,
                                                  read=reader(runs), clock=lambda: now)
            for now in (1000, 1700, 2300, 2900, 3000):
                run({}, now)
            self.assertEqual(queued, [f"{started.PREFIX}456/{HEAD[:12]}"])
            action = queued[0]
            self.assertFalse(started.stale(store.state, None, dict(action=action)))
            run({"verify": "in_progress"}, 3100)
            run({"verify": "in_progress"}, 3200)
            self.assertTrue(started.stale(store.state, None, dict(action=action)))
