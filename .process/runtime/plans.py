"""Store the exact plan reviewed by Codex and enforce its approved path list."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import tempfile

from .dispatch import Refused

SCOPE_ITEM = r"- `([^`]+)`"
# The one line a `## Scope` section holds in place of its paths when the plan changes no repository file.
NO_CHANGE = r"No repository change: (\S.*)"


def no_change(text):
    """The reason a plan gives for changing no repository file, or None when its `## Scope` lists paths. The
    declaration is the section's only line: a plan never declares it beside a path."""
    lines,scope=[],False
    for line in text.splitlines():
        heading=re.match(r"^#{1,2}\s+(.*)$",line)
        if heading:
            scope=heading.group(1).strip()=="Scope"
        elif scope and line.strip():
            lines.append(re.sub(r"^\s*>+","",line).rstrip())
    found=re.fullmatch(NO_CHANGE,lines[0]) if len(lines)==1 else None
    return found.group(1).strip() if found else None


def review_contract(text,baseline):
    """Keep the registered reference set independent of the revision's three representations."""
    marker="```process-review-contract"
    lines=text.splitlines()
    positions=[n for n,line in enumerate(lines) if line.strip()==marker]
    if not positions and baseline is None:
        return None
    if len(positions)!=1:
        raise Refused("retain the single registered review contract")
    first=positions[0]+1
    def distinct(pairs):
        result=dict(pairs)
        if len(result)!=len(pairs):
            raise Refused("duplicate review contract entry")
        return result
    try:
        end=lines.index("```",first)
        contract=json.loads("\n".join(lines[first:end]),object_pairs_hook=distinct)
    except ValueError as exc:
        raise Refused("invalid review contract JSON block") from exc
    if not isinstance(contract,dict) or set(contract)!={"expected","producer","rendered","consumer"}:
        raise Refused("declare the reference set and its three representations")
    expected=contract["expected"]
    if (not isinstance(expected,list) or not expected or not all(isinstance(name,str) and name.strip() for name in expected)
            or len(set(expected))!=len(expected)):
        raise Refused("expected output must enumerate distinct entries")
    names=sorted(expected)
    if baseline is not None and names!=baseline:
        raise Refused("reference set differs from the signed baseline")
    for role in ("producer","rendered","consumer"):
        values=contract[role]
        if not isinstance(values,dict) or sorted(values)!=names or not all(isinstance(v,str) and v.strip() for v in values.values()):
            raise Refused(f"{role} must cover the complete reference set")
        if values!=contract["producer"]:
            raise Refused(f"{role} disagrees with the producer")
    return names


def review_index(text,criteria):
    """Point the reviewer to the authored work and its shared definitions without copying inventories."""
    scope=extract_scope(text,criteria)
    lines=text.splitlines()
    sections=[]
    for n,line in enumerate(lines,1):
        heading=re.fullmatch(r"#{1,2}\s+(.+?)\s*",line)
        if heading:
            if sections:
                sections[-1]["end"]=n-1
            sections.append(dict(title=heading[1],start=n,end=len(lines)))
    definitions=[s for s in sections if not re.match(r"Criterion\s+\d+",s["title"],re.I) and s["title"]!="Scope"]
    for parent in definitions.copy():
        nested=[]
        for n in range(parent["start"]+1,parent["end"]+1):
            heading=re.fullmatch(r"###\s+(.+?)\s*",lines[n-1])
            if heading:
                if nested:
                    nested[-1]["end"]=n-1
                nested.append(dict(title=heading[1],start=n,end=parent["end"]))
        definitions.extend(nested)
    rows=[]
    for n,criterion in enumerate(criteria,1):
        section=next(s for s in sections if re.match(rf"Criterion\s+{n}(?!\d)",s["title"]))
        body="\n".join(lines[section["start"]:section["end"]])
        refs=[]
        for definition in definitions:
            title=definition["title"]
            anchor="#"+re.sub(r"[^\w-]","",title.lower().replace(" ","-"))
            operation=re.match(r"([A-Za-z][\w-]*-\d+):",title)
            if title in body or anchor in body or (operation and re.search(r"(?<![\w-])"+re.escape(operation[1])+r"(?![\w-])",body)):
                refs.append(title)
        rows.append(dict(number=n,criterion=criterion,firstLine=section["start"],lastLine=section["end"],definitions=refs))
    paths=next(s for s in sections if s["title"]=="Scope")
    return dict(criteria=rows,definitions=definitions,scope=dict(firstLine=paths["start"],lastLine=paths["end"],pathCount=len(scope)))


def extract_scope(text, criteria):
    sections = {}
    section = None
    for line in text.splitlines():
        heading = re.match(r"^#{1,2}\s+(.*)$",line)
        if heading:
            section = heading.group(1).strip()
            if section in sections:
                raise Refused("duplicate plan section")
            sections[section] = []
        elif section is not None:
            sections[section].append(re.sub(r"^\s*>+", "", line))
    for number, criterion in enumerate(criteria, 1):
        matches = [lines for name, lines in sections.items()
                   if re.match(rf"Criterion\s+{number}(?!\d)",name)]
        quote = " ".join(criterion.split())
        if len(matches) != 1:
            raise Refused(f"missing or ambiguous Criterion {number}")
        body = " ".join(" ".join(matches[0]).split())
        if quote not in body or not body.replace(quote,"").strip(" \"'`*_-“”"):
            raise Refused(f"Criterion {number} needs the written criterion and planned work")
    paths = set()
    if no_change(text) is not None:
        return []
    for line in sections.get("Scope", []):
        if not line.strip():
            continue
        item = re.fullmatch(SCOPE_ITEM,line.rstrip())
        if not item:
            raise Refused("malformed plan scope")
        name = item.group(1)
        path = PurePosixPath(name)
        if (str(path) != name or path.is_absolute() or name == "." or name != name.strip()
                or any(p.casefold() in {".git",".."} for p in path.parts)):
            raise Refused("scope must name repository-relative files")
        paths.add(name)
    if not paths:
        raise Refused("missing plan scope")
    return sorted(paths)


def save_plan(root, text, criteria):
    if not isinstance(text,str) or not 0 < len(text.encode()) <= 100000:
        raise Refused("invalid plan length")
    paths = extract_scope(text, criteria)
    return save_bytes(root,text.encode()), paths


def save_bytes(root, data):
    root = Path(root)
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    if root.is_symlink() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise Refused("evidence archive must be owner-private")
    digest = hashlib.sha256(data).hexdigest()
    with tempfile.NamedTemporaryFile(dir=root,delete=False) as file:
        tmp = Path(file.name)
        try:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
            os.replace(tmp,root/digest)
        finally:
            tmp.unlink(missing_ok=True)
    return digest


def read_plan(root, digest):
    if not isinstance(digest,str) or not re.fullmatch("[a-f0-9]{64}",digest):
        raise Refused("invalid plan digest")
    from .dispatch import Unreadable
    try:
        data = (Path(root)/digest).read_bytes()
    except FileNotFoundError:
        raise  # a file that is not there is a record that is missing, not a read that failed
    except OSError:
        raise Unreadable("stored plan cannot be read now") from None
    if hashlib.sha256(data).hexdigest() != digest:
        # Bytes that are not the reviewed bytes are a read that went wrong until a later read says otherwise.
        raise Unreadable("stored plan differs from reviewed bytes")
    return data
