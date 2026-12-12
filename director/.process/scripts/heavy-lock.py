"""Hold one of the machine's heavy-run slots while a command runs. Run through heavy-lock:
heavy-lock [--wait <seconds>] <argument>...

The command is the arguments. When the project's project.json (beside this script's folder) names a heavy-run
wrapper (heavyRuns.wrapper, a path from the repository root), the command is that wrapper with the arguments, run
with HOLDER_VARIABLE set to "<descriptor>:<this process's ID>:<the slot file>", and that held slot file open at that
descriptor in the run, which is the proof a wrapper checks to tell it already runs inside the lock (the kernel drops
the flock only once every process holding that descriptor has ended, so a leftover process of the run keeps the slot
held until it ends). Without
heavyRuns, the arguments run as given; the first can't start with -. The wait defaults to heavyRuns.waitSeconds,
else WAIT.

For a configured wrapper using the account's pinned settings path, an outer supervisor retains a native broker
which launches this exact isolated admission entry. That entry ignores caller holder values and pins its settings
path before admission. The generic wrapper still runs after acquisition. The proof verifier binds the native
broker's executable and complete argv, its direct admission child and lifetime, and that child's open slot vnode.
The native adapters use macOS lockf/libproc and Linux forked flock/procfs; an unavailable adapter refuses admission, never accepts a weaker
proof. Ordinary invocations with a separately selected settings path retain their settings behavior but do not
issue authenticated native-launch proof to the wrapper.

Capacity and the load ceilings come from project.json's heavyRuns (TUNING_KEYS). The machine's settings are
SETTINGS_FILE in the Director's settings folder, outside the repository: the folder the SETTINGS_FOLDER_VARIABLE
environment variable names, else SETTINGS_FOLDER in the home folder; the folder must be an absolute path. The file is
optional (missing, the project's values hold) and may override each of those keys and name the lock folder; both
files are read again at every launch, and a key in the settings replaces the project's whole.
With neither, every default holds: CAPACITY run at a time, no load ceiling and the lock folder LOCK_DIR. The keys,
each optional:
- slots: total heavy-run capacity, at least 2, including one QA reservation (default CAPACITY);
- reviewerSlots: exactly 1, included in slots rather than added to it;
- timeZone: the IANA time zone the windows are read in (default: the machine's local time);
- loadCeilings: the load-ceiling table, a list of windows {"from": "HH:MM", "to": "HH:MM", "ceiling": <number>},
  each from its start up to, not including, its end, past midnight when "to" is earlier than "from". A development
  run starts only while the 1-minute load average is at or below the ceiling of the first window holding the current time
  (the lowest ceiling in the table when none holds it); with no table, no load ceiling applies;
- lockDir, heavyRuns.lockDir in project.json, which the settings' lockDir overrides: the lock folder, an absolute
  path with no NUL, "<uid>" standing for this user's numeric ID, normalized (a trailing slash or /. dropped) before
  the folder is made (default LOCK_DIR, in the system temp folder).
Settings or a project.json that can't be read or break these rules are refused before anything is made or locked.

A run is QA only when its direct issuer is an isolated qa-matrix entry launched by the native broker, with matching
protected implementation bytes in the initiating checkout and the tested clone. Kernel executable, complete argv,
bounded ancestry and lifetime supply identity; reviewerEnv is legacy data with no admission authority. QA first takes
reviewer-1, then may overflow into the next free development slot. A QA-intent flock gives a registered QA waiter
priority over waiting developers without preempting running commands. QA bypasses development load ceilings.
Developer --load atomically acquires every development slot, retaining all descriptors in its workload descendants.

The lock folder holds one file per slot, slot-1 to slot-<slots minus one> and reviewer-1, plus qa-intent and admission
guard files. Each is
opened with O_NOFOLLOW in the folder's open descriptor; a slot that opens as anything but an ordinary file is
refused. The folder is made (mode 0700) when missing, and refused when it is a link, isn't a folder, isn't this
user's or is open to other users. On macOS that includes its extended ACL: the folder is refused when an applying
entry gives another identity access, when the evidence can't show that none does (an unresolved qualifier, a group
whose membership can't be proven complete), or when the ACL can't be read. On Linux the mode check covers ACLs, since
a POSIX access ACL's named entries are effective only through its mask, the group mode bits, and a default ACL grants
no access to the folder itself, so Linux reads no ACL. A holder holds an exclusive fcntl.flock on its slot file and
writes its
record there (its process ID and command), which it empties when it releases the slot. The kernel drops the flock
when the holder's process ends by any means, SIGKILL included; a slot taken with a record still in it was left by a
holder whose process is gone, and is reclaimed with one line on stderr naming that stale holder. The command runs
in its own process group and inherits every allocated slot file, as proof of the lock; a slot file that is gone when
the command is to start is refused (exit 2).

A slot keeper owns the held slots from before the command can run (#1902), so a heavy-lock killed by any means,
SIGKILL included, or one that exits while a descendant of its command still runs, never lets a second run start
while that workload runs, whether or not the workload kept the slot descriptor. The command leads its own session.
On macOS the keeper is heavy-lock's child, beside the command: it learns the command's pid before exec and keeps the
slot until that pid has ended and two complete kernel snapshots (KERN_PROC_ALL) show no member of the session and no
(pid, start time) identity it hasn't inspected; zombies, which run nothing, are left out. Known macOS limitation: a
worker that leaves the session through setsid() (itself or through an ancestor that did) and closes its inherited
descriptors is not held for, since macOS lets a user process follow it no further. On Linux the keeper is the
command's parent, leads the session and is the child subreaper of everything below it; it reports the command's exit
status to heavy-lock and keeps the slot until waitpid reports no child left (ECHILD), and stop() signals the command's
group, never the keeper. When the keeper outlives heavy-lock, the record stays, and the run that takes the slot after
the workload ends reclaims it from that stale holder. A workload that never ends holds the slot.

Over capacity, behind a registered QA waiter, or over the load ceiling, a caller prints one line on stderr saying
why and waits, trying again every RETRY seconds, for up to the wait; once it gets a slot after waiting, it prints the time waited as waiting time, not
working time. An uncontended QA row explicitly prints waited 0.0 s. When the wait runs out it refuses, naming each
holder (or the load and its ceiling). No partial load allocation or admission mutex is held during a wait.

An interrupt (SIGINT), SIGTERM or SIGHUP stops the whole command group with SIGTERM, waits up to GRACE seconds,
then kills remaining group members and releases the slot. A supervisor atomically cancels startup or observes
admission's claim made after its handlers are installed. Canceled startup is killed before a wrapper can exist;
otherwise the native broker receives SIGINT and waits while admission cleans the wrapper's group. Further stopping signals cannot interrupt
cleanup. While waiting for admission, a stop holds no slot.

Exit codes: the command's own (128 + N when signal N ends it or this process, 127 when it can't be started); 2,
running nothing, with one line on stderr: bad arguments (USAGE), settings or a project.json that can't be used, or
a lock folder or slot file that can't be used; 3, running nothing, still over capacity or the load ceiling when the
wait ran out, with one line naming each holder or the load.

A command can exit 2, 3 or 127 itself and print a line starting "heavy-lock: ", so the exit code and the last line
can't tell heavy-lock's own refusal from the command's exit. Only the refusal file can (#1844): when the caller's
environment sets REFUSAL_VARIABLE (HEAVY_LOCK_REFUSAL_FILE) to an absolute path, heavy-lock writes the refusal's one
stderr line there (UTF-8, opened with O_NOFOLLOW, mode 0600, emptied first) whenever it returns having run nothing
because of its own refusal: exit 2, exit 3, and exit 127 for a command it can't start. The file holds that line and
is never written for a command's own exit, a heavy-lock the command runs itself included. A relative or empty
value is ignored, and a file that can't be written changes nothing else (the stderr line and the exit code stay).
The variable is never passed to the command: heavy-lock removes it from the command's environment, so the command
can't write the caller's file. heavy-lock never removes the file itself, so a caller names a path that doesn't exist
yet, or removes the file, before each invocation: a file left by an earlier refusal would otherwise read as this
invocation's (qa-matrix removes <id>.refusal before each heavy row).
"""
import datetime
import errno
import hashlib
import fcntl
import functools
import grp
import json
import os
import pwd
import re
import runpy
import resource
import select
import shlex
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time

WAIT = 1800  # seconds a caller waits by default when project.json gives no heavyRuns.waitSeconds
RETRY = 0.05  # seconds between tries while waiting
GRACE = 10
ADMISSION = "--native-admission"
KEEP_POLL = 0.25  # seconds between the macOS slot keeper's checks of the command's session
KERN_PROC_ALL = (1, 14, 0, 0)  # CTL_KERN, KERN_PROC, KERN_PROC_ALL: every process, one atomic kernel table
KERN_PROC_PID = 1  # the KERN_PROC selector for one process
RECORD_SIZE = 648  # the macOS kinfo_proc record: kp_proc.p_starttime at 0, p_stat at 36, p_pid at 40
SZOMB = 5  # p_stat of a zombie (sys/proc.h)
SNAPSHOT_TRIES = 8  # times the process table is sized again when it outgrew its buffer (ENOMEM)
PR_SET_CHILD_SUBREAPER = 36  # linux/prctl.h
CAPACITY = 3  # total machine capacity, including the single QA reservation
LOCK_DIR = os.path.join(tempfile.gettempdir(), "heavy-lock-%d" % os.getuid())  # with no lockDir in either file
SETTINGS_FOLDER_VARIABLE = "DIRECTOR_SETTINGS_DIR"  # names the Director's settings folder, shared with sql-lease
SETTINGS_FOLDER = os.path.join("~", ".config", "director")  # the settings folder without that variable
SETTINGS_FILE = "heavy-lock.json"  # this script's own file in that folder
HOLDER_VARIABLE = "HEAVY_LOCK_HOLDER"
REFUSAL_VARIABLE = "HEAVY_LOCK_REFUSAL_FILE"  # the caller's absolute path for heavy-lock's own refusal line
REFUSAL_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_NONBLOCK  # a FIFO with no reader fails
STOPPING = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)  # the signals that end a run (main and run)
REVIEWER_SLOTS = 1  # reviewer runs at once with no reviewerSlots
TUNING_KEYS = ("slots", "reviewerSlots", "timeZone", "loadCeiling", "loadCeilings", "orphanReclaimSeconds")
MARKER_RULE = "heavyRuns.reviewerEnv must be an object of at least one variable name and its value"
SETTINGS_KEYS = TUNING_KEYS + ("lockDir",)
WINDOW_KEYS = ("from", "to", "ceiling")
CLOCK = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
SECONDS = re.compile(r"[0-9]+")
USAGE = "usage: heavy-lock [--wait <seconds>] <argument>..."
SLOT_FLAGS = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
FOLDER_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
READ_FLAGS = os.O_RDONLY | os.O_NONBLOCK  # a FIFO with no writer opens at once, so it is refused, never waited on
ACL_TYPE_EXTENDED = 0x100  # sys/acl.h: macOS's extended ACL
ACL_FIRST_ENTRY, ACL_NEXT_ENTRY = 0, -1  # sys/acl.h
ACL_EXTENDED_ALLOW, ACL_EXTENDED_DENY = 1, 2  # sys/acl.h; the same as KAUTH_ACE_PERMIT and KAUTH_ACE_DENY
ACL_ENTRY_ONLY_INHERIT = 1 << 8  # sys/acl.h: the entry applies only to descendants
ACL_MAX_ENTRIES = 128  # sys/acl.h
KAUTH_FILESEC_MAGIC = 0x012cc16d  # sys/kauth.h: the native external form's fsec_magic
KAUTH_FILESEC_COUNT = 36  # the offset of the native external form's entry count
KAUTH_FILESEC_HEADER = 44  # KAUTH_FILESEC_SIZE(0); each entry follows, 16-byte GUID, flags, rights
KAUTH_ACE_SIZE = 24
KAUTH_ACE_KINDMASK = 0xf
ID_TYPE_UID, ID_TYPE_GID = 0, 1  # membership.h
OWNER_PRINCIPAL = b"\xab\xcd\xef\xab\xcd\xef\xab\xcd\xef\xab\xcd\xef\x00\x00\x00\x0a"  # matches only the owner
GROUP_PRINCIPAL = b"\xab\xcd\xef\xab\xcd\xef\xab\xcd\xef\xab\xcd\xef\x00\x00\x00\x10"  # the file's owning group
EVERYONE_PRINCIPAL = b"\xab\xcd\xef\xab\xcd\xef\xab\xcd\xef\xab\xcd\xef\x00\x00\x00\x0c"  # every credential
NOBODY_PRINCIPAL = b"\xab\xcd\xef\xab\xcd\xef\xab\xcd\xef\xab\xcd\xef\xff\xff\xff\xfe"  # no requester
GENERIC_READ_BITS = 1 << 1 | 1 << 7 | 1 << 9 | 1 << 11  # sys/kauth.h KAUTH_VNODE_GENERIC_READ_BITS
GENERIC_WRITE_BITS = 1 << 2 | 1 << 4 | 1 << 5 | 1 << 6 | 1 << 8 | 1 << 10 | 1 << 12
GENERIC_EXECUTE_BITS = 1 << 3
GENERIC_EXPANSIONS = ((1 << 24, GENERIC_READ_BITS), (1 << 23, GENERIC_WRITE_BITS), (1 << 22, GENERIC_EXECUTE_BITS),
                      (1 << 21, GENERIC_READ_BITS | GENERIC_WRITE_BITS | GENERIC_EXECUTE_BITS))
