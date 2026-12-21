"""Read the project's own delivery-exemption decision at one exact PR head."""
from pathlib import Path
import os
import subprocess
import re
import tempfile

from .delivery import SHA
from .dispatch import Refused
from .launch_argv import argv_for


def verifier_path(binding):
    train = binding["project"].get("train",{})
    verifier = train.get("exemptionVerifier")
    if verifier is None and "exemptionCheck" not in train:
        return None
    # Older project configurations declared the parser and shipped this skill entry point.
    if verifier is None and train.get("exemptionCheck") == ".claude/scripts/delivery_check.py":
        verifier = ".claude/scripts/record-exemption.sh"
    if verifier == "@process":
        program = Path(__file__).resolve().parents[1] / "scripts/record-exemption.sh"
        if program.resolve() != program or not program.is_file():
            raise Refused("missing or invalid installed delivery exemption verifier")
        return program
    if not isinstance(verifier,str) or not verifier or Path(verifier).is_absolute() or ".." in Path(verifier).parts:
        raise Refused("missing or invalid project delivery exemption verifier")
    root = Path(binding["root"]).resolve(strict=True)
    program = (root/verifier).resolve(strict=True)
    if not program.is_relative_to(root):
        raise Refused("exemption verifier escaped the default-branch checkout")
    return program


def review_exemptions(binding,pr,head):
    program = verifier_path(binding)
    if program is None:
        return dict(required=False)
    if type(pr) is not int or pr < 1 or not SHA.fullmatch(head):
        raise Refused("delivery exemption verification requires an exact PR head")
    root = Path(binding["root"])
    reply = subprocess.run([*argv_for(program),"verify-train",str(pr)],cwd=root,
                           env=dict(os.environ,PROCESS_PROJECT_ROOT=str(root)),capture_output=True,
                           stdin=subprocess.DEVNULL,text=True,timeout=300)
    lines = reply.stdout.splitlines()
    expected = {0:[f"verify-train: include: #{pr}@{head}","verify-train: 1 joined, 0 dropped, 0 errors"],
                2:["verify-train: include: none","verify-train: 0 joined, 1 dropped, 0 errors"]}
    if reply.returncode not in expected or lines[-2:] != expected[reply.returncode]:
        raise Refused("delivery exemption verifier did not confirm the requested PR result")
    return dict(required=True,eligible=reply.returncode == 0,report=reply.stdout)


def screen_train(binding,branch,prs,lock,*,run=subprocess.run):
    """Use the project's idempotent train writer and retain the complete exemption report."""
    program = verifier_path(binding)
    if program is None:
        return dict(joined=prs,report=None)
    expected = {row["pr"]:row["head"] for row in prs}
    with tempfile.TemporaryDirectory(prefix="train-screen-") as tmp:
        report = Path(tmp)/"exemptions.md"
        result = run([*argv_for(program),"verify-train",*(str(pr) for pr in expected),"--apply","--train",branch,"--report",report],
                     cwd=binding["root"],env=dict(os.environ,PROCESS_PROJECT_ROOT=binding["root"],TMPDIR=tmp),
                     pass_fds=(lock,),stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=900)
        lines = result.stdout.splitlines()
        if result.returncode not in (0,2) or len(lines)<2 or not report.is_file():
            raise Refused(f"train exemption report incomplete (exit {result.returncode})")
        prefix = "verify-train: include: "
        if not lines[-2].startswith(prefix):
            raise Refused("missing verified train include list")
        tokens = lines[-2][len(prefix):]
        joined = []
        for term in [] if tokens=="none" else tokens.split():
            match = re.fullmatch(r"#([1-9][0-9]*)@([0-9a-f]{40})",term)
            if not match or expected.get(int(match[1]))!=match[2]:
                raise Refused("exemption verifier returned a moved or unselected head")
            joined.append(dict(pr=int(match[1]),head=match[2]))
        if (len(joined)!=len({row["pr"] for row in joined}) or
                lines[-1]!=f"verify-train: {len(joined)} joined, {len(expected)-len(joined)} dropped, 0 errors"
                or (result.returncode==0)!=(len(expected)==len(joined))):
            raise Refused("exemption verifier totals disagree")
        return dict(joined=joined,report=report.read_text())
