import fcntl
import json
import os
from pathlib import Path
import runpy
import stat
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings as kit_settings


class Clock:
    """A clock the test moves: sleep advances it and may run a hook (to free a slot while the caller waits)."""

    def __init__(self, hook=None):
        self.now, self.hook, self.sleeps = 0.0, hook, 0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += max(seconds, 1.0)
        self.sleeps += 1
        if self.hook:
            self.hook(self.sleeps)


class HeavyLockSlotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scripts = Path(kit_settings.__file__).resolve().parents[1] / "scripts"
        cls.api = runpy.run_path(str(scripts / "heavy-lock.py"))
        cls.Failure, cls.Refused = cls.api["Failure"], cls.api["Refused"]

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.lock = self.tmp / "locks"
        self.fd = self.api["open_folder"](str(self.lock))
        self.addCleanup(self._close_fd)
        self.path = str(self.lock)
        self.opened = []
        self.addCleanup(lambda: [f.close() for f in self.opened])

    def _close_fd(self):
        try:
            os.close(self.fd)
        except OSError:
            pass

    def hold(self, name):
        """Another open file description holding `name`'s flock."""
        f = open(self.lock / name, "a+")
        fcntl.flock(f, fcntl.LOCK_EX)
        self.opened.append(f)
        return f

    def test_open_folder_makes_a_private_folder_and_refuses_every_unsafe_one(self):
        open_folder = self.api["open_folder"]
        self.assertEqual(stat.S_IMODE(os.fstat(self.fd).st_mode), 0o700)
        again = open_folder(self.path)
        os.close(again)
        loose = self.tmp / "loose"
        loose.mkdir()
        loose.chmod(0o755)
        (self.tmp / "afile").write_text("x")
        readonly = self.tmp / "readonly"
        readonly.mkdir()
        readonly.chmod(0o500)
        self.addCleanup(readonly.chmod, 0o700)
        cases = [(loose, "is open to other users \\(mode 0755\\)"), (self.tmp / "afile", "can't be opened as a folder"),
                 (self.tmp / "afile/sub", "can't be made"), (readonly / "inner", "can't be made")]
        for path, text in cases:
            with self.subTest(path=path.name), self.assertRaisesRegex(self.Failure, text):
                open_folder(str(path))
        with patch("os.getuid", return_value=os.getuid() + 1), self.assertRaisesRegex(self.Failure, "isn't this user's"):
            open_folder(self.path)
        with patch("sys.platform", "darwin"), patch.dict(open_folder.__globals__, {"acl_grant": lambda *_: "has an ACL"}):
            with self.assertRaisesRegex(self.Failure, "locks has an ACL"):
                open_folder(self.path)

    def test_a_slot_is_taken_with_its_stale_record_and_a_held_one_names_its_holder(self):
        try_slot, try_slots, describe = self.api["try_slot"], self.api["try_slots"], self.api["describe"]
        record = json.dumps({"pid": 7, "command": ["echo", "a b"]})
        self.assertEqual(describe("slot-1", record), "slot-1 pid 7 running echo 'a b'")
        self.assertEqual(describe("slot-1", "nonsense"), "slot-1 an unreadable holder record")
        self.assertEqual(describe("slot-1", b"\xff"), "slot-1 an unreadable holder record")
        self.assertEqual(describe("slot-1", "[" * 100000), "slot-1 an unreadable holder record")
        self.assertIn("\\n", describe("slot-1", json.dumps({"pid": 7, "command": ["a\nb"]})))
        (self.lock / "slot-1").write_text(record)
        held, stale = try_slot(self.fd, 1, self.path)
        self.assertEqual(stale, "slot-1 pid 7 running echo 'a b'")
        taken, fresh = try_slot(self.fd, 2, self.path)
        self.assertIsNone(fresh)
        self.assertEqual((self.lock / "slot-2").read_text(), "")
        other, holder = try_slot(self.fd, 1, self.path)
        self.assertIsNone(other)
        self.assertEqual(holder, "slot-1 pid 7 running echo 'a b'")
        held.close()
        taken.close()
        first, stale, holders = try_slots(self.fd, 2, self.path)
        self.assertEqual((stale, holders), ("slot-1 pid 7 running echo 'a b'", []))
        second, _, _ = try_slots(self.fd, 2, self.path)
        self.assertEqual(os.path.basename(self.api["slot_path"](second, self.path)), "slot-2")
        self.assertEqual(try_slots(self.fd, 2, self.path)[:2], (None, None))
        self.assertEqual(len(try_slots(self.fd, 2, self.path)[2]), 2)
        self.assertIsNone(self.api["slot_path"](second, str(self.tmp)))
        first.close()
        second.close()
        named, _, _ = try_slots(self.fd, 1, self.path, "reviewer")
        self.assertTrue((self.lock / "reviewer-1").exists())
        named.close()

    def test_unusable_slot_files_are_refused_before_anything_is_written(self):
        try_slot = self.api["try_slot"]
        os.mkdir(self.lock / "slot-1")
        os.mkfifo(self.lock / "slot-2")
        os.symlink(self.tmp, self.lock / "slot-3")
        for number, text in ((1, "can't be opened"), (2, "is not an ordinary file"), (3, "can't be opened")):
            with self.subTest(number=number), self.assertRaisesRegex(self.Failure, text):
                try_slot(self.fd, number, self.path)
        with self.assertRaisesRegex(self.Failure, "slot-2 is not an ordinary file"):
            self.api["guard_file"](self.fd, self.path, "slot-2")
        with self.assertRaisesRegex(self.Failure, "slot-3 can't be opened"):
            self.api["guard_file"](self.fd, self.path, "slot-3")
        with self.api["guard_file"](self.fd, self.path, "admission") as guard:
            self.assertTrue(stat.S_ISREG(os.fstat(guard.fileno()).st_mode))

    def test_attempt_applies_reservation_capacity_and_load_ceiling(self):
        attempt = self.api["attempt"]
        settings = {"slots": 3}
        held, stale, why = attempt(self.fd, settings, self.path, reviewer=True)
        self.assertEqual((stale, why), (None, None))
        self.assertEqual(os.path.basename(self.api["slot_path"](held, self.path)), "reviewer-1")
        overflow, _, _ = attempt(self.fd, settings, self.path, reviewer=True)
        self.assertEqual(os.path.basename(self.api["slot_path"](overflow, self.path)), "slot-1")
        dev, _, _ = attempt(self.fd, settings, self.path)
        self.assertEqual(os.path.basename(self.api["slot_path"](dev, self.path)), "slot-2")
        nothing, _, why = attempt(self.fd, settings, self.path)
        self.assertIsNone(nothing)
        self.assertRegex(why, r"all 2 slots are held: slot-1 an unreadable holder record; slot-2")
        none, _, why = attempt(self.fd, settings, self.path, reviewer=True)
        self.assertRegex(why, "all 2 development slots are held")
        for f in (held, overflow, dev):
            f.close()
        with patch("os.getloadavg", return_value=(5.0, 0, 0)):
            self.assertEqual(attempt(self.fd, {"slots": 3, "loadCeiling": 2}, self.path),
                             (None, None, "the 1-minute load 5.00 is over the ceiling 2"))
            viewer, _, why = attempt(self.fd, {"slots": 3, "loadCeiling": 2}, self.path, reviewer=True)
            self.assertIsNone(why)
            viewer.close()
        with patch("os.getloadavg", return_value=(1.0, 0, 0)):
            ok, _, why = attempt(self.fd, {"slots": 3, "loadCeiling": 2}, self.path)
            self.assertIsNone(why)
            ok.close()

    def test_a_load_run_takes_every_development_slot_or_none(self):
        attempt_run = self.api["attempt_run"]
        settings = {"slots": 3}
        (self.lock / "slot-2").write_text(json.dumps({"pid": 9, "command": ["old"]}))
        taken, stale, why = attempt_run(self.fd, settings, self.path, False, True)
        self.assertEqual((len(taken), stale, why), (2, "slot-2 pid 9 running old", None))
        for f in taken:
            f.close()
        blocker = self.hold("slot-2")
        taken, stale, why = attempt_run(self.fd, settings, self.path, False, True)
        self.assertEqual((taken, stale), ([], None))
        self.assertRegex(why, "a load run needs every development slot: slot-2 ")
        with open(self.lock / "slot-1", "a+") as freed:  # the partial allocation was not retained
            fcntl.flock(freed, fcntl.LOCK_EX | fcntl.LOCK_NB)
        blocker.close()
        with patch("os.getloadavg", return_value=(8.0, 0, 0)):
            self.assertEqual(attempt_run(self.fd, {"slots": 3, "loadCeiling": 1}, self.path, False, True),
                             ([], None, "the 1-minute load 8.00 is over the ceiling 1"))
        single, _, why = attempt_run(self.fd, settings, self.path, True, True)
        self.assertEqual(len(single), 1)
        single[0].close()

    def test_acquire_run_waits_by_the_clock_then_takes_a_freed_slot_or_refuses(self):
        acquire_run, acquire = self.api["acquire_run"], self.api["acquire"]
        settings, lines = {"slots": 2}, []
        first, stale, waited = acquire_run(self.fd, settings, self.path, 5, lines.append, Clock())
        self.assertEqual((len(first), stale, waited, lines), (1, None, None, []))
        with self.assertRaisesRegex(self.Refused, r"heavy-lock: refused after waiting 0 s: all 1 slots are held"):
            acquire_run(self.fd, settings, self.path, 0, lines.append, Clock())
        self.assertEqual(lines, [])
        clock = Clock(lambda count: first[0].close() if count == 2 else None)
        held, _, waited = acquire_run(self.fd, settings, self.path, 10, lines.append, clock)
        self.assertEqual(waited, 2.0)
        self.assertEqual(len(lines), 1)
        self.assertRegex(lines[0], r"heavy-lock: waiting up to 10 s: all 1 slots are held")
        with self.assertRaisesRegex(self.Refused, "after waiting 3 s"):
            acquire_run(self.fd, settings, self.path, 3, lines.append, Clock())
        held[0].close()
        slot, stale, waited = acquire(self.fd, settings, self.path, 1, lines.append, Clock())
        self.assertEqual((os.path.basename(self.api["slot_path"](slot, self.path)), waited), ("slot-1", None))
        slot.close()

    def test_acquire_run_defers_to_a_qa_waiter_and_to_a_concurrent_admission(self):
        acquire_run = self.api["acquire_run"]
        lines = []
        intent = open(self.lock / "qa-intent", "a+")
        fcntl.flock(intent, fcntl.LOCK_EX)
        self.opened.append(intent)
        with self.assertRaisesRegex(self.Refused, "QA admission has priority"):
            acquire_run(self.fd, {"slots": 2}, self.path, 1, lines.append, Clock())
        fcntl.flock(intent, fcntl.LOCK_UN)
        mutex = open(self.lock / "admission", "a+")
        fcntl.flock(mutex, fcntl.LOCK_EX)
        self.opened.append(mutex)
        with self.assertRaisesRegex(self.Refused, "another admission decision is in progress"):
            acquire_run(self.fd, {"slots": 2}, self.path, 1, lines.append, Clock())
        self.assertEqual(len(lines), 2)
        fcntl.flock(mutex, fcntl.LOCK_UN)
        qa, _, _ = acquire_run(self.fd, {"slots": 2}, self.path, 1, lines.append, Clock(), reviewer=True)
        self.assertEqual(os.path.basename(self.api["slot_path"](qa[0], self.path)), "reviewer-1")
        qa[0].close()

    def test_record_and_release_write_and_empty_the_holder_record(self):
        record, release = self.api["record"], self.api["release"]
        held, _ = self.api["try_slot"](self.fd, 1, self.path)
        record(held, ["a", "b"], ["1:2:x"])
        self.assertEqual(json.loads((self.lock / "slot-1").read_text()),
                         {"pid": os.getpid(), "command": ["a", "b"], "holders": ["1:2:x"]})
        record(held, ["c"])
        self.assertEqual(json.loads((self.lock / "slot-1").read_text()), {"pid": os.getpid(), "command": ["c"]})
        release(held, keep_record=True)
        self.assertTrue(held.closed)
        self.assertNotEqual((self.lock / "slot-1").read_text(), "")
        again, stale = self.api["try_slot"](self.fd, 1, self.path)
        self.assertEqual(stale, "slot-1 pid %d running c" % os.getpid())
        release(again)
        self.assertEqual((self.lock / "slot-1").read_text(), "")


if __name__ == "__main__":
    unittest.main()