GENERIC_RIGHTS = 0xf << 21  # KAUTH_ACE_GENERIC_ALL, _EXECUTE, _WRITE and _READ
RECOGNIZED_RIGHTS = sum(1 << bit for bit in range(1, 14)) | 1 << 20  # the specific rights and SYNCHRONIZE
ACL_GRANTS = "is open to other users (ACL grants another identity access)"
ACL_UNDETERMINED = "can't be shown private (ACL access for another identity can't be determined)"
HERE = os.path.dirname(os.path.realpath(__file__))
PROJECT = os.path.join(os.path.dirname(HERE), "project.json")
ROOT = os.path.dirname(os.path.dirname(HERE))


class Failure(Exception):
    """Settings, project.json, the lock folder or a slot file can't be used; the message names it."""


class Refused(Exception):
    """Still over capacity or the load ceiling when the wait ran out; the message names why."""


def read_json(path, what):
    """The JSON object in the file `path`; a Failure naming `what` when it can't be read, isn't an ordinary file (a
    FIFO or a device, through a link too, is refused without being read) or isn't a JSON object."""
    try:
        with os.fdopen(os.open(path, READ_FLAGS), encoding="utf-8") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise Failure("%s %s is not an ordinary file" % (what, path))
            found = json.load(f)
    except OSError as error:
        raise Failure("%s %s can't be read: %s" % (what, path, error.strerror))
    except ValueError:
        raise Failure("%s %s is not JSON" % (what, path))
    if not isinstance(found, dict):
        raise Failure("%s %s is not a JSON object" % (what, path))
    return found


def whole(value, least):
    """Whether `value` is a whole number (never a bool) of at least `least`."""
    return type(value) is int and value >= least


def zone(name):
    """The time zone `name`; a ValueError when it isn't one."""
    from zoneinfo import ZoneInfo  # Python 3.9 and later
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError, TypeError, OSError):
        raise ValueError(name)


def check_window(window, prefix):
    """The reason the load-ceiling window `window` breaks the rules, else None; `prefix` names where the table is
    ("heavyRuns." in project.json, "" in the settings)."""
    which = prefix + "loadCeilings " if prefix else ""
    if not isinstance(window, dict) or sorted(window) != sorted(WINDOW_KEYS):
        return "each %sloadCeilings window must have exactly from, to and ceiling" % prefix
    for key in ("from", "to"):
        if not isinstance(window[key], str) or not CLOCK.fullmatch(window[key]):
            return "a %swindow's %s must be a time HH:MM" % (which, key)
    if window["from"] == window["to"]:
        return "a %swindow's from and to must differ" % which
    ceiling = window["ceiling"]
    if type(ceiling) not in (int, float) or not ceiling > 0:
        return "a %swindow's ceiling must be a number above 0" % which
    return None


def check_tuning(found, prefix):
    """The reason the TUNING_KEYS in `found` break the rules, else None; `prefix` as in check_window."""
    if "orphanReclaimSeconds" in found and not whole(found["orphanReclaimSeconds"], 1):
        return "%sorphanReclaimSeconds must be a positive whole number" % prefix
    if "slots" in found and not (type(found["slots"]) is int and found["slots"] >= 2):
        return "%sslots must be a whole number at least 2 (total capacity)" % prefix
    if "reviewerSlots" in found and not (type(found["reviewerSlots"]) is int and found["reviewerSlots"] == 1):
        return "%sreviewerSlots must be exactly 1" % prefix
    if "timeZone" in found:
        try:
            zone(found["timeZone"])
        except ValueError:
            return "%stimeZone must be an IANA time zone" % prefix
    if "loadCeiling" in found:
        if "loadCeilings" in found or type(found["loadCeiling"]) not in (int, float) or not found["loadCeiling"] > 0:
            return "%sloadCeiling must be a number above 0 and replaces loadCeilings" % prefix
    if "loadCeilings" in found:
        windows = found["loadCeilings"]
        if not isinstance(windows, list) or not windows:
            return "%sloadCeilings must be a list of at least one window" % prefix
        for window in windows:
            reason = check_window(window, prefix)
            if reason:
                return reason
    return None


def absolute(path):
    """Whether the lockDir `path` is an absolute path: a string that starts at the root and holds no NUL."""
    if not (isinstance(path, str) and os.path.isabs(path) and "\0" not in path):
        return False
    try:
        os.fsencode(path)
    except UnicodeEncodeError:
        return False
    return True


def check_settings(found):
    """The reason the settings `found` break the rules, else None."""
    unknown = sorted(set(found) - set(SETTINGS_KEYS))
    if unknown:
        return "unknown keys %s" % ", ".join(unknown)
    if "lockDir" in found and not absolute(found["lockDir"]):
        return "lockDir must be an absolute path"
    return check_tuning(found, "")


def settings_path(environ):
    """The machine settings file: SETTINGS_FILE in the folder SETTINGS_FOLDER_VARIABLE names in `environ`, else in
    SETTINGS_FOLDER in the home folder; a Failure when that folder isn't an absolute path."""
    folder = environ.get(SETTINGS_FOLDER_VARIABLE) or os.path.expanduser(SETTINGS_FOLDER)
    if not os.path.isabs(folder):
        raise Failure("settings folder %s must be an absolute path" % folder)
    return os.path.join(folder, SETTINGS_FILE)


def load_settings(environ):
    """The machine settings (see settings_path), {} when there is no file; a Failure when they can't be read or
    break the rules."""
    path = settings_path(environ)
    try:
        os.lstat(path)
    except FileNotFoundError:
        return {}
    except OSError:
        pass  # a folder that is a file, or a broken link, isn't missing: reading it fails below, naming it
    found = read_json(path, "settings")
    reason = check_settings(found)
    if reason:
        raise Failure("settings %s: %s" % (path, reason))
    return found


def load_project(path=None):
    """The heavyRuns object of project.json (`path`, default PROJECT), {} when it has none; a Failure when
    project.json can't be read or heavyRuns breaks the rules."""
    root = project_root()
    path = path or (PROJECT if root == ROOT else os.path.join(root, ".process", "project.json"))
    project = read_json(path, "project.json")
    runs = project.get("heavyRuns", {})
    if not isinstance(runs, dict):
        raise Failure("project.json %s: heavyRuns must be an object" % path)
    wrapper = runs.get("wrapper")
    if "wrapper" in runs and not (isinstance(wrapper, str) and wrapper and not os.path.isabs(wrapper)
                                  and absolute(os.path.join(root, wrapper))):
        raise Failure("project.json %s: heavyRuns.wrapper must be a path from the repository root" % path)
    if "lockDir" in runs and not absolute(runs["lockDir"]):
        raise Failure("project.json %s: heavyRuns.lockDir must be an absolute path" % path)
    if "waitSeconds" in runs and not whole(runs["waitSeconds"], 0):
        raise Failure("project.json %s: heavyRuns.waitSeconds must be a whole number" % path)
    reason = check_tuning(runs, "heavyRuns.")
    if reason:
        raise Failure("project.json %s: %s" % (path, reason))
    if "reviewerEnv" in runs and not check_marker(runs["reviewerEnv"]):
        raise Failure("project.json %s: %s" % (path, MARKER_RULE))
    resolver = os.path.join(HERE, "heavy_wrapper.py")
    if os.path.isfile(resolver):
        return runpy.run_path(resolver)["project_with_wrapper"](project).get("heavyRuns", {})
    return runs


def project_root():
    if os.path.basename(os.path.dirname(HERE)) == ".process" and not os.path.isfile(os.path.join(HERE, "..", "release-manifest.json")):
        return ROOT
    directory = os.path.realpath(os.getcwd())
    while not os.path.exists(os.path.join(directory, ".git")):
        parent = os.path.dirname(directory)
        if parent == directory:
            raise Failure("heavy admission requires the project checkout")
        directory = parent
    override = os.environ.get("PROCESS_PROJECT_ROOT")
    if override is not None and (not os.path.isabs(override) or os.path.realpath(override) != directory):
        raise Failure("PROCESS_PROJECT_ROOT must match the current checkout")
    return directory


def check_marker(marker):
    """Whether `marker` is a reviewerEnv: an object of at least one environment variable name (no =) and its value."""
    return isinstance(marker, dict) and bool(marker) and all(
        isinstance(name, str) and name and "=" not in name and isinstance(value, str) for name, value in marker.items())


def is_reviewer(runs, environ, pid=None):
    """Only a direct row of the native, isolated matrix issuer receives QA admission.

    Legacy reviewerEnv remains parseable project data, but has no authority.
    The bounded chain excludes arbitrary workload descendants.
    """
    pid = os.getpid() if pid is None else pid
    try:
        current = native_process(pid)
        parent_pid = current[2]
        # Native heavy admission has its own broker and supervisor between it and matrix.
        if native_launch(pid, os.path.realpath(__file__), ADMISSION, "heavy-lock"):
            broker = native_process(parent_pid)
            supervisor_pid = broker[2]
            supervisor = native_process(supervisor_pid)
            expected = ["-I", "-B", "-X", "pycache_prefix=/nonexistent/heavy-lock-no-bytecode",
                        os.path.realpath(__file__)]
            if supervisor[0] not in trusted_interpreters(supervisor[0]) or supervisor[1][1:6] != expected:
                return False
            parent_pid = supervisor[2]
        matrix = native_process(parent_pid)
        if len(matrix[1]) != 8:
            return False
        script = matrix[1][5]
        if not (native_launch(parent_pid, script, "--native-matrix", "qa-matrix")
                and re.fullmatch(r"[1-9][0-9]*", matrix[1][7])
                and native_process(parent_pid) == matrix and native_process(pid) == current):
            return False
    except (Failure, OSError, ValueError, IndexError, TypeError):
        return False
    try:
        if same_script(script, os.path.join(HERE, "qa-matrix.py")):
            return True
    except OSError:
        # An unreadable issuer candidate cannot establish identity; refuse it below.
        pass
    raise Failure("matrix issuer implementation does not match the checked-out kit")


