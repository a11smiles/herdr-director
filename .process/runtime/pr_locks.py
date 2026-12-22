"""One writer of a pull request's description at a time: a completion step or the metadata sweep, never both, and never one lock
for pull requests that have nothing to do with each other. No lock here is held across anything but the write of one pull request."""
import threading

_LOCKS, _GUARD = {}, threading.Lock()


def pr_lock(pr):
    with _GUARD:
        return _LOCKS.setdefault(str(pr), threading.RLock())
