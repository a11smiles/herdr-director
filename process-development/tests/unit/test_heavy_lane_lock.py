import fcntl
import json
import os
import stat
import unittest
from unittest.mock import patch

from test_heavy_lane_config import LaneCase

PROJECT = {"name": "demo", "heavyRuns": {"slots": 3, "commands": [["make", "all"]]}}


class Clock:
    def __init__(self, hook=None):
        self.now, self.hook, self.sleeps = 0.0, hook, 0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += 1.0
        self.sleeps += 1
        if self.hook:
            self.hook(self.sleeps)


class HeavyLaneLockFolderTests(LaneCase):
    def setUp(self):
        super().setUp()
        self.lane(PROJECT)
        self.locks = self.root / "outer/locks"
        self.g["LOCK_DIR"] = str(self.locks)

    def test_lock_folder_is_made_private_and_every_unsafe_one_is_refused_naming_the_owner(self):
        lane = self.api
        folder = lane["lock_dir"]()
        self.addCleanup(os.close, folder)
        self.assertEqual(stat.S_IMODE(os.stat(self.locks).st_mode), 0o700)
        self.assertEqual(os.fstat(folder).st_ino, os.stat(self.locks).st_ino)
        os.close(lane["lock_dir"]())  # an existing private folder is used as it is
        outer = self.locks.parent
        cases = []
        shared = self.root / "shared"
        shared.mkdir(mode=0o700)
        shared.chmod(0o777)
        cases.append((str(shared / "locks"), "is open to other users without the sticky bit \\(mode 0777\\)"))
        (self.root / "real").mkdir()
        (self.root / "viaLink").symlink_to(self.root / "real")
        cases.append((str(self.root / "viaLink/locks"), "viaLink is a link"))
        loose = self.root / "loose"
        (loose / "locks").mkdir(parents=True)
        (loose / "locks").chmod(0o755)
        cases.append((str(loose / "locks"), "is open to other users \\(mode 0755\\)"))
        (self.root / "aFile").write_text("x")
        cases.append((str(self.root / "aFile"), "can't be opened|is not a folder"))
        linked = self.root / "linkedlock"
        (self.root / "target").mkdir(mode=0o700)
        linked.symlink_to(self.root / "target")
        cases.append((str(linked), "is a link"))
        readonly = self.root / "ro"
        readonly.mkdir()
        readonly.chmod(0o500)
        self.addCleanup(readonly.chmod, 0o700)
        cases.append((str(readonly / "x/y/locks"), "can't be made in .*ro, which belongs to"))
        cases.append((str(readonly / "locks"), "locks can't be made in .*ro, which belongs to"))
        (self.root / "parentfile").write_text("x")
        cases.append((str(self.root / "parentfile/locks"), "parentfile can't be made"))
        for path, text in cases:
            self.g["LOCK_DIR"] = path
            with self.subTest(path=path), self.assertRaisesRegex(self.api["Failure"], text):
                lane["lock_dir"]()
        self.g["LOCK_DIR"] = str(self.locks)
        with patch("os.getuid", return_value=os.getuid() + 1):
            with self.assertRaisesRegex(self.api["Failure"], "isn't this user's; it belongs to"):
                lane["lock_dir"]()
        root_owned = os.stat("/")
        with patch("os.lstat", return_value=root_owned), patch.dict(lane["lock_dir"].__globals__, make_folder=lambda: None):
            with self.assertRaisesRegex(self.api["Failure"], "isn't this user's"):
                lane["lock_dir"]()
        self.g.update(POOL="surprise", POOLS={None: ""}, POOL_REFUSED="POOLV must be unset or rev")
        with self.assertRaisesRegex(self.api["Failure"], "POOLV must be unset or rev"):
            lane["lock_dir"]()
        self.assertFalse(outer.joinpath("never").exists())

    def test_parent_checks_accept_sticky_root_folders_and_refuse_the_rest(self):
        check = self.api["check_parent"]
        self.locks.parent.mkdir()
        check()
        with patch("os.lstat") as lstat:
            def status(mode, uid):
                return os.stat_result((mode, 1, 1, 1, uid, 0, 0, 0, 0, 0))
            lstat.return_value = status(stat.S_IFDIR | 0o1777, 0)
            check()  # root's with the sticky bit, open to others because of it
            lstat.return_value = status(stat.S_IFDIR | 0o755, 0)
            with self.assertRaisesRegex(self.api["Failure"], "isn't this user's or root's with the sticky bit; it belongs to"):
                check()
            lstat.return_value = status(stat.S_IFDIR | 0o700, os.getuid())
            check()
            lstat.side_effect = OSError(2, "No such file or directory")
            with self.assertRaisesRegex(self.api["Failure"], "can't be read: No such file"):
                check()

    def test_owner_and_nearest_name_the_closest_folder_that_exists(self):
        lane = self.api
        here = os.stat(self.root)
        self.assertRegex(lane["owner"](here), r"\(uid %d\)$" % os.getuid())
        self.assertEqual(lane["owner"](os.stat_result((0, 0, 0, 0, 4242421, 0, 0, 0, 0, 0))), "uid 4242421")
        missing = self.root / "a/b/c"
        self.assertEqual(lane["nearest"](str(missing))[0], str(self.root))
        self.assertEqual(lane["nearest"](str(self.root))[0], str(self.root))
        self.assertRegex(lane["belongs_to"](str(missing)), "^; %s belongs to .* \\(mode 0700\\)$" % self.root)
        with patch("os.stat", side_effect=FileNotFoundError):
            self.assertIsNone(lane["nearest"]("/x/y"))
            self.assertEqual(lane["belongs_to"]("/x/y"), "")
        with patch("os.stat", side_effect=OSError(5, "I/O")):
            self.assertIsNone(lane["nearest"]("/x"))
        with patch("os.stat", side_effect=[PermissionError, os.stat(self.root)]):
            self.assertEqual(lane["nearest"](str(self.root / "hidden/x"))[0], str(self.root / "hidden"))

    def test_make_folder_names_the_folder_it_cannot_make_and_who_owns_the_one_above(self):
        lane = self.api
        lane["make_folder"]()
        lane["make_folder"]()  # an existing folder is left as it is
        self.assertTrue(self.locks.is_dir())
        with patch("os.makedirs", side_effect=OSError(13, "Permission denied")), \
                patch.dict(lane["make_folder"].__globals__, nearest=lambda p: None):
            with self.assertRaisesRegex(self.api["Failure"], "outer can't be made: Permission denied"):
                lane["make_folder"]()
        with patch("os.mkdir", side_effect=OSError(30, "Read-only file system")), \
                patch.dict(lane["make_folder"].__globals__, nearest=lambda p: None):
            self.g["LOCK_DIR"] = str(self.root / "outer/other")
            with self.assertRaisesRegex(self.api["Failure"], "other can't be made in .*outer: Read-only file system"):
                lane["make_folder"]()


