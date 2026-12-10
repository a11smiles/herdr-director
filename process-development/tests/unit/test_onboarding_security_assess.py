"""assess(): the isolated hosted reviewer gets read-only inputs and its bounded report is read back."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import onboarding_security as ob
from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes

HEAD = "a" * 40


class FakeProcess:
    behavior = None

    def __init__(self, cmd, **kw):
        self.cmd, self.pid, self.waits = cmd, os.getpid(), 0
        FakeProcess.last = self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def wait(self, timeout=None):
        self.waits += 1
        return FakeProcess.behavior(self)

    def poll(self):
        return 0


class AssessTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.storage = Path(temp.name)
        patch_sha = save_bytes(self.storage, b"diff --git a b\n")
        self.packet = dict(issue=7, pr=9, head=HEAD, patch=dict(sha256=patch_sha))
        self.cfg = dict(project="o/r", workerImage="img", targets=dict(security=dict(hostedWorker=True, harness="claude")))
        self.seen = {}

    def run_assess(self, write, rc=0, cfg=None):
        def checkout(area, source, project, evidence, head, writable):
            work = Path(area) / "work"
            work.mkdir()
            (work / "run.sh").write_text("#!/bin/sh\n")
            (work / "run.sh").chmod(0o755)
            (work / "notes.txt").write_text("x")
            self.seen["work"] = work
            return work

        def export(src, dest):
            Path(dest).mkdir()
            return Path(dest)

        def governed(spec, argv, image, grant):
            self.seen["grant"] = sorted(p.name for p in Path(grant).iterdir())
            self.seen["argv"] = argv
            return argv

        def behavior(process):
            out = [a for a in process.cmd if "target=/run/process-out" in a][0]
            path = Path(out.split("source=")[1].split(",")[0]) / "assessment.json"
            write(path)
            return rc
        FakeProcess.behavior = staticmethod(behavior)
        with patch.object(ob, "checkout", checkout), patch.object(ob, "export_worker_payload", export), \
                patch.object(ob, "worker_argv", lambda image, args: ["run", image, *args]), \
                patch.object(ob, "mount_checkout", lambda argv, image, work, writable: argv), \
                patch.object(ob, "governed_command", governed), patch.object(ob.subprocess, "Popen", FakeProcess):
            return ob.assess(cfg or self.cfg, "/src", self.packet, self.storage, "ev1")

    def test_the_reviewer_receives_read_only_inputs_and_its_report_is_returned(self):
        report = dict(issue=7, verdict="pass", findings=[])
        result = self.run_assess(lambda path: path.write_text(json.dumps(report)))
        self.assertEqual(result, report)
        self.assertEqual(self.seen["grant"], ["change.patch", "identity.json", "packet.json"])
        mounts = [a for a in self.seen["argv"] if a.startswith("type=bind")]
        access = {m.split("target=/run/")[1].replace(",readonly", ""): m.endswith(",readonly") for m in mounts}
        self.assertEqual(access, {"process-kit": True, "process-grant": True, "process-out": False})
        self.assertTrue(all(self.seen["argv"].index(m) < self.seen["argv"].index("img") for m in mounts))

    def test_a_failed_or_unsafe_reviewer_run_is_refused(self):
        cases = {
            "worker failed": (lambda path: path.write_text("{}"), 1, "worker failed"),
            "oversized": (lambda path: path.write_bytes(b" " * 131073), 0, "exceeds the evidence limit"),
            "not regular": (lambda path: (path.unlink(), os.mkfifo(path)), 0, "regular file"),
        }
        for name, (write, rc, text) in cases.items():
            with self.subTest(name):
                with self.assertRaisesRegex(Refused, text):
                    self.run_assess(write, rc)
        for spec in (dict(hostedWorker=False), dict(hostedWorker=True, localInference=True)):
            with self.subTest(spec), self.assertRaisesRegex(Refused, "isolated hosted security harness"):
                self.run_assess(lambda path: None, cfg=dict(self.cfg, targets=dict(security=spec)))
