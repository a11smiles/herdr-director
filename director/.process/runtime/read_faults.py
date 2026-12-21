"""A read or a transport that fails once is retried on the next pass and counted against nothing.

A failure of a read (a terminal listing, a hosted answer, a file, the journal) is never evidence about the Task it was
made for. The code that reads catches it per Task or row, leaves the Task as it was, and calls `note` here: the fault is
said only once it has lasted QUIET seconds, again when its words change or every REPEAT seconds, and `clear` ends it."""
import sys
import time

QUIET = 300
REPEAT = 1800


def note(owner, key, error, *, clock=time.monotonic, out=None):
    """Record one failed read under `key` (kept on `owner`). True when it was said now."""
    from .seat_yield import fault
    words = fault(error)
    seen = owner.__dict__.setdefault("readFaults", {})
    now = clock()
    first, said, last = seen.get(key, (now, None, None))
    if last != words:
        first, said = now, None
    seen[key] = (first, said, words)
    if now - first < QUIET or (said is not None and now - said < REPEAT):
        return False
    seen[key] = (first, now, words)
    (out or (lambda text: print(text, file=sys.stderr, flush=True)))(
        f"{key} fault: {words}; it is read again every pass and nothing is counted against the Task")
    return True


def clear(owner, key):
    owner.__dict__.get("readFaults", {}).pop(key, None)
