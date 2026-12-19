"""Measure the exact case an approved criterion depends on in an isolated worker image."""
import hashlib
import json
import subprocess
import tempfile

from .authority import canonical
from .build_checks import run_container
from .dispatch import Refused
from .worker import worker_argv
from .workspace import checkout,mount_checkout
from .seat_yield import fault


def validate_case(check):
    if not isinstance(check,dict) or set(check)-{"decisions"}!={"command","expected","verification"}:
        raise Refused("case check requires its command, expected observations and smallest verification")
    if "decisions" in check:
        choices=check["decisions"]
        if (not isinstance(choices,list) or not choices or
                any(not isinstance(d,str) or d not in {"approve","dispatch","resume","completion"} for d in choices)
                or len(set(choices))!=len(choices)):
            raise Refused("name the decisions that depend on this premise")
    command=check["command"]
    if (not isinstance(command,list) or not 1<=len(command)<=32 or
            not all(isinstance(arg,str) and arg and "\0" not in arg and len(arg)<=1024 for arg in command)):
        raise Refused("invalid case check command")
    expected=check["expected"]
    if (not isinstance(expected,dict) or not 1<=len(expected)<=16 or
            not all(isinstance(k,str) and k and isinstance(v,str) and v.strip() for k,v in expected.items()) or
            len(canonical(expected))>4096 or not isinstance(check["verification"],str)
            or not 0<len(check["verification"].strip())<=2048):
        raise Refused("case check requires named observable values and a verification action")


def measure_cases(cfg,source,action,contracts,*,execute=run_container):
    cases={}
    for contract in contracts:
        check=contract.get("caseCheck")
        if check is None:
            continue
        validate_case(check)
        key=hashlib.sha256(canonical([action["id"],source["revision"],contract])).hexdigest()
        observed=None
        with tempfile.TemporaryDirectory(prefix="process-case-") as tmp:
            tree=checkout(tmp,source["repository"],cfg["project"],key,source["revision"],writable=False,
                          verified_history=source.get("verifiedHistory",False))
            image=cfg["workerImage"]
            argv=mount_checkout(worker_argv(image,check["command"]),image,tree,writable=False)
            try:
                code,log=execute(argv,image,check["command"],wait_timeout=60)
            except (OSError,subprocess.SubprocessError,Refused) as error:
                code,log=None,fault(error).encode()
            if len(log)<=8192:
                try:
                    value=json.loads(log)
                    if (isinstance(value,dict) and value.keys()==check["expected"].keys()
                            and all(isinstance(v,str) for v in value.values())):
                        observed=value
                except (ValueError,UnicodeError):
                    pass
        matched=code==0 and observed==check["expected"]
        cases[contract["id"]]=dict(status="verified" if matched else "unknown",criterion=contract["criterion"],
                    predicate=check["expected"],observed=observed,head=source["revision"],exit=code,
                    outputSha256=hashlib.sha256(log).hexdigest(),owner="qa",verification=check["verification"])
    return cases


def require_cases(measured,reported):
    if not isinstance(reported,dict) or set(measured)!=set(reported):
        raise Refused("QA must cite every measured case for the approved criteria")
    for key,row in measured.items():
        if row["status"]!="verified" or reported[key]!=row:
            raise Refused(json.dumps(dict(status="unknown",case=key,owner=row["owner"],criterion=row["criterion"],
                                          verification=row["verification"],predicate=row["predicate"],observed=row["observed"])))


def decision_cases(cfg,state,issue,decision):
    from .worker_receipts import source_for
    task=state.get("tasks",{}).get(str(issue),{})
    contracts=[p for p in task.get("probeContracts",[]) if decision in p.get("caseCheck",{}).get("decisions",[])]
    if not contracts:
        return {}
    try:
        if not cfg:
            raise Refused("missing registered evidence source")
        source=source_for(cfg,state,issue)
        return measure_cases(cfg,source,dict(id=f"{issue}/{decision}"),contracts)
    except (OSError,ValueError,KeyError,Refused,subprocess.SubprocessError):
        return {p["id"]:dict(status="unknown",owner="director",criterion=p["criterion"],
                    predicate=p["caseCheck"]["expected"],observed=None,verification=p["caseCheck"]["verification"])
                for p in contracts}


def require_decision(cfg,state,issue,decision):
    rows=decision_cases(cfg,state,issue,decision)
    require_cases(rows,rows)
    return rows
