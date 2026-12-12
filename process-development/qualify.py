"""Collect exact-source executable evidence from the frozen unit and adoption runs."""
import argparse
import fcntl
import hashlib
import json
import os
import re
import runpy
import platform
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parent))
from distribution_evidence import confirm_distribution,distribution_snapshot,verification_digest
from release_snapshot import entries,manifest,project_target_blobs,vetting_dir


GROUPS = ("herdr","integration","provider","project_adoption")


def file_digest(path):
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
        return digest.hexdigest()


def resume_key(source, unit_report, signature, hosted_repo):
    """Identify one frozen qualification and its local execution inputs."""
    inputs = [str(source.resolve()), signature, file_digest(unit_report), hosted_repo,
              sys.version, platform.uname()._asdict(), sorted(os.environ.items())]
    for program in ("herdr-app", "hc", "node", "git", "docker", "ssh", "ssh-keygen",
                    "codex", "claude", "copilot", "python3", "gh", "tar", "sandbox-exec"):
        executable = shutil.which(program)
        inputs.append((program, executable, file_digest(Path(executable)) if executable else None))
    for variable in ("PROCESS_VETTING_MODEL", "PROCESS_VETTING_TEXT_MODEL"):
        if os.environ.get(variable):
            inputs.append((variable, file_digest(Path(os.environ[variable]))))
    for variable in ("PROCESS_VETTING_MULTIPLI_CLONE", "PROCESS_VETTING_DIRECTOR_CLONE"):
        if os.environ.get(variable):
            inputs.append(subprocess.check_output(["git", "-C", os.environ[variable], "rev-parse", "HEAD"], text=True))
    profile = Path(os.environ.get("PROCESS_VETTING_HERDR_PROFILE", Path.home()/".config/herdr-app"))
    paths = [profile/"layouts/director.json", profile/"themes/director.json"]
    paths.extend(sorted((profile/"mods/director").rglob("*")))
    inputs.extend((str(path), file_digest(path)) for path in paths if path.is_file())
    if shutil.which("docker"):
        for command in (["docker","info","--format","{{.ID}} {{.ServerVersion}}"],
                        ["docker","image","inspect","--format","{{.Id}}","process-vetting-harnesses:disposable",
                         "process-vetting-native-director:disposable"]):
            try:
                probe = subprocess.run(command, capture_output=True, text=True, timeout=15)
            except subprocess.TimeoutExpired:
                return None
            if probe.returncode or not probe.stdout.strip():
                return None
            inputs.append(probe.stdout)
    return hashlib.sha256(json.dumps(inputs,sort_keys=True).encode()).hexdigest()


def save_json(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent,mode="w",delete=False) as tmp:
        json.dump(value,tmp)
        tmp.flush()
        os.fsync(tmp.fileno())
    Path(tmp.name).replace(path)


def observed_suite(source, reports, name, hosted_repo, key, lock_fd):
    log_path = reports/("qualification-"+name+".log")
    receipt = reports/("qualification-"+name+".checkpoint.json")
    command = [sys.executable, "-B", source/"qualify.py"]
    expected = json.loads(subprocess.check_output([*command,"--list-suite",name], cwd=source,text=True))
    if not expected or len(set(expected)) != len(expected):
        raise ValueError("invalid discovered qualification cases: "+name)
    reusable = bool(key) and name in ("herdr","integration","provider")
    if reusable and receipt.is_file() and log_path.is_file():
        try:
            record = json.loads(receipt.read_bytes())
        except (ValueError, UnicodeError):
            record = {}
        if record == dict(key=key, suite=name, cases=expected, log=file_digest(log_path)):
            print("Resuming completed suite "+name, file=sys.stderr, flush=True)
            return expected
    receipt.unlink(missing_ok=True)
    flags = ["--hosted-repo",hosted_repo] if name=="hosted" else []
    with log_path.open("w") as log:
        run = subprocess.run([*command,"--suite",name,*flags],cwd=source,stderr=log,
                             stdout=subprocess.PIPE,text=True,pass_fds=(lock_fd,))
    if run.returncode:
        raise ValueError("failed qualification suite: "+name)
    cases = json.loads(run.stdout.strip().splitlines()[-1])
    if cases != expected:
        raise ValueError("qualification results differ from discovery: "+name)
    if reusable:
        save_json(receipt, dict(key=key,suite=name,cases=cases,log=file_digest(log_path)))
    return cases


