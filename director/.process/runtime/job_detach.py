"""A scheduled check that never holds its caller.

The host's scheduler calls `process job-tick` for one managed job after another and kills a call at 360 seconds. A
job whose collection can be long (a train build measuring every Ready pull request, a review inventory, a Question
sweep, a promotion observing its train) therefore runs here in a worker of its own session, which the caller's
timeout cannot reach. The caller waits for it a few seconds: a worker that finishes in that time is answered exactly
as an inline check would be; a worker still running is answered with its slot's journal record marked `running`,
and the next tick reads the finished record.

One worker holds a job at a time: the lock is the operating system's, so a worker that died holds nothing, and the
next tick starts its successor, which also resumes a slot the dead worker had reserved and left without an inventory."""
import contextlib
import datetime
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import tempfile
import time

# Jobs whose collection reads the tracker or a train in bulk. `progress` is left out: its receipt must carry its report.
LONG_JOBS = frozenset({"train-build", "completed-work-review", "question-sweep", "train-promotion"})
WAIT = 20          # seconds the caller waits for the worker
POLL = 0.2
LIFE = 1500        # a worker is ended after this many seconds, whatever it is doing
RESUME_HOURS = 2   # a slot reserved without an inventory this long ago is still collected by a later tick


def applies(args):
    return args.job in LONG_JOBS and args.slot is None and (args.now or args.since_ms is not None)


def lock_path(cfg, job):
    return Path(cfg["cache"])/f"job-tick-{job}.lock"


def log_target(cfg, job):
    """Where a worker writes: the caller's own stderr when it is a file, else a log beside the journal's cache."""
    try:
        if stat.S_ISREG(os.fstat(2).st_mode):
            return sys.stderr
    except OSError:
        pass
    path = Path(cfg["cache"])/f"job-worker-{job}.log"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > 1_000_000:
            path.write_text("")
        return open(path, "a")
    except OSError:
        return subprocess.DEVNULL


def spawn(argv, log):
    """The worker: its own session, no pipe of the caller's, so the caller's timeout and its readers never wait on it."""
    return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=log if log is not None else subprocess.DEVNULL, start_new_session=True, close_fds=True)


def _instant(slot):
    try:
        return datetime.datetime.fromisoformat(str(slot).rsplit("/", 1)[-1])
    except ValueError:
        return None


def running_rows(state, job, args, now, at):
    """What the journal holds of the slots this check started or is waiting for, each marked running."""
    from .manual_job import receipt, refusal
    jobs = (state or {}).get("jobs") or {}
    if args.now:
        from .manual_job import manual_slot
        slot = manual_slot(state["project"], job, at)
        if slot in jobs:
            return [dict(receipt(job, slot, jobs[slot]), running=True)]
        if job == "train-promotion":
            # A promotion run ahead of its slot takes the slot of its own minute, and waits for the host to show the
            # renamed train before it records it.
            minute = at.astimezone(datetime.timezone.utc).replace(second=0, microsecond=0)
            for name, row in sorted(jobs.items()):
                when = _instant(name)
                if row.get("job") == job and row.get("state") != "complete" and when is not None and when >= minute:
                    return [dict(receipt(job, name, row), running=True)]
            return [refusal(job, None, None, "not started yet: the promotion is waiting for GitHub to show the renamed train "
                                              "(it can take several seconds); the run list shows it when it starts, and "
                                              "running the promotion again takes the renamed train from where it stopped")]
        return [refusal(job, None, None, "not started: the process did not answer in time; the job may still start, "
                                          "and the run list shows it when it does")]
    since = datetime.datetime.fromtimestamp(args.since_ms/1000, datetime.timezone.utc)
    rows = []
    for slot, row in sorted(jobs.items()):
        when = _instant(slot)
        if row.get("job") == job and row.get("state") != "complete" and when is not None and when >= since - datetime.timedelta(minutes=1):
            rows.append(dict(row, running=True))
    return rows


SWEEP_AFTER = 86400   # seconds: a result or a waiting mark this old was left by a caller that is gone


def sweep(cache, *, clock=time.time):
    """Remove the result files (and waiting marks) of checks that are a day old: the caller that would have read them is gone.
    The job locks are kept. Whatever cannot be removed is left."""
    for path in Path(cache).glob("job-tick-*"):
        if path.name.endswith(".lock"):
            continue
        with contextlib.suppress(OSError):
            if clock()-path.stat().st_mtime > SWEEP_AFTER:
                path.unlink()


def waiting_mark(name):
    return Path(str(name)+".waiting")


def deliver(args, payload):
    """Write the worker's answer where its caller reads it. The process's own request (`on_demand`) makes a mark while its caller
    waits and removes it on leaving: a worker that ends after the caller has gone writes nothing, so nothing is left to remove."""
    if getattr(args, "on_demand", False) and not waiting_mark(args.worker).exists():
        return
    _write_result(args.worker, payload)


def answer(rt, args, argv, *, wait=WAIT, spawn=spawn, sleep=time.sleep, clock=time.monotonic, now=None):
    """The check's answer: the worker's own when it finishes within `wait` seconds, else the running slot's record."""
    cfg = rt.cfg
    at = now or datetime.datetime.now(datetime.timezone.utc)
    Path(cfg["cache"]).mkdir(parents=True, exist_ok=True)
    sweep(cfg["cache"])
    handle, name = tempfile.mkstemp(prefix=f"job-tick-{args.job}-", suffix=".json", dir=cfg["cache"])
    os.close(handle)
    os.unlink(name)
    if getattr(args, "on_demand", False):
        waiting_mark(name).write_text("")
    try:
        return _answered(rt, args, argv, name, at, wait, spawn, sleep, clock)
    finally:
        with contextlib.suppress(OSError):
            waiting_mark(name).unlink()


