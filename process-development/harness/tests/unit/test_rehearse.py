import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import runpy


class RehearsalTests(unittest.TestCase):
    def test_retained_suite_requires_exact_count_success_and_clean_exit(self):
        validate = runpy.run_path(str(Path(__file__).resolve().parents[2]/"rehearse.py"))["retained_suite_passed"]
        receipt = "Ran 19 tests in 0.2s\n\nOK\n"
        self.assertTrue(validate(19, 0, receipt))
        for expected, code, output in ((18,0,receipt),(19,-15,receipt),(19,0,receipt.replace("OK","OK (skipped=1)")),
                                       (19,0,"OK\n"),(19,0,receipt+receipt)):
            with self.subTest(expected=expected, code=code, output=output):
                self.assertFalse(validate(expected,code,output))
    def test_retained_case_requires_its_explicit_passing_result(self):
        parse=runpy.run_path(str(Path(__file__).resolve().parents[2]/"rehearse.py"))["retained_results"]
        log="test_a (__main__.Example.test_a) ... ok\ntest_b (__main__.Example) ... ok\ntest_c (__main__.Example.test_c) ... FAIL"
        self.assertEqual(parse("suite",log),{"retained.suite.Example.test_a","retained.suite.Example.test_b"})
    def test_cli_refuses_to_write_evidence_outside_vetting_root(self):
        d=Path(__file__).resolve().parents[2];script=d/"rehearse.py"
        vetting=tempfile.TemporaryDirectory()
        self.addCleanup(vetting.cleanup)
        def run(p):
            return subprocess.run([sys.executable,"-B",script,"--check-output",p],capture_output=True,text=True,
                                  env=dict(os.environ,PROCESS_VETTING_DIR=vetting.name))
        self.assertNotEqual(run(d).returncode,0)
        scoped=Path(vetting.name).resolve()/"reports/sample.json"
        self.assertEqual(run(scoped).stdout.strip(),str(scoped))
