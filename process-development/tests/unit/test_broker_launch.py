"""An installed broker that launchd started by exec'ing a `#!` file is corrected and restarted on an interpreter."""
import os
import plistlib
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

from kit.runtime import broker_launch as bl

LABEL = "local.herdr.process-broker.glory"
PRINT = """gui/501/{label} = {{
\tactive count = 1
\tpath = {plist}
\tstate = running
\tprogram = {first}
\targuments = {{
{arguments}
\t}}
\tpid = 4242
}}
"""


class Launchd:
    """A fake launchctl: `print` answers with the loaded job, everything else is recorded."""
    def __init__(self, first, plist, fail=None):
        self.first, self.plist, self.fail, self.calls = first, plist, fail, []

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        if argv[1] == "print":
            arguments = "\n".join("\t\t" + word for word in (self.first, "serve", "--config", "/c.json"))
            return subprocess.CompletedProcess(argv, 0, PRINT.format(label=LABEL, plist=self.plist, first=self.first,
                                                                     arguments=arguments), "")
        if argv[1] == "bootstrap" and self.fail:
            return subprocess.CompletedProcess(argv, 5, "", "Bootstrap failed: 5")
        return subprocess.CompletedProcess(argv, 0, "", "")


class Left(Exception):
    pass


class BrokerLaunchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.entry = self.home / ".process/bin/process-broker"
        self.entry.parent.mkdir(parents=True)
        self.entry.write_text("#!/usr/bin/env python3\n")
        self.plist = self.home / "Library/LaunchAgents" / (LABEL + ".plist")
        self.plist.parent.mkdir(parents=True)
        with self.plist.open("wb") as out:
            plistlib.dump({"Label": LABEL, "KeepAlive": {"SuccessfulExit": False}, "RunAtLoad": True, "ThrottleInterval": 30,
                           "EnvironmentVariables": {"PATH": "/usr/bin"},
                           "ProgramArguments": [str(self.entry), "serve", "--config", "/c.json"]}, out)
        self.said, self.left = [], []

    def ensure(self, run, **kw):
        def leave(code):
            self.left.append(code)
            raise Left()
        options = dict(env={"XPC_SERVICE_NAME": LABEL}, platform="darwin", uid=501, run=run, home=self.home,
                       clock=lambda: 1000, leave=leave, say=self.said.append)
        options.update(kw)
        try:
            return bl.ensure(**options)
        except Left:
            return bl.LAUNCH

    def test_a_job_started_by_exec_of_a_shebang_file_is_rewritten_and_relaunched_through_its_own_job(self):
        launchd = Launchd(str(self.entry), self.plist)
        self.ensure(launchd)
        self.assertEqual(self.left, [75])
        data = plistlib.loads(self.plist.read_bytes())
        first, second, script = data["ProgramArguments"][:3]
        self.assertTrue(os.path.isabs(first) and "python" in os.path.basename(first), first)
        self.assertEqual((second, script), ("-B", str(self.entry)))
        self.assertEqual(data["ProgramArguments"][3:], ["serve", "--config", "/c.json"])
        self.assertEqual((data["KeepAlive"], data["ThrottleInterval"], data["EnvironmentVariables"]),
                         ({"SuccessfulExit": False}, 30, {"PATH": "/usr/bin"}))
        state = self.home / ".process/state/broker-launch"
        self.assertEqual(plistlib.loads((state / (LABEL + ".original.plist")).read_bytes())["ProgramArguments"][0], str(self.entry))
        job = plistlib.loads((state / (LABEL + ".relaunch.plist")).read_bytes())
        self.assertEqual(job["ProgramArguments"][:2], ["/bin/sh", "-c"])
        self.assertEqual(launchd.calls[-1], ["launchctl", "bootstrap", "gui/501", str(state / (LABEL + ".relaunch.plist"))])
        self.assertEqual([call[1] for call in launchd.calls], ["print", "bootstrap"])
        self.assertTrue(any("started by exec'ing" in line for line in self.said))
        self.assertFalse(self.plist.parent.joinpath(LABEL + ".relaunch.plist").exists())

    def test_a_job_that_already_names_its_interpreter_and_a_machine_that_is_not_launchd_are_left_alone(self):
        before = self.plist.read_bytes()
        launchd = Launchd("/opt/homebrew/bin/python3.14", self.plist)
        self.assertEqual(self.ensure(launchd), {"explicit": True, "first": "/opt/homebrew/bin/python3.14", "label": LABEL})
        self.assertEqual((self.left, [call[1] for call in launchd.calls], self.plist.read_bytes()), ([], ["print"], before))
        quiet = Launchd(str(self.entry), self.plist)
        self.assertEqual(self.ensure(quiet, env={}), {})
        self.assertEqual(self.ensure(quiet, platform="linux"), {})
        self.assertEqual(quiet.calls, [])

    def test_the_correction_is_tried_three_times_an_hour_then_says_so_and_machine_health_has_its_fault(self):
        launchd = Launchd(str(self.entry), self.plist, fail=True)
        for _ in range(3):
            self.ensure(launchd)
        self.assertEqual(self.left, [])
        self.assertTrue(any("could not be corrected" in line for line in self.said))
        self.said.clear()
        found = self.ensure(launchd)
        self.assertEqual((found["explicit"], self.left), (False, []))
        self.assertTrue(any("tried 3 times" in line for line in self.said))
        self.assertIn("leaks 1 KiB of kernel memory", bl.fault())
        self.assertIsNone(self.ensure(Launchd("/usr/bin/python3", self.plist)) and bl.fault())

    def test_the_relaunch_job_boots_the_job_out_and_in_and_puts_the_original_back_when_the_new_one_will_not_load(self):
        bin = self.home / "bin"
        bin.mkdir()
        log = self.home / "calls"
        control = self.home / "bootstrap-fails"
        fake = bin / "launchctl"
        fake.write_text('#!/bin/sh\necho "$@" >> "%s"\n[ "$1" = print ] && exit 1\n'
                        '[ "$1" = bootstrap ] && [ -e "%s" ] && [ ! -e "%s.once" ] && { : > "%s.once"; exit 5; }\nexit 0\n'
                        % (log, control, control, control))
        fake.chmod(0o755)
        original, plist, mine = self.home / "orig.plist", self.home / "new.plist", self.home / "mine.plist"
        original.write_text("original")
        plist.write_text("corrected")
        mine.write_text("job")
        env = dict(os.environ, PATH=f"{bin}:{os.environ['PATH']}")
        arguments = ["/bin/sh", "-c", bl.SCRIPT, "relaunch", "gui/501", LABEL, str(plist), str(original), LABEL + ".relaunch", str(mine)]
        subprocess.run(arguments, env=env, check=True, timeout=60)
        self.assertEqual(log.read_text().splitlines(), [
            f"print gui/501/{LABEL}", f"bootout gui/501/{LABEL}", f"print gui/501/{LABEL}", f"bootstrap gui/501 {plist}",
            f"bootout gui/501/{LABEL}.relaunch"])
        self.assertEqual((plist.read_text(), mine.exists()), ("corrected", False))
        log.unlink()
        control.write_text("")
        mine.write_text("job")
        subprocess.run(arguments, env=env, check=True, timeout=60)
        self.assertEqual(plist.read_text(), "original")
        self.assertEqual([line.split()[0] for line in log.read_text().splitlines()].count("bootstrap"), 2)


if __name__ == "__main__":
    unittest.main()