def same_script(candidate, expected):
    """Exact protected implementation identity across initiating checkout and head clone."""
    if not os.path.isabs(candidate) or os.path.realpath(candidate) != candidate:
        return False
    hashes = []
    for path in (candidate, expected):
        with os.fdopen(os.open(path, READ_FLAGS), "rb") as source:
            found = os.fstat(source.fileno())
            if not stat.S_ISREG(found.st_mode) or found.st_size > 4 * 1024 * 1024:
                return False
            hashes.append(hashlib.sha256(source.read(4 * 1024 * 1024 + 1)).digest())
    return hashes[0] == hashes[1]


def tuning(runs, settings):
    """The TUNING_KEYS that apply: each from the settings when they have it, else from heavyRuns `runs`."""
    found = {key: runs[key] for key in TUNING_KEYS if key in runs}
    if "loadCeiling" in settings:
        found.pop("loadCeilings", None)
    if "loadCeilings" in settings:
        found.pop("loadCeiling", None)
    found.update((key, settings[key]) for key in TUNING_KEYS if key in settings)
    return found


def minutes(clock):
    """The minutes past midnight of the time `clock`, HH:MM."""
    hours, mins = clock.split(":")
    return int(hours) * 60 + int(mins)


def current_time(settings):
    """Now, in the settings' timeZone, else in the machine's local time."""
    if "timeZone" in settings:
        return datetime.datetime.now(zone(settings["timeZone"]))
    return datetime.datetime.now()


def ceiling(settings, now):
    """The load ceiling at `now`: the ceiling of the first loadCeilings window holding it, the lowest in the table
    when none does, None when there is no table."""
    windows = settings.get("loadCeilings")
    if not windows:
        return settings.get("loadCeiling")
    minute = now.hour * 60 + now.minute
    for window in windows:
        start, end = minutes(window["from"]), minutes(window["to"])
        inside = start <= minute < end if start < end else (minute >= start or minute < end)
        if inside:
            return window["ceiling"]
    return min(window["ceiling"] for window in windows)


@functools.lru_cache(maxsize=None)
def libsystem():
    """libSystem's ACL and membership calls, with their argument and result types."""
    import ctypes
    lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    pointer, size = ctypes.c_void_p, ctypes.c_ssize_t
    for name, result, arguments in (
            ("acl_get_fd_np", pointer, [ctypes.c_int, ctypes.c_int]),
            ("acl_dup", pointer, [pointer]),
            ("acl_valid", ctypes.c_int, [pointer]),
            ("acl_free", ctypes.c_int, [pointer]),
            ("acl_size", size, [pointer]),
            ("acl_copy_ext_native", size, [pointer, pointer, size]),
            ("acl_get_entry", ctypes.c_int, [pointer, ctypes.c_int, ctypes.POINTER(pointer)]),
            ("acl_get_tag_type", ctypes.c_int, [pointer, ctypes.POINTER(ctypes.c_int)]),
            ("acl_get_flagset_np", ctypes.c_int, [pointer, ctypes.POINTER(pointer)]),
            ("acl_get_flag_np", ctypes.c_int, [pointer, ctypes.c_int]),
            ("acl_get_qualifier", pointer, [pointer]),
            ("mbr_uid_to_uuid", ctypes.c_int, [ctypes.c_uint32, ctypes.c_char_p]),
            ("mbr_gid_to_uuid", ctypes.c_int, [ctypes.c_uint32, ctypes.c_char_p]),
            ("mbr_uuid_to_id", ctypes.c_int,
             [ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_int)])):
        function = getattr(lib, name)
        function.restype, function.argtypes = result, arguments
    return lib


def group_members(group):
    """(the member GUIDs of the group whose GUID is `group`, whether that list is complete). macOS offers no evidence
    that any listing (pwd.getpwall, grp.getgrall's gr_mem, a directory-service record listing) is exhaustive: a user
    can be left out of every one (a non-owner whose primary group it is, a directory-node user, a calculated group
    such as localaccounts) while the system still places it in the group. So this never claims completeness: ((),
    False) for every group, with no enumeration and no lookup."""
    return (), False


class Undetermined(Exception):
    """A lookup that effective access depends on failed or can't be trusted."""


def acl_failure():
    """An OSError for an ACL call that failed: its errno, or EINVAL when it set none."""
    import ctypes
    code = ctypes.get_errno() or errno.EINVAL
    return OSError(code, os.strerror(code))


def acl_invalid():
    """An OSError for an ACL whose parts disagree with one another."""
    return OSError(errno.EINVAL, os.strerror(errno.EINVAL))


def read_acl(descriptor):
    """The extended ACL of the open `descriptor`, each entry (whether it is an allow, whether it applies only to
    descendants, its qualifier GUID, its native rights) in order, or None when it has none; an OSError when any part
    can't be read, or when the walk, the native external form and the size disagree, so a partial walk is never used.
    Only a copy is validated (acl_valid may reorder the ACL it checks)."""
    import ctypes
    lib = libsystem()
    ctypes.set_errno(0)
    acl = lib.acl_get_fd_np(descriptor, ACL_TYPE_EXTENDED)
    if not acl:
        if ctypes.get_errno() == errno.ENOENT:
            return None
        raise acl_failure()
    try:
        ctypes.set_errno(0)
        copy = lib.acl_dup(acl)
        if not copy:
            raise acl_failure()
        try:
            ctypes.set_errno(0)
            if lib.acl_valid(copy) != 0:
                raise acl_failure()
        finally:
            ctypes.set_errno(0)
            lib.acl_free(copy)
        ctypes.set_errno(0)
        size = lib.acl_size(acl)
        if size < 0:
            raise acl_failure()
        count, rest = divmod(size - KAUTH_FILESEC_HEADER, KAUTH_ACE_SIZE)
        if size < KAUTH_FILESEC_HEADER or rest or count > ACL_MAX_ENTRIES:
            raise acl_invalid()
        native = ctypes.create_string_buffer(size)
        ctypes.set_errno(0)
        written = lib.acl_copy_ext_native(native, acl, size)
        if written < 0:
            raise acl_failure()
        raw = native.raw
        if (written != size or struct.unpack_from("=I", raw, 0)[0] != KAUTH_FILESEC_MAGIC
                or struct.unpack_from("=I", raw, KAUTH_FILESEC_COUNT)[0] != count):
            raise acl_invalid()
        entries, entry = [], ctypes.c_void_p()
        for index in range(count + 1):
            ctypes.set_errno(0)
            found = lib.acl_get_entry(acl, ACL_NEXT_ENTRY if index else ACL_FIRST_ENTRY, ctypes.byref(entry))
            if index == count:
                if found != -1:
                    raise acl_invalid()  # not exactly -1: more entries, or an answer that isn't the end
                if ctypes.get_errno() != errno.EINVAL:
                    raise acl_failure()
            elif found != 0:
                raise acl_failure()
            else:
                entries.append(acl_entry(entry, raw, index))
        return entries
    finally:
        ctypes.set_errno(0)
        lib.acl_free(acl)


def acl_entry(entry, raw, index):
    """(allow, only inherit, qualifier GUID, native rights) of the walked `entry`, the `index`-th, checked against
    the native external form `raw`; an OSError when a call fails or the two disagree."""
    import ctypes
    lib = libsystem()
    tag = ctypes.c_int()
    ctypes.set_errno(0)
    if lib.acl_get_tag_type(entry, ctypes.byref(tag)) != 0:
        raise acl_failure()
    if tag.value not in (ACL_EXTENDED_ALLOW, ACL_EXTENDED_DENY):
        raise acl_invalid()
    flags = ctypes.c_void_p()
    ctypes.set_errno(0)
    if lib.acl_get_flagset_np(entry, ctypes.byref(flags)) != 0:
        raise acl_failure()
    ctypes.set_errno(0)
    only = lib.acl_get_flag_np(flags, ACL_ENTRY_ONLY_INHERIT)
    if only not in (0, 1):
        raise acl_failure()
    ctypes.set_errno(0)
    qualifier = lib.acl_get_qualifier(entry)
    if not qualifier:
        raise acl_failure()
    try:
        guid = ctypes.string_at(qualifier, 16)
    finally:
        ctypes.set_errno(0)
        lib.acl_free(qualifier)
    applicable, kind, rights = struct.unpack_from("=16sII", raw, KAUTH_FILESEC_HEADER + KAUTH_ACE_SIZE * index)
    if applicable != guid or kind & KAUTH_ACE_KINDMASK != tag.value:
        raise acl_invalid()
    return tag.value == ACL_EXTENDED_ALLOW, only == 1, guid, rights


def expanded(rights):
    """The native `rights` with each generic right replaced by the rights XNU expands it to at evaluation time;
    every other bit, recognized or not, kept as it is."""
    found = rights & ~GENERIC_RIGHTS
    for generic, specific in GENERIC_EXPANSIONS:
        if rights & generic:
            found |= specific
    return found


def uid_guid(uid):
    """The GUID of the user `uid`; Undetermined when it can't be found."""
    import ctypes
    found = ctypes.create_string_buffer(16)
    ctypes.set_errno(0)
    if libsystem().mbr_uid_to_uuid(uid, found) != 0:
        raise Undetermined()
    return found.raw


def gid_guid(gid):
    """The GUID of the group `gid`, which must exist (mbr_gid_to_uuid makes one up for any gid); else Undetermined."""
    import ctypes
    try:
        grp.getgrgid(gid)
    except (KeyError, OSError):
        raise Undetermined()
    found = ctypes.create_string_buffer(16)
    ctypes.set_errno(0)
    if libsystem().mbr_gid_to_uuid(gid, found) != 0:
        raise Undetermined()
    return found.raw


def identity(guid):
    """"user" or "group" when `guid` is established as an existing user or group, else None (mbr_uuid_to_id makes
    up an id for a GUID it doesn't know, so the account or group must also be found)."""
    import ctypes
    ident, kind = ctypes.c_uint32(), ctypes.c_int(-1)
    ctypes.set_errno(0)
    if libsystem().mbr_uuid_to_id(guid, ctypes.byref(ident), ctypes.byref(kind)) != 0:
        return None
    try:
        if kind.value == ID_TYPE_UID:
            pwd.getpwuid(ident.value)
            return "user"
        if kind.value == ID_TYPE_GID:
            grp.getgrgid(ident.value)
            return "group"
    except (KeyError, OverflowError, OSError):
        pass  # not found, or the lookup failed: not established
    return None


def might_match(deny, user):
    """Whether the deny for `deny` might match the credential of the user `user` (a GUID): never for NOBODY or
    OWNER (`user` is never the owner), for a deny established as a user only when it is that user, and otherwise
    (a group, GROUP, an unresolved qualifier) always, since a credential can leave out a group its account is in."""
    if deny in (NOBODY_PRINCIPAL, OWNER_PRINCIPAL):
        return False
    if deny != GROUP_PRINCIPAL and identity(deny) == "user":
        return deny == user
    return True


def requester(user, rights, denies):
    """None when the earlier `denies` naming the user `user` (a GUID) cover all of `rights`; else True when `user` is
    proven granted a recognized right of them (no earlier deny might match it), False when that can't be shown,
    which includes any unrecognized right left open, since it can't be proven effective."""
    for guid, denied in denies:
        if guid == user:
            rights &= ~denied
    if not rights:
        return None
    if rights & ~RECOGNIZED_RIGHTS:
        return False
    unsure = 0
    for guid, denied in denies:
        if denied & rights and might_match(guid, user):
            unsure |= denied
    return bool(rights & ~unsure & RECOGNIZED_RIGHTS)


