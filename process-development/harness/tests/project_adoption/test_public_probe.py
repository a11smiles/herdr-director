"""Exercise the same real gate, Git fetch and pre-teardown lock assertion across the fix."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import shlex
import shutil
import subprocess
import tempfile
import unittest

from kit.runtime.probe_evidence import assess
from test_matrix_tools import BASELINE,DEVELOPMENT,vetting_dir


class PublicProbeTests(unittest.TestCase):
    def test_unrelated_ready_pid_and_relocated_hook_are_refused_before_signalling(self):
        reporter=DEVELOPMENT/"tests/carried/scripts/tests/run_qa_gate_check.py"
        with tempfile.TemporaryDirectory() as tmp:
            scripts=Path(tmp)/".process/scripts"
            (scripts/"tests").mkdir(parents=True)
            for name in ("qa-gate-check","qa-gate-check.py"):
                shutil.copy2(DEVELOPMENT/"kit/scripts"/name,scripts/name)
            shutil.copy2(reporter,scripts/"tests"/reporter.name)
            suite=runpy.run_path(str(scripts/"tests"/reporter.name))
            case=suite["RefLockTests"]()
            self.addCleanup(case.doCleanups)
            case.build("/usr/bin/python3")
            with self.assertRaisesRegex(AssertionError,"signal not permitted"):
                case.stop_gate("SIGKILL",locked=True)
            Path(case.ready).write_text(f"{os.getpid()} {os.getppid()}\n")
            with self.assertRaisesRegex(AssertionError,"gate wasn't held"):
                case.stop_gate("SIGTERM")
            self.assertFalse(hasattr(case,"before_teardown"))
            Path(case.ready).unlink()
            case.git("-C",case.clone,"config","core.hooksPath",case.path("inactive-hooks"))
            hook=case.path("clone",".git/hooks/reference-transaction")
            case.write(hook,suite["REF_UPDATE_HOOK"]+suite["hold"](case.ready),0o755)
            with self.assertRaisesRegex(AssertionError,"gate wasn't held"):
                case.stop_gate("SIGTERM",locked=True)
            self.assertFalse(hasattr(case,"before_teardown"))

    def test_fetch_lock_matrix_uses_the_same_public_gate_before_and_after_the_fix(self):
        clone=os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        old="7e1549ada44581c6f1b28250200cb349673c9843"
        def blob(rev,path):
            return subprocess.check_output(["git","-C",clone,"show",rev+":"+path])
        reporter=DEVELOPMENT/"tests/carried/scripts/tests/run_qa_gate_check.py"
        criteria=["No fetch-owned ref lock survives gate exit."]
        interpreters=["/usr/bin/python3","/opt/homebrew/bin/python3"]
        contract=dict(id="ref-lock",criterion=criteria[0],entry="qa-gate-check",target="origin/main.lock",
                      postcondition="absent after gate exit",prerequisites=["private clone","gate-owned git fetch"],
                      actions=["SIGTERM"],teardownActions=["SIGKILL"],windows=["ref-update","delayed-download"],
                      environments=interpreters,redRequired=True)
        observations=[]
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            scripts=root/".process/scripts"
            (scripts/"tests").mkdir(parents=True)
            runner=scripts/"tests"/reporter.name
            shutil.copy2(reporter,runner)
            relay=scripts/"tests/relay.py"
            relay.write_bytes(blob(BASELINE,".process/evidence/issue-2809/relay.py"))
            fixture=hashlib.sha256(runner.read_bytes()+relay.read_bytes()).hexdigest()
            candidate=hashlib.sha256((DEVELOPMENT/"kit/scripts/qa-gate-check.py").read_bytes()).hexdigest()
            suite=runpy.run_path(str(runner))
            for phase,head in (("red",old),("green",candidate)):
                for name in ("qa-gate-check","qa-gate-check.py"):
                    if phase=="red":
                        (scripts/name).write_bytes(blob(old,".process/scripts/"+name))
                    else:
                        shutil.copy2(DEVELOPMENT/"kit/scripts"/name,scripts/name)
                for runtime in interpreters:
                    for window in contract["windows"]:
                        case=suite["RefLockTests"]()
                        try:
                            case.build(runtime)
                            if window=="ref-update":
                                hook=case.git("-C",case.clone,"rev-parse","--git-path","hooks/reference-transaction")
                                case.write(str(Path(case.clone)/hook),suite["REF_UPDATE_HOOK"]+suite["hold"](case.ready),0o755)
                            else:
                                case.git("-C",case.clone,"config","protocol.version","2")
                                case.git("-C",case.clone,"config","remote.origin.uploadpack",
                                         shlex.join(["/usr/bin/python3","-IB",str(relay),case.ready]))
                            code,stderr=case.stop_gate("SIGTERM",locked=window=="ref-update",download=window=="delayed-download")
                            self.assertEqual(code,143,stderr)
                            path=case.target
                            holds=case.before_teardown is None
                            observations.append(dict(entry=contract["entry"],target=contract["target"],phase=phase,
                                postcondition=contract["postcondition"],prerequisites=contract["prerequisites"],
                                actions=["SIGTERM"],teardownActions=["SIGKILL"],environment=runtime,window=window,
                                fixture=fixture,head=head,windowObserved=True,ownedTarget=path,observedTarget=path,
                                beforeTeardown=True,holds=holds,observation=f"origin/main.lock present after gate exit: {not holds}"))
                        finally:
                            case.doCleanups()
            self.assertEqual({(r["environment"],r["window"]) for r in observations if r["phase"]=="red" and not r["holds"]},
                             {(runtime,"ref-update") for runtime in interpreters})
            self.assertEqual(assess(contract,observations,candidate),"clean")
            reports=vetting_dir(DEVELOPMENT)/"reports/project-adoption"
            reports.mkdir(parents=True,exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=reports,prefix="public-fetch-lock-",suffix=".json",mode="w",delete=False) as stream:
                json.dump(dict(contract=contract,observations=observations),stream)
