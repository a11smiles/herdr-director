"""Measure the registered nested-signal check against the installed, identified heavy-lock source."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


SCRIPTS=Path(__file__).resolve().parents[1]/"scripts"
TARGET=SCRIPTS/"heavy-lock.py"
TESTS=("StoppedCommandTests.test_a_second_signal_sent_at_once_keeps_the_first_exit_code_and_prints_nothing",
       "StopTests.test_a_second_handler_during_installation_preserves_the_first_exit_code",
       "StopTests.test_a_stop_that_reenters_cleanup_installation_keeps_the_first_exit_code",
       "StopTests.test_a_stop_nested_in_cleanup_installation_returns_at_once_and_cleanup_runs_once",
       "StopTests.test_a_stop_right_after_the_first_is_recorded_returns_at_once_and_later_stops_change_nothing",
       "StopTests.test_a_handler_run_inside_another_stops_handler_returns_and_the_handler_entered_first_records",
       "StopTests.test_a_handler_called_with_no_frame_inside_another_stops_handler_returns_and_the_handler_entered_first_records",
       "StopTests.test_a_handler_given_an_outer_frame_inside_another_stops_handler_returns_and_the_handler_entered_first_records",
       "StopTests.test_a_handler_run_inside_a_helper_of_another_stops_handler_returns_and_the_handler_entered_first_records")


def mac_interpreters():
    if sys.platform!="darwin":
        return []
    brew=shutil.which("brew")
    system=shutil.which("python3",path=os.defpath)
    if not brew or not system:
        return []
    prefix=subprocess.run([brew,"--prefix"],text=True,capture_output=True,check=True,timeout=15).stdout.strip()
    brewed=Path(prefix)/"bin/python3"
    if not brewed.is_absolute() or not brewed.is_file() or brewed.samefile(system):
        return []
    return [str(brewed),system]


def interpret(runs):
    if len(runs)!=2 or not all(run["completed"] and run["status"] in (0,1) for run in runs):
        return "indeterminate"
    return "fail" if any(run["status"] for run in runs) else "pass"


def measure(expected,*,interpreters=None):
    source=TARGET.read_bytes()
    runner=SCRIPTS/"tests/run_heavy_lock.py"
    report=dict(check="nested-signal-exit",subject=hashlib.sha256(source).hexdigest(),
                probe=hashlib.sha256(runner.read_bytes()).hexdigest(),runs=[],result="indeterminate")
    if report["subject"]!=expected:
        return report
    try:
        runtimes=mac_interpreters() if interpreters is None else interpreters
        if len(runtimes)!=2:
            return report
        with tempfile.TemporaryDirectory() as scratch:
            root=Path(scratch)
            suite=root/"scripts/tests"/runner.name
            suite.parent.mkdir(parents=True)
            shutil.copyfile(runner,suite)
            (suite.parents[1]/TARGET.name).write_bytes(source)
            shutil.copy2(SCRIPTS/"heavy-lock",suite.parents[1]/"heavy-lock")
            (root/"project.json").write_text(json.dumps({"heavyRuns":{"wrapper":"scripts/heavy-lock"}}))
            env=dict(HOME=scratch,TMPDIR=scratch,PATH=os.defpath,LC_ALL="C")
            for runtime in runtimes:
                outcome=subprocess.run([runtime,"-IB",str(suite),"-v",*TESTS],cwd=root,env=env,
                                       capture_output=True,text=True,timeout=180)
                log=outcome.stderr
                completed=(all(case.split(".")[1]+" (" in log for case in TESTS)
                           and re.search(rf"^Ran {len(TESTS)} tests in ",log,re.MULTILINE) is not None
                           and ((outcome.returncode==0 and log.rstrip().endswith("\nOK"))
                                or (outcome.returncode==1 and re.search(r"\nFAILED \(failures=[1-9]\d*\)\s*\Z",log) is not None)))
                report["runs"].append(dict(runtime=str(runtime),status=outcome.returncode,completed=completed,
                                           output=hashlib.sha256(log.encode()).hexdigest()))
    except (OSError,subprocess.SubprocessError):
        return report
    report["result"]=interpret(report["runs"])
    return report
