"""A read or a transport that fails is retried on the next pass and counted against nothing, for a bound.

A failure of a read (a terminal listing, a hosted answer, a file, the journal) says nothing about the Task it was made
for, so the code that reads leaves the Task as it was and asks `hold` whether to keep retrying. The same failure (same
site, same words) standing for BOUND seconds is no longer transient: `hold` says it once as a process defect, naming
the site and the error, and returns False, and the caller runs the judgement it ran before reads were retried. A
success calls `clear`, which resets the count. The counts live on the service object (`owner`), which belongs to one
project, or on the per-project holder of `holder`; nothing is written to the journal."""
import sys
import time

BOUND = 300
REPEAT = 1800
_HOLDERS = {}


class _Holder:
    def __init__(self, project):
        self.cfg = dict(project=project)


def holder(project):
    """The object that keeps the counts of a project's sites that have no service object of their own."""
    return _HOLDERS.setdefault(project, _Holder(project))


def key_of(owner, site, issue):
    return ((getattr(owner, "cfg", None) or {}).get("project"), site, issue)


def hold(owner, site, error, *, issue=None, bound=BOUND, clock=None, out=None):
    """Record one failed read at `site`. True while it is still within its bound (retry, judge nothing); False once the
    same failure has stood for `bound` seconds, after saying it once as a process defect."""
    from .seat_yield import fault
    words = fault(error)
    seen = owner.__dict__.setdefault("readFaults", {})
    key = key_of(owner, site, issue)
    now = (clock or time.monotonic)()
    first, said, last = seen.get(key, (now, None, None))
    if last != words:
        first, said = now, None
    seen[key] = (first, said, words)
    if now - first < bound:
        return True
    if said is None or now - said >= REPEAT:
        seen[key] = (first, now, words)
        (out or (lambda text: print(text, file=sys.stderr, flush=True)))(
            f"{site}{'' if issue is None else f' of #{issue}'} process defect: {words}; the same failure has stood for "
            f"{int(now - first) // 60} minutes, so it is no longer treated as the host failing")
    return False


def clear(owner, site, issue=None):
    owner.__dict__.get("readFaults", {}).pop(key_of(owner, site, issue), None)