def group_reason(group, rights, denies, owner):
    """The refusal for an allow of `rights` to the group `group` (a GUID), None when it reaches only the owner."""
    members, complete = group_members(group)
    if not complete:
        return ACL_UNDETERMINED
    for member in members:
        if member == owner():
            continue
        granted = requester(member, rights, denies)
        if granted is not None:
            return ACL_GRANTS if granted else ACL_UNDETERMINED
    return None


def allow_reason(guid, rights, denies, descriptor, owner_uid, owner):
    """The refusal for an allow of the uncovered `rights` to `guid` after `denies`, None when it reaches no other
    identity; `owner()` is the owner's GUID."""
    if guid in (OWNER_PRINCIPAL, NOBODY_PRINCIPAL):
        return None
    if guid == EVERYONE_PRINCIPAL:
        try:
            accounts = pwd.getpwall()
        except OSError:
            raise Undetermined()
        for account in accounts:
            if account.pw_uid == owner_uid:
                continue
            if requester(uid_guid(account.pw_uid), rights, denies):  # a failed lookup is Undetermined
                return ACL_GRANTS
        return ACL_UNDETERMINED
    if guid == GROUP_PRINCIPAL:
        try:
            owning = os.fstat(descriptor).st_gid
        except OSError:
            raise Undetermined()  # the owning group can't be read
        return group_reason(gid_guid(owning), rights, denies, owner)
    if guid == owner():
        return None
    kind = identity(guid)
    if kind == "user":
        return ACL_GRANTS if requester(guid, rights, denies) else ACL_UNDETERMINED
    if kind == "group":
        return group_reason(guid, rights, denies, owner)
    return ACL_UNDETERMINED


def acl_grant(descriptor, owner):
    """None when the extended ACL of the open folder `descriptor`, owned by the user `owner`, shows that no other
    identity has effective access; else the refusal: ACL_GRANTS when another identity is proven to have access,
    ACL_UNDETERMINED when that can't be shown either way, or that the ACL can't be read.

    Entries apply in order, the first matching one deciding each right; only-inherit and zero-rights entries apply
    to nothing here. An earlier deny covers an allow's right only when it carries that right and names the identical
    GUID or everyone (compared by bytes, no lookup); membership never establishes cover. OWNER and NOBODY allows
    reach no other identity, GROUP means the folder's owning group, an everyone allow reaches every other account,
    and a group allow reaches the members a complete membership source names. A right outside the recognized ones
    can't be proven effective, so it refuses as ACL_UNDETERMINED whenever it may reach another identity."""
    try:
        entries = read_acl(descriptor)
    except OSError as error:
        return "can't have its ACL read: %s" % error.strerror
    kept = [(allow, guid, expanded(rights)) for allow, only, guid, rights in entries or () if not only and rights]
    if not any(allow for allow, _, _ in kept):
        return None  # no allow grants anything, whoever the denies match
    known = []

    def owner_guid():
        if not known:
            known.append(uid_guid(owner))
        return known[0]
    try:
        for index, (allow, guid, rights) in enumerate(kept):
            if not allow:
                continue
            denies = [(other, denied) for grants, other, denied in kept[:index] if not grants]
            for other, denied in denies:
                if other in (guid, EVERYONE_PRINCIPAL):
                    rights &= ~denied
            if rights:
                reason = allow_reason(guid, rights, denies, descriptor, owner, owner_guid)
                if reason:
                    return reason
    except Undetermined:
        return ACL_UNDETERMINED
    return None


def open_folder(path):
    """An open descriptor of the lock folder `path`, made (mode 0700) when missing, its parents too; a Failure when it
    can't be made or opened, is a link, isn't a folder, isn't this user's or is open to other users. After the owner
    and mode checks, on macOS its extended ACL is read on the same descriptor (acl_grant): a Failure when it grants
    another identity access, when that can't be shown either way, or when it can't be read. Linux needs no ACL read:
    a POSIX access ACL's named-user and named-group entries are effective only through the ACL mask, which stat
    reports as the group mode bits, so any effective grant to another identity already sets st_mode & 0o070 and the
    mode check refuses it, and a default ACL grants no access to the folder itself."""
    parent = os.path.dirname(path)
    try:
        os.makedirs(parent, exist_ok=True)
    except OSError as error:
        raise Failure("%s can't be made: %s" % (parent, error.strerror))
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass  # an earlier run made it; its owner and mode are checked below
    except OSError as error:
        raise Failure("%s can't be made: %s" % (path, error.strerror))
    try:
        folder = os.open(path, FOLDER_FLAGS)
    except OSError as error:
        raise Failure("%s can't be opened as a folder: %s" % (path, error.strerror))
    found = os.fstat(folder)
    reason = None
    if found.st_uid != os.getuid():
        reason = "isn't this user's"
    elif found.st_mode & 0o077:
        reason = "is open to other users (mode %04o)" % stat.S_IMODE(found.st_mode)
    elif sys.platform == "darwin":
        reason = acl_grant(folder, found.st_uid)
    if reason:
        os.close(folder)
        raise Failure("%s %s" % (path, reason))
    return folder


def describe(slot, text):
    """One holder for the waiting and refusal lines: "<slot> pid <pid> running <command>", in %r form when it holds a
    character that isn't printable, so the line stays one line. Decode record bytes here so invalid encoding and
    decoder recursion or numeric formatting overflow use the same unreadable-record diagnostic for held and stale slots."""
    try:
        record = json.loads(text)
        holder = "pid %d running %s" % (record["pid"], shlex.join(record["command"]))
    except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
        return "%s an unreadable holder record" % slot
    return "%s %s" % (slot, holder if holder.isprintable() else repr(holder))


def try_slot(folder, number, path, name="slot"):
    """(slot file `name`-`number`'s open file, now held, its stale holder or None) when this process gets its flock,
    else (None, its holder)."""
    slot = "%s-%d" % (name, number)
    try:
        descriptor = os.open(slot, SLOT_FLAGS, 0o600, dir_fd=folder)
    except OSError as error:
        raise Failure("%s can't be opened: %s" % (os.path.join(path, slot), error.strerror))
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise Failure("%s is not an ordinary file" % os.path.join(path, slot))
        f = os.fdopen(descriptor, "r+")
    except BaseException:
        os.close(descriptor)
        raise
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        with f:
            return None, describe(slot, f.buffer.read())
    except BaseException:
        f.close()
        raise
    try:
        left = f.buffer.read()
    except BaseException:
        f.close()
        raise
    return f, (describe(slot, left) if left else None)


def try_slots(folder, capacity, path, name="slot"):
    """(the held slot file, its stale holder or None, []) for the first free slot of `name`-1 to `name`-`capacity`,
    else (None, None, each holder)."""
    holders = []
    for number in range(1, capacity + 1):
        held, holder = try_slot(folder, number, path, name)
        if held:
            return held, holder, []
        holders.append(holder)
    return None, None, holders


def attempt(folder, settings, path, reviewer=False):
    """(the held slot file, its stale holder or None, None) when a run may start now, else (None, None, why not). A
    `reviewer` run tries its reserved slot then development slots, with no load ceiling; any other only development slots, under
    the load ceiling."""
    if reviewer:
        held, stale, holders = try_slots(folder, 1, path, "reviewer")
        if held:
            return held, stale, None
        capacity, name, kind = settings.get("slots", CAPACITY) - 1, "slot", "development slots"
    else:
        limit = ceiling(settings, current_time(settings))
        if limit is not None:
            load = os.getloadavg()[0]
            if load > limit:
                return None, None, "the 1-minute load %.2f is over the ceiling %s" % (load, limit)
        capacity, name, kind = settings.get("slots", CAPACITY) - 1, "slot", "slots"
    held, stale, holders = try_slots(folder, capacity, path, name)
    if not held:
        return None, None, "all %d %s are held: %s" % (capacity, kind, "; ".join(holders))
    return held, stale, None


def acquire(folder, settings, path, wait, announce, clock=time, reviewer=False):
    """(the held slot file, its stale holder or None, the seconds waited, or None when it didn't wait); calls
    announce(line) once when it starts to wait, and raises Refused once `wait` seconds have passed. `reviewer` as in
    attempt."""
    held, stale, waited = acquire_run(folder, settings, path, wait, announce, clock, reviewer)
    return held[0], stale, waited


def guard_file(folder, path, name):
    """A private ordinary admission guard; a link, FIFO or device is refused before flock."""
    try:
        descriptor = os.open(name, SLOT_FLAGS, 0o600, dir_fd=folder)
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise Failure("%s is not an ordinary file" % os.path.join(path, name))
            return os.fdopen(descriptor, "r+")
        except BaseException:
            os.close(descriptor)
            raise
    except OSError as error:
        raise Failure("%s can't be opened: %s" % (os.path.join(path, name), error.strerror))


def attempt_run(folder, settings, path, reviewer, load):
    if not load or reviewer:
        held, stale, why = attempt(folder, settings, path, reviewer)
        return ([held] if held else []), stale, why
    limit = ceiling(settings, current_time(settings))
    if limit is not None and os.getloadavg()[0] > limit:
        return [], None, "the 1-minute load %.2f is over the ceiling %s" % (os.getloadavg()[0], limit)
    taken, stale = [], []
    try:
        for number in range(1, settings.get("slots", CAPACITY)):
            held, holder = try_slot(folder, number, path)
            if not held:
                return [], None, "a load run needs every development slot: %s" % holder
            taken.append(held)
            if holder:
                stale.append(holder)
        result, taken = taken, []
        return result, "; ".join(stale) or None, None
    finally:
        for held in taken:
            held.close()  # Never retain a partial allocation while waiting.


