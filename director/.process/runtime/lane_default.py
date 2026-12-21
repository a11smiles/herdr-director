"""A Task body written without a valid Lane line gets the default lane, as a Task found without one does
(places.keep_lanes): the owner's dirty backlog is dealt with and the work moves forward, never refused for it."""
import re

DEFAULT="Standard"
LANES=("Trivial","Standard","High")
LINE=re.compile(r"(?m)^[ \t]*(?:[-*][ \t]+)?Lane:[ \t]*([A-Za-z]+)[^\n]*\n?")
PARENT=re.compile(r"(?m)^([ \t]*(?:[-*][ \t]+)?Parent:[^\n]*)\n")


def with_lane(body):
    """The body with exactly one valid Lane line: one valid line is kept as it is; none, several or an invalid one
    become one line (the first valid one, else `- Lane: Standard`) placed after the Parent line (or under the Context heading)."""
    if not isinstance(body,str):
        return body
    found=LINE.findall(body)
    if len(found)==1 and found[0] in LANES:
        return body
    # Written data is not discarded for a default: of several lines the first valid one stays, Standard only when none is valid.
    keep=next((name for name in found if name in LANES),DEFAULT)
    cleaned=LINE.sub("",body)
    line=f"- Lane: {keep}\n"
    placed=PARENT.sub(lambda m:m.group(1)+"\n"+line,cleaned,count=1)
    if placed!=cleaned:
        return placed
    heading=re.search(r"(?m)^### Context[ \t]*\n(?:[ \t]*\n)?",cleaned)
    if heading:
        return cleaned[:heading.end()]+line+cleaned[heading.end():]
    return body
