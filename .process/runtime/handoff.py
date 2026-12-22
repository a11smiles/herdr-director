"""Package private project evidence for the successor named by a Director retirement."""
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tarfile
import tempfile

from .authority import canonical
from .dispatch import Refused
from .handoff_artifact import export_artifact, restore_artifact, export_source, restore_source
from .task_source import validate_source
from .worker_receipts import action_area


AREAS = ("interrupted-work","plans","pr-evidence","qa-evidence","scope-evidence","review-evidence","matrix-evidence",
         "build-evidence","measurements","alerts","incidental-evidence","question-evidence","requirement-evidence",
         "prior-work-evidence","directions","native-governor","native-reviews","coaching-evidence","repair-evidence")
SHA256 = re.compile(r"[a-f0-9]{64}")


def private_dir(directory):
    directory.mkdir(parents=True,mode=0o700,exist_ok=True)
    if directory.is_symlink() or directory.stat().st_uid!=os.getuid() or directory.stat().st_mode & 0o077:
        raise Refused("project handoff needs an owner-private directory")
    return directory


@contextmanager
def regular(path):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid():
            raise Refused("project evidence must be an owned regular file")
        yield stream


def digest_stream(stream):
    digest=hashlib.sha256()
    for block in iter(lambda:stream.read(1024*1024),b""):
        digest.update(block)
    return digest.hexdigest()


def digest_file(path):
    with regular(path) as stream:
        return digest_stream(stream)


def members(cfg,state):
    witness=Path(cfg["witness"])
    for area in AREAS:
        directory=witness.with_suffix("."+area)
        if not directory.exists():
            continue
        private_dir(directory)
        for path in sorted(directory.iterdir()):
            if SHA256.fullmatch(path.name):
                yield area+"/"+path.name,path,path.name
    for case,receipt in sorted(state.get("governorCases",{}).items()):
        expected=state["actions"][receipt].get("evidence")
        if expected:
            if not SHA256.fullmatch(case):
                raise Refused("invalid Governor case in handoff")
            yield "governor/"+case,private_dir(Path(cfg["governorEvidence"]))/case,expected
    for key,action in sorted(state.get("actions",{}).items()):
        expected=action.get("finding")
        if expected:
            if not SHA256.fullmatch(expected):
                raise Refused("invalid finding in handoff")
            yield "findings/"+key,action_area(cfg,key)/("finding-"+expected),expected


def active_artifacts(state):
    for issue,task in sorted(state.get("tasks",{}).items()):
        key=task.get("artifact")
        if key and issue not in state.get("landedTasks",{}):
            action=state["actions"][key]
            if (action["id"]!=key or action["issue"]!=int(issue) or action["stage"]!="development"
                    or action["status"]!="settled" or action["disposition"]!="approved"):
                raise Refused("handoff requires a verified developer result")
            yield action


def active_sources(state):
    sources={}
    for key,task in state.get("tasks",{}).items():
        source=(task.get("launchAdmission") or {}).get("source") or task.get("source")
        if source and not task.get("artifact") and key not in state.get("landedTasks",{}):
            source=validate_source(source)
            sources[source["revision"]]=source
    return sources


def direction_members(state):
    required=set()
    required.update("directions/"+key for key in state.get("directions",{}))
    required.update("directions/"+key for key in state.get("instructionConflicts",{}))
    return required


def native_governor_members(state):
    required=set()
    for revisions in state.get("nativeGovernorHistory",{}).values():
        required.update("native-governor/"+digest for digest in revisions)
    required.update("native-governor/"+digest for digest in state.get("nativeGovernorOutcomes",{}).values())
    return required


def job_evidence_members(state):
    required=set()
    for job in state.get("jobs",{}).values():
        if job.get("job") == "coaching":
            required.update("coaching-evidence/"+job[key] for key in
                            ("evidence","assessment","qaAssessment","receipt","correctionEvidence","stopEvidence") if job.get(key))
            required.update("coaching-evidence/"+row["id"].split("/",1)[0] for row in job.get("securityRechecks",[]))
        if job.get("job") == "review-repair" and job.get("receipt"):
            required.add("repair-evidence/"+job["receipt"])
    return required


def question_members(state):
    required=set()
    for question in state.get("questions",{}).values():
        required.add("alerts/"+question["details"])
        if question["state"]=="answered":
            required.add("alerts/"+question["answer"])
    for question in state.get("productQuestions",{}).values():
        required.add("incidental-evidence/"+question["digest"])
    return required


def case_evidence_members(state):
    required=set()
    for case,receipt in state.get("governorCases",{}).items():
        if state["actions"][receipt].get("evidence"):
            required.add("governor/"+case)
    for item in state.get("incidentalFindings",{}).values():
        required.add("incidental-evidence/"+item["digest"])
        if item.get("assessment"):
            required.add("incidental-evidence/"+item["assessment"])
    return required