class HeavyLaneSlotTests(LaneCase):
    def setUp(self):
        super().setUp()
        self.lane(PROJECT)
        self.g["LOCK_DIR"] = str(self.root / "locks")
        self.lock = self.root / "locks"
        self.opened = []
        self.addCleanup(lambda: [f.close() for f in self.opened])
        self.fd = self.api["lock_dir"]()
        self.addCleanup(os.close, self.fd)

    def hold(self, name):
        f = open(self.lock / name, "a+")
        fcntl.flock(f, fcntl.LOCK_EX)
        self.opened.append(f)

    def test_slots_describe_their_holders_and_refuse_files_that_are_not_ordinary(self):
        lane = self.api
        record = json.dumps({"session": "S=1", "pid": 4, "command": ["a b"], "group": 9})
        self.assertEqual(lane["describe"]("slot-1", record), "slot-1 S=1 pid 4 running 'a b', process group 9")
        self.assertEqual(lane["describe"]("slot-1", json.dumps({"session": "S", "pid": 4, "command": ["x"]})),
                         "slot-1 S pid 4 running x")
        self.assertEqual(lane["describe"]("slot-1", "{"), "slot-1 an unreadable holder record")
        self.assertIn("\\n", lane["describe"]("slot-1", json.dumps({"session": "S", "pid": 4, "command": ["a\nb"]})))
        (self.lock / "slot-1").write_text(record)
        self.hold("slot-1")
        held, holder = lane["try_slot"](self.fd, 1)
        self.assertEqual((held, holder), (None, "slot-1 S=1 pid 4 running 'a b', process group 9"))
        free, nothing = lane["try_slot"](self.fd, 2)
        self.assertIsNone(nothing)
        free.close()
        second, others = lane["try_slots"](self.fd)
        self.assertEqual((second is not None, others), (True, []))
        second.close()
        os.mkfifo(self.lock / "slot-3")
        (self.lock / "slot-4").mkdir()
        os.link(self.lock / "slot-2", self.lock / "linked")
        os.symlink(self.root, self.lock / "slot-5")
        for number, text in ((3, "slot-3 is not an ordinary file"), (4, "slot-4 can't be opened"), (2, "has 2 links"),
                             (5, "slot-5 can't be opened")):
            with self.subTest(number=number), self.assertRaisesRegex(lane["Failure"], text):
                lane["try_slot"](self.fd, number)
        with patch("fcntl.flock", side_effect=OSError(5, "I/O error")), self.assertRaises(OSError):
            os.unlink(self.lock / "linked")
            lane["try_slot"](self.fd, 2)
        os.unlink(self.lock / "slot-3")
        self.g["SLOTS"] = 1
        self.assertEqual(lane["try_slots"](self.fd), (None, ["slot-1 S=1 pid 4 running 'a b', process group 9"]))

    def test_record_names_session_group_and_ports_and_acquire_waits_by_the_clock(self):
        lane, lines = self.api, []
        self.g["SLOTS"] = 1
        with patch.dict(os.environ, {"CODEX_THREAD_ID": "th"}, clear=False):
            for name in ("HC_TERMINAL_ID", "CLAUDE_CODE_SESSION_ID"):
                os.environ.pop(name, None)
            first = lane["acquire"](["make", "all"], 5, lines.append, Clock())
            self.assertEqual(json.loads((self.lock / "slot-1").read_text()),
                             {"session": "CODEX_THREAD_ID=th", "pid": os.getpid(), "command": ["make", "all"]})
            lane["record"](first, ["x"], 7, 8, [1, 2])
            self.assertEqual(json.loads((self.lock / "slot-1").read_text()),
                             {"session": "CODEX_THREAD_ID=th", "pid": 7, "command": ["x"], "group": 8, "ports": [1, 2]})
            self.assertEqual(lane["session"](), "CODEX_THREAD_ID=th")
            os.environ["HC_TERMINAL_ID"] = "term"
            self.assertEqual(lane["session"](), "HC_TERMINAL_ID=term")
            os.environ.pop("HC_TERMINAL_ID")
            os.environ.pop("CODEX_THREAD_ID")
            self.assertEqual(lane["session"](), "no session variable")
        with self.assertRaisesRegex(lane["Refused"], r"heavy-lane: all 1 slots are still held after 0 s: slot-1 CODEX_THREAD_ID=th pid 7 running x, process group 8"):
            with patch.dict(os.environ, {"CODEX_THREAD_ID": "th"}):
                lane["acquire"](["y"], 0, lines.append, Clock())
        self.assertEqual(lines, [])
        clock = Clock(lambda count: first.close() if count == 2 else None)
        second = lane["acquire"](["y"], 10, lines.append, clock)
        self.assertEqual((clock.sleeps, len(lines)), (2, 1))
        self.assertRegex(lines[0], "heavy-lane: all 1 slots are held; waiting up to 10 s: slot-1 ")
        second.close()

    def test_a_load_run_takes_every_slot_in_order_or_frees_what_it_took_when_the_wait_ends(self):
        lane, lines = self.api, []
        self.g["SLOTS"] = 2
        taken = lane["acquire_all"](["--load", "x"], 3, lines.append, Clock())
        self.assertEqual(len(taken), 2)
        self.assertEqual(json.loads((self.lock / "slot-2").read_text())["command"], ["--load", "x"])
        for held in taken:
            held.close()
        self.hold("slot-2")
        clock = Clock()
        with self.assertRaisesRegex(lane["Refused"], "a load run needs all 2 slots; still held after 2 s: slot-2 "):
            lane["acquire_all"](["--load", "x"], 2, lines.append, clock)
        self.assertEqual(len(lines), 1)
        self.assertRegex(lines[0], "a load run needs all 2 slots; waiting up to 2 s: slot-2")
        with open(self.lock / "slot-1", "a+") as slot:  # the slot it had taken was freed
            fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with self.assertRaises(lane["Refused"]):
            lane["acquire_all"](["x"], 0, lines.append, Clock())
        self.assertEqual(len(lines), 1)

    def test_hold_gives_one_slot_or_all_and_releases_them_after_the_body(self):
        lane = self.api
        self.g["SLOTS"] = 2
        seen = []
        with lane["hold"](["a"], wait=1, announce=seen.append) as taken:
            self.assertEqual(len(taken), 1)
            with open(self.lock / "slot-1", "a+") as other, self.assertRaises(BlockingIOError):
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertTrue(taken[0].closed)
        with lane["hold"](["--load", "a"], wait=1, announce=seen.append, load=True) as taken:
            self.assertEqual(len(taken), 2)
        self.assertTrue(all(held.closed for held in taken))
        with lane["hold"](["a"], wait=0):
            pass
        self.g["WAIT"] = 0
        with lane["hold"](["a"]):
            pass
        self.assertEqual(seen, [])


if __name__ == "__main__":
    unittest.main()
