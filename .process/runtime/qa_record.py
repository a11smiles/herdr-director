"""The QA record a Task's pull request description carries: rows and gates the QA analyst could only mark before the
pull request existed. The fixed token for such a row is PENDING-PUBLICATION in its result cell; wording an analyst used
before the token ("BLOCKED: hosted CI pending publication") is read as well. Once the Task is published and its hosted
checks have run, a row that still says so is a stale record, not a measurement."""
import re

TOKEN="PENDING-PUBLICATION"
OWN=re.compile(r"(?i)\b(?:pending|awaits?|awaiting|after)\s+(?:the\s+)?(?:publication|hosted)\b|\bhosted\b[^|]*\bpending\b")
ELSEWHERE=re.compile(r"(?i)#\d+|\b(?:owner|decision|subscription|environment|credentials?)\b")
SEPARATOR=re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")


def cells_of(line):
    line=line.strip()
    if not (line.startswith("|") and line.endswith("|")):
        return None
    return [cell.strip() for cell in line.strip("|").split("|")]


def rows_of(body):
    """(id, result cell, whole row) of every data row of every table of `body`, outside code fences, in order. The
    result cell is the column headed Result; a table without one has no rows here."""
    found,fenced,header,column=[],False,None,None
    lines=str(body or "").splitlines()
    for number,line in enumerate(lines):
        if line.strip().startswith("```"):
            fenced=not fenced
            header=None
            continue
        cells=None if fenced else cells_of(line)
        if cells is None:
            header=None
            continue
        if header is None:
            following=lines[number+1] if number+1<len(lines) else ""
            if SEPARATOR.match(following) and cells_of(following) is not None:
                header=cells
                column=next((i for i,cell in enumerate(cells) if cell.casefold()=="result"),None)
            continue
        if SEPARATOR.match(line):
            continue
        if column is not None and len(cells)>column and cells[0]:
            found.append((cells[0],cells[column],cells))
    return found


def stale_rows(body):
    """The ids (matrix row or gate) of the table rows of `body` whose result cell is PENDING-PUBLICATION, or BLOCKED for
    this pull request's own publication or hosted run, in the order they stand. A row blocked for another Task, an
    environment the project lacks or an owner decision is not stale."""
    found=[]
    for name,result,cells in rows_of(body):
        plain=re.sub(r"[*_`]","",result).strip()
        if plain.upper().startswith(TOKEN):
            found.append(name)
        elif plain.casefold().startswith("blocked"):
            reason=" ".join(cells[1:])
            if OWN.search(reason) and not ELSEWHERE.search(reason):
                found.append(name)
    return found


def names_file(text,files):
    """Whether `text` names a path of `files`, by its full path or by its file name."""
    for path in files:
        for name in {path,path.rsplit("/",1)[-1]}:
            if name and re.search(r"(?<![\w./-])"+re.escape(name)+r"(?![\w-])",text):
                return True
    return False


def about_the_record(findings,files):
    """Whether Not Ready findings are about the description's record: the host named the files of the diff and no
    finding names one of them. A diff the host does not name leaves the finding to its existing route."""
    return bool(findings) and files is not None and not any(names_file(str(text),files) for text in findings)


def changed_rows(old,new,named):
    """The ids of the rows other than `named` that differ between two records: a row whose cells changed, one that
    appeared and one that vanished, in the order of the earlier record and then the later."""
    before={name:cells for name,_,cells in rows_of(old)}
    after={name:cells for name,_,cells in rows_of(new)}
    order=[*before,*(name for name in after if name not in before)]
    return [name for name in order if name not in set(named) and before.get(name)!=after.get(name)]


def mentioned_rows(report,findings):
    """The ids of the rows of `report` that a finding names, as a whole word."""
    text="\n".join(str(entry) for entry in findings)
    return [name for name,_,_ in rows_of(report) if re.search(r"(?<![\w-])"+re.escape(name)+r"(?![\w-])",text)]


POST_PUBLICATION=("The pull request is published. For each row named below, record the measured result from correction.json: "
                  "PASS or FAIL with the evidence named there. Do not write PENDING-PUBLICATION or BLOCKED for a row whose "
                  "measurement is in the packet. Change no other row.")

REVIEWER_ROW=("A row or gate that says the delivery reviewer runs it after publication is not yours to measure: record it as "
              "REVIEWER in the result cell (run by the delivery reviewer at review time).")


def qa_instruction(rows,said):
    """What QA is told when the record comes back to it after publication: the post-publication text only."""
    text=POST_PUBLICATION+(" Rows: "+", ".join(rows)+"." if rows else "")
    if said:
        text+=" The delivery review's findings, word for word:\n"+"\n".join("- "+str(entry) for entry in said)+"\n"
    return text+" "+REVIEWER_ROW+" The measured packet is /run/process-grant/correction.json under measured."


def architect_instruction(pr,head,rows):
    """What the architect is told once QA has recorded the measured results: republish the description, head unchanged."""
    return (f"QA has recorded the measured results of the rows named below for head {str(head)[:12]} of PR #{pr} in the "
            "verified QA report. Republish the description of the pull request with that report as its QA record, on the "
            "same head, and change no other part of the description."+(" Rows: "+", ".join(rows)+"." if rows else ""))