def action_evidence_members(state):
    required=set()
    for action in state["actions"].values():
        required.update("coaching-evidence/"+digest for digest in action.get("coachingSnapshots",{}).values())
        if action.get("stage") in {"coaching","coaching-qa","coaching-metadata","validator-metadata"} and action.get("evidence"):
            required.add("coaching-evidence/"+action["evidence"])
            if action.get("feedback"):
                required.add("coaching-evidence/"+action["feedback"])
            if action.get("assessment"):
                required.add("coaching-evidence/"+action["assessment"])
        if action.get("stage")=="security" and action.get("slot"):
            required.update("pr-evidence/"+action[key] for key in ("evidence","assessment","patch") if action.get(key))
        if action.get("stage") == "native-review":
            required.add("native-reviews/"+action["evidence"])
            if action.get("assessment"):
                required.add("native-reviews/"+action["assessment"])
        if action.get("nativeFacts"):
            required.add("native-governor/"+action["nativeFacts"])
        if action.get("interruptedEvidence"):
            required.add("interrupted-work/"+action["interruptedEvidence"])
        if action.get("finding") and action.get("plan"):
            required.add("plans/"+action["plan"])
        if action.get("existingPr") and action.get("assessment"):
            required.add("qa-evidence/"+action["assessment"])
        if (action.get("stage")=="plan" or action.get("proofAssignment")) and action.get("assessment"):
            required.add("review-evidence/"+action["assessment"])
        if action.get("stage")=="question-sweep":
            required.add("question-evidence/"+action["evidence"])
            if action.get("assessment"):
                required.add("question-evidence/"+action["assessment"])
        if action.get("stage") in {"requirement-review","iteration-conflict-review"}:
            required.add("requirement-evidence/"+action["evidence"])
            if action.get("assessment"):
                required.add("requirement-evidence/"+action["assessment"])
        if action.get("stage")=="requirement-acceptance":
            required.add("acceptance-evidence/"+action["evidence"])
            if action.get("assessment"):
                required.add("acceptance-evidence/"+action["assessment"])
        if action.get("stage")=="backlog-filing":
            required.add("incidental-evidence/"+action["evidence"])
        if action.get("stage")=="prior-work-review":
            required.add("prior-work-evidence/"+action["evidence"])
            if action.get("assessment"):
                required.add("prior-work-evidence/"+action["assessment"])
    return required


def scope_reconciliation_members(state):
    required=set()
    for receipt,row in state.get("scopeReconciliations",{}).items():
        required.update("prior-work-evidence/"+row[k] for k in ("before","after"))
    return required


def task_evidence_members(state):
    required=set()
    for issue,task in state.get("tasks",{}).items():
        if issue in state.get("landedTasks",{}):
            continue
        interrupted=task.get("interruptedWorker")
        if interrupted and not state["actions"][interrupted].get("interruptedEvidence"):
            raise Refused("capture the interrupted developer files before transferring ownership")
        for key in ("candidatePlan","approvedPlan"):
            if task.get(key):
                required.add("plans/"+task[key])
        for key,area in (("qaReceipt","qa-evidence"),("prReceipt","pr-evidence")):
            if task.get(key):
                required.add(area+"/"+state["actions"][task[key]]["assessment"])
        if task.get("gateDecision"):
            required.add("pr-evidence/"+task["gateDecision"]["digest"])
        if task.get("metadataCorrection"):
            required.add("pr-evidence/"+task["metadataCorrection"]["digest"])
        if (task.get("completionCheck") or {}).get("next") in ("correct-provenance-report","refresh-qa-record"):
            required.add("pr-evidence/"+task["completionCheck"]["digest"])
        for receipt in (task.get("active"),task.get("prReceipt")):
            if receipt and state["actions"][receipt].get("metadataEvidence"):
                required.add("pr-evidence/"+state["actions"][receipt]["metadataEvidence"])
    return required


def migration_members(state):
    required=set()
    for issue,item in state.get("migrationInventory",{}).items():
        if issue not in state.get("landedTasks",{}) and item.get("evidence"):
            required.add("scope-evidence/"+item["evidence"])
            if item.get("registration"):
                required.add("scope-evidence/"+item["registration"]["scope"])
    return required


def required_members(state):
    required=set()
    for collect in (direction_members,native_governor_members,job_evidence_members,question_members,case_evidence_members,
                    action_evidence_members,scope_reconciliation_members,task_evidence_members,migration_members):
        required|=collect(state)
    required.update("artifacts/"+action["id"] for action in active_artifacts(state))
    required.update("sources/"+head for head in active_sources(state))
    return required


def add_bytes(archive,name,stream,size):
    info=tarfile.TarInfo(name)
    info.size=size
    info.mode=0o600
    archive.addfile(info,stream)


def add_file(archive,name,path):
    measured=hashlib.sha256()
    with regular(path) as source:
        class Reader:
            def read(self,count):
                block=source.read(count)
                measured.update(block)
                return block
        add_bytes(archive,name,Reader(),os.fstat(source.fileno()).st_size)
    return measured.hexdigest()