def acquire_run(folder, settings, path, wait, announce, clock=time, reviewer=False, load=False):
    """One admission owner, QA intent before admission mutex, and atomic load allocation."""
    start, announced, intent_held = clock.monotonic(), False, False
    with guard_file(folder, path, "qa-intent") as intent, guard_file(folder, path, "admission") as mutex:
        while True:
            why = "QA admission has priority"
            try:
                if not intent_held:
                    mode = fcntl.LOCK_EX if reviewer else fcntl.LOCK_SH
                    fcntl.flock(intent, mode | fcntl.LOCK_NB)
                    intent_held = True
                try:
                    fcntl.flock(mutex, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    try:
                        held, stale, why = attempt_run(folder, settings, path, reviewer, load)
                        if held:
                            return held, stale, (clock.monotonic() - start if announced else None)
                    finally:
                        fcntl.flock(mutex, fcntl.LOCK_UN)
                except BlockingIOError:
                    why = "another admission decision is in progress"
                finally:
                    if not reviewer:
                        fcntl.flock(intent, fcntl.LOCK_UN)
                        intent_held = False
            except BlockingIOError:
                # Nonblocking intent contention follows the timeout and retry path below.
                pass
            if clock.monotonic() - start >= wait:
                raise Refused("heavy-lock: refused after waiting %d s: %s" % (wait, why))
            if not announced:
                announce("heavy-lock: waiting up to %d s: %s" % (wait, why))
                announced = True
            clock.sleep(RETRY)


def record(held, command, holders=None):
    """Writes this holder's record, its process ID and `command`, to the held slot file `held`."""
    held.seek(0)
    held.truncate(0)
    found = {"pid": os.getpid(), "command": list(command)}
    if holders is not None:
        found["holders"] = holders
    held.write(json.dumps(found))
    held.flush()


def release(held, keep_record=False):
    """Empties the held slot file's record and closes it, which drops this process's flock. With `keep_record` the
    record stays: the slot keeper still holds the slot for a workload that outlived the command, and the next run
    reclaims it from that stale holder."""
    if not keep_record:
        held.seek(0)
        held.truncate(0)
    held.close()


def lock_path(runs, settings):
    """The lock folder: the settings' lockDir, else heavyRuns `runs`' lockDir, else LOCK_DIR, "<uid>" expanded and
    normalized."""
    return os.path.normpath(settings.get("lockDir", runs.get("lockDir", LOCK_DIR)).replace("<uid>", str(os.getuid())))


def slot_path(held, path):
    """The path of the held slot file `held`, a file of the lock folder `path`; None when none there is that file."""
    found = os.fstat(held.fileno())
    for name in sorted(os.listdir(path)):
        try:
            other = os.stat(os.path.join(path, name))
        except OSError:
            continue
        if (other.st_dev, other.st_ino) == (found.st_dev, found.st_ino):
            return os.path.join(path, name)
    return None


def run(command, environ, keep=(), broker=False, kept=None):
    """The exit status of `command`, run in its own process group with `environ` and the descriptors `keep` open;
    when this process is interrupted or terminated while it waits, it kills that whole group and reaps the command
    first. The stopping signals are blocked while the command starts and unblocked once that cleanup is in place, so
    one that arrives as it starts is handled there too (#1751); the command itself starts with this process's own
    signal mask.

    When `keep` holds slot descriptors (never for the broker), the command leads its own session and a slot keeper
    holds those descriptors too, from before the command can run until that session has ended (#1902): on macOS a
    sibling (keep_slots), on Linux the command's parent and child subreaper (run_kept). When the keeper still holds
    the slot for a workload that outlived the command, `kept`, a list, gets True, and main() leaves the record."""
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, STOPPING)
    if keep and not broker and sys.platform.startswith("linux"):
        return run_kept(command, environ, keep, mask, kept)
    try:
        keeper, writer = keep_slots(keep) if keep and not broker else (None, None)
    except BaseException:
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        raise

    def started():
        if keeper is None:
            os.setpgrp()
        else:
            os.setsid()  # also a new group whose ID is this pid, so stop()'s group signals are unchanged
            os.write(writer, b"C%d\n" % os.getpid())  # before exec: the keeper has the pid before the command runs
        if broker:
            signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)

    process = None
    try:
        try:
            process = subprocess.Popen(command, env=environ, preexec_fn=started, pass_fds=keep)
        except BaseException:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)
            raise
        try:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)
            code = process.wait()
        except BaseException:
            stop(process, broker)
            raise
        return 128 - code if code < 0 else code
    finally:
        if keeper is not None:
            hand_off(keeper, writer, None if process is None else process.pid, kept)


def close_others(keep):
    """Closes every descriptor above 2 through the descriptor limit except those in `keep`."""
    soft = resource.getrlimit(resource.RLIMIT_NOFILE)[0]
    limit = os.sysconf("SC_OPEN_MAX") if soft == resource.RLIM_INFINITY else soft
    start = 3
    for descriptor in sorted(found for found in keep if found >= 3):
        os.closerange(start, descriptor)
        start = descriptor + 1
    os.closerange(start, limit)


def quiet_descriptors():
    """Points 0-2 at the null device, so a keeper never holds its caller's output open."""
    null = os.open(os.devnull, os.O_RDWR)
    for descriptor in (0, 1, 2):
        os.dup2(null, descriptor)
    if null > 2:
        os.close(null)


def retire_disposable(identity, bound, remove, clock=time, missed=None):
    """Reserve the final half of short bounds (up to 30s) to confirm removal."""
    deadline = clock.monotonic() + bound
    clock.sleep(max(0, bound - min(30, bound / 2)))
    while True:
        remaining = deadline - clock.monotonic()
        if remaining <= 0 and missed is not None:
            missed()
            missed = None
        if remove(identity, remaining if remaining > 0 else 30):
            return clock.monotonic() <= deadline
        # A disconnected daemon cannot prove termination. Keep the kernel lock.
        remaining = deadline - clock.monotonic()
        clock.sleep(min(0.1, remaining) if remaining > 0 else 0.1)


def remove_disposable(identity, timeout, engine, docker=("docker",)):
    deadline = time.monotonic() + timeout
    def invoke(args):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(args, timeout)
        return subprocess.run([*docker, *args], capture_output=True, timeout=remaining)
    try:
        removed = invoke(["rm", "--force", "--volumes", identity])
        if removed.returncode == 0:
            return True
        actual = invoke(["info", "--format", "{{.ID}}"])
        if actual.returncode or actual.stdout.strip() != engine:
            return False
        inventory = invoke(["ps", "-aq", "--no-trunc", "--filter", "id=" + identity])
        return inventory.returncode == 0 and not inventory.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return False


def guard_disposable(identity, slots, bound, engine, docker):
    """Before docker start, give an independent keeper the live flocks and exact engine ID."""
    if not re.fullmatch("[a-f0-9]{64}", identity) or not slots or not whole(bound, 1) or not engine:
        raise Failure("invalid disposable slot reservation")
    for slot in slots:
        record(slot, ["disposable container", identity])
    reader, writer = os.pipe()
    ready, acknowledge = os.pipe()
    try:
        keeper = os.fork()
    except BaseException:
        os.close(reader)
        os.close(writer)
        os.close(ready)
        os.close(acknowledge)
        raise
    if keeper:
        os.close(reader)
        os.close(acknowledge)
        try:
            if os.read(ready, 1) != b"R":
                raise Failure("disposable keeper could not take custody before launch")
        except BaseException:
            os.close(writer)
            os.waitpid(keeper, 0)
            raise
        finally:
            os.close(ready)
        return keeper, writer
    initialized = False
    try:
        os.close(writer)
        os.close(ready)
        os.setsid()
        ignore_stopping()
        quiet_descriptors()
        close_others({reader, acknowledge, *(slot.fileno() for slot in slots)})
        os.write(acknowledge, b"R")
        os.close(acknowledge)
        initialized = True
        if os.read(reader, 1) != b"D":
            def report_missed():
                for slot in slots:
                    record(slot, ["disposable container", identity, "deadline missed; awaiting confirmed removal"])
            on_time = retire_disposable(identity, bound, lambda key, timeout: remove_disposable(key, timeout, engine, docker),
                                        missed=report_missed)
            for slot in slots:
                record(slot, ["retired disposable container", identity,
                              "within bound" if on_time else "deadline missed"])
        os._exit(0)
    except BaseException:
        if not initialized:
            os._exit(1)
        # Never release a reservation on an unverified cleanup error.
        while not remove_disposable(identity, 30, engine, docker):
            time.sleep(1)
        os._exit(1)


def finish_disposable(guard, removed):
    keeper, writer = guard
    try:
        if removed:
            os.write(writer, b"D")
    finally:
        os.close(writer)
    if removed:
        os.waitpid(keeper, 0)
    else:
        threading.Thread(target=os.waitpid, args=(keeper, 0), daemon=True).start()


def keep_slots(keep):
    """macOS: forks the slot keeper before the command exists and returns (its pid, the write end of its pipe). The
    keeper shares the held slots' open file descriptions, so their flocks stay held while it lives; it ignores the
    stopping signals, holds no other descriptor and ends only with os._exit, never touching the record. It leads a
    session of its own, so a signal to heavy-lock's process group (a SIGKILL to the whole group included) never reaches
    it, and heavy-lock waits for its ready byte, sent once it is in that session, before the command can start. A
    keeper that ends before it is ready raises OSError: no command starts unkept."""
    reader, writer = os.pipe()  # both close at exec; the command's child writes its pid before exec
    ready, readied = os.pipe()
    keeper = os.fork()
    if keeper == 0:
        try:
            os.close(writer)
            os.close(ready)
            os.setsid()
            for number in STOPPING:
                signal.signal(number, signal.SIG_IGN)
            quiet_descriptors()
            close_others(set(keep) | {reader, readied})
            os.write(readied, b"K")
            os.close(readied)
            watch(reader)
        finally:
            os._exit(0)
    os.close(reader)
    os.close(readied)
    try:
        started = os.read(ready, 1)
    finally:
        os.close(ready)
    if started != b"K":
        os.close(writer)
        os.waitpid(keeper, 0)
        raise OSError(errno.ECHILD, "the slot keeper ended before it was ready")
    return keeper, writer


def watch(reader, poll=KEEP_POLL):
    """The macOS keeper's loop: reads the command's pid (C<pid>, written before exec) until heavy-lock's done byte (D)
    or end of file (heavy-lock gone, SIGKILL included), then keeps the slot while session_alive(pid), checking every
    `poll` seconds. With no pid, no command exists and it returns at once."""
    data = b""
    while b"D" not in data:
        chunk = os.read(reader, 64)
        if not chunk:
            break
        data += chunk
    found = re.search(rb"C(\d+)\n", data)
    if found is None:
        return
    pid = int(found.group(1))
    if b"D" in data and session_ended(pid):
        return  # heavy-lock waits for this keeper only when the session has ended
    while session_alive(pid):
        time.sleep(poll)


def session_ended(pid):
    """Whether session_alive(pid) says false in any of SNAPSHOT_TRIES checks, KEEP_POLL seconds apart: a scan left
    unclean by an unrelated process that ended mid-scan doesn't count as a descendant that outlived the command, and
    stop()'s killed descendants, zombies (EPERM) until launchd reaps them, are normally gone by a later check. A live
    member, or zombies that linger, keep every check true, and the keeper holds the slot."""
    for attempt in range(SNAPSHOT_TRIES):
        if attempt:
            time.sleep(KEEP_POLL)
        if not session_alive(pid):
            return True
    return False


def hand_off(keeper, writer, pid, kept):
    """macOS, after the command is reaped, stopped or never started: tells the keeper (D) and, when the command's
    session has ended, reaps it, so it has let the slot go before main() releases it; otherwise leaves it holding the
    slot and adds True to `kept`."""
    try:
        os.write(writer, b"D")
    except OSError:
        pass  # the keeper has already gone
    os.close(writer)
    if pid is not None and not session_ended(pid):
        if kept is not None:
            kept.append(True)
        return
    os.waitpid(keeper, 0)


@functools.lru_cache(maxsize=None)
def libc():
    import ctypes
    return ctypes.CDLL(None, use_errno=True)


def kernel_sysctl(mib, size):
    """The bytes macOS's sysctl `mib` gives in a buffer of `size` bytes, or, when `size` is None, the size it needs; a
    failure raises OSError with its errno."""
    import ctypes
    name = (ctypes.c_int * len(mib))(*mib)
    length = ctypes.c_size_t(0 if size is None else size)
    data = None if size is None else ctypes.create_string_buffer(size)
    if libc().sysctl(name, len(mib), data, ctypes.byref(length), None, 0):
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number))
    return length.value if size is None else data.raw[:length.value]


def running(records):
    """[(pid, (seconds, microseconds))] of the kinfo_proc `records`, RECORD_SIZE bytes each, leaving out zombies, which
    run nothing: macOS's getsid() raises ESRCH for a zombie, and one can last for days, so a scan that inspected it
    would never be clean (the zombie fix)."""
    found = []
    for offset in range(0, len(records), RECORD_SIZE):
        if records[offset + 36] != SZOMB:
            found.append((struct.unpack_from("i", records, offset + 40)[0], struct.unpack_from("qi", records, offset)))
    return found


