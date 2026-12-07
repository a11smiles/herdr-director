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
import shlex
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import time

WAIT = 1800  # seconds a caller waits by default when project.json gives no heavyRuns.waitSeconds
RETRY = 0.05  # seconds between tries while waiting
GRACE = 10
ADMISSION = "--native-admission"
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
TUNING_KEYS = ("slots", "reviewerSlots", "timeZone", "loadCeiling", "loadCeilings")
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


def release(held):
    """Empties the held slot file's record and closes it, which drops its flock."""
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


def run(command, environ, keep=(), broker=False):
    """The exit status of `command`, run in its own process group with `environ` and the descriptors `keep` open;
    when this process is interrupted or terminated while it waits, it kills that whole group and reaps the command
    first. The stopping signals are blocked while the command starts and unblocked once that cleanup is in place, so
    one that arrives as it starts is handled there too (#1751); the command itself starts with this process's own
    signal mask."""
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, STOPPING)

    def started():
        os.setpgrp()
        if broker:
            signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)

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


@functools.lru_cache(maxsize=None)
def trusted_interpreters(candidate=None):
    """Resolve the supported absolute installations, never an environment-selected path or claimed argv[0].
    macOS Python launchers can exec their framework image; ask each fixed isolated installation for its kernel image.
    Resolve only until the candidate is verified, or the first available runtime for a new broker.
    Cache discovery in this process; every proof still rechecks the live child and broker in native_launch.
    """
    paths = ("/opt/homebrew/bin/python3", "/usr/bin/python3") if sys.platform == "darwin" else (
        "/usr/bin/python3", "/usr/local/bin/python3")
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
            inherited = {key: value for key, value in environ.items() if key != REFUSAL_VARIABLE}
            return run(command, dict(inherited, **{HOLDER_VARIABLE: proofs[0]}),
                       tuple(item.fileno() for item in held))
        except OSError as error:
            return refuse("heavy-lock: %s can't be run: %s" % (command[0], error.strerror), 127, environ)
    except KeyboardInterrupt:
        return 128 + signal.SIGINT
    finally:
        for item in held:
            release(item)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
