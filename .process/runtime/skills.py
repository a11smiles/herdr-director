"""Select on-demand skill guidance from installed process and explicit project roots."""
from pathlib import Path
import re
import shutil
import subprocess
from .dispatch import Refused

STAGE_SKILLS = {
    "director": ("requirement-selection", "questions", "plan-tracking"),
    "refinement": ("plan-approval", "plan-tracking", "requirements-clarification"),
    "plan": ("plan-approval",),
    "development": ("plan-tracking",),
    "conformance": (),
    "qa": ("pr-metadata",),
    "completion": ("pr-metadata", "record-exemption"),
    "backlog-filing": ("backlog-management","requirement-selection"),
    "question-sweep": ("questions",),
    "coaching": ("team-performance-review",),
    "requirement-review": ("requirement-selection","questions"),
    "requirement-acceptance": ("requirement-selection",),
    "prior-work-review": ("requirement-selection",),
    "iteration-conflict-review": ("requirement-selection",),
    "governor": ("questions",),
    "security": ("pr-metadata",),
    "delivery-review": ("pr-metadata", "record-exemption"),
    "train-provenance": ("provenance-check","pr-metadata", "record-exemption"),
    "promotion-provenance": ("provenance-check","pr-metadata", "record-exemption"),
    "principal-review": ("pr-metadata",),
}


def assigned_context(release,checkout,role,skills,criterion):
    if not isinstance(criterion,str) or not criterion.strip():
        raise Refused("written criterion required")
    release=Path(release).resolve(strict=True)
    checkout=Path(checkout).resolve(strict=True)
    def local(root,relative):
        target=(root/relative).resolve(strict=True)
        if not target.is_relative_to(root) or not target.is_file():raise Refused("guide escaped configured root")
        return str(target)
    if role not in {"director","worker","governor"}:raise Refused("unknown operating role")
    if not isinstance(skills,(list,tuple)) or len(skills)>8 or not all(
        isinstance(s,str) and re.fullmatch("[a-z][a-z0-9-]{0,63}",s) for s in skills
    ):raise Refused("invalid skill assignment")
    docs=[local(release,"guide/herdr.md"),local(release,"guide/"+role+".md")]
    for name in dict.fromkeys(skills):
        docs.append(local(release,"skills/"+name+"/SKILL.md"))
    return {"role":role,"writtenRequirement":criterion,"instructions":docs,
            "projectConfig":local(checkout,".process/project.json")}


def herdr_guidance(folder, role, stage):
    """Prepare read-only manuals for a managed terminal without exposing the host control socket."""
    if role not in {"director","worker","governor"} or stage not in STAGE_SKILLS:
        raise Refused("invalid Herdr guidance role")
    folder = Path(folder)
    folder.mkdir(mode=0o755)
    guides = Path(__file__).resolve().parents[1]/"guide"
    for name in ("herdr",role):
        shutil.copyfile(guides/(name+".md"),folder/(name+".md"))
    shutil.copytree(guides,folder/"guide")
    for source in (guides.parent/"adapters").rglob("*.md"):
        target = folder/source.relative_to(guides.parent)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source,target)
    for name in STAGE_SKILLS[stage]:
        shutil.copyfile(guides.parent/"skills"/name/"SKILL.md",folder/("skill-"+name+".md"))
    for manual in sorted((guides.parent/"skills").glob("*/SKILL.md")):
        target=folder/"skills"/manual.parent.name/"SKILL.md"
        target.parent.mkdir(parents=True)
        shutil.copyfile(manual,target)
    for group in ("templates","definitions","roles","workflows"):
        shutil.copytree(guides.parent/group,folder/group)
    for name in ("pr-metadata-rubric.md","security-review.md"):
        shutil.copyfile(guides.parent/name,folder/name)
    for program in ("hc","herdr-app"):
        result = subprocess.run([program,"--skill"],stdin=subprocess.DEVNULL,capture_output=True,timeout=15)
        if result.returncode or not result.stdout.startswith(b"# ") or len(result.stdout) > 262144:
            raise Refused("unable to read the installed "+program+" capabilities")
        (folder/(program+".md")).write_bytes(result.stdout)
    for file in folder.rglob("*"):
        if file.is_file():
            file.chmod(0o444)
    folder.chmod(0o755)
