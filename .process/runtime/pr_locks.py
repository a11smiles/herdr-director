"""One writer of a pull request's description at a time: a completion step, a security publication or the metadata sweep, never two
at once, and never one lock for pull requests that have nothing to do with each other. The lock is held only across the write
(and the check that precedes it), never across a read, a clone or a measurement."""
import threading
from contextlib import contextmanager

_LOCKS, _GUARD = {}, threading.Lock()
# Seconds a writer waits for the pull request before it gives up this pass (the step is tried again next pass): a worker
# that hung inside its write must not hold every other writer of the pull request for ever.
WRITE_WAIT = 60


class PullBusy(RuntimeError):
    """The pull request is being written by another worker past WRITE_WAIT."""


def pr_lock(pr):
    with _GUARD:
        return _LOCKS.setdefault(str(pr), threading.RLock())


_WAITED = threading.local()


def waited(reset=False):
    """Seconds this thread has waited for pull request locks since it was last reset (a step says what it waited for)."""
    found = getattr(_WAITED, "seconds", 0.0)
    if reset:
        _WAITED.seconds = 0.0
    return found


@contextmanager
def pr_write(pr):
    import time
    lock = pr_lock(pr)
    asked = time.monotonic()
    got = lock.acquire(timeout=WRITE_WAIT)
    _WAITED.seconds = getattr(_WAITED, "seconds", 0.0) + time.monotonic() - asked
    if not got:
        raise PullBusy(f"pull request #{pr} is being written by another worker; this step is tried again next pass")
    try:
        yield
    finally:
        lock.release()
