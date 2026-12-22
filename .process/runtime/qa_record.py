"""The QA record a Task's pull request description carries: rows and gates the QA analyst could only mark BLOCKED
before the pull request existed ("hosted CI pending publication", "awaits hosted CI"). Once the Task is published
and its hosted checks have run, a row that still says so is a stale record, not a measurement."""
import re

PENDING=re.compile(r"(?i)\b(?:pending|awaits?|awaiting)\s+(?:publication|hosted)\b|\bhosted\b[^|]*\bpending\b")


def stale_rows(body):
    """The ids (matrix row or gate) of the table rows of `body` whose result is BLOCKED for a publication or hosted
    run that is pending, in the order they stand."""
    found=[]
    for line in str(body or "").splitlines():
        line=line.strip()
        if not (line.startswith("|") and line.endswith("|")):
            continue
        cells=[cell.strip() for cell in line.strip("|").split("|")]
        if cells and cells[0] and any(cell.startswith("BLOCKED") for cell in cells[1:]) and PENDING.search(line):
            found.append(cells[0])
    return found
