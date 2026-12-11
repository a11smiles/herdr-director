import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import unittest
from unittest.mock import patch

from test_heavy_lane_config import LaneCase, SCRIPTS

PROJECT = {"name": "demo", "heavyRuns": {"slots": 3, "commands": [["make", "all"]]}}


class RunCase(LaneCase):
    def setUp(self):
        super().setUp()
        shutil.copy2(SCRIPTS / "heavy-lock.py", self.kit / "scripts/heavy-lock.py")
        self.lane(PROJECT)
        self.lock = self.root / "locks"
        self.g.update(LOCK_DIR=str(self.lock), SLOTS=2, STOP_WAIT=1, STOP_POLL=0.05)
        self.children = []
        self.addCleanup(self.reap)
        self.fd = self.api["lock_dir"]()
        self.addCleanup(os.close, self.fd)

    def reap(self):
        for child in self.children:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except OSError:
                pass
            child.wait()

    def spawn(self, script="sleep 60", slot=1):
        """A live run: a process group leader holding slot `slot` on its descriptor, recorded in the ledger. Returns
        (child, entry-writing arguments)."""
        held, _ = self.api["try_slot"](self.fd, slot)
        child = subprocess.Popen(["/bin/sh", "-c", script], start_new_session=True, pass_fds=[held.fileno()])
        self.children.append(child)
        command = ["make", "all"]
        self.api["record"](held, command, os.getpid(), child.pid, [])
        self.api["write_entry"](child.pid, os.getpid(), [held], command, [], False)
        descriptor = held.fileno()
        held.close()  # the child's copy keeps the flock
        entry = self.api["find_entry"](child.pid)
        self.assertEqual((entry["descriptor"], entry["slot"], entry["group"]), (descriptor, "slot-%d" % slot, child.pid))
        return child, entry