def package(cfg,state,revision,successor):
    folder=private_dir(Path(cfg["witness"]).with_suffix(".handoffs"))
    files={}
    artifacts={}
    sources={}
    manifest=dict(project=state["project"],revision=revision,successor=successor,files=files,artifacts=artifacts,sources=sources)
    with tempfile.TemporaryDirectory(dir=folder) as scratch:
        root=Path(scratch)
        archive_path=root/"handoff.tar"
        with tarfile.open(archive_path,"w") as archive:
            for name,path,expected in members(cfg,state):
                files[name]=add_file(archive,name,path)
                if files[name]!=expected:
                    raise Refused("project evidence differs from its digest")
            def add_pack(name,pack):
                files[name]=add_file(archive,name,pack)
                pack.unlink()
            for action in active_artifacts(state):
                pack=root/(action["id"]+".pack")
                artifacts[action["id"]]=export_artifact(cfg,action,pack)
                add_pack("artifacts/"+action["id"],pack)
            for head,source in sorted(active_sources(state).items()):
                pack=root/(head+".pack")
                sources[head]=export_source(cfg,source,pack)
                add_pack("sources/"+head,pack)
            if not required_members(state)<=files.keys():
                raise Refused("active project evidence is missing before retirement")
            if not files:
                return None
            content=canonical(manifest)
            add_bytes(archive,"manifest.json",io.BytesIO(content),len(content))
        digest=digest_file(archive_path)
        result=dict(sha256=digest,size=archive_path.stat().st_size,sourceRevision=revision)
        archive_path.chmod(0o600)
        os.replace(archive_path,folder/digest)
        return result


def install_member(path,source,expected):
    private_dir(path.parent)
    if path.exists():
        if digest_file(path)!=expected:
            raise Refused("existing evidence conflicts with the signed project handoff")
        return
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as target:
        name=Path(target.name)
        try:
            shutil.copyfileobj(source,target,1024*1024)
            target.flush()
            os.fsync(target.fileno())
            if digest_file(name)!=expected:
                raise Refused("handoff evidence failed its digest check")
            os.replace(name,path)
        finally:
            name.unlink(missing_ok=True)


@contextmanager
def checked_archive(path,record):
    with regular(path) as stream:
        if os.fstat(stream.fileno()).st_size!=record["size"] or digest_stream(stream)!=record["sha256"]:
            raise Refused("private handoff archive differs from the signed retirement")
        stream.seek(0)
        with tarfile.open(fileobj=stream,mode="r:") as archive:
            yield archive


def restore(cfg,state,record,archive_path):
    with checked_archive(archive_path,record) as archive:
        entries={}
        for item in archive:
            if item.name in entries or not item.isfile() or item.name.startswith("/") or ".." in Path(item.name).parts:
                raise Refused("invalid or duplicate project handoff entry")
            entries[item.name]=item
        manifest=json.load(archive.extractfile(entries.pop("manifest.json")))
        if ((manifest["project"],manifest["successor"],manifest["revision"])!=
                (cfg["project"],cfg["machine"],record["sourceRevision"]) or set(entries)!=set(manifest["files"])
                or not required_members(state)<=entries.keys()):
            raise Refused("handoff archive does not belong to this project, revision and successor")
        artifacts={action["id"]:action for action in active_artifacts(state)}
        if set(manifest["artifacts"])!=set(artifacts):
            raise Refused("handoff is missing an active developer artifact")
        sources=active_sources(state)
        if set(manifest.get("sources",{}))!=set(sources):
            raise Refused("handoff is missing a registered task source")
        witness=Path(cfg["witness"])
        for name,item in entries.items():
            area,key=name.split("/")
            expected=manifest["files"][name]
            if not (SHA256.fullmatch(key) or (area=="sources" and key in sources)) or not SHA256.fullmatch(expected):
                raise Refused("invalid handoff evidence identity")
            if area in AREAS and key==expected:
                target=witness.with_suffix("."+area)/key
            elif area=="governor" and state["actions"][state["governorCases"][key]]["evidence"]==expected:
                target=Path(cfg["governorEvidence"])/key
            elif area=="findings" and state["actions"][key]["finding"]==expected:
                target=action_area(cfg,key)/("finding-"+expected)
            elif area=="artifacts" and key in artifacts:
                with tempfile.TemporaryDirectory(dir=witness.parent) as tmp:
                    pack=Path(tmp)/"objects.pack"
                    install_member(pack,archive.extractfile(item),expected)
                    restore_artifact(cfg,artifacts[key],manifest["artifacts"][key],pack)
                continue
            elif area=="sources" and key in sources:
                with tempfile.TemporaryDirectory(dir=witness.parent) as tmp:
                    pack=Path(tmp)/"objects.pack"
                    install_member(pack,archive.extractfile(item),expected)
                    restore_source(cfg,sources[key],manifest["sources"][key],pack)
                continue
            else:
                raise Refused("unrecognized project handoff entry")
            install_member(target,archive.extractfile(item),expected)
