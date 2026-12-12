from pathlib import Path
import hashlib
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock
from unittest.mock import patch
from kit.runtime.dispatch import Refused
from kit.runtime.native_governor import decide_native
from kit.runtime.workflow import begin_task
from test_effects import MemoryStore

SOURCE=Path(__file__).resolve().parents[2]
SUITE=SOURCE/"integration/multipli/.process/scripts/tests/run_governor.py"


class PublicGovernorTests(runpy.run_path(str(SUITE))["NativeGovernorCliTests"]):
    def setUp(self):
        environment=patch.dict(os.environ,PROCESS_TEST_KIT=str(SOURCE/"kit"))
        environment.start()
        self.addCleanup(environment.stop)
        super().setUp()


class NativeCheckTests(unittest.TestCase):
    def test_project_gate_runs_in_a_clean_account_without_a_runtime_installation(self):
        with tempfile.TemporaryDirectory() as home:
            env = dict(os.environ, HOME=home)
            env.pop("PROCESS_TEST_KIT", None)
            result = subprocess.run([sys.executable, "-IB", SUITE, "-v"], env=env,
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("test_forwards_governor_arguments_and_exit_status", result.stderr)
            self.assertIn("Ran 1 test", result.stderr)

    def test_only_a_registered_measurement_can_release_a_conditional_branch(self):
        from kit.runtime.governor_check import TARGET
        with tempfile.TemporaryDirectory() as tmp:
            store=MemoryStore()
            store.state["owner"]=dict(machine="m",terminal="t1")
            begin_task(store.state,7,["Keep the first signal."])
            cfg=dict(project="r",machine="m",witness=tmp+"/head",governorSigningKey="fixture")
            trust=Mock()
            trust.sign.return_value="signed"
            packet=dict(source="plan",authority="delivery",impact="low",question="Which exit is observed?",
                        criteria=["Keep the first signal."],evidence=[dict(id="signal",content="Unmeasured.",summary="exit")],rulings=[],
                        options={"probe":dict(kind="check",type="measure",check="nested-signal-exit",actor="QA",target="signal"),
                                 "keep":dict(kind="delivery",type="retain",actor="Developer",target="signal"),
                                 "fix":dict(kind="delivery",type="implement",actor="Developer",target="signal")})
            proposal=dict(issue=7,case="nested",command="decide",revision=None,packet=packet,reopen=None,cache=None)
            model=Mock(return_value=dict(route="check",criterion=1,evidence=[1],reason="Observe both exits.",next="probe",
                                         **{"pass":"keep","fail":"fix","excluded_checks":[]}))
            def call(**changes):
                return decide_native(cfg,store,trust,dict(proposal,**changes),lambda:True,evaluate=model)
            self.assertEqual(call()["decision"]["route"],"check")
            with self.assertRaisesRegex(Refused,"no verified"):
                call(command="outcome",revision=1,packet=None)
            with self.assertRaisesRegex(Refused,"current signed"):
                call(command="measure",revision=2,packet=None)
            digest=hashlib.sha256(TARGET.read_bytes()).hexdigest()
            observed=dict(subject=digest,runs=[dict(completed=True,status=s) for s in (0,1)])
            with patch("kit.runtime.native_governor.measure",return_value=observed) as measure:
                settled=call(command="measure",revision=1,packet=None)
                self.assertEqual(settled["decision"]["action"]["type"],"implement")
                self.assertEqual(call(command="outcome",revision=1,packet=None)["decision"],settled["decision"])
                self.assertEqual(call(command="measure",revision=1,packet=None)["decision"],settled["decision"])
                measure.assert_called_once_with(digest)
            model.assert_called_once()
