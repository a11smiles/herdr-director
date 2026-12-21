"""The machine-health guard: kernel zone growth, its Alerts and hold, and the Docker open-file flush."""
import subprocess
import tempfile
import unittest
from pathlib import Path

from kit.runtime import machine_health as mh

ZPRINT = """\
zone name                    elem size   cur size    max size  cur #  max #  cur inuse   alloc size  alloc #
-------------------------------------------------------------------------------------------------------------
data.kalloc.512               512          0K          0K          0           0       100     0K      0
data.kalloc.1024            1024          0K          0K          0           0       {n}     0K      0
data.kalloc.2048            2048          0K          0K          0           0       900     0K      0
kalloc.16                     16          0K          0K          0           0       7777     0K      0
"""
STATE = dict(owner=dict(machine="m", terminal="t0"))
CFG = dict(installedHerdr="/h", workerImage="sha256:" + "a" * 64)


class Machine:
    """Fake zprint, sysctl, docker and hc, recording what ran."""
    def __init__(self, zone=1000, files=(1000, 1000000), fail=None):
        self.zone, self.files, self.fail, self.calls, self.alerts, self.after = zone, list(files), fail, [], [], None

    def run(self, argv, **kw):
        self.calls.append(argv[0])
        if self.fail == argv[0]:
            raise OSError("boom")
        if argv[0] == "zprint":
            out = ZPRINT.format(n=self.zone)
        elif argv[0] == "sysctl":
            out = f"{self.files[0]}\n{self.files[1]}\n"
        else:
            if self.after is not None:
                self.files[0] = self.after
            out = ""
        return subprocess.CompletedProcess(argv, 0, out, "")

    def hc(self, argv, **kw):
        if argv[:2] == ["hc", "ls"]:
            import json
            return subprocess.CompletedProcess(argv, 0, json.dumps(dict(terminals=[dict(name=n, state="live", address="a") for n in self.alerts])), "")
        self.alerts.append(argv[argv.index("--name") + 1])
        return subprocess.CompletedProcess(argv, 0, "", "")


