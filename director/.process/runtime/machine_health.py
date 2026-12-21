"""Watch the machine the broker runs on: kernel memory that only grows, and the files Docker holds open.

On 2026-12-21 a Mac panicked after 14.5 days with the kernel zone data.kalloc.1024 at about 21 million elements. The
guard reads `zprint` (no sudo) every five minutes, keeps a day of history, says the growth and the time left, tells the
owner once at 25%, 50% and 75% of LIMIT_ELEMENTS that only a restart of the machine clears it, and at 85% holds every
new Task's first dispatch (a named wait, admission.project_admission) so the machine can be restarted cleanly. Nothing
running is stopped.

Docker Desktop's VM keeps host file descriptors for files its containers read through bind mounts. The guard flushes
the VM's file cache (the same `docker run --privileged ... drop_caches` each time) every ten minutes while the open
file count is above FLOOR, at once above 40% of kern.maxfiles (never more than once a minute), and tells the owner once
when it stays above 70% after a flush.

Several brokers (one per project) share a machine: the measurement, the flush and the Alerts are kept in one state file
under a lock, so only one broker acts per interval and each Alert is raised once. Every failure is one quiet line."""
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import broker_launch
from .container_watch import find_alert

LIMIT_ELEMENTS = 20_000_000     # data.kalloc.1024 at the 2026-12-21 panic
ZONE = "data.kalloc.1024"
EVERY = 300                     # seconds between two measurements, machine-wide
HISTORY = 86400
RATE_WINDOW = 3600
MIN_SPAN = 600                  # shortest span of history a growth rate is read from
BANDS = (0.25, 0.50, 0.75)      # one owner Alert each
HOLD_AT = 0.85
STALE = 900                     # a hold older than this was measured by nobody: it is not held
FLOOR = 30_000                  # open files above which the Docker cache is flushed on schedule
FLUSH_EVERY = 600
URGENT_AT, URGENT_EVERY = 0.40, 60
ALERT_FILES_AT = 0.70
LOGGED_RELEASE = 5000
FLUSH = ["sh", "-c", "sync; echo 2 > /proc/sys/vm/drop_caches"]


def home():
    return Path.home() / ".process" / "state" / "admission"


def parse_zprint(text):
    """{zone name: elements in use} for every data.kalloc.* row (the in-use count is the seventh field)."""
    rows = {}
    for line in str(text).splitlines():
        fields = line.split()
        if len(fields) >= 7 and fields[0].startswith("data.kalloc.") and fields[6].isdigit():
            rows[fields[0]] = int(fields[6])
    return rows


def rate_per_minute(history, now):
    """Elements gained a minute over the last hour, or None when the history spans less than ten minutes."""
    recent = [row for row in history if now - row[0] <= RATE_WINDOW]
    if len(recent) < 2 or recent[-1][0] - recent[0][0] < MIN_SPAN:
        return None
    return (recent[-1][1] - recent[0][1]) / ((recent[-1][0] - recent[0][0]) / 60)


def days_left(count, rate):
    return (LIMIT_ELEMENTS - count) / rate / 1440 if rate and rate > 0 else None


def level(count):
    """0 below 25% of the limit, 1..3 from each Alert band, 4 from the point where new work is held."""
    share = count / LIMIT_ELEMENTS
    return 4 if share >= HOLD_AT else sum(1 for band in BANDS if share >= band)


LEAK = ("a `#!` script started from a `#!`-started process leaks 1 KiB of kernel memory per start on this macOS: "
        "every launch of ours names its interpreter")


def words(count, rate):
    left = days_left(count, rate)
    return (f"Kernel memory: {ZONE} at {count} buffers ({LEAK}), "
            + ("growth not yet measured" if rate is None else
               f"growing {rate:.0f} a minute; at this rate the machine panics in about {left:.1f} days" if left is not None
               else "not growing; no panic is projected"))


def read_state(directory):
    try:
        found = json.loads((directory / "machine-health.json").read_text())
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def write_state(directory, data):
    with tempfile.NamedTemporaryFile("w", dir=directory, delete=False) as out:
        try:
            json.dump(data, out)
            out.flush()
            os.replace(out.name, directory / "machine-health.json")
        finally:
            Path(out.name).unlink(missing_ok=True)


def held(*, clock=time.time, directory=None):
    """Why no new Task may start now (a measured 85% of the kernel zone limit), or None. Read-only and total."""
    try:
        data = read_state(directory or home())
        if data.get("hold") and clock() - float(data.get("measuredAt") or 0) <= STALE:
            return (f"the machine's kernel memory is at {data['hold']} buffers ({data.get('share', 85)}% of the point where it "
                    "panics): no new work starts until the machine is restarted")
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return None


def open_files(run):
    out = run(["sysctl", "-n", "kern.num_files", "kern.maxfiles"], capture_output=True, text=True, timeout=10, check=True).stdout
    used, most = (int(word) for word in out.split()[:2])
    return used, most


def alert(cfg, state, hc, name, title, text):
    from .herdr import ask
    if not find_alert(cfg, hc, name):
        hc(ask(cfg["installedHerdr"], state["owner"]["terminal"], name, title, text, ["Acknowledged"]),
           capture_output=True, text=True, timeout=30, check=True)


