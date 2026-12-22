"""The change queue against the real signed journal (git and ssh-keygen), real threads and a foreign writer; and the starts lane's
admission, which measures under the journal's writer hold and records only on the head it measured."""
import runtime_loaded  # noqa: F401
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from kit.runtime import change_queue, journal, task_publication as tp
from kit.runtime.authority import Authority
from kit.runtime.journal import Conflict, Journal, SignedJournal
from kit.runtime.receipts import ObservedHead


class Fixture:
    def __init__(self):
        self.dir = tempfile.TemporaryDirectory()
        root = self.root = Path(self.dir.name)
        key = root/"key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
        (root/"trust").write_text("process-journal "+key.with_suffix(".pub").read_text())
        subprocess.run(["git", "init", "--bare", "-q", str(root/"r.git")], check=True)
        self.key = key
        self.rival, self.serving = self.process("rival-cache"), self.process("cache")
        self.rival.append(None, dict(project="fixture", version=1, actions={}, owner=None, epoch=1, landedTasks={},
                                     tasks={str(i): dict(n=0, stage="development", recheckClaims=True) for i in range(8)}))

    def process(self, name):
        root = self.root
        return SignedJournal(Journal(root/name, str(root/"r.git")), "fixture", Authority(root/"trust"), self.key,
                             ObservedHead(root/"head"))

    def cleanup(self):
        self.dir.cleanup()


class LiveJournalTests(unittest.TestCase):
    def setUp(self):
        self.fixture = Fixture()
        self.addCleanup(self.fixture.cleanup)
        self.serving, self.rival = self.fixture.serving, self.fixture.rival

    def job(self):
        d = self.fixture.root
        cfg = dict(machine="m", witness=str(d/"witness"), worktree=str(d), targets={})
        job = tp.TaskPublication(cfg, self.serving, lambda: True, lane="starts")
        self.addCleanup(job.close)
        return job

    def test_eight_workers_and_a_foreign_writer_lose_nothing_and_keep_each_tasks_order(self):
        stop, foreign = threading.Event(), []

        def writer():
            while not stop.is_set():
                try:
                    tip, state = self.rival.read()
                    state["rival"] = state.get("rival", 0)+1
                    self.rival.append(tip, state)
                    foreign.append(1)
                except Conflict:
                    pass
                time.sleep(0.05)
        thread = threading.Thread(target=writer, daemon=True)
        thread.start()
        errors = []

        def worker(k):
            for n in range(4):
                def patch_(live, key, n=n):
                    live["tasks"][key].setdefault("log", []).append(n)
                try:
                    change_queue.queue_for(self.serving).submit(k, lambda live, key: None, patch_).result(60)
                except Exception as error:   # noqa: BLE001
                    errors.append(repr(error))
        workers = [threading.Thread(target=worker, args=(str(i),)) for i in range(8)]
        [w.start() for w in workers]
        [w.join() for w in workers]
        stop.set()
        thread.join()
        _, final = self.rival.read_fresh()
        self.assertEqual(errors, [])
        self.assertEqual([final["tasks"][str(i)]["log"] for i in range(8)], [[0, 1, 2, 3]]*8)
        self.assertGreater(len(foreign), 0)
        self.assertEqual(final.get("rival"), len(foreign))

    def test_an_admission_recorded_while_its_thread_holds_the_writer_lock_does_not_wait_out_the_hold(self):
        job = self.job()
        tip, state = self.serving.read()
        task = state["tasks"]["0"]
        fence = job._fence(state, "0", task)
        done = []

        def starts():
            with self.serving.hold():
                measured, _ = fence()
                turn = tp._Turn(key="0", task=task, fence=fence, measured_tip=measured)
                begun = time.monotonic()
                job._record(turn, dict(launchAdmission=dict(claims=["a.py"]), recheckClaims=False))
                done.append(time.monotonic()-begun)
        with patch.object(journal, "HOLD_WAIT", 6):
            thread = threading.Thread(target=starts, daemon=True)
            thread.start()
            thread.join(30)
        self.assertTrue(done and done[0] < 3, f"the record waited {done} s on a lock its own submitter holds")
        _, final = self.rival.read_fresh()
        self.assertEqual(final["tasks"]["0"]["launchAdmission"], dict(claims=["a.py"]))

    def test_an_admission_measured_on_one_head_is_not_recorded_on_another(self):
        job = self.job()
        tip, state = self.serving.read()
        task = state["tasks"]["0"]
        fence = job._fence(state, "0", task)
        measured, _ = fence()
        t2, live = self.rival.read_fresh()
        live["tasks"]["1"]["launchAdmission"] = dict(claims=["a.py"])   # another Task claims the file after the measurement
        self.rival.append(t2, live)
        job._record(tp._Turn(key="0", task=task, fence=fence, measured_tip=measured),
                    dict(launchAdmission=dict(claims=["a.py"]), recheckClaims=False))
        _, final = self.rival.read_fresh()
        self.assertNotIn("launchAdmission", final["tasks"]["0"], "recorded on a head other than the one it measured")


if __name__ == "__main__":
    unittest.main()