class Guard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir, self.said, self.at = Path(self.tmp.name), [], 10_000

    def go(self, machine, step=300, platform="darwin", cfg=CFG):
        self.at += step
        memory = self.__dict__.setdefault("memory", {})
        mh.sweep(cfg, STATE, memory, clock=lambda: self.at, platform=platform, run=machine.run, hc=machine.hc,
                 directory=self.dir, out=self.said.append)

    def test_zprint_rows_give_the_in_use_count_from_the_seventh_field(self):
        rows = mh.parse_zprint(ZPRINT.format(n=44724))
        self.assertEqual(rows, {"data.kalloc.512": 100, "data.kalloc.1024": 44724, "data.kalloc.2048": 900})

    def test_rate_needs_ten_minutes_of_history_and_projects_the_days_left(self):
        self.assertIsNone(mh.rate_per_minute([[0, 10], [300, 20]], 300))
        rate = mh.rate_per_minute([[0, 0], [3600, 6000]], 3600)
        self.assertEqual(rate, 100)
        self.assertAlmostEqual(mh.days_left(0, 100), 20_000_000 / 100 / 1440)
        self.assertIsNone(mh.days_left(5, 0))

    def test_levels_follow_the_quarter_half_three_quarter_and_hold_points(self):
        self.assertEqual([mh.level(n) for n in (4_999_999, 5_000_000, 10_000_000, 15_000_000, 17_000_000)], [0, 1, 2, 3, 4])

    def test_non_darwin_does_nothing(self):
        machine = Machine()
        self.go(machine, platform="linux")
        self.assertEqual(machine.calls, [])
        self.assertFalse(list(self.dir.iterdir()))

    def test_one_measurement_per_interval_across_brokers(self):
        machine = Machine()
        self.go(machine)
        self.go(machine, step=100)
        self.assertEqual(machine.calls.count("zprint"), 1)
        self.go(machine, step=300)
        self.assertEqual(machine.calls.count("zprint"), 2)

    def test_each_band_raises_one_alert_and_logs_the_band_change_once(self):
        machine = Machine(zone=5_100_000)
        self.go(machine)
        self.go(machine)
        self.assertEqual(machine.alerts, ["ask-kernel-memory-25"])
        self.assertEqual(sum(1 for line in self.said if line.startswith("Kernel memory")), 1)
        machine.zone = 15_500_000
        self.go(machine)
        self.assertEqual(machine.alerts, ["ask-kernel-memory-25", "ask-kernel-memory-50", "ask-kernel-memory-75"])
        machine.alerts[:] = []
        self.go(machine)
        self.assertEqual(machine.alerts, [])

    def test_growth_rate_and_days_are_said(self):
        machine = Machine()
        for n in range(15):
            machine.zone = 1_000_000 + 300_000 * n
            self.go(machine)
        line = [x for x in self.said if x.startswith("Kernel memory")][-1]
        self.assertIn("growing 60000 a minute", line)
        self.assertIn("panics in about", line)

    def test_hold_at_eighty_five_percent_releases_after_a_restart_and_goes_stale(self):
        machine = Machine(zone=17_500_000)
        self.go(machine)
        self.assertIn("17500000 buffers", mh.held(clock=lambda: self.at, directory=self.dir))
        self.assertIsNone(mh.held(clock=lambda: self.at + 3600, directory=self.dir))
        machine.zone = 1500
        self.go(machine)
        self.assertIsNone(mh.held(clock=lambda: self.at, directory=self.dir))
        self.assertEqual(mh.read_state(self.dir)["alerted"], 0)

    def test_the_alert_text_names_the_restart_and_the_hold(self):
        seen = []
        machine = Machine(zone=5_100_000)
        machine.hc = lambda argv, **kw: seen.append(" ".join(argv)) or subprocess.CompletedProcess(argv, 0, '{"terminals":[]}', "")
        self.go(machine)
        text = [x for x in seen if "--name" in x][0]
        self.assertIn("Only a restart of the machine clears it", text)
        self.assertIn("stops launching new workers at 85%", text)
        self.assertIn("a `#!` script started from a `#!`-started process leaks 1 KiB of kernel memory per start on this macOS", text)

    def test_a_broker_launchd_started_by_exec_of_a_shebang_file_is_said_once_with_one_alert(self):
        from kit.runtime import broker_launch
        broker_launch.LAUNCH.update(explicit=False, first="/h/.process/bin/process-broker", label="local.herdr.process-broker.p")
        self.addCleanup(broker_launch.LAUNCH.clear)
        machine = Machine()
        for _ in range(3):
            self.go(machine)
        faults = [x for x in self.said if x.startswith("Machine health: local.herdr.process-broker.p was started by exec'ing")]
        self.assertEqual(len(faults), 1)
        self.assertEqual(machine.alerts, ["ask-broker-launch-shebang"])
        broker_launch.LAUNCH.clear()
        self.go(Machine())
        self.assertEqual(len([x for x in self.said if "exec'ing" in x]), 1)

    def test_scheduled_flush_every_ten_minutes_above_the_floor_logs_only_big_releases(self):
        machine = Machine(files=(40_000, 10_000_000))
        machine.after = 38_000
        self.go(machine)
        self.assertEqual(machine.calls.count("docker"), 1)
        self.assertFalse([x for x in self.said if x.startswith("Open files")])
        self.go(machine, step=300)
        self.assertEqual(machine.calls.count("docker"), 1)
        machine.files[0], machine.after = 60_000, 20_000
        self.go(machine, step=300)
        self.assertEqual(machine.calls.count("docker"), 2)
        self.assertIn("Open files: 60000 → 20000 after flushing the Docker file cache", self.said[-1])

    def test_no_flush_below_the_floor(self):
        machine = Machine(files=(12_000, 491_520))
        self.go(machine)
        self.assertNotIn("docker", machine.calls)

    def test_forty_percent_flushes_at_once_but_not_twice_in_a_minute(self):
        machine = Machine(files=(300_000, 491_520))
        self.go(machine)
        self.assertEqual(machine.calls.count("docker"), 1)
        self.go(machine, step=300)      # five minutes later: urgent again, scheduled clock not yet due
        self.assertEqual(machine.calls.count("docker"), 2)
        mh.sweep(CFG, STATE, {}, clock=lambda: self.at + 5, platform="darwin", run=machine.run, hc=machine.hc,
                 directory=self.dir, out=self.said.append)
        self.assertEqual(machine.calls.count("docker"), 2)

    def test_seventy_percent_after_a_flush_raises_one_alert(self):
        machine = Machine(files=(400_000, 491_520))
        self.go(machine)
        self.go(machine)
        self.assertEqual(machine.alerts.count("ask-open-files"), 1)
        self.assertEqual(mh.read_state(self.dir)["filesAlerted"], True)

    def test_without_a_local_worker_image_the_flush_is_skipped_and_said(self):
        machine = Machine(files=(300_000, 491_520))
        self.go(machine, cfg=dict(installedHerdr="/h"))
        self.assertNotIn("docker", machine.calls)
        self.assertIn("no local worker image", self.said[-1])

    def test_a_failing_command_is_one_quiet_line_and_never_raises(self):
        machine = Machine(fail="zprint")
        self.go(machine)
        self.go(machine)
        self.assertEqual([x for x in self.said if x.startswith("Machine health check failed")], ["Machine health check failed: boom"])
        broken = Machine(fail="sysctl")
        self.go(broken)
        self.go(broken)

    def test_the_flush_command_is_the_documented_shape(self):
        argv = []
        mh.flush("img", lambda cmd, **kw: argv.append(cmd))
        self.assertEqual(argv[0], ["docker", "run", "--rm", "--privileged", "--pull=never", "img", "sh", "-c",
                                   "sync; echo 2 > /proc/sys/vm/drop_caches"])

    def test_a_held_machine_refuses_a_new_dispatch_as_a_named_launch_hold(self):
        from unittest import mock
        from kit.runtime import admission, broker
        task = dict(tasks={"1": {}})
        with mock.patch.object(mh, "held", return_value="the machine's kernel memory is at 1 buffers"):
            with self.assertRaisesRegex(admission.LaunchHeld, "kernel memory"):
                broker.require_project_resources(task, 1, "plan", lambda state, issue: admission.project_admission({}, state, issue), None)


if __name__ == "__main__":
    unittest.main()