class HeavyLaneLedgerTests(RunCase):
    def test_run_ledger_entries_are_written_privately_and_read_back_only_when_valid(self):
        lane = self.api
        child, entry = self.spawn()
        path = self.lock / "runs" / ("%d.json" % child.pid)
        self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")
        self.assertEqual((entry["holder"], entry["outer"], entry["ports"], entry["command"]), (os.getpid(), False, [], ["make", "all"]))
        self.assertEqual(entry["started"], lane["start_time"](child.pid))
        self.assertTrue(lane["valid_entry"](entry, child.pid))
        mtime, same = lane["read_entry"](str(self.lock), child.pid)
        self.assertEqual(same, entry)
        self.assertIsNone(lane["read_entry"](str(self.lock), child.pid + 1))
        pool = self.root / ("demo-heavy-lanes-rev-%d" % os.getuid())
        self.g.update(POOLS={None: "", "rev": "rev-"})
        self.assertEqual(lane["find_entry"](child.pid), entry)
        pool.mkdir(mode=0o700)
        (pool / "runs").mkdir(mode=0o700)
        newer = dict(entry, holder=entry["holder"] + 1)
        (pool / "runs" / ("%d.json" % child.pid)).write_text(json.dumps(newer))
        os.utime(pool / "runs" / ("%d.json" % child.pid), (mtime + 100, mtime + 100))
        self.assertEqual(lane["find_entry"](child.pid)["holder"], entry["holder"] + 1)
        broken = [None, [], dict(entry, group=entry["group"] + 1), dict(entry, session=1), dict(entry, pid=0),
                  dict(entry, holder=True), dict(entry, group=1), dict(entry, slot="other"), dict(entry, path="rel"),
                  dict(entry, file=[1]), dict(entry, file=[1, -1]), dict(entry, descriptor=-1), dict(entry, outer=1),
                  dict(entry, ports=["x"]), dict(entry, ports=3), dict(entry, started="x"), dict(entry, started=[1, "a"])]
        for candidate in broken:
            with self.subTest(candidate=candidate):
                self.assertFalse(lane["valid_entry"](candidate, child.pid))
        self.assertTrue(lane["valid_entry"](dict(entry, started=None), child.pid))
        ledger = self.lock / "runs"
        for content, label in (("not json", "text"), ("[]", "list")):
            (ledger / "7777.json").write_text(content)
            self.assertIsNone(lane["read_entry"](str(self.lock), 7777), label)
        os.mkfifo(ledger / "7778.json")
        os.link(path, ledger / "7779.json")
        self.assertIsNone(lane["read_entry"](str(self.lock), 7778))
        self.assertIsNone(lane["read_entry"](str(self.lock), 7779))  # a second link: not an ordinary file of one link
        ledger.chmod(0o755)
        self.assertIsNone(lane["read_entry"](str(self.lock), child.pid))
        ledger.chmod(0o700)
        self.assertIsNone(lane["read_entry"](str(self.root / "no-such-folder"), child.pid))

    def test_a_ledger_entry_for_a_slot_that_is_not_held_is_refused_and_replaced_by_a_later_run(self):
        lane = self.api
        held, _ = lane["try_slot"](self.fd, 1)
        (self.lock / "runs").mkdir(mode=0o700)
        other_name = self.root / "elsewhere"
        other_name.write_text("")
        with open(other_name, "a+") as stranger, self.assertRaisesRegex(lane["Failure"], "isn't a slot of"):
            lane["write_entry"](77, 1, [stranger], ["x"], [])
        self.g["SLOTS"] = 1
        with open(other_name, "a+") as stranger, self.assertRaisesRegex(lane["Failure"], "isn't a slot of"):
            lane["write_entry"](77, 1, [stranger], ["x"], [])
        self.g["SLOTS"] = 2
        lane["write_entry"](77, 11, [held], ["first"], [1])
        lane["write_entry"](77, 12, [held], ["second"], [2])
        self.assertEqual(lane["find_entry"](77)["command"], ["second"])
        self.assertIsNone(lane["find_entry"](78))
        (self.lock / "runs/79.json").mkdir()
        with self.assertRaises(OSError):
            lane["write_entry"](79, 1, [held], ["x"], [])
        os.link(self.lock / "runs/77.json", self.lock / "runs/80.json")
        with self.assertRaisesRegex(lane["Failure"], "has 2 links"):
            lane["write_entry"](80, 1, [held], ["x"], [])
        (self.lock / "runs").chmod(0o755)
        with self.assertRaisesRegex(lane["Failure"], "is open to other users"):
            lane["write_entry"](81, 1, [held], ["x"], [])
        (self.lock / "runs").chmod(0o700)
        (self.lock / "slot-2").write_text("")
        with patch.dict(os.environ, {"HEAVY_LOCK_HOLDER": "%d:4242:%s" % (held.fileno(), self.lock / "slot-1")}):
            outer = lane["held_slot"](self.fd, held, 1, True)
            self.assertEqual(outer[0], "slot-1")
            self.assertEqual(outer[2], 4242)
        with patch.dict(os.environ, {"HEAVY_LOCK_HOLDER": "garbage"}), self.assertRaisesRegex(lane["Failure"], "names no slot file"):
            lane["held_slot"](self.fd, held, 1, True)
        with patch.dict(os.environ, {"HEAVY_LOCK_HOLDER": "3:4:%s" % (self.lock / "nothing-1")}), \
                self.assertRaisesRegex(lane["Failure"], "names no slot file"):
            lane["held_slot"](self.fd, held, 1, True)
        with patch.dict(os.environ, {"HEAVY_LOCK_HOLDER": "3:4:%s" % (self.lock / "slot-7")}), \
                self.assertRaisesRegex(lane["Failure"], "can't be read"):
            lane["held_slot"](self.fd, held, 1, True)
        with patch.dict(os.environ, {"HEAVY_LOCK_HOLDER": "3:4:%s" % (self.lock / "slot-2")}), \
                self.assertRaisesRegex(lane["Failure"], "isn't the slot file this run holds"):
            lane["held_slot"](self.fd, held, 1, True)
        held.close()

    def test_slot_and_group_liveness_evidence_decide_ownership(self):
        lane = self.api
        child, entry = self.spawn()
        self.assertTrue(lane["holds_slot"](entry))
        self.assertTrue(lane["group_alive"](child.pid))
        self.assertTrue(lane["leader_in_group"](entry) and lane["leads"](entry))
        self.assertTrue(lane["member_holds"](entry))
        self.assertTrue(lane["owns"](entry))
        self.assertFalse(lane["stopped"](entry))
        self.assertEqual([pid for pid, live in lane["members"](child.pid) if live][0], child.pid)
        self.assertEqual(lane["start_time"](child.pid), entry["started"])
        wrong = {"holder": dict(entry, holder=entry["holder"] + 1), "path": dict(entry, path=str(self.lock / "slot-2")),
                 "file": dict(entry, file=[0, 0]), "group": dict(entry, group=entry["group"] + 5)}
        for label, other in wrong.items():
            with self.subTest(label):
                self.assertFalse(lane["holds_slot"](other))
        self.assertFalse(lane["holds_slot"](dict(entry, path=str(self.lock / "missing"))))
        self.assertFalse(lane["leads"](dict(entry, started=None)))
        self.assertFalse(lane["leads"](dict(entry, started=[1, 1])))
        self.assertFalse(lane["owns"](dict(entry, started=[1, 1])))
        self.assertFalse(lane["member_holds"](dict(entry, descriptor=entry["descriptor"] + 20)))
        self.assertFalse(lane["member_holds"](dict(entry, file=[1, 1])))
        self.assertFalse(lane["leader_in_group"](dict(entry, pid=os.getpid())))
        self.assertFalse(lane["group_alive"](2 ** 22 - 1))
        with patch("os.killpg", side_effect=PermissionError), patch.dict(lane["group_alive"].__globals__, members=lambda g: None):
            self.assertTrue(lane["group_alive"](5))
        with patch("os.killpg", side_effect=PermissionError), patch.dict(lane["group_alive"].__globals__, members=lambda g: []):
            self.assertFalse(lane["group_alive"](5))
        with patch("os.killpg"), patch.dict(lane["group_alive"].__globals__, members=lambda g: []):
            self.assertTrue(lane["group_alive"](5))
        with patch("os.killpg"), patch.dict(lane["group_alive"].__globals__, members=lambda g: [(4, False), (5, False)]):
            self.assertFalse(lane["group_alive"](5))
        text = self.lock / "slot-1"
        for content, expected in (("", False), ("not json", False), ("[]", False)):
            text.write_text(content)
            self.assertFalse(lane["holds_slot"](entry), content)
        with patch.dict(lane["holds_slot"].__globals__, lock_module=lambda: None):
            self.assertFalse(lane["member_holds"](entry))
        outer = dict(entry, outer=True)
        text.write_text("")
        self.assertTrue(lane["holds_slot"](outer))
        text.write_text(json.dumps({"pid": entry["holder"]}))
        self.assertTrue(lane["holds_slot"](outer))
        self.assertFalse(lane["holds_slot"](entry))

    def test_members_reads_proc_stat_files_or_libproc_and_reports_what_it_cannot_list(self):
        lane = self.api
        proc = self.root / "proc"
        for name, stat in (("10", "S 1 55 x"), ("11", "Z 1 55 x"), ("12", "S 1 66 x"), ("13", "garbage"), ("14", "S")):
            (proc / name).mkdir(parents=True)
            (proc / name / "stat").write_text("%s (we ird) %s" % (name, stat))
        (proc / "self").mkdir()
        (proc / "15").mkdir()
        self.g["PROC"] = str(proc)
        self.assertEqual(sorted(lane["members"](55)), [(10, True), (11, False)])
        self.assertEqual(lane["members"](77), [])
        with patch("os.listdir", side_effect=OSError):
            self.assertIsNone(lane["members"](55))
        child, entry = self.spawn()
        # the platform actually running: Linux reads the real /proc, Darwin has no /proc and asks libproc
        self.g["PROC"] = "/proc" if sys.platform != "darwin" else str(self.root / "nowhere")
        found = dict(lane["members"](child.pid))
        self.assertEqual(found.get(child.pid), True)
        self.assertEqual(lane["members"](2 ** 22 - 3), [])
        self.g["PROC"] = str(self.root / "nowhere")
        with patch("sys.platform", "linux"):
            self.assertIsNone(lane["members"](child.pid))
        with patch.dict(lane["members"].__globals__, lock_module=lambda: None):
            self.assertIsNone(lane["members"](child.pid))
        self.g["PROC"] = "/proc" if sys.platform != "darwin" else str(self.root / "nowhere")
        os.killpg(child.pid, signal.SIGKILL)
        child.wait()
        # a killed member this process doesn't reap (its parent is gone) stays a zombie: listed, but not live
        self.assertEqual([member for member in lane["members"](child.pid) if member[1]], [])