def flush(image, run):
    run(["docker", "run", "--rm", "--privileged", "--pull=never", image, *FLUSH], capture_output=True, text=True, timeout=120,
        check=True)


def measure(cfg, state, data, now, say, run, hc):
    """One measurement, under the machine lock. `data` is the shared record, changed in place."""
    zones = parse_zprint(run(["zprint"], capture_output=True, text=True, timeout=30, check=True).stdout)
    if ZONE in zones:
        count = zones[ZONE]
        history = [row for row in data.get("history", []) if now - row[0] <= HISTORY] + [[now, count]]
        rate = rate_per_minute(history, now)
        before, now_level = data.get("level", 0), level(count)
        data.update(history=history, level=now_level, share=int(100 * count / LIMIT_ELEMENTS),
                    top=dict(sorted(zones.items(), key=lambda row: -row[1])[:3]), hold=count if now_level == 4 else 0)
        if now_level != before:
            say(words(count, rate) + (f"; no new work starts from {int(HOLD_AT * 100)}%" if now_level == 4 else ""))
        for number in range(1, min(now_level, 3) + 1):
            if number > data.get("alerted", 0):
                data["alerted"] = number
                try:
                    pct = int(BANDS[number - 1] * 100)
                    left = days_left(count, rate)
                    alert(cfg, state, hc, f"kernel-memory-{pct}", "Machine memory is leaking",
                          f"{ZONE} holds {count} buffers, {pct}% of the {LIMIT_ELEMENTS} at which the machine panicked on 2026-12-21; "
                          f"cause: {LEAK}. "
                          + (f"it grows {rate:.0f} a minute, so the machine panics in about {left:.1f} days. " if left is not None
                             else "it is not growing now. ")
                          + "Only a restart of the machine clears it. The process stops launching new workers at "
                          f"{int(HOLD_AT * 100)}% so that you can restart cleanly; nothing running is stopped.")
                except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
                    data["alerted"] = number - 1
                    say(f"Machine health: the kernel memory Alert could not be raised ({' '.join(str(error).split())[:160]})")
                    break
        if now_level == 0:
            data["alerted"] = 0
    try:
        used, most = open_files(run)
    except (OSError, ValueError, subprocess.SubprocessError):
        return
    due = now - data.get("flushedAt", 0)
    urgent = used > URGENT_AT * most and now - data.get("flushedAt", 0) >= URGENT_EVERY
    if urgent or (used > FLOOR and due >= FLUSH_EVERY):
        data["flushedAt"] = now
        image = cfg.get("workerImage")
        if not image:
            say("Open files: no local worker image to flush the Docker file cache with")
        else:
            try:
                flush(image, run)
                after = open_files(run)[0]
                if used - after > LOGGED_RELEASE:
                    say(f"Open files: {used} → {after} after flushing the Docker file cache (limit {most})")
                used = after
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                say(f"Open files: the Docker file cache could not be flushed ({' '.join(str(error).split())[:160]})")
    if used > ALERT_FILES_AT * most and not data.get("filesAlerted"):
        data["filesAlerted"] = True
        try:
            alert(cfg, state, hc, "open-files", "The machine is running out of open files",
                  f"{used} of {most} open files are in use even after the Docker file cache was flushed. Docker Desktop's VM "
                  "usually holds them; restarting Docker Desktop releases them. The process takes no other action.")
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            data["filesAlerted"] = False
    elif used <= 0.5 * most:
        data["filesAlerted"] = False


def launch(cfg, state, memory, say, hc, now):
    """Once per broker: when launchd started it by exec'ing a `#!` file (broker_launch.ensure could not correct that),
    one fault line and one Alert. Never raises."""
    text = broker_launch.fault()
    if text is None or memory.get("launchSaid") == text or now - memory.get("launchAt", 0) < EVERY:
        return
    memory["launchAt"] = now
    try:
        alert(cfg, state, hc, "broker-launch-shebang", "The broker leaks kernel memory",
              f"{text}. The process corrects the job's launch by itself and has not been able to; restarting the broker "
              "job so that launchd loads ProgramArguments naming the interpreter fixes it.")
        memory["launchSaid"] = text
        say("Machine health: " + text)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        say(f"Machine health: the broker launch Alert could not be raised ({' '.join(str(error).split())[:160]})")


def sweep(cfg, state, memory, *, clock=time.time, platform=sys.platform, run=subprocess.run, hc=subprocess.run,
          directory=None, out=None):
    """One pass: measure when the machine-wide interval has passed. Never raises."""
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    if platform != "darwin" or not state or not (state.get("owner") or {}).get("terminal"):
        return
    launch(cfg, state, memory, say, hc, int(clock()))
    now = int(clock())
    try:
        directory = Path(directory or home())
        directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        with (directory / "machine-health.lock").open("a+b") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return      # another broker is measuring now
            data = read_state(directory)
            if now - data.get("measuredAt", 0) < EVERY:
                return
            data["measuredAt"] = now
            try:
                measure(cfg, state, data, now, say, run, hc)
            finally:
                write_state(directory, data)
        memory.pop("failed", None)
    except Exception as error:      # nothing here may reach the pass
        text = f"Machine health check failed: {' '.join(str(error).split())[:160]}"
        if memory.get("failed") != text:
            memory["failed"] = text
            say(text)
