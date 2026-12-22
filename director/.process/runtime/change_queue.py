"""One writer for the journal's changes to a Task's rows: workers submit, one sequencer applies in order and appends once.

A worker does its slow work (GitHub reads, git, a measurement) in parallel, then submits a change: a check of the Task's rows
as they are when the change is applied, and a patch that touches only those rows. The sequencer takes what has arrived, reads
the head once, applies each change in arrival order (a change whose check refuses fails alone, with its error, for its worker
to measure again), and appends once for the batch. Nothing is acknowledged before the append has succeeded. A write by another
process moves the head between the read and the append: the sequencer reads again and applies the same batch in the same order,
asking every check again, up to `tries`, and then fails every change of the batch with the Conflict. Workers never meet each
other's conflicts and a slow Task never holds the writer, because its slow work happens before it submits."""
import copy
import queue as _queue
import sys
import threading
import time
from concurrent.futures import Future

from .journal import Conflict

WINDOW = 0.05   # seconds the sequencer waits after the first change for others to arrive: a change waits well under a second
TRIES = 12
IDLE = 2.0   # seconds with nothing to write after which the sequencer's thread ends (the next change starts another)
PAUSE = 0.05


class QueueClosed(RuntimeError):
    pass


class WriterHeld(QueueClosed):
    """A thread that holds the journal's writer lock submitted a change: the sequencer's thread would wait on that lock for the
    holder's whole hold, so a holder writes directly (never queues)."""


class ChangeQueue:
    def __init__(self, store, *, window=None, tries=None, pause=None):
        self.store = store
        self.window, self.tries, self.pause = (WINDOW if window is None else window, TRIES if tries is None else tries,
                                               PAUSE if pause is None else pause)
        self.items = _queue.Queue()
        self.lock = threading.Lock()
        self.thread = None
        self.closed = False
        self.held = []

    def submit(self, key, check, patch):
        """Queue one change; the future resolves with the committed head, or fails with why it was not committed."""
        from .journal import holding
        if holding():
            raise WriterHeld("this thread holds the journal's writer lock: its change is written directly, never queued behind it")
        future = Future()
        with self.lock:
            if self.closed:
                raise QueueClosed("the journal's change queue is closed")
            self.items.put((str(key), check, patch, future))
            if not self.thread or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._run, name="journal-sequencer", daemon=True)
                self.thread.start()
        return future

    def close(self):
        """Fail what is still queued, explicitly, and refuse new changes."""
        with self.lock:
            self.closed = True
        self.items.put(None)
        thread = self.thread
        if thread and thread is not threading.current_thread():
            thread.join(10)
        self._fail(self._drain(), QueueClosed("the journal's change queue was closed before the change was written"))

    def _drain(self):
        found = []
        while True:
            try:
                row = self.items.get_nowait()
            except _queue.Empty:
                return found
            if row is not None:
                found.append(row)

    @staticmethod
    def _fail(rows, error):
        for _, _, _, future in rows:
            if not future.done():
                future.set_exception(error)

    def _run(self):
        try:
            while True:
                try:
                    row = self.items.get(timeout=IDLE)
                except _queue.Empty:
                    with self.lock:
                        if self.items.empty():
                            self.thread = None   # nothing to write: no thread stays behind
                            return
                    continue
                if row is None or self.closed:
                    if row is not None:
                        self._fail([row], QueueClosed("the journal's change queue was closed before the change was written"))
                    return
                batch, deadline = [row], time.monotonic()+self.window
                while time.monotonic() < deadline:
                    try:
                        more = self.items.get(timeout=max(deadline-time.monotonic(), 0))
                    except _queue.Empty:
                        break
                    if more is None:
                        self.items.put(None)
                        break
                    batch.append(more)
                self.held = batch
                self._commit(batch)
                self.held = []
        except BaseException as error:
            # A sequencer that dies leaves nothing hanging: what it held and what is queued fail loudly, and the next
            # submit starts another.
            from .seat_yield import fault
            print(f"Journal sequencer died: {fault(error)} {str(error)[:200]}",file=sys.stderr,flush=True)
            with self.lock:
                # A change submitted from here on finds no thread and starts another; one queued before is drained below.
                self.thread = None
            rows = self.held+self._drain()
            self._fail(rows, RuntimeError(f"the journal sequencer died before the change was written: {error}"))
            self.held = []

    def _commit(self, batch, *, alone=False):
        failure = None
        for attempt in range(self.tries):
            try:
                tip, live = self.store.read()
            except Exception as error:
                # A read that failed once is asked again; only one that keeps failing fails the batch.
                failure = error
                time.sleep(self.pause*(attempt+1))
                continue
            applied, state = [], copy.deepcopy(live)
            for key, check, patch, future in batch:
                trial = None
                try:
                    check(state, key)
                    trial = copy.deepcopy(state["tasks"].get(key)) if key in state.get("tasks", {}) else None
                    patch(state, key)
                except Exception as error:
                    # Fails alone; what an earlier change of the batch wrote stands.
                    if trial is not None and key in state.get("tasks", {}):
                        state["tasks"][key] = trial
                    future.set_exception(error)
                    continue
                applied.append(future)
            if not applied:
                return
            try:
                head = self.store.append(tip, state)
            except Conflict as error:
                failure = error
                batch = [row for row in batch if not row[3].done()]
                time.sleep(self.pause*(attempt+1))
                continue
            except Exception as error:
                for future in applied:
                    future.set_exception(error)
                return
            for future in applied:
                future.set_result(head)
            return
        pending = [row for row in batch if not row[3].done()]
        if len(pending) > 1 and not alone:
            # The other writers move the head faster than a whole batch lands: each change goes on its own.
            for row in pending:
                self._commit([row], alone=True)
            return
        for _, _, _, future in pending:
            if not future.done():
                future.set_exception(failure or Conflict("journal parent changed"))


import weakref
_QUEUES, _GUARD = weakref.WeakKeyDictionary(), threading.Lock()


def queue_for(store):
    """The one queue of this store: every lane of the process writes a Task's rows through it, in one order."""
    with _GUARD:
        found = _QUEUES.get(store)
        if found is None or found.closed:
            found = _QUEUES[store] = ChangeQueue(store)
        return found
