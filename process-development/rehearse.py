"""Run release units in a private fixture root and bind observed results to entry-point digests."""
import argparse
import hashlib
import json
import os
import re
import runpy
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parent))
from release_snapshot import vetting_dir
from distribution_evidence import RETAINED,distribution_snapshot,verification_digest


def verify_discovery(source):
    qualification=runpy.run_path(str(source/"qualify.py"))
    discovered=set()
    for name in ("unit",*qualification["GROUPS"],"hosted"):
        output=subprocess.check_output([sys.executable,"-B",source/"qualify.py","--list-suite",name],cwd=source,
                                       text=True,timeout=90)
        discovered.update(json.loads(output))
    from distribution_evidence import distribution_cases
    required=set(distribution_cases().values())
    for file in ("register/criterion-cases.json","kit/policy/executables.json"):
        for cases in json.loads((source/file).read_bytes()).values():
            required.update(cases)
    missing=sorted(case for case in required if case.startswith("test_") and case not in discovered)
    if missing:
        raise ValueError("missing registered test cases before execution: "+", ".join(missing))


def retained_suite_passed(expected, code, log):
    totals = re.findall(r"^Ran (\d+) tests? in [\d.]+s$", log, re.MULTILINE)
    return code == 0 and totals == [str(expected)] and log.rstrip().endswith("\nOK")


def retained_results(name,log):
    cases=set()
    for line in log.splitlines():
        match=re.fullmatch(r"(test_\w+) \(__main__\.(\w+)(?:\.(test_\w+))?\) \.\.\. ok",line)
        if match and match[3] in (None,match[1]):
            cases.add(f"retained.{name}.{match[2]}.{match[1]}")
    return cases


def validated_output(base, candidate):
    base=base.resolve(strict=True)
    candidate=candidate.resolve()
    if not candidate.is_relative_to(base) or candidate==base:
        raise ValueError("results must be inside the designated vetting root")
    return candidate


def execute(source,root):
    os.environ["PYTHONDONTWRITEBYTECODE"]="1"
    out=validated_output(root,root/"reports/executable-unit-evidence.json")
    out.parent.mkdir(parents=True,exist_ok=True)
    scratch=validated_output(root,root/"scratch")
    scratch.mkdir(parents=True,exist_ok=True)
    os.environ["TMPDIR"]=str(scratch)
    tempfile.tempdir=str(scratch)
    sys.path.insert(0,str(source))
    verify_discovery(source)
    from release_snapshot import entries, manifest
    snapshot = entries(source / "kit")
    development = distribution_snapshot(source)
    verification = verification_digest(source)
    integration_snapshot = entries(source / "integration")
    packaged_bootstrap = source / "packaging/process-bootstrap"
    bootstrap_digest = hashlib.sha256(packaged_bootstrap.read_bytes()).hexdigest()
    suite=unittest.defaultTestLoader.discover(str(source/"tests/unit"))
    passed=set()
    class Recording(unittest.TextTestResult):
        def addSuccess(self,test):
            super().addSuccess(test)
            passed.add(test.id())
    def digest(file):
        return hashlib.sha256(file.read_bytes()).hexdigest()
    bindings=json.loads((source/"kit/policy/executables.json").read_text())
    hashes={p:digest(source/"kit"/p) for p in bindings}
    result=unittest.TextTestRunner(resultclass=Recording,verbosity=1).run(suite)
    if not result.wasSuccessful() or result.skipped:raise RuntimeError("unit gate failed")
    for name,count in (("update",2),("dialog",1)):
        mod_test = subprocess.run(["node","--test","--test-reporter=tap",source/"tests/unit"/f"test_mod_{name}.mjs"],
                                  capture_output=True,text=True,timeout=90)
        (root/"reports"/f"herdr-{name}-tests.tap").write_text(mod_test.stdout)
        if (mod_test.returncode or f"# pass {count}" not in mod_test.stdout.splitlines()
                or "# skipped 0" not in mod_test.stdout.splitlines()):
            raise RuntimeError(f"Herdr Agent Instructions {name} tests did not pass")
        passed.add("node.mod-"+name)
    common = source/"tests/carried/scripts/tests"
    runners = {name:common/("run_"+name.replace("-","_")+".py") for name in RETAINED}
    runners["set-verdict"] = source/"tests/carried/adapters/codex/scripts/tests/run_set_verdict.py"
    runners["loop-usage"] = source/"tests/carried/adapters/codex/scripts/tests/run_loop_usage.py"
    for name,runner in runners.items():
        entry = runner.relative_to(source/"tests/carried").as_posix()
        contract = source/"tests/contracts"/("T__carried__"+entry.replace("/","__")+".json")
        suite = json.loads(contract.read_bytes())
        if suite["entry"] != entry:
            raise RuntimeError(f"retained suite contract names a different entry: {name}")
        flags=["-v"] if name=="train-promote" else []
        outcome=subprocess.run([sys.executable,"-IB",str(runner),*flags],capture_output=True,text=True,timeout=300)
        report=root/"reports"/f"retained-{name}-tests.txt"
        report.write_text(outcome.stdout+outcome.stderr)
        if not retained_suite_passed(suite["tests"], outcome.returncode, outcome.stderr):
            raise RuntimeError(f"retained suite failed: {name}")
        passed.add("retained."+name)
        passed.update(retained_results(name,outcome.stderr))
    if entries(source / "kit") != snapshot:
        raise RuntimeError("release changed while unit suites ran")
    if entries(source/"integration") != integration_snapshot or digest(packaged_bootstrap) != bootstrap_digest:
        raise RuntimeError("integration changed during verification")
    if development!=distribution_snapshot(source) or verification_digest(source)!=verification:
        raise RuntimeError("verification programs changed during unit tests")
    evidence={"payloadSha256":hashlib.sha256(manifest(snapshot)).hexdigest(),
              "development":development,"verificationSha256":verification,"observedCases":sorted(passed),
              "integrationSha256":hashlib.sha256(manifest(integration_snapshot)).hexdigest(),
              "bootstrapSha256":bootstrap_digest}
    for entry,required in bindings.items():
        if not set(required)<=passed or digest(source/"kit"/entry)!=hashes[entry]:
            raise RuntimeError("missing or unstable unit evidence: "+entry)
        evidence[entry]={"sha256":hashes[entry],"passed":required}
    with tempfile.NamedTemporaryFile(mode="w",dir=out.parent,delete=False) as stream:
        json.dump(evidence,stream,indent=2);stream.write("\n");path=stream.name
    os.replace(path,out)
    return out


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-output",type=Path)
    args=parser.parse_args()
    source=Path(__file__).resolve().parent
    base=vetting_dir(source)
    try:
        print(validated_output(base,args.check_output) if args.check_output else execute(source,base))
    except (ValueError,OSError,RuntimeError) as error:parser.exit(1,str(error)+"\n")
