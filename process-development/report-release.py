"""Evaluate release evidence. This command produces a decision only; it never installs or activates jobs."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import re
import runpy
import subprocess
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent))
from release_snapshot import vetting_dir


def registered_criteria(register):
    ids = set()
    with register.open(encoding="utf-8",newline="") as stream:
        for row in csv.DictReader(stream,delimiter="\t"):
            parts = re.split(r"- \[[ xX]\] (\d+)\.\s*",row["written contract"])
            numbers = parts[1::2]
            if (not row["issue"].isdigit() or parts[0].strip() or not numbers
                    or numbers != [str(i) for i in range(1,len(numbers)+1)]):
                raise ValueError("invalid written-criterion inventory")
            for number,body in zip(numbers,parts[2::2]):
                contract = " ".join(body.split())
                key = f"criterion/{row['issue']}/{number}/{hashlib.sha256(contract.encode()).hexdigest()}"
                if not contract or key in ids:
                    raise ValueError("empty or repeated written criterion")
                ids.add(key)
    if not ids:
        raise ValueError("empty criterion register")
    return ids


def decision(digest, requirements, observations):
    if not re.fullmatch(r"[0-9a-f]{64}",digest):
        raise ValueError("invalid candidate digest")
    if not isinstance(requirements,dict) or not requirements:
        raise ValueError("release requires named checks")
    if not isinstance(observations,dict):raise ValueError("invalid observations")
    failures={}
    for key,kind in requirements.items():
        if not isinstance(key,str) or not key or kind not in {"unit","model","fixture","hosted","two-machine","installed"}:
            raise ValueError("invalid mandatory check")
        evidence=observations.get(key,{})
        if evidence.get("candidate")!=digest:failures[key]="missing or stale candidate evidence"
        elif evidence.get("kind")!=kind:failures[key]="wrong evidence type"
        elif evidence.get("result")!="passed":failures[key]="mandatory check did not pass"
        elif not evidence.get("receipt"):failures[key]="missing observation receipt"
    return {"candidate":digest,"approved":not failures,"mandatory":len(requirements),"failures":failures}


def coverage(source,digest,signature,passed):
    required=registered_criteria(source/"register/rules.tsv")
    bindings=fixture_bindings(source)
    if set(bindings)-required:
        raise ValueError("test binding identifies a changed or missing written criterion")
    rows={}
    for criterion,cases in bindings.items():
        if (not isinstance(cases,list) or not cases or len(set(cases))!=len(cases) or
                not all(isinstance(case,str) and case for case in cases)):
            raise ValueError("invalid criterion case assignment")
        missing=set(cases)-passed
        rows[criterion]=dict(cases=cases,missing=sorted(missing),result="pending" if missing else "passed")
    return dict(candidate=digest,verificationSha256=signature,total=len(required),bound=len(rows),
                passed=sum(row["result"]=="passed" for row in rows.values()),criteria=rows,unmapped=sorted(required-set(bindings)))


def fixture_bindings(source):
    """Read the exact observable scenarios specified for each issue in the acceptance register."""
    mapped = {}
    with (source/"register/rules.tsv").open(newline="") as stream:
        for row in csv.DictReader(stream,delimiter="\t"):
            issue = int(row["issue"])
            fixture = json.loads((source/"tests/criteria"/f"{issue}.json").read_bytes())
            parts = re.split(r"- \[[ xX]\] (\d+)\.\s*",row["written contract"])
            criteria = fixture["criteria"]
            if (fixture["issue"]!=issue or fixture["requirement"]!=int(row["parent"])
                    or len(criteria)!=len(parts[1::2])):
                raise ValueError(f"wrong acceptance fixture for #{issue}")
            for criterion,number,body in zip(criteria,parts[1::2],parts[2::2]):
                text=" ".join(body.split())
                key=f"criterion/{issue}/{number}/"+hashlib.sha256(text.encode()).hexdigest()
                if (criterion["receiptKey"]!=key or criterion["number"]!=int(number)
                        or criterion["criterion"]!=text.removesuffix(" |")):
                    raise ValueError("criterion fixture differs from registered requirement: "+key)
                cases=[]
                for scenario in criterion["scenarios"]:
                    file=(source/scenario["fixture"]).resolve(strict=True)
                    if not file.is_relative_to((source/"tests").resolve()) or not file.is_file():
                        raise ValueError("criterion fixture source is outside the test tree: "+key)
                    cases.append(scenario["case"])
                mapped[key]=cases
    if mapped!=json.loads((source/"register/criterion-cases.json").read_bytes()):
        raise ValueError("issue fixtures disagree with qualification case bindings")
    return mapped


def portable_contracts(source):
    manifest=set(json.loads((source/"packaging/bundle-files.json").read_bytes()))
    files={}
    with (source/"register/portable-contracts.tsv").open(newline="") as stream:
        for row in csv.DictReader(stream,delimiter="\t"):
            path=Path(row["destination"])
            if (path.is_absolute() or ".." in path.parts or not path.parts or str(path) in files
                    or not re.fullmatch("[a-f0-9]{40}",row["blob"]) or not re.fullmatch("[a-f0-9]{40}",row["revision"])):
                raise ValueError("invalid portable contract "+str(path))
            key=str(path)
            target=source/"kit"/path
            files[key]=key in manifest and target.is_file() and not target.is_symlink()
    if not files:
        raise ValueError("empty portable contract register")
    return files


def planned_files(source,package=None):
    roots = {"K":"kit","T":"tests","O":"integration"}
    payload = set(json.loads((source/"packaging/bundle-files.json").read_bytes()))
    inventory = {}
    with (source/"register/planned-files.tsv").open(newline="") as stream:
        for row in csv.DictReader(stream,delimiter="\t"):
            key = row["planned file"]
            kind, _, name = key.partition("/")
            path = Path(name)
            if (kind not in roots or not name or path.is_absolute() or ".." in path.parts or
                    key in inventory or not re.fullmatch(r"[1-9]\d*(?:,[1-9]\d*)*",row["specification lines"])):
                raise ValueError("invalid planned file "+key)
            folder=source/roots[kind]
            target=folder/path
            if key=="K/release-manifest.json":
                # The manifest is generated after hashing the payload. It cannot include itself.
                inventory[key]=bool(package and (package/name).is_file() and not (package/name).is_symlink())
            else:
                inventory[key]=(target.is_file() and target.resolve().is_relative_to(folder.resolve())
                                and not target.is_symlink() and (kind!="K" or name in payload))
    if not inventory:
        raise ValueError("empty planned file register")
    return inventory


def caller_coverage(source, observed, project_blobs=None):
    """Every audited route needs an explicit disposition and passing evidence from this build."""
    def rows(name):
        with (source/"register"/name).open(newline="") as stream:
            return list(csv.DictReader(stream,delimiter="\t"))
    routes={(row["caller"],row["target"]) for row in rows("callers.tsv")}
    bound=set()
    seen=set()
    pinned = None
    for row in rows("caller-proofs.tsv"):
        key=(row["caller"],row["baseline target"])
        if key in seen or key not in routes:
            raise ValueError("duplicate or unknown caller binding: "+str(key))
        seen.add(key)
        target=row["installed target"]
        path=source/target
        if (not row["proof case"] or row["disposition"] not in {"redirect","carry","retire","archive","project"}
                or not target or Path(target).is_absolute() or ".." in Path(target).parts):
            raise ValueError("invalid caller disposition: "+str(key))
        present=path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(source.resolve())
        disposition_met=(not path.exists() and not path.is_symlink()) if row["disposition"]=="retire" else present
        if target.startswith("project-checkout/"):
            if pinned is None:
                pinned = {m["source"]:m["blob"] for m in rows("migration.tsv")}
            name = target.removeprefix("project-checkout/")
            blob = (project_blobs or {}).get(name,"")
            disposition_met = (row["disposition"]=="project" and name==key[1] and
                               re.fullmatch("[0-9a-f]{40}",blob) and pinned.get(name)==blob)
        if row["proof case"] in observed and disposition_met:
            bound.add(key)
    return routes-bound


def migration_coverage(source, observed):
    """Require a pinned source and candidate-specific proof for each audited migration."""
    missing = set()
    seen = set()
    required = ("destination","unchanged client contract","required permission","durable state","unit binding","rollback")
    with (source/"register/migration.tsv").open(encoding="utf-8",newline="") as stream:
        for row in csv.DictReader(stream,delimiter="\t"):
            key = (row["source revision"],row["source"])
            path = Path(row["source"])
            if (key in seen or not re.fullmatch("[a-f0-9]{40}",key[0])
                    or not re.fullmatch("[a-f0-9]{40}",row["blob"])
                    or not row["source"] or path.is_absolute() or ".." in path.parts):
                raise ValueError("invalid migration source: "+str(key))
            seen.add(key)
            if row["action"] == "pending":
                missing.add(key)
                continue
            target = Path(row["destination"])
            if (row["action"] not in {"carry","archive","redirect","retire","project"}
                    or any(not row[field].strip() or row[field]=="pending" for field in required)
                    or target.is_absolute() or ".." in target.parts):
                raise ValueError("incomplete migration contract: "+str(key))
            if row["unit binding"] not in observed:
                missing.add(key)
    if not seen:
        raise ValueError("empty migration inventory")
    return missing


def provider_failures(path, digest, signature, targets):
    gate = "qualification/production-provider-readiness"
    if not targets or not path.is_file():
        return {gate:"missing governed provider launch evidence or registered targets"}
    record = json.loads(path.read_bytes())
    if record.get("candidate") != digest or record.get("verificationSha256") != signature:
        return {gate:"provider observations belong to another candidate or verification source"}
    observed = record.get("stages", {})
    failures = {}
    for stage, target in targets.items():
        row = observed.get(stage, {})
        checks = ["authenticatedAnswer","governedLaunch"]
        checks.extend(["signedDecision"] if stage=="governor" else ["isolatedTool","refusedHostFallback"])
        if (row.get("harness") != target["harness"] or row.get("model") != target.get("model")
                or any(row.get(field) is not True for field in checks)):
            failures["qualification/provider/"+stage] = "registered worker route lacks a verified isolated model response"
    return failures


def qualification_failures(source, digest):
    """Recompute coverage from recorded runs on the candidate before permitting activation."""
    reports = vetting_dir(source)/"reports"
    files = ("executable-unit-evidence.json","distribution-executable-evidence.json","criterion-evidence.json")
    failures = {"qualification/"+name:"missing qualification report" for name in files
                if not (reports/name).is_file()}
    if failures:
        return failures
    units, distribution, criteria = [json.loads((reports/name).read_bytes()) for name in files]
    signature = runpy.run_path(str(source/"distribution_evidence.py"))["verification_digest"](source)
    for name,record in zip(files,(units,distribution,criteria)):
        if record.get("candidate",record.get("payloadSha256"))!=digest or record.get("verificationSha256")!=signature:
            failures["qualification/"+name]="candidate or verification source changed"
    if failures:
        return failures
    suites = distribution["suites"]
    unit_cases = set(units["observedCases"])
    observed = unit_cases.copy()
    for group in ("unit","herdr","integration","provider","project_adoption","hosted"):
        if group!="unit" and not suites.get(group):
            failures["qualification/"+group]="missing mandatory qualification suite"
            continue
        run = subprocess.run([sys.executable,"-IB",source/"qualify.py","--list-suite",group],
                             cwd=source,capture_output=True,text=True,timeout=90)
        if run.returncode:
            failures["qualification/"+group]="cannot discover the required test cases"
            continue
        expected = set(json.loads(run.stdout))
        evidence = unit_cases if group=="unit" else set(suites[group])
        if not expected or expected-evidence or (group!="unit" and evidence!=expected):
            failures["qualification/"+group]="recorded cases differ from mandatory suite"
        if group!="unit":
            observed.update(evidence)
    measured = coverage(source,digest,signature,observed)
    if measured!=criteria or measured["passed"]!=measured["total"]:
        failures["qualification/criteria"]="recorded runs do not establish every written criterion"
    missing=caller_coverage(source,observed,distribution.get("projectBlobs",{}))
    if missing:
        failures["qualification/callers"]=f"{len(missing)} audited routes lack verified disposition"
    missing = migration_coverage(source,observed)
    if missing:
        failures["qualification/migration"]=f"{len(missing)} source files lack verified migration contracts"
    return failures


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("digest");parser.add_argument("required",type=Path);parser.add_argument("observed",type=Path)
    parser.add_argument("--checks-only",action="store_true",help="evaluate selected checks without authorizing release")
    parser.add_argument("--broker-config", type=Path, help="registered stage targets for the intended deployment")
    args=parser.parse_args()
    try:
        required=json.loads(args.required.read_text())
        result=decision(args.digest,required,json.loads(args.observed.read_text()))
        if args.checks_only:
            result["checksPassed"]=result.pop("approved")
        else:
            source=Path(__file__).resolve().parent
            result["failures"].update(qualification_failures(source,args.digest))
            config = json.loads(args.broker_config.read_bytes()) if args.broker_config else {}
            targets = {**config["targets"], "director":config["director"]} if config else {}
            signature = runpy.run_path(str(source/"distribution_evidence.py"))["verification_digest"](source)
            result["failures"].update(provider_failures(vetting_dir(source)/"reports/production-provider-readiness.json",
                                                       args.digest,signature,targets))
            criteria=registered_criteria(source/"register/rules.tsv")
            for key in sorted(criteria-required.keys()):
                result["failures"][key]="written criterion missing from mandatory checks"
            contracts=portable_contracts(source)
            package=vetting_dir(source)/"release"/args.digest
            planned=planned_files(source,package)
            for path,present in planned.items():
                if not present:
                    result["failures"]["planned/"+path]="file named in the approved implementation plan is absent"
            for path,installed in contracts.items():
                if not installed:
                    result["failures"]["portable/"+path]="planned public entry missing from the release manifest or payload"
            inventory=package/"release-manifest.json"
            if not inventory.is_file() or hashlib.sha256(inventory.read_bytes()).hexdigest()!=args.digest:
                result["failures"]["packaged-payload"]="the candidate has no matching packaged release manifest"
            else:
                snapshot=runpy.run_path(str(source/"release_snapshot.py"))
                actual=snapshot["entries"](package)
                del actual["release-manifest.json"]
                if snapshot["manifest"](actual)!=inventory.read_bytes() or actual!=snapshot["entries"](source/"kit"):
                    result["failures"]["packaged-payload"]="packaged files or modes differ from the candidate"
            result.update(approved=not result["failures"],mandatory=len(set(required)|criteria|{"packaged-payload","qualification/production-provider-readiness"}|
                          {"portable/"+p for p in contracts}|{"planned/"+p for p in planned}|
                          {"qualification/"+p for p in ("executable-unit-evidence.json","distribution-executable-evidence.json",
                           "criterion-evidence.json","unit","herdr","integration","provider","project_adoption","hosted","criteria","callers")}))
    except (ValueError,OSError,AttributeError,KeyError,TypeError,subprocess.TimeoutExpired) as error:
        parser.exit(2,str(error)+"\n")
    print(json.dumps(result,indent=2))
    raise SystemExit(0 if result.get("checksPassed",result.get("approved")) else 1)
