"""Run the canonical assembler against the captured refs and hosted read inside a disconnected worker."""
from contextlib import redirect_stdout
from datetime import datetime
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace

from .assembly_source import assembly_script,source_bundle
from .authority import canonical
from .build_checks import run_container
from .dispatch import Refused
from .promotion_matrix import mount
from .train_source import git
from .worker import worker_argv
from .update import export_worker_payload


def run_snapshot():
    """Container entry. All writes are local except the two explicitly mounted result files."""
    packet = json.loads(Path("/input.json").read_bytes())
    scratch = Path("/work")
    repo = scratch/"origin.git"
    git(scratch,"init","--bare","--quiet","--template=",repo)
    git(repo,"fetch","--quiet","--no-tags","/input.bundle",*(ref+":"+ref for ref in packet["refs"]))
    project = scratch/"project"
    git(scratch,"clone","--no-local","--branch",packet["default"],"--",repo,project)
    os.environ.update(PROCESS_PROJECT_ROOT=str(project),TMPDIR=str(scratch))
    tempfile.tempdir = str(scratch)
    kit = assembly_script()
    cfg = kit["read_config"](kit["read_project"]())
    args = SimpleNamespace(train=packet["branch"],at=datetime.fromisoformat(packet["at"]),
                           operator=bool(packet.get("promotion")),as_json=True)
    output = io.StringIO()
    with redirect_stdout(output):
        code = kit["run"](args,cfg,captured_pages=packet["pages"])
    if code not in (0,2):
        raise Refused("disconnected train assembly failed")
    details = json.loads(output.getvalue())
    record = json.loads(Path(details["record"]).read_bytes())
    checkout = Path(details["folder"])/"clone"
    bundle = scratch/"assembled.bundle"
    git(checkout,"update-ref","refs/process/assembled",record["head"])
    git(checkout,"bundle","create",bundle,"refs/process/assembled")
    shutil.copyfile(bundle,"/output.bundle")
    Path("/receipt.json").write_bytes(canonical(dict(record=record,moved=details["moved"],run=checkout.parent.name,exit=code)))


def receipt_candidates(packet,base,branch_head):
    candidates = packet["prs"]
    if not packet.get("prior"):
        return candidates
    assembler = assembly_script()
    record, _ = assembler["record_of"](assembler["Support"]().record, packet["prior"], packet["branch"])
    if record is None:
        return candidates
    selected = [dict(number=row["pr"], head=row["head"]) for row in candidates]
    captured_heads = {row["number"]: row["headRefOid"]
                      for page in packet["pages"] for row in page["data"]["prs"]["nodes"]}
    _, changed = assembler["rebuild_reason"](record, selected, base, branch_head, captured_heads)
    ordered = assembler["merge_order"](record, selected, changed)
    return [dict(pr=row["number"], head=row["head"]) for row in ordered]


def verify_members(candidates,included):
    remaining = iter(candidates)
    for item in included:
        candidate = next((row for row in remaining if row["pr"] == item["pr"]), None)
        if candidate is None or candidate["head"] != item["head"]:
            raise Refused("assembled train membership differs from the selected PR order or heads")


def assemble_snapshot(binding,packet,at,image,bundle_out):
    with tempfile.TemporaryDirectory(prefix="train-assembly-") as tmp:
        folder = Path(tmp)
        refs,source = source_bundle(binding,packet,folder)
        data = folder/"input.json"
        data.write_bytes(canonical(dict(packet,refs=refs,at=at,default=binding["branch"])))
        receipt = folder/"receipt.json"
        product = folder/"output.bundle"
        for file in (source,data):
            file.chmod(0o444)
        for file in (receipt,product):
            file.touch(mode=0o600)
            file.chmod(0o666)
        entry = "import sys; sys.path.insert(0,'/process'); from runtime.assembly_worker import run_snapshot; run_snapshot()"
        command = ["python3","-I","-B","-c",entry]
        argv = worker_argv(image,command)
        public_kit = export_worker_payload(Path(__file__).resolve().parents[1], folder/"worker-kit")
        mounts = [(public_kit,"/process",True),(source,"/input.bundle",True),
                  (data,"/input.json",True),(receipt,"/receipt.json",False),(product,"/output.bundle",False)]
        args = ["--tmpfs=/work:rw,exec,nosuid,nodev,mode=1777"]
        for file,target,readonly in mounts:
            args.extend(["--mount",mount(file,target,readonly)])
        argv[argv.index(image):argv.index(image)] = args
        code,log = run_container(argv,image,command)
        if code:
            raise Refused(f"isolated assembly failed (exit {code}): "+log.decode(errors="replace")[-600:])
        result = json.loads(receipt.read_bytes())
        record = result["record"]
        if (record["base"]!=refs["refs/heads/"+binding["branch"]] or record["train"]!=packet["branch"]
                or result["exit"] not in (0,2)):
            raise Refused("assembled train record differs from the captured branch or base")
        ordered = receipt_candidates(packet, record["base"], refs.get("refs/heads/"+packet["branch"]))
        verify_members(ordered,record["included"])
        repo = folder/"source.git"
        git(repo,"-c","fetch.fsckObjects=true","fetch","--no-tags",product,"refs/process/assembled:refs/process/assembled")
        tip = git(repo,"rev-parse","refs/process/assembled^{commit}")
        if tip!=record["head"]:
            raise Refused("assembly bundle differs from its record")
        for commit in [record["base"],*(item["head"] for item in record["included"])]:
            git(repo,"merge-base","--is-ancestor",commit,tip)
        shutil.copyfile(product,bundle_out)
        return dict(result,refs=refs)