def _answered(rt, args, argv, name, at, wait, spawn, sleep, clock):
    cfg = rt.cfg
    log = log_target(cfg, args.job)
    try:
        process = spawn([*argv, "--worker", name, "--worker-at", at.isoformat()], log)
    finally:
        if hasattr(log, "close") and log is not sys.stderr:
            log.close()
    end = clock()+wait
    while process.poll() is None and clock() < end:
        sleep(POLL)
    if process.poll() is not None:
        try:
            result = json.loads(Path(name).read_text())
        except (OSError, ValueError):
            result = None
        with contextlib.suppress(OSError):
            os.unlink(name)
        if isinstance(result, dict) and "rows" in result:
            return result["rows"]
        if isinstance(result, dict) and result.get("fault"):
            from .dispatch import Refused
            raise Refused(result["fault"])
        if result is None and args.slot is None and (args.since_ms is not None or getattr(args,"on_demand",False)):
            # The worker ended and left no answer (killed, or its code gone): the slot is not checked. The fault is on
            # the slot and in the log, and the next tick collects the slot again.
            from .dispatch import Refused
            words = f"{args.job} worker ended without an answer (exit {process.poll()})"
            print(f"Job fault: {args.job}", words, file=sys.stderr, flush=True)
            with contextlib.suppress(Exception):
                record_fault(rt.store, args.job, words)
            raise Refused(words)
    return running_rows(rt.store.read()[1], args.job, args, datetime.datetime.now(datetime.timezone.utc), at)


def _write_result(path, payload):
    folder = Path(path).parent
    with tempfile.NamedTemporaryFile("w", dir=folder, prefix=".r-", delete=False) as handle:
        json.dump(payload, handle)
    os.replace(handle.name, path)


def record_fault(store, job, words, slot=None):
    """Put the words of a worker's failure on the slot (else every unfinished slot of the job) that has no inventory yet."""
    from .journal import Conflict, waited
    for _ in waited():
        tip, state = store.read()
        marked = False
        for name, row in ((state or {}).get("jobs") or {}).items():
            if (row.get("job") == job and slot in (None, name) and row.get("state") != "complete" and "inventory" not in row
                    and row.get("fault") != words):
                row["fault"] = words
                marked = True
        if not marked:
            return
        try:
            store.append(tip, state)
        except Conflict:
            continue
        return


def clear_faults(store, job):
    """A slot that has its inventory, or is complete, no longer carries the words of an earlier failure."""
    from .journal import Conflict, waited
    for _ in waited():
        tip, state = store.read()
        cleared = False
        for row in ((state or {}).get("jobs") or {}).values():
            if row.get("job") == job and "fault" in row and ("inventory" in row or row.get("state") == "complete"):
                del row["fault"]
                cleared = True
        if not cleared:
            return
        try:
            store.append(tip, state)
        except Conflict:
            continue
        return


def fault_line(job, slot, error):
    from .dispatch import Refused
    from .journal import Conflict
    from .seat_yield import fault
    words = fault(error)
    if isinstance(error, (Refused, Conflict, OSError, ValueError, RuntimeError)):
        words += ": " + str(error)[:300]
    print(f"Job fault: {job} {slot or ''}".rstrip(), words, file=sys.stderr, flush=True)
    return words


def work(rt, args, collect, *, building=None, life=LIFE):
    """The worker's whole run: take the job's lock (a second worker leaves at once), run `collect`, write the rows or the
    failure where the caller reads them. Every failure is recorded on the slot and logged as one `Job fault:` line."""
    from .jobs import building as hold
    cfg, job = rt.cfg, args.job
    logged = []

    def failed(error, slot=None):
        words = fault_line(job, slot, error)
        logged.append(words)
        try:
            record_fault(rt.store, job, words, slot)
        except Exception as problem:
            from .seat_yield import fault as words_of
            print(f"Job fault: {job} the failure could not be recorded", words_of(problem), file=sys.stderr, flush=True)
        return words

    with (building or hold)(lock_path(cfg, job)) as mine:
        if not mine:
            deliver(args, dict(busy=True))
            return
        def expire(signum, frame):
            raise TimeoutError(f"the worker was ended after {life} s")
        previous = signal.signal(signal.SIGALRM, expire)
        signal.alarm(life)
        try:
            rows = collect(failed)
            signal.alarm(0)
            try:
                clear_faults(rt.store, job)
            except Exception:
                pass
            deliver(args, dict(rows=rows))
        except Exception as error:
            signal.alarm(0)
            words = logged[-1] if logged else failed(error)
            deliver(args, dict(fault=f"{job} could not be collected: {words}"))
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)


def unfinished(state, job, now):
    """Slots of this job reserved without an inventory within the last RESUME_HOURS: a worker that died left them."""
    if job not in LONG_JOBS or job == "train-promotion":
        return []
    found = []
    for slot, row in sorted(((state or {}).get("jobs") or {}).items()):
        when = _instant(slot)
        if (row.get("job") == job and row.get("state") != "complete" and "inventory" not in row and when is not None
                and now-datetime.timedelta(hours=RESUME_HOURS) <= when <= now):
            found.append((job, slot))
    return found
