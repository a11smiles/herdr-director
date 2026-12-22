"""The QA record a Task's pull request description carries: rows and gates the QA analyst could only mark before the
pull request existed. The fixed token for such a row is PENDING-PUBLICATION in its result cell; wording an analyst used
before the token ("BLOCKED: hosted CI pending publication") is read as well. Once the Task is published and its hosted
checks have run, a row that still says so is a stale record, not a measurement."""
import re

TOKEN="PENDING-PUBLICATION"
# A row waiting for this pull request's publication says so in so many words; one waiting for "hosted" work or CI may be
# waiting for an environment the project lacks, which is not a stale record.
PUBLISHED=re.compile(r"(?i)\b(?:pending|awaits?|awaiting|after|until|before)\s+(?:the\s+)?(?:pull request\s+|pr\s+)?publication\b"
                     r"|\bnot\s+yet\s+(?:been\s+)?published\b|\bunpublished\b")
HOSTED=re.compile(r"(?i)\b(?:pending|awaits?|awaiting|after)\s+(?:the\s+)?hosted\b|\bhosted\b[^|]*\bpending\b"
                  r"|\b(?:pending|awaits?|awaiting)\s+(?:the\s+)?(?:ci|checks|run)\b")
ELSEWHERE=re.compile(r"(?i)\b(?:owner|decision|subscription|credentials?)\b")
ENVIRONMENT=re.compile(r"(?i)\benvironment\b")
TASK=re.compile(r"#(\d+)")
SEPARATOR=re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")


def cells_of(line):
    """The cells of a table line, or None for any other line. An escaped pipe stays in its cell."""
    line=line.strip()
    if not (line.startswith("|") and line.endswith("|")) or len(line)<2:
        return None
    return [cell.strip() for cell in re.split(r"(?<!\\)\|",line[1:-1])]


FENCE=re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def uncommented(line,inside):
    """(the text of `line` outside HTML comments, whether a comment is still open at its end)."""
    kept,position=[],0
    while True:
        if inside:
            end=line.find("-->",position)
            if end<0:
                return "".join(kept),True
            position,inside=end+3,False
        else:
            start=line.find("<!--",position)
            if start<0:
                kept.append(line[position:])
                return "".join(kept),False
            kept.append(line[position:start])
            position,inside=start+4,True


def literal_lines(body):
    """The (number, line) pairs of `body` that Markdown reads as text: not inside a fence (three or more backticks or
    tildes, closed by as many or more), an HTML comment (wherever it opens and closes) or an indented code block."""
    fence,comment=None,False
    for number,line in enumerate(str(body or "").splitlines()):
        if fence:
            closing=FENCE.match(line)
            if closing and closing.group(1)[0]==fence[0] and len(closing.group(1))>=len(fence) and not closing.group(2).strip():
                fence=None
            yield number,None
            continue
        text,comment=uncommented(line,comment)
        opening=FENCE.match(text)
        if opening and not (opening.group(1)[0]=="`" and "`" in opening.group(2)):
            fence=opening.group(1)
            yield number,None
        elif text.startswith(("    ","\t")) or (line.strip() and not text.strip()):
            yield number,None
        else:
            yield number,text


def plain(cell):
    """A cell without its emphasis or code marks."""
    return re.sub(r"[*_`]","",cell).strip()


def rows_of(body):
    """(id, result cell, whole row) of every data row of every table of `body`, outside code and comments, in order. The
    result cell is the column headed Result (or Status); a table without one has no rows here."""
    found,header,column=[],None,None
    visible=list(literal_lines(body))
    for number,line in visible:
        cells=cells_of(line) if line is not None else None
        if cells is None:
            header=None
            continue
        if header is None:
            following=visible[number+1][1] if number+1<len(visible) else None
            if following is not None and SEPARATOR.match(following) and cells_of(following) is not None:
                header=cells
                column=next((i for i,cell in enumerate(cells) if plain(cell).casefold() in ("result","status")),None)
            continue
        if SEPARATOR.match(line):
            continue
        if column is not None and len(cells)>column and cells[0]:
            found.append((cells[0],cells[column],cells))
    return found


def waits_for_own_publication(reason,pr=None):
    """Whether the reason a row is blocked is this pull request's own publication or hosted run: not another Task (a #N
    that is not this pull request), an owner decision, or an environment or access the project lacks."""
    if ELSEWHERE.search(reason) or any(int(number)!=pr for number in TASK.findall(reason)):
        return False
    return bool(PUBLISHED.search(reason) or (HOSTED.search(reason) and not ENVIRONMENT.search(reason)))


def stale_rows(body,pr=None):
    """The ids (matrix row or gate) of the table rows of `body` whose result cell is PENDING-PUBLICATION, or BLOCKED for
    this pull request's own publication or hosted run, in the order they stand. A row blocked for another Task, an
    environment the project lacks or an owner decision is not stale."""
    found=[]
    for name,result,cells in rows_of(body):
        plain=re.sub(r"[*_`]","",result).strip()
        if plain.upper().startswith(TOKEN):
            found.append(name)
        elif plain.casefold().startswith("blocked"):
            if waits_for_own_publication(" ".join(cells[1:]),pr):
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


def positioned_rows(report):
    """The rows of `report` keyed by id and by which row of that id it is, so two rows sharing an id stay two."""
    seen,found={},{}
    for name,_,cells in rows_of(report):
        seen[name]=seen.get(name,0)+1
        found[(name,seen[name])]=cells
    return found


def changed_rows(old,new,named):
    """The ids of the rows other than `named` that differ between two records: a row whose cells changed, one that
    appeared and one that vanished, in the order of the earlier record and then the later. Rows that share an id are
    compared one by one."""
    before,after=positioned_rows(old),positioned_rows(new)
    order=[*before,*(key for key in after if key not in before)]
    return list(dict.fromkeys(key[0] for key in order if key[0] not in set(named) and before.get(key)!=after.get(key)))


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
