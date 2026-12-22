"""The QA record a Task's pull request description carries: rows and gates the QA analyst could only mark before the
pull request existed. A row is settled when its result cell starts with PASS, FAIL, REVIEWER or EXEMPT; every other row of
a QA table (the matrix and the gates) waits for a measurement. The fixed token for a row that cannot be measured before
the pull request exists is PENDING-PUBLICATION. Once the Task is published and its hosted checks have run, a row that is
still unsettled is a stale record, not a measurement: it is found by this structure and never by what its text says."""
import re

TOKEN="PENDING-PUBLICATION"
SETTLED=("pass","fail","reviewer","exempt")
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


def row_id(cell):
    """The id of a row as its id cell writes it, without code or emphasis marks around it."""
    return cell.strip("`* ").strip()


def is_qa_table(header):
    """The tables of a QA record: the matrix (Row, with a Command column) and the gates (Gate)."""
    names=[plain(cell).casefold() for cell in header]
    return names[0]=="gate" or (names[0]=="row" and "command" in names)


def keyed_rows(body):
    """((id, n), result cell, whole row, in a QA table) of every data row of every table of `body` with a Result (or Status)
    column, outside code and comments, in order; n counts the rows of that id so far, so rows sharing an id stay apart."""
    found,header,column,seen=[],None,None,{}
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
        if column is not None and len(cells)>column and row_id(cells[0]):
            name=row_id(cells[0])
            seen[name]=seen.get(name,0)+1
            found.append(((name,seen[name]),cells[column],cells,is_qa_table(header)))
    return found


def rows_of(body):
    """(id, result cell, whole row) of every data row of every table of `body` with a Result (or Status) column."""
    return [(key[0],result,cells) for key,result,cells,_ in keyed_rows(body)]


def result_word(cell):
    """The first word of a result cell, without emphasis, in lower case."""
    match=re.match(r"[a-z]+",plain(cell).casefold())
    return match.group() if match else ""


def unsettled_rows(body):
    """The keys (id, n) of the rows of the QA tables of `body` whose result cell does not start with PASS, FAIL, REVIEWER or
    EXEMPT, in the order they stand."""
    return [key for key,result,_,qa in keyed_rows(body) if qa and result_word(result) not in SETTLED]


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
    return {key:cells for key,_,cells,_ in keyed_rows(report)}


def changed_rows(old,new,allowed):
    """The ids of the rows other than the `allowed` keys that differ between two records: a row whose cells changed, one that
    appeared and one that vanished, in the order of the earlier record and then the later."""
    before,after=positioned_rows(old),positioned_rows(new)
    allowed={tuple(key) for key in allowed}
    order=[*before,*(key for key in after if key not in before)]
    return list(dict.fromkeys(key[0] for key in order if key not in allowed and before.get(key)!=after.get(key)))


def mentions(text,name):
    """Whether `text` names the row `name` as a whole id, as written in its id cell. An id that is an ordinary word (build,
    lint) is named only as an id: in code marks or quotes, or after the word row or gate."""
    word=re.escape(name)
    if re.fullmatch(r"[a-z]+",name):
        return bool(re.search(r"[`\"'\u201c\u2018]"+word+r"[`\"'\u201d\u2019]|\b(?i:rows?|gates?)\s+"+word+r"(?![\w-])",text))
    return bool(re.search(r"(?<![\w-])"+word+r"(?![\w-])",text))


def mentioned_rows(report,findings):
    """The ids of the rows of `report` that a finding names."""
    text="\n".join(str(entry) for entry in findings)
    return list(dict.fromkeys(name for name,_,_ in rows_of(report) if mentions(text,name)))


def changeable_rows(report,findings):
    """The keys of the rows QA may change in `report`: the unsettled ones, and every row a finding names (a FAIL row only
    when one does)."""
    named=set(mentioned_rows(report,findings))
    return list(dict.fromkeys([*unsettled_rows(report),*(key for key,_,_,_ in keyed_rows(report) if key[0] in named)]))


def refresh_problems(finding,new,notes):
    """What is wrong with the record QA wrote back for a stale-record finding, or None: it changed a row it was not asked to,
    left a row unsettled that the packet measured or without a reason, or named a reason for a row it did not leave. QA
    names why it could not measure a row in `notes`, a list of {"row","reason"}."""
    other=changed_rows(finding["report"],new,finding.get("changeable") or [])
    if other:
        return ("the refreshed QA record changed rows it was not asked to update: "+", ".join(other)
                +". Update only "+", ".join(finding["rows"])+" and leave every other row as it was.")
    if notes is None:
        notes=[]
    if not isinstance(notes,list) or any(not isinstance(note,dict) or set(note)!={"row","reason"} or not isinstance(note["row"],str)
                                         or not isinstance(note["reason"],str) or not note["reason"].strip() for note in notes):
        return 'unmeasured must be a list of {"row": <id>, "reason": <why the process measured nothing for it>}'
    asked={tuple(key) for key in finding.get("unsettled") or []}
    left=[key[0] for key in unsettled_rows(new) if key in asked]
    named=[note["row"] for note in notes]
    measured={row for gate in (finding.get("measured") or {}).get("gates",[]) for row in gate.get("rows",[])}
    stray=[row for row in named if row not in left]
    if stray:
        return "unmeasured names "+", ".join(stray)+", not left unsettled in the record"
    answered=[row for row in dict.fromkeys(named) if row in measured]
    if answered:
        return ("the record leaves "+", ".join(answered)+" unsettled, but the packet measured it: record its PASS or FAIL "
                "with the evidence from correction.json")
    silent=[row for row in dict.fromkeys(left) if row not in named]
    if silent:
        return ("the record leaves "+", ".join(silent)+" unsettled without a reason: record the packet's result, REVIEWER, or "
                'name the row and why nothing was measured for it in unmeasured')
    return None


POST_PUBLICATION=("The pull request is published. The rows named below are the rows of the record that are not settled (their result "
                  "cell is not PASS, FAIL, REVIEWER or EXEMPT) and the rows the delivery review's findings name; change only those rows. "
                  "For each: record the result the process measured, PASS or FAIL with the evidence named in correction.json under "
                  "measured; or REVIEWER when the row's own text says the delivery reviewer runs it; or, when the packet holds no "
                  "measurement for the row, leave it as it is and name the row and the reason in an `unmeasured` list of your settle JSON "
                  '([{"row":<id>,"reason":<why>}]). A row the packet measured is never left unsettled.')

REVIEWER_ROW=("A row or gate that says the delivery reviewer runs it after publication is not yours to measure: record it as "
              "REVIEWER in the result cell (run by the delivery reviewer at review time).")


def qa_instruction(rows,said,measured=None):
    """What QA is told when the record comes back to it after publication: the post-publication text only."""
    text=POST_PUBLICATION+(" Rows: "+", ".join(rows)+"." if rows else "")
    for row in (measured or {}).get("unmeasured",[]):
        text+=f" {row} is not measured by the process: leave this row's result as it is and name it in your receipt."
    if said:
        text+=" The delivery review's findings, word for word:\n"+"\n".join("- "+str(entry) for entry in said)+"\n"
    return text+" "+REVIEWER_ROW+" The measured packet is /run/process-grant/correction.json under measured."


def architect_instruction(pr,head,rows):
    """What the architect is told once QA has recorded the measured results: republish the description, head unchanged."""
    return (f"QA has recorded the measured results of the rows named below for head {str(head)[:12]} of PR #{pr} in the "
            "verified QA report. Republish the description of the pull request with that report as its QA record, on the "
            "same head, and change no other part of the description."+(" Rows: "+", ".join(rows)+"." if rows else ""))