def snapshot_records(sysctl):
    """The complete fixed-width KERN_PROC_ALL records. It isn't atomic: the kernel
    collects the pids under its process-list lock and reads each record after releasing it, so a process that forks its
    successor and is reaped in between is missing. session_alive checks the command's group first, so a missed process
    can only keep the slot held longer, never release it. It is sized with no buffer, then read into that size plus a quarter;
    ENOMEM (the kernel's "buffer too small", which it returns instead of truncating) sizes it again, up to
    SNAPSHOT_TRIES times. A partial record or any other failure raises."""
    for _ in range(SNAPSHOT_TRIES):
        size = sysctl(KERN_PROC_ALL, None)
        try:
            records = sysctl(KERN_PROC_ALL, size + size // 4)
        except OSError as error:
            if error.errno == errno.ENOMEM:
                continue
            raise
        if len(records) % RECORD_SIZE:
            raise ValueError("the process table holds a partial record")
        return records
    raise OSError(errno.ENOMEM, "the process table never fit its buffer")


def snapshot(sysctl=kernel_sysctl):
    return running(snapshot_records(sysctl))


def inspect_process(pid):
    """(session ID, kernel start time) of process `pid`, the start time read after the session, so the session belongs
    to the snapshotted process only when the start time still matches. Neither read needs permission over the process.
    A process that has ended raises ProcessLookupError."""
    session = None
    try:
        session = os.getsid(pid)
        record = kernel_sysctl(KERN_PROC_ALL[:2] + (KERN_PROC_PID, pid), RECORD_SIZE)
    except PermissionError:
        # The all-process snapshot is available to ordinary users even when the per-PID read is denied.
        # Darwin's 64-bit kinfo_proc contains p_ruid, p_svuid and cr_uid at these SDK offsets.
        # The caller checks this record's start time against its original snapshot before trusting it.
        rows = snapshot_records(kernel_sysctl)
        for offset in range(0, len(rows), RECORD_SIZE):
            if struct.unpack_from("i", rows, offset + 40)[0] == pid:
                owners = {struct.unpack_from("I", rows, offset + field)[0] for field in (392, 396, 420)}
                if owners.isdisjoint({os.getuid(), os.geteuid()}):
                    if session is None:
                        # A foreign UID alone does not exclude a worker from our session. The
                        # kernel records EPROC_SLEADER for a session leader. All members of
                        # a POSIX process group otherwise belong to its leader's session.
                        if struct.unpack_from("i", rows, offset + 612)[0] & 2:
                            session = pid
                        else:
                            group = struct.unpack_from("i", rows, offset + 564)[0]
                            if group <= 0 or group == pid:
                                raise
                            try:
                                session = os.getsid(group)
                            except ProcessLookupError as missing_leader:
                                raise PermissionError(errno.EACCES, "cannot establish member's session") from missing_leader
                            if os.getpgid(pid) != group:
                                raise
                    return session, struct.unpack_from("qi", rows, offset)
                break
        raise
    if len(record) != RECORD_SIZE:
        raise ProcessLookupError(errno.ESRCH, "process %d has ended" % pid)
    return session, struct.unpack_from("qi", record, 0)


def scan_session(pid, processes, inspect):
    """True only when this scan of `processes`, [(pid, start time)], is clean and shows the session `pid` leads empty:
    every process inspected with `inspect` (its session, its start time), its start time unchanged (otherwise its pid
    was reused after the snapshot), and none in that session. A process that ended after the snapshot
    (ProcessLookupError) or any other failed inspection leaves the scan unclean: not empty."""
    for found, start in processes:
        try:
            session, now = inspect(found)
        except (OSError, ValueError):
            return False
        if now != start or session == pid:
            return False
    return True


def session_empty(pid, take_snapshot, inspect):
    """True only on positive evidence that the session `pid` leads has ended: a clean, empty scan of one snapshot, then
    a later snapshot holding no (pid, start time) identity not already inspected. Any new identity is inspected and
    scanned under the same rules and another snapshot is taken; no clock decides anything. A table that keeps changing
    for SNAPSHOT_TRIES snapshots says not empty, and the keeper tries again at its next check.

    Here a process that ended before its inspection (ProcessLookupError) counts as inspected: its identity can never
    come back, and a successor it forked is a new identity in the later snapshot, so that snapshot, not this scan,
    decides. On a busy machine some unrelated process ends during almost every scan, which would otherwise leave every
    scan unclean."""
    starts = {}

    def inspected_or_ended(found):
        try:
            return inspect(found)
        except ProcessLookupError:
            return None, starts[found]

    processes = take_snapshot()
    starts.update(processes)
    if not scan_session(pid, processes, inspected_or_ended):
        return False
    inspected = set(processes)
    for _ in range(SNAPSHOT_TRIES):
        new = [found for found in take_snapshot() if found not in inspected]
        if not new:
            return True
        starts.update(new)
        if not scan_session(pid, new, inspected_or_ended):
            return False
        inspected.update(new)
    return False


def session_alive(pid):
    """macOS: whether any process of the command's group (its ID is `pid`, which leads its own session) or of that
    session may still run. The group is checked first: a member there, or a check that fails for any reason other than
    ESRCH, counts as alive. EPERM holds too: macOS gives it for a group whose only members are zombies, and XNU's group
    iterator can also give it while missing a live member that a fork/reap handoff moved. Only ESRCH goes on to the
    session scan. The snapshot isn't atomic and can miss a live process, so the scan can only add holding: a member
    found, or a snapshot or inspection that fails, counts as alive."""
    try:
        os.kill(-pid, 0)
        return True
    except ProcessLookupError:
        pass
    except OSError:
        return True
    try:
        return not session_empty(pid, snapshot, inspect_process)
    except (OSError, ValueError):
        return True


class KeptCommand:
    """Linux: the command the slot keeper started, as run() and stop() see it. Its pid and group are the command's;
    waiting reads the keeper's exit report from `status` (a binary pipe file), so stop() signals the command's group
    only, and the keeper, outside that group, is never signaled."""

    def __init__(self, keeper, pid, status):
        self.keeper, self.pid, self.status, self.returncode, self.buffer = keeper, pid, status, None, b""

    def line(self, timeout=None):
        """The keeper's next report line, b"" at end of file; raises subprocess.TimeoutExpired after `timeout`."""
        end = None if timeout is None else time.monotonic() + timeout
        while b"\n" not in self.buffer:
            left = None if end is None else max(0, end - time.monotonic())
            if not select.select([self.status], [], [], left)[0]:
                raise subprocess.TimeoutExpired("the kept command", timeout)
            # There is one pipe reader. Only block stops while moving already-ready bytes
            # into durable object state, never while waiting for a live command to exit.
            previous = signal.pthread_sigmask(signal.SIG_BLOCK, STOPPING)
            try:
                chunk = os.read(self.status.fileno(), 256)
                if not chunk:
                    return b""
                self.buffer += chunk
            finally:
                signal.pthread_sigmask(signal.SIG_SETMASK, previous)
        previous = signal.pthread_sigmask(signal.SIG_BLOCK, STOPPING)
        try:
            found, _, self.buffer = self.buffer.partition(b"\n")
            if found.startswith(b"S"):
                self.returncode = int(found[1:])
            return found
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, previous)

    def launched(self):
        """Reads the command's pid (C<pid>, written by its child before exec) and whether it started (R), raising
        OSError when it couldn't (E<errno>) or the keeper ended first."""
        line = self.line()
        if line.startswith(b"C"):
            self.pid = int(line[1:])
            line = self.line()
        if line.startswith(b"E"):
            number = int(line[1:])
            raise OSError(number, os.strerror(number))
        if line != b"R" or self.pid is None:
            raise OSError(errno.ECHILD, "the slot keeper ended before the command started")

    def wait(self, timeout=None):
        """The command's exit status from the keeper's report (S<status>); the keeper's own when it ended first."""
        if self.returncode is None:
            line = self.line(timeout)
            self.returncode = int(line[1:]) if line.startswith(b"S") else self.keeper.wait()
        return self.returncode

    def outlived(self, stopped=False):
        """Whether the keeper still holds the slot once the command has been reaped: it reports K when children are
        left, and otherwise ends, closing its end. It reports G once the command's group has no member left, then K
        again when children remain. After stop(), which ends by killing that group, only the report after G counts:
        the one made when the command itself was reaped can predate the group kill."""
        self.wait()
        line = self.line()
        if line == b"G":
            return self.line() == b"K"
        if not stopped:
            return line == b"K"
        while line not in (b"G", b""):
            line = self.line()
        return line == b"G" and self.line() == b"K"


class ForkedKeeper:
    """The Linux keeper, forked by this heavy-lock, as KeptCommand waits for it: its pid and its exit status."""

    def __init__(self, pid):
        self.pid, self.returncode = pid, None

    def wait(self):
        if self.returncode is None:
            self.returncode = os.waitstatus_to_exitcode(os.waitpid(self.pid, 0)[1])
        return self.returncode


def run_kept(command, environ, keep, mask, kept):
    """Linux: run()'s path with the slot keeper as the command's parent. This heavy-lock, which already holds the
    slots, forks the keeper (keep_session); there is no other way to start one (#1902 security review). The keeper
    leads its own session, becomes the child subreaper and starts the command in a group of its own inside that
    session. run_kept learns the command's pid before it unblocks the stopping signals, returns the reported exit
    status, and adds True to `kept` when the keeper still holds the slot for descendants."""
    reader, writer = os.pipe()
    try:
        pid = os.fork()
    except BaseException:
        os.close(reader)
        os.close(writer)
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        raise
    if pid == 0:
        code = 127
        try:
            os.close(reader)
            code = keep_session([str(writer), ",".join(str(found) for found in keep), "--"] + list(command), environ,
                                mask)
        finally:
            os._exit(code)  # the keeper never runs this process's cleanup or touches the record
    os.close(writer)
    keeper = ForkedKeeper(pid)
    status = os.fdopen(reader, "rb", buffering=0)
    process, stopped = KeptCommand(keeper, None, status), False
    try:
        try:
            process.launched()
        except BaseException:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)
            raise
        try:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)
            code = process.wait()
        except BaseException:
            stopped = True
            stop(process)
            raise
        return 128 - code if code < 0 else code
    finally:
        if process.outlived(stopped):
            if kept is not None:
                kept.append(True)
        else:
            keeper.wait()
        status.close()


def keeper_signals():
    """The Linux keeper ignores the stopping signals and SIGPIPE, so neither a stop nor a failed report ends it."""
    for number in STOPPING + (signal.SIGPIPE,):
        signal.signal(number, signal.SIG_IGN)