class HeavyLaneStopTests(RunCase):
    def stop(self, args, owner=1, caller=1):
        out, err = [], []
        with patch.dict(self.g, run_owner=lambda group: owner, kernel_owner=lambda pid: caller), \
                patch("builtins.print", side_effect=lambda *a, file=None, **k: (err if file else out).append(a[0])):
            code = self.api["stop"](args)
        return code, out, err

    def test_stop_refuses_what_it_cannot_prove_and_signals_nothing(self):
        child, entry = self.spawn()
        usage = [[], ["--kill"], ["x"], ["1"], ["0"], ["--kill", "5", "6"], ["11111111111"]]
        for args in usage:
            with self.subTest(args=args):
                self.assertEqual(self.stop(args), (2, [], [self.api["STOP_USAGE"]]))
        code, out, err = self.stop([str(child.pid + 1)])
        self.assertEqual((code, out), (2, []))
        self.assertIn("no heavy-lane run of this user records group %d" % (child.pid + 1), err[0])
        self.assertEqual(self.stop([str(child.pid)], owner=None)[0], 2)
        self.assertEqual(self.stop([str(child.pid)], caller=None)[0], 2)
        self.assertIn("can't be verified as this session's heavy-lane run", self.stop([str(child.pid)], owner=None)[2][0])
        code, out, err = self.stop([str(child.pid)], owner=1, caller=2)
        self.assertEqual(code, 2)
        self.assertIn("another session's run", err[0])
        self.g["ERROR"] = "bad project"
        self.assertEqual(self.stop([str(child.pid)])[2], ["heavy-lane: bad project"])
        self.g["ERROR"] = None
        with patch.dict(self.g, find_entry=lambda g: (_ for _ in ()).throw(self.api["Failure"]("ledger broken"))):
            self.assertEqual(self.stop([str(child.pid)])[2], ["heavy-lane: ledger broken"])
        self.assertTrue(self.api["group_alive"](child.pid))  # nothing was signaled
        with patch.dict(self.g, signal_run=lambda e, n: (False, "heavy-lane: refused: can't signal")):
            self.assertEqual(self.stop([str(child.pid)]), (2, [], ["heavy-lane: refused: can't signal"]))
        os.killpg(child.pid, signal.SIGKILL)
        child.wait()
        self.assertEqual(self.stop([str(child.pid)]), (0, ["already stopped %d" % child.pid], []))

    def test_stop_ends_a_verified_run_with_term_and_reports_the_freed_slot(self):
        child, entry = self.spawn()
        code, out, err = self.stop([str(child.pid)])
        self.assertEqual((code, out, err), (0, ["stopped %d (freed slot-1)" % child.pid], []))
        self.assertEqual(child.wait(), -signal.SIGTERM)

    def test_stop_kill_escalates_and_a_surviving_run_is_reported_with_its_slot_and_ports(self):
        stubborn = "trap '' TERM; while :; do sleep 1; done"
        child, entry = self.spawn(stubborn)
        entry["ports"] = [4100, 4101]
        with patch.dict(self.g, find_entry=lambda group: entry):
            code, out, err = self.stop([str(child.pid)])
            self.assertEqual((code, out), (1, []))
            self.assertEqual(err, ["heavy-lane: group %d still holds slot-1 after 1 s; ports kept: 4100, 4101" % child.pid])
            code, out, err = self.stop(["--kill", str(child.pid)])
        self.assertEqual((code, out, err), (0, ["stopped %d (freed slot-1, killed)" % child.pid], []))
        child.wait()
        entry["ports"] = []
        self.assertIn("ports kept: none recorded", self.api["still"](entry, False))
        self.assertIn("still running, slot-1 released", self.api["still"](dict(entry, path=str(self.lock / "slot-2")), True))
        self.assertIn("1 s after SIGKILL", self.api["still"](entry, True))

    def test_signals_are_sent_only_to_a_live_verified_group(self):
        lane = self.api
        child, entry = self.spawn()
        gone = dict(entry, group=2 ** 22 - 5)
        self.assertEqual(lane["signal_run"](gone, signal.SIGTERM), (False, None))
        self.assertEqual(lane["signal_run"](dict(entry, holder=1), signal.SIGTERM)[0], False)
        self.assertIn("can't be verified as this session's heavy-lane run", lane["signal_run"](dict(entry, holder=1), 15)[1])
        def failing(error):
            return lambda group, number: None if number == 0 else (_ for _ in ()).throw(error)
        with patch("os.killpg", side_effect=failing(ProcessLookupError())):
            self.assertEqual(lane["signal_run"](entry, signal.SIGTERM), (True, None))
        with patch("os.killpg", side_effect=failing(PermissionError(1, "Operation not permitted"))):
            sent, refusal = lane["signal_run"](entry, signal.SIGTERM)
            self.assertFalse(sent)
            self.assertRegex(refusal, "can't signal group %d \\(Operation not permitted\\); run stop outside the sandbox" % child.pid)
        self.assertEqual(lane["stop_wait"](dict(entry, group=2 ** 22 - 5, path=str(self.lock / "slot-2"))), True)
        self.assertFalse(lane["stop_wait"](entry))


if __name__ == "__main__":
    unittest.main()
