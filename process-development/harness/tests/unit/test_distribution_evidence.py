import json
import runpy
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from distribution_evidence import confirm_distribution,distribution_snapshot,verification_digest


ROOT = Path(__file__).resolve().parents[2]


class DistributionEvidenceTests(unittest.TestCase):
    def test_discovery_refuses_a_removed_registered_test_before_execution(self):
        verify = runpy.run_path(str(ROOT / "rehearse.py"))["verify_discovery"]
        missing = "test_bootstrap.BootstrapTests.removed"
        with patch("distribution_evidence.distribution_cases", return_value={"bootstrap": missing}):
            with self.assertRaisesRegex(ValueError, "missing registered test cases before execution") as error:
                verify(ROOT)
        self.assertIn(missing, str(error.exception))

    def test_hosted_suite_requires_an_explicit_disposable_repository_and_private_scratch(self):
        cli=[sys.executable,"-IB",ROOT/"qualify.py","--suite","hosted"]
        for args,message in (([],"explicit disposable"),(["--hosted-repo","example/project"],"explicit disposable")):
            run=subprocess.run([*cli,*args],capture_output=True,text=True)
            self.assertNotEqual(run.returncode,0)
            self.assertIn(message,run.stderr)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for name in ("qualify.py","distribution_evidence.py","release_snapshot.py"):
                shutil.copyfile(ROOT/name,root/name)
            run=subprocess.run([sys.executable,"-IB",root/"qualify.py","--suite","hosted","--hosted-repo",
                                "example/herdr-process-vetting-test"],capture_output=True,text=True)
            self.assertNotEqual(run.returncode,0)
            self.assertIn("frozen scratch build",run.stderr)
    def test_cli_refuses_an_unverified_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)/"dev"
            root.mkdir()
            for name in ("qualify.py","distribution_evidence.py","release_snapshot.py"):
                shutil.copyfile(ROOT/name,root/name)
            run = subprocess.run([sys.executable,"-IB",root/"qualify.py"],capture_output=True,text=True)
            self.assertNotEqual(run.returncode,0)
            self.assertIn("run the frozen unit rehearsal first",run.stderr)

    def test_unknown_executable_and_missing_case_block_distribution_proof(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copyfile(ROOT/"audit-executables.py",root/"audit-executables.py")
            hidden = root/"unknown"
            hidden.write_text("#!/bin/sh\nexit 0")
            with self.assertRaisesRegex(ValueError,"untested distribution executable: unknown"):
                distribution_snapshot(root)
            evidence = {"worker":{"case":"unit.works","sha256":"a"*64}}
            self.assertEqual(confirm_distribution(evidence,evidence,["unit.works"]),evidence)
            with self.assertRaisesRegex(ValueError,"missing executable unit"):
                confirm_distribution(evidence,evidence,[])
            with self.assertRaisesRegex(ValueError,"changed"):
                confirm_distribution(evidence,{},["unit.works"])
            fixtures = root/"tests"
            fixtures.mkdir()
            fixture = fixtures/"sample.json"
            fixture.write_text(json.dumps({"result":"first"}))
            original = verification_digest(root)
            fixture.write_text(json.dumps({"result":"second"}))
            self.assertNotEqual(verification_digest(root),original)