def children_remain():
    """Whether this process still has a child, reaping none (Linux waitid WNOWAIT)."""
    try:
        os.waitid(os.P_ALL, 0, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    except ChildProcessError:
        return False
    return True


def group_gone(group):
    """Whether process group `group` has no member left, reaped ones only (a zombie still counts as a member)."""
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return False


def status_report(descriptor, command):
    """The Linux keeper's report for each reaped child, written to `descriptor`: for `command`, S<exit status>; then,
    at that reap or at the later reap that leaves the command's group (its pid) with no member, G; and after either,
    K when children are left. A failed write (heavy-lock already gone, its reader closed) is dropped."""
    state = {"reported": False, "gone": False}

    def report(pid, status):
        lines = b""
        if pid == command:
            state["reported"] = True
            lines += b"S%d\n" % os.waitstatus_to_exitcode(status)
        elif not state["reported"] or state["gone"]:
            return
        if group_gone(command):
            state["gone"] = True
            lines += b"G\n"
        elif pid != command:
            return  # the group still has a member: nothing new to report
        if hasattr(os, "waitid") and children_remain():
            lines += b"K\n"
        try:
            os.write(descriptor, lines)
        except OSError:
            pass

    return report


def reap_until_empty(waitpid, report, command=None):
    """The Linux keeper's loop: reaps every child, the command and each descendant the kernel reparents to it,
    passing each to `report`, and returns only when `waitpid` raises ChildProcessError (ECHILD), the kernel's statement
    that none remains."""
    observe_group = False
    while True:
        try:
            pid, status = waitpid(-1, os.WNOHANG if observe_group else 0)
        except ChildProcessError:
            return
        if pid:
            report(pid, status)
            if pid == command:
                observe_group = True
        if observe_group and group_gone(command):
            report(0, 0)  # G/K can follow a setpgid even when no further child has exited.
            observe_group = False
        elif not pid:
            time.sleep(KEEP_POLL)


def launch_kept(command, environ, keep, status):
    """Pin the still-blocked child's identity before admitting its executable."""
    gate, admit = os.pipe()
    errors, failed = os.pipe()
    try:
        child = os.fork()
    except OSError:
        for fd in (gate, admit, errors, failed):
            os.close(fd)
        raise
    if not child:
        try:
            os.close(admit)
            os.close(errors)
            if os.read(gate, 1) != b"R":
                os._exit(127)
            os.close(gate)
            os.setpgid(0, 0)
            for number in STOPPING + (signal.SIGPIPE,):
                signal.signal(number, signal.SIG_DFL)
            os.write(status, b"C%d\n" % os.getpid())
            for fd in keep:
                os.set_inheritable(fd, True)
            for entry in os.listdir("/proc/self/fd"):
                fd = int(entry)
                if fd >= 3 and fd != failed and fd not in keep:
                    try:
                        os.close(fd)
                    except OSError:
                        pass  # the directory listing's own descriptor is already closed
            os.execvpe(command[0], command, os.environ if environ is None else environ)
        except OSError as error:
            os.write(failed, str(error.errno or errno.ENOEXEC).encode())
        finally:
            os._exit(127)
    os.close(gate)
    os.close(failed)
    handle = None
    try:
        if not hasattr(os, "pidfd_open"):
            raise OSError(errno.ENOTSUP, "pidfd support is required")
        handle = os.pidfd_open(child)
        os.write(admit, b"R")
        error = os.read(errors, 32)
        if error:
            raise OSError(int(error), "cannot launch heavy command")
        return child, handle
    except BaseException:
        os.close(admit)
        admit = None
        if handle is not None:
            os.close(handle)
        os.waitpid(child, 0)
        raise
    finally:
        if admit is not None:
            os.close(admit)
        os.close(errors)


def keep_session(args, environ=None, mask=None):
    """The Linux slot keeper, run in the child run_kept forks from the heavy-lock that holds the slots; `args` is
    [<status descriptor>, <slot descriptors>, "--", <command>...], `environ` the command's environment and `mask` the
    signal mask to restore. It leads its own session, becomes the child subreaper and holds the inherited slot
    descriptors; the command's child joins a group of its own, restores the stopping
    signals and writes C<pid> before exec. The keeper reports R (started) or E<errno>, the command's exit status, and
    reaps until no descendant remains, then returns, and its process exits, dropping the flock."""
    status = int(args[0])
    keep = tuple(int(found) for found in args[1].split(",") if found)
    command = args[3:]
    os.setsid()
    if libc().prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0):
        os.write(status, b"E%d\n" % errno.EPERM)
        return 127
    keeper_signals()
    if mask is not None:
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)  # the stopping signals stay ignored here

    try:
        child, command_handle = launch_kept(command, environ, keep, status)
    except OSError as error:
        os.write(status, b"E%d\n" % (error.errno or errno.ENOEXEC))
        return 127
    try:
        os.write(status, b"R\n")
    except OSError:
        pass  # heavy-lock is gone (SIGKILL included): drop the report and keep the slot while the command lives
    quiet_descriptors()
    try:
        reap_until_empty(os.waitpid, status_report(status, child), child)
    finally:
        os.close(command_handle)
    return 0


def ignored(number, frame):
    """Keep a second stop from interrupting cleanup."""


def ignore_stopping():
    for number in STOPPING:
        signal.signal(number, ignored)
    signal.pthread_sigmask(signal.SIG_BLOCK, STOPPING)


def claim_start(witness):
    """One atomic decision: admission may start, or supervisor cancels before any wrapper can exist."""
    try:
        os.mkdir(witness + ".started", 0o700)
        return True
    except FileExistsError:
        return False