def discovered_cases(suite):
    for test in suite:
        if isinstance(test,unittest.TestSuite):
            yield from discovered_cases(test)
        else:
            yield test.id()


def list_cases(source,name):
    loader=unittest.TestLoader()
    suite=loader.discover(str(source/"tests"/name))
    if loader.errors:
        raise ValueError("test discovery failed for "+name+": "+"\n".join(loader.errors))
    return list(discovered_cases(suite))


def run_group(source,name,hosted_repo=None,selected=()):
    os.environ["PYTHONDONTWRITEBYTECODE"]="1"
    sys.path.insert(0,str(source))
    if name=="hosted":
        if not hosted_repo or not re.fullmatch(r"[\w.-]+/herdr-process-vetting-[\w.-]+",hosted_repo):
            raise ValueError("hosted qualification needs an explicit disposable vetting repository")
        directory=(vetting_dir(source)/"reports/hosted").resolve()
        scratch=(vetting_dir(source)/"scratch").resolve()
        source=source.resolve()
        if (source.name!="development" or source.parent.parent!=scratch or
                directory!=vetting_dir(source)/"reports/hosted"):
            raise ValueError("hosted qualification receipts require a frozen scratch build")
        directory.mkdir(parents=True,exist_ok=True,mode=0o700)
        os.environ["PROCESS_VETTING_HOSTED_REPO"]=hosted_repo
    cases = []
    class Recording(unittest.TextTestResult):
        def startTest(self,test):
            if name=="hosted":
                os.environ["PROCESS_VETTING_HOSTED_EVIDENCE"]=str(directory/(test.id()+".json"))
            super().startTest(test)
        def addSuccess(self,test):
            super().addSuccess(test)
            if name=="hosted" and not json.loads((directory/(test.id()+".json")).read_bytes()):
                raise ValueError("hosted case has no observed tracker receipt")
            cases.append(test.id())
    suite = unittest.defaultTestLoader.discover(str(source/"tests"/name))
    if selected:
        if unittest.defaultTestLoader.errors:
            raise ValueError("test discovery failed for "+name)
        available = set(discovered_cases(suite))
        missing = set(selected)-available
        if missing:
            raise ValueError("unknown case in "+name+": "+", ".join(sorted(missing)))
        suite = unittest.defaultTestLoader.loadTestsFromNames(list(dict.fromkeys(selected)))
    result = unittest.TextTestRunner(verbosity=2,resultclass=Recording).run(suite)
    if not cases or not result.wasSuccessful() or result.skipped or result.expectedFailures:
        raise ValueError("incomplete qualification suite: "+name)
    return cases


def qualify(source,hosted_repo=None,fresh=False):
    base = vetting_dir(source)
    report = base/"reports/executable-unit-evidence.json"
    if not report.is_file():
        raise ValueError("run the frozen unit rehearsal first")
    with (report.parent/"qualification.lock").open("a") as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("qualification is already running for this candidate") from error
        checkpoints = [report.parent/("qualification-"+name+".checkpoint.json") for name in GROUPS]
        if fresh:
            for checkpoint in checkpoints:
                checkpoint.unlink(missing_ok=True)
        result = qualify_locked(source,hosted_repo,report,lock.fileno())
        for checkpoint in checkpoints:
            checkpoint.unlink(missing_ok=True)
        return result


