"""Exercise the qualification subprocess and its interruption checkpoints."""
import json
import fcntl
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import qualify


class ResumeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name)
        for name in ("qualify.py", "distribution_evidence.py", "release_snapshot.py"):
            shutil.copy2(ROOT/name, self.source/name)
        for group in ("integration", "project_adoption"):
            folder = self.source/"tests"/group
            folder.mkdir(parents=True)
            (folder/"test_probe.py").write_text(
                "import unittest\nfrom pathlib import Path\n"
                "class Probe(unittest.TestCase):\n"
                " def test_a(self):\n"
                "  with Path('calls').open('a') as f: f.write('a')\n"
                " def test_b(self):\n"
                "  self.assertFalse(Path('fail').exists())\n")
        self.lock = (self.source/"lock").open("a")
        self.addCleanup(self.lock.close)

    def run_suite(self, group="integration", key="first"):
        return qualify.observed_suite(self.source,self.source,group,None,key,self.lock.fileno())

    def test_restart_reuses_only_complete_matching_results_with_intact_log(self):
        expected = self.run_suite()
        self.assertEqual(self.run_suite(), expected)
        self.assertEqual((self.source/"calls").read_text(), "a")
        self.run_suite(key="changed")
        (self.source/"qualification-integration.log").write_text("truncated")
        self.run_suite(key="changed")
        self.assertEqual((self.source/"calls").read_text(), "aaa")
        receipt = self.source/"qualification-integration.checkpoint.json"
        row = json.loads(receipt.read_text())
        row["cases"].pop()
        receipt.write_text(json.dumps(row))
        self.run_suite(key="changed")
        self.assertEqual((self.source/"calls").read_text(), "aaaa")

    def test_failed_suite_and_live_project_adoption_are_executed_again(self):
        (self.source/"fail").touch()
        with self.assertRaisesRegex(ValueError,"failed qualification suite"):
            self.run_suite()
        self.assertFalse((self.source/"qualification-integration.checkpoint.json").exists())
        (self.source/"fail").unlink()
        self.run_suite()
        self.run_suite("project_adoption")
        self.run_suite("project_adoption")
        self.assertEqual((self.source/"calls").read_text(),"aaaa")

    def test_focused_cli_rejects_unknown_cases_and_never_creates_a_checkpoint(self):
        cli = [sys.executable,"-B",self.source/"qualify.py","--suite","integration","--case"]
        run = subprocess.run([*cli,"test_probe.Probe.test_b"],cwd=self.source,capture_output=True,text=True)
        self.assertEqual(run.returncode,0,run.stderr)
        self.assertEqual(json.loads(run.stdout),["test_probe.Probe.test_b"])
        self.assertFalse((self.source/"calls").exists())
        self.assertFalse(list(self.source.glob("*.checkpoint.json")))
        invalid = subprocess.run([*cli,"missing"],cwd=self.source,capture_output=True,text=True)
        self.assertNotEqual(invalid.returncode,0)

    def test_model_contents_and_source_revision_invalidate_the_resume_key(self):
        model = self.source/"model"
        model.write_bytes(b"first")
        report = self.source/"units"
        report.write_text("units")
        with patch.dict(os.environ,{"PATH":"","HOME":str(self.source),"PROCESS_VETTING_MODEL":str(model)},clear=True):
            first = qualify.resume_key(self.source,report,"revision",None)
            self.assertEqual(first,qualify.resume_key(self.source,report,"revision",None))
            self.assertNotEqual(first,qualify.resume_key(self.source,report,"next",None))
            model.write_bytes(b"other")
            self.assertNotEqual(first,qualify.resume_key(self.source,report,"revision",None))

    def test_driver_resumes_after_failure_then_starts_fresh_after_completion(self):
        # Supply a tiny frozen distribution. Both attempts use the actual driver and suite subprocesses.
        source = self.source/"development"
        source.mkdir()
        shutil.copy2(ROOT/"qualify.py",source/"qualify.py")
        (source/"distribution_evidence.py").write_text(
            "def distribution_snapshot(source): return {}\n"
            "def verification_digest(source): return 'revision'\n"
            "def confirm_distribution(before,after,cases): return {}\n")
        (source/"release_snapshot.py").write_text(
            "def entries(path): return {}\ndef manifest(files): return b'payload'\n"
            "def project_target_blobs(source,repo): return {}\ndef vetting_dir(source): return source.parent/'vetting'\n")
        (source/"report-release.py").write_text("def coverage(*args): return {}\n")
        reports = self.source/"vetting/reports"
        reports.mkdir(parents=True)
        (reports/"executable-unit-evidence.json").write_text(json.dumps(dict(
            development={},verificationSha256="revision",observedCases=[],
            payloadSha256=hashlib.sha256(b"payload").hexdigest())))
        for name in qualify.GROUPS:
            folder = source/"tests"/name
            folder.mkdir(parents=True)
            (folder/"test_example.py").write_text(
                "import unittest\nfrom pathlib import Path\nclass Example(unittest.TestCase):\n"
                f" def test_{name}(self):\n"
                f"  with Path('calls').open('a') as f: f.write('{name}\\n')\n"
                f"  self.assertFalse(Path('fail-{name}').exists())\n")
        cli = [sys.executable,"-B",source/"qualify.py"]
        env = dict(PATH="", HOME=str(self.source), PROCESS_VETTING_MULTIPLI_CLONE="")
        def invoke(*args):
            return subprocess.run([*cli,*args],env=env,cwd=source,capture_output=True,text=True)
        lock = reports/"qualification.lock"
        with lock.open("a") as stream:
            fcntl.flock(stream,fcntl.LOCK_EX)
            self.assertIn("already running",invoke().stderr)
        stop = source/"fail-project_adoption"
        stop.touch()
        self.assertNotEqual(invoke().returncode,0)
        self.assertEqual(invoke("--fresh").returncode,1)
        stop.unlink()
        resumed = invoke()
        self.assertEqual(resumed.returncode,0,resumed.stderr)
        self.assertEqual(resumed.stderr.count("Resuming completed suite"),3)
        self.assertFalse(list(reports.glob("*.checkpoint.json")))
        self.assertEqual(invoke().returncode,0)
        calls = (source/"calls").read_text().splitlines()
        self.assertEqual(calls.count("integration"),3)
        self.assertEqual(calls.count("project_adoption"),4)