def ended_group(group):
    """Prove a Darwin group contains only gone/zombie members; inspection failures prove nothing."""
    if sys.platform != "darwin":
        return False
    import ctypes
    try:
        lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)

        def members():
            size = lib.proc_listpids(2, group, None, 0)  # PROC_PGRP_ONLY, same native inspection as native_process.
            if size <= 0:
                raise OSError("cannot size owned process group")
            data = (ctypes.c_int * (size // ctypes.sizeof(ctypes.c_int) + 1))()
            ctypes.set_errno(0)
            count = lib.proc_listpids(2, group, data, ctypes.sizeof(data))
            if count < 0 or count >= ctypes.sizeof(data) or (count == 0 and ctypes.get_errno()):
                raise OSError("incomplete owned process group")
            return set(data[:count // ctypes.sizeof(ctypes.c_int)])

        observed = members()
        for pid in observed:
            try:
                native_process(pid)
            except ProcessLookupError:
                continue  # proc_pidinfo returns ESRCH for zombies as well as reaped processes.
            return False  # A live member means the original permission failure must remain visible.
        # A member could have forked after the first list but before exiting. Never lose that descendant.
        return members().issubset(observed)
    except (OSError, ValueError):
        return False


def signal_group(process, number):
    """Signal an owned group, preserving denials unless native inspection proves it has ended."""
    try:
        os.killpg(process.pid, number)
    except PermissionError:
        if not ended_group(process.pid):
            raise


def stop(process, broker=False):
    """A native broker retains its lock while its admission child handles SIGINT and cleans its wrapper group."""
    ignore_stopping()
    if broker:
        # If cancellation wins the startup decision, admission cannot launch a wrapper even if it
        # has not forked yet. Otherwise admission already installed its handler before claiming start.
        number = signal.SIGKILL if claim_start(process.args[4]) else signal.SIGINT
        try:
            signal_group(process, number)
        except ProcessLookupError:
            pass  # Already reaped; retain the broker's existing cleanup ordering.
        # Admission owns the single GRACE and its wrapper group. A competing supervisor deadline can kill
        # admission before its final group kill/reap. The native broker exits only after admission completes.
        process.wait()
        return
    try:
        signal_group(process, signal.SIGTERM)
        process.wait(timeout=GRACE)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        pass  # Gone or out of grace: the final group kill below still removes any surviving descendants.
    try:
        signal_group(process, signal.SIGKILL)
    except ProcessLookupError:
        pass  # The group may have exited between the grace wait and this final kill.
    process.wait()


FIRST_STOP = {}  # the first stopping signal, recorded once by the handler that wins


def terminated(number, frame):
    # A later signal's handler can run before the first one's has recorded only at a bytecode boundary inside the
    # first handler's frame or a function it calls. The walk starts at this call's actual caller on every entry,
    # whatever `frame` is passed: when a terminated frame is on that chain, this call returns at once, and the handler
    # entered first records its own signal (#1962).
    caller = sys._getframe(1)
    while caller is not None:
        if caller.f_code is terminated.__code__:
            return
        caller = caller.f_back
    # One atomic claim: dict.setdefault stores this call's own new list only when no stop is recorded yet, and the
    # identity test says whether it was stored. A nested or later stop, of any signal (the same one too), returns
    # here at once; the first one recorded owns cleanup and the exit code.
    if FIRST_STOP.setdefault("signal", mine := [number]) is not mine:
        return
    ignore_stopping()
    raise SystemExit(128 + FIRST_STOP["signal"][0])


def account_home():
    return pwd.getpwuid(os.getuid()).pw_dir


def native_process_info(pid):
    """Kernel parent, lifetime and zombie flag; unavailable inspection raises, never means absent.

    Darwin's fixed-width proc_bsdinfo is 136 bytes (sys/proc_info.h); SZOMB is 5 (sys/proc.h).
    ESRCH can also describe an exited, unreaped Darwin child. Only an observer may treat it as stopped.
    """
    if sys.platform.startswith("linux"):
        with open("/proc/%d/stat" % pid, "rb") as f:
            fields = f.read().rpartition(b") ")[2].split()  # comm may contain spaces and parentheses
        return int(fields[1]), int(fields[19]), fields[0] == b"Z"
    if sys.platform != "darwin":
        raise Failure("native admission process inspection is unavailable on this platform")
    import ctypes
    lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    data = ctypes.create_string_buffer(136)
    ctypes.set_errno(0)
    size = lib.proc_pidinfo(pid, 3, 0, data, len(data))
    if size <= 0:
        raise OSError(ctypes.get_errno(), "cannot inspect admission process")
    if size != len(data):
        raise ValueError("incomplete admission process record")
    found, parent = struct.unpack_from("II", data.raw, 12)
    if found != pid:
        raise ValueError("admission process ID changed")
    return parent, struct.unpack_from("QQ", data.raw, 120), struct.unpack_from("I", data.raw, 4)[0] == 5


def native_process(pid, descriptor=None):
    """Kernel executable, complete argv, parent, lifetime and optional open vnode identity.
    Darwin layouts are the fixed-width proc_bsdinfo/vnode_fdinfowithpath ABI in sys/proc_info.h.
    No ps display, argv substring, caller path or environment supplies executable identity.
    """
    before = native_process_info(pid)[:2]
    if sys.platform.startswith("linux"):
        root = "/proc/%d" % pid
        executable = os.readlink(root + "/exe")
        with open(root + "/cmdline", "rb") as f:
            raw = f.read()
        if not raw or not raw.endswith(b"\0"):
            raise ValueError("incomplete admission argument vector")
        argv = [os.fsdecode(value) for value in raw[:-1].split(b"\0")]
        vnode = None
        if descriptor is not None:
            found = os.stat(root + "/fd/%d" % descriptor)
            vnode = found.st_dev, found.st_ino
        if before != native_process_info(pid)[:2]:
            raise ValueError("admission lifetime changed")
        return executable, argv, before[0], before[1], vnode
    import ctypes
    lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    libc = ctypes.CDLL(None, use_errno=True)

    image = ctypes.create_string_buffer(4096)
    if lib.proc_pidpath(pid, image, len(image)) <= 0:
        raise OSError(ctypes.get_errno(), "cannot inspect admission executable")
    mib = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2
    size = ctypes.c_size_t(0)
    if libc.sysctl(mib, 3, None, ctypes.byref(size), None, 0):
        raise OSError(ctypes.get_errno(), "cannot size admission arguments")
    data = ctypes.create_string_buffer(size.value)
    if libc.sysctl(mib, 3, data, ctypes.byref(size), None, 0):
        raise OSError(ctypes.get_errno(), "cannot inspect admission arguments")
    raw = data.raw[:size.value]
    argc = struct.unpack_from("i", raw)[0]
    offset = raw.index(b"\0", 4) + 1  # kernel exec path, followed by alignment NULs
    while offset < len(raw) and raw[offset] == 0:
        offset += 1
    parts = raw[offset:].split(b"\0")
    if argc < 1 or len(parts) <= argc:
        raise ValueError("incomplete admission argument vector")
    argv = [os.fsdecode(value) for value in parts[:argc]]
    vnode = None
    if descriptor is not None:
        data = ctypes.create_string_buffer(1200)  # proc_fileinfo24 + vnode_info152 + path1024
        if lib.proc_pidfdinfo(pid, descriptor, 2, data, len(data)) != len(data):
            raise OSError(ctypes.get_errno(), "cannot inspect admission slot")
        vnode = (struct.unpack_from("I", data.raw, 24)[0], struct.unpack_from("Q", data.raw, 32)[0])
    if native_process_info(pid)[:2] != before:
        raise ValueError("admission lifetime changed")
    return os.fsdecode(image.value), argv, before[0], before[1], vnode


def native_prefix():
    if sys.platform == "darwin":
        return ["/usr/bin/lockf", "-k", "-t", "0"]
    if sys.platform.startswith("linux"):
        return ["/usr/bin/flock", "--exclusive", "--nonblock", "--close"]
    raise Failure("native admission broker is unavailable on this platform")


TRUSTED_PYTHONS = {"darwin": ("/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3"),
                   "linux": ("/usr/bin/python3", "/usr/local/bin/python3")}  # fixed installations, each used only if present


def trusted_python_paths():
    """The fixed Python installations to consider on this platform: never a PATH or environment lookup."""
    return TRUSTED_PYTHONS["darwin" if sys.platform == "darwin" else "linux"]


@functools.lru_cache(maxsize=None)
def trusted_interpreters(candidate=None):
    """Resolve the supported absolute installations, never an environment-selected path or claimed argv[0].
    macOS Python launchers can exec their framework image; ask each fixed isolated installation for its kernel image.
    Resolve only until the candidate is verified, or the first available runtime for a new broker.
    Cache discovery in this process; every proof still rechecks the live child and broker in native_launch.
    """
    paths = trusted_python_paths()
    found = set()
    for path in paths:
        if not os.path.isfile(path):
            continue
        if sys.platform == "darwin":
            code = ("import ctypes,os\nlib=ctypes.CDLL('/usr/lib/libproc.dylib')\n"
                    "buf=ctypes.create_string_buffer(4096)\n"
                    "assert lib.proc_pidpath(os.getpid(),buf,len(buf)) > 0\nprint(os.fsdecode(buf.value))\n")
            done = subprocess.run([path, "-I", "-B", "-c", code], capture_output=True, text=True, timeout=5)
            if done.returncode or not os.path.isabs(done.stdout.strip()):
                raise Failure("cannot identify supported interpreter %s" % path)
            found.add(done.stdout.strip())
        else:
            found.add(os.path.realpath(path))
        if candidate is None or candidate in found:
            return found
    return found


def broker_command(witness, args, script=None):
    interpreter = native_process(os.getpid())[0]
    available = trusted_interpreters()
    if not available:
        raise Failure("no verified admission interpreter is available")
    if interpreter not in available:
        interpreter = min(available)  # Independently verified admission runtime; caller/wrapper Python is unrestricted.
    target = os.path.realpath(script or __file__)
    matrix = script is not None
    return native_prefix() + [witness, interpreter, "-I", "-B", "-X",
            "pycache_prefix=/nonexistent/%s-no-bytecode" % ("qa-matrix" if matrix else "heavy-lock"),
            target, "--native-matrix" if matrix else ADMISSION] + list(args)


def native_launch(pid, script, marker, cache, descriptor=None):
    """The immutable broker and its direct isolated Python child, rechecked for PID reuse."""
    child = native_process(pid, descriptor)
    parent = native_process(child[2])
    command = parent[1]
    prefix = native_prefix()
    if parent[0] != os.path.realpath(prefix[0]) or command[:4] != prefix:
        return None
    if len(command) < 12 or not os.path.isabs(command[4]):
        return None
    interpreter = command[5]
    if interpreter not in trusted_interpreters(interpreter):
        return None
    expected = [interpreter, "-I", "-B", "-X", "pycache_prefix=/nonexistent/%s-no-bytecode" % cache,
                script, marker]
    if (command[5:12] != expected or child[0] != interpreter or child[1] != command[5:]
            or native_process(child[2]) != parent or native_process(pid, descriptor) != child):
        return None
    return child, parent


def proves_launch(pid, number, found):
    """Bind the admitted slot's actual open vnode to the native broker's direct child and exact invocation."""
    proof = native_launch(pid, os.path.realpath(__file__), ADMISSION, "heavy-lock", number)
    return bool(proof and proof[0][4] == (found.st_dev, found.st_ino))


def supervised(args, environ, script=None):
    """Own the broker and its scratch before spawning; SIGINT reaches admission while the broker keeps waiting."""
    for number in STOPPING:
        signal.signal(number, terminated)
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, STOPPING)
    temporary = None
    try:
        temporary = tempfile.TemporaryDirectory(prefix="heavy-admission-")
        command = (broker_command(os.path.join(temporary.name, "broker"), args) if script is None else
                   broker_command(os.path.join(temporary.name, "broker"), args, script))
        # run owns the child before unblocking; restore the caller's mask in its child too.
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        return run(command, environ, broker=True)
    finally:
        if temporary is not None:
            temporary.cleanup()
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)


def say(line):
    print(line, file=sys.stderr, flush=True)


def refuse(line, code, environ):
    """`code`, after saying `line` on stderr and, when `environ` holds REFUSAL_VARIABLE as an absolute path, writing
    `line` and a newline there; a file that can't be written changes nothing else."""
    say(line)
    path = environ.get(REFUSAL_VARIABLE, "")
    if os.path.isabs(path):
        try:
            descriptor = os.open(path, REFUSAL_FLAGS, 0o600)
            try:
                os.write(descriptor, (line + "\n").encode("utf-8", errors="replace"))
            finally:
                os.close(descriptor)
        except (OSError, ValueError):
            pass  # best effort: the stderr line and the exit code already report the refusal
    return code


def argument_wait(args):
    """The admission and wrapper wait prefix; invalid input leaves no command."""
    if args[:1] != ["--wait"]:
        return None, args
    if len(args) < 2 or not SECONDS.fullmatch(args[1]):
        return None, []
    try:
        return int(args[1]), args[2:]
    except ValueError:
        return None, []


def load_requested(args, runs):
    _, command = argument_wait(args)
    return "wrapper" in runs and command[:1] == ["--load"]


def expected_slots(pid, require_load=False):
    """Complete load allocation from immutable native argv and pinned policy, never the writable slot record."""
    proof = native_launch(pid, os.path.realpath(__file__), ADMISSION, "heavy-lock")
    if not proof:
        raise Failure("native allocation issuer is unavailable")
    runs = load_project()
    _, args = argument_wait(proof[0][1][7:])
    load = load_requested(args, runs)
    if require_load and not load:
        raise Failure("authenticated issuer has no load grant")
    if not load or is_reviewer(runs, {}, pid):
        return None  # A regular or QA row holds exactly one verified slot.
    settings = load_settings({SETTINGS_FOLDER_VARIABLE: os.path.join(account_home(), ".config", "director")})
    total = tuning(runs, settings).get("slots", CAPACITY)
    return {"slot-%d" % number for number in range(1, total)}


def main(args, environ=None):
    environ = os.environ if environ is None else environ
    admitted_entry = args[:1] == [ADMISSION]
    if admitted_entry:
        args = args[1:]
        environ = {key: value for key, value in environ.items() if key != HOLDER_VARIABLE}
        environ[SETTINGS_FOLDER_VARIABLE] = os.path.join(account_home(), ".config", "director")
    launch_args = list(args)
    wait, args = argument_wait(args)
    if not args:
        return refuse(USAGE, 2, environ)
    try:
        runs = load_project()
        settings = load_settings(environ)
    except Failure as error:
        return refuse("heavy-lock: %s" % error, 2, environ)
    bound = tuning(runs, settings).get("orphanReclaimSeconds")
    disposable = args[:1] == ["--disposable"]
    if disposable:
        if "wrapper" in runs:
            return refuse("heavy-lock: project-wrapped commands require the managed disposable executor", 2, environ)
        if len(args) < 3 or not re.fullmatch("sha256:[0-9a-f]{64}", args[1]):
            return refuse("heavy-lock: --disposable requires an immutable image ID and command", 2, environ)
        image, args = args[1], args[2:]
    elif bound is not None:
        return refuse("heavy-lock: bounded heavy runs require a disposable executor", 2, environ)
    if "wrapper" not in runs and args[0].startswith("-"):
        return refuse(USAGE, 2, environ)
    if not admitted_entry and "wrapper" in runs:
        try:
            pinned = os.path.join(account_home(), ".config", "director", SETTINGS_FILE)
            if os.path.realpath(settings_path(environ)) == os.path.realpath(pinned):
                return supervised(launch_args, environ)
        except (Failure, OSError, ValueError) as error:
            return refuse("heavy-lock: %s" % error, 2, environ)
    command = [os.path.join(project_root(), runs["wrapper"])] + args if "wrapper" in runs else args
    wait = runs.get("waitSeconds", WAIT) if wait is None else wait
    for number in STOPPING:
        signal.signal(number, terminated)
    if admitted_entry:
        parent = native_process(os.getppid())
        prefix = native_prefix()
        if parent[0] == os.path.realpath(prefix[0]) and parent[1][:4] == prefix:
            if not claim_start(parent[1][4]):
                return 128 + signal.SIGINT  # Supervisor canceled before this entry was ready.
    path = lock_path(runs, settings)
    try:
        folder = open_folder(path)
        try:
            load = load_requested(args, runs)
            reviewer = is_reviewer(runs, environ)
            held, stale, waited = acquire_run(folder, tuning(runs, settings), path, wait, say,
                                              reviewer=reviewer, load=load)
        finally:
            os.close(folder)
    except Failure as error:
        return refuse("heavy-lock: %s" % error, 2, environ)
    except Refused as error:
        return refuse(str(error), 3, environ)
    except KeyboardInterrupt:
        return 128 + signal.SIGINT
    kept = []  # True once the slot keeper holds the slot for a workload that outlived the command
    try:
        proofs = []
        for item in held:
            proof = slot_path(item, path)
            if proof is None:
                return refuse("heavy-lock: the held slot file is gone from %s" % path, 2, environ)
            proofs.append("%d:%d:%s" % (item.fileno(), os.getpid(), proof))
        for item in held:
            if len(proofs) > 1:
                record(item, command, proofs)
            else:
                record(item, command)
        if any(slot_path(item, path) is None for item in held):
            return refuse("heavy-lock: the held slot file is gone from %s" % path, 2, environ)
        if stale:
            say("heavy-lock: reclaimed %s from a stale holder whose process is gone" % stale)
        if waited is not None or reviewer:
            say("heavy-lock: waited %.1f s for a slot (waiting time, not working time)" % (waited or 0))
        try:
            if disposable:
                # Resolve only the runtime installed beside this wrapper.
                sys.path.insert(0, os.path.dirname(HERE))
                from runtime.build_checks import run_container
                from runtime.dispatch import Refused as ExecutorRefused
                from runtime.worker import worker_argv
                try:
                    code, output = run_container(worker_argv(image, command), image, command,
                                                 reservation=(globals(), held, bound or 3600))
                except (ExecutorRefused, Failure, subprocess.SubprocessError) as error:
                    return refuse("heavy-lock: %s" % error, 2, environ)
                sys.stdout.buffer.write(output)
                return code
            inherited = {key: value for key, value in environ.items() if key != REFUSAL_VARIABLE}
            return run(command, dict(inherited, **{HOLDER_VARIABLE: proofs[0]}),
                       tuple(item.fileno() for item in held), kept=kept)
        except OSError as error:
            return refuse("heavy-lock: %s can't be run: %s" % (command[0], error.strerror), 127, environ)
    except KeyboardInterrupt:
        return 128 + signal.SIGINT
    finally:
        for item in held:
            release(item, keep_record=bool(kept))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