def qualify_locked(source,hosted_repo,report,lock_fd):
    base = vetting_dir(source)
    units = json.loads(report.read_bytes())
    before = distribution_snapshot(source)
    signature = verification_digest(source)
    if (units.get("development")!=before or units.get("verificationSha256")!=signature or
            units["payloadSha256"]!=hashlib.sha256(manifest(entries(source/"kit"))).hexdigest()):
        raise ValueError("qualification requires unit evidence for the exact source")
    passed = set(units["observedCases"])
    groups = {}
    key = resume_key(source,report,signature,hosted_repo)
    for name in ((*GROUPS,"hosted") if hosted_repo else GROUPS):
        cases = observed_suite(source,report.parent,name,hosted_repo,key,lock_fd)
        groups[name] = cases
        passed.update(cases)
    proven = confirm_distribution(before,distribution_snapshot(source),passed)
    if verification_digest(source)!=signature:
        raise ValueError("source changed during qualification")
    measured=runpy.run_path(str(source/"report-release.py"))["coverage"](source,units["payloadSha256"],signature,passed)
    with tempfile.NamedTemporaryFile(dir=report.parent,mode="w",delete=False) as tmp:
        json.dump(measured,tmp,indent=2)
    Path(tmp.name).replace(report.parent/"criterion-evidence.json")
    clone = os.environ.get("PROCESS_VETTING_MULTIPLI_CLONE")
    if clone is None:
        raise ValueError("set PROCESS_VETTING_MULTIPLI_CLONE to a checkout of the sample adopting project")
    project_blobs = project_target_blobs(source,clone)
    result = {"payloadSha256":units["payloadSha256"],"verificationSha256":signature,"executables":proven,"suites":groups,
              "projectBlobs":project_blobs}
    target = base/"reports/distribution-executable-evidence.json"
    with tempfile.NamedTemporaryFile(dir=target.parent,mode="w",delete=False) as tmp:
        json.dump(result,tmp,indent=2)
        tmp.write("\n")
    Path(tmp.name).replace(target)
    return target


def package_qualified(source):
    reports=vetting_dir(source)/"reports"
    units=reports/"executable-unit-evidence.json"
    distribution=json.loads((reports/"distribution-executable-evidence.json").read_bytes())
    criteria=json.loads((reports/"criterion-evidence.json").read_bytes())
    candidate=distribution["payloadSha256"]
    if (criteria["candidate"]!=candidate or distribution["verificationSha256"]!=verification_digest(source)
            or criteria["verificationSha256"]!=distribution["verificationSha256"]
            or set(distribution["suites"])!=set((*GROUPS,"hosted")) or not all(distribution["suites"].values())):
        raise ValueError("packaging needs the frozen candidate's complete qualification receipts")
    unit_evidence=json.loads(units.read_bytes())
    if unit_evidence["payloadSha256"]!=candidate or unit_evidence["verificationSha256"]!=distribution["verificationSha256"]:
        raise ValueError("unit and distribution evidence belong to different candidates")
    build=runpy.run_path(str(source/"build-release.py"))["build"]
    return build(source/"kit",source/"packaging/bundle-files.json",units,vetting_dir(source)/"release")


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument("--suite",choices=("unit",*GROUPS,"hosted"),help="run diagnostics without publishing release evidence")
    mode.add_argument("--list-suite",choices=("unit",*GROUPS,"hosted"),help="list discoverable case IDs without running tests")
    mode.add_argument("--package",action="store_true",help="package the candidate using its completed qualification receipts")
    parser.add_argument("--hosted-repo",help="include hosted tests in the named private disposable vetting repository")
    parser.add_argument("--fresh",action="store_true",help="discard unfinished suite checkpoints before qualifying")
    parser.add_argument("--case",action="append",default=[],help="run one discovered case ID within --suite; repeat for multiple cases")
    args = parser.parse_args()
    if args.case and not args.suite:
        parser.error("--case requires --suite")
    if args.fresh and (args.suite or args.list_suite or args.package):
        parser.error("--fresh applies to full qualification")
    source = Path(__file__).resolve().parent
    try:
        if args.package:
            print(package_qualified(source))
        elif args.list_suite:
            print(json.dumps(list_cases(source,args.list_suite)))
        else:
            print(json.dumps(run_group(source,args.suite,args.hosted_repo,args.case)) if args.suite else qualify(source,args.hosted_repo,args.fresh))
    except (ValueError,OSError,KeyError) as error:
        parser.exit(1,str(error)+"\n")
