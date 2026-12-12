"""Run the full QA matrix on a pull request's exact head and write its evidence. Run through qa-matrix.sh:
qa-matrix.sh <pr number>
qa-matrix.sh --expected-head <sha> <pr number>
qa-matrix.sh --ref <sha> --rows <id,...>

The shell entry is supervised by the native admission broker. A heavy row verifies its direct matrix issuer,
isolated interpreter, exact argument vector and matching protected source at the tested head before claiming the
reserved QA slot. A source mismatch is refused explicitly; environment markers alone grant no QA admission.

The argument is the pull request's number, a positive decimal of ASCII digits (PR_NUMBER) and nothing else. The
head and the base are the commits one `gh pr view` names at the start (headRefOid and baseRefOid, each 40 lowercase
hex digits; a missing or malformed one is exit 2 with no row run). The evidence folder is
$TMPDIR/qa-matrix/pr-<number>-<head>/; TMPDIR must name a folder, a link to one included. qa-matrix and the run
folder below it are made mode 0700 when missing, and refused when either is a link, isn't a folder, can't be opened,
isn't this user's or is open to other users (open_folder); the evidence and log files are made mode 0600 and
opened with O_NOFOLLOW (FILE_FLAGS) in the run folder's open descriptor, so nothing is written through a planted link,
and refused unless they are regular files. Before each row and after the evidence, the run folder's path must still
name the folder opened, or the run is refused. The head is checked out, detached,
in a throwaway clone in the run folder, `clone`: cloned from this repository (ROOT), its origin set to this
repository's origin (get-url's line as it is, a relative local path joined onto ROOT), then that commit, and in the
PR form the base, fetched from the origin.
The clone is removed on every way out, SIGINT, SIGTERM and SIGHUP included, through the run folder's
descriptor only; those signals (CAUGHT) are held from the run folder's opening on and delivered only while the clone
is made or a row's process is waited on. Each row runs in its own process group;
an interrupted row's group gets SIGINT, and whatever is left of it is killed once the row's process ends or STOP
seconds pass, before the clone goes; a second signal while a row is stopping kills its group at once. A `clone`
already there, of any kind, is refused and kept.

The `--ref` form runs the chosen rows at a given commit, for a rerun on another branch: sha is 40 lowercase hex
digits and ids are matrix ids at that commit, comma-separated, none empty, none twice, each present (else exit 2 with
no row run); the rows run in matrix order. Its evidence folder is $TMPDIR/qa-matrix/ref-<sha>-<pid>/, made new each run
(an existing one is refused; one left empty because the run was refused before any row ran is removed), its evidence.md head line is `Commit <sha>.`, it makes no gh call and has no head-moved
check, and it isn't supervised: a heavy row runs as an ordinary development run. A command holding PLACEHOLDER is
BLOCKED (needs a PR number). The fixture lifecycle covers only the chosen rows that consume it. A row may declare
`failures: {parser, path}` selects the report for baseline-compare. For playwright-json with
`<row-id>.playwright.json`, qa-matrix gives the row a fresh report file. It uses the row's configured
split manifest variable or PLAYWRIGHT_JSON_OUTPUT_FILE when the project has no custom variable.

In the PR form, the rows are the `matrix` entries of .process/project.json at the PR's base commit, read once
with `git cat-file blob <base>:.process/project.json`, in their order, and run against the head: the head's own
project.json is never read, so it can't drop, empty, replace or add a row, and a base that moves during the run changes
nothing. The fixture contract and the ids the exemptions may name come from the same base project.json. In the --ref
form, the rows are the `matrix` entries of the commit's own project.json. Either way they are checked before any row
runs (FIELDS, ROW_ID; no NUL in a command part or cwd, and no lone surrogate escape in a command part, cwd or note);
the head's project.json (--ref form) and the exemptions must be regular files, or links to them.
A row's command runs exactly as written, from its `cwd` in the clone (the clone's root when
left out), with every PLACEHOLDER replaced by the PR number; a `heavy` row runs as the head's HEAVY_LOCK with that
command. A row's `note` is printed on stderr before it runs, never parsed. Rows named in the head's
.process-records/notes/qa-matrix-exemptions.md, by matrix id in the table's first cell, keep their own result
with EXEMPT and the ruling beside it.

A row's result: PASS on exit 0; BLOCKED when it can't start, its folder isn't at the head, can't have its refusal file
cleared, or (a heavy row) exits 2, 3 or 127 (LOCK_REFUSALS) and heavy-lock's refusal file holds a first line, which is the
result's text. A heavy row runs with HEAVY_LOCK_REFUSAL_FILE (REFUSAL_VARIABLE) naming <id>.refusal in the evidence
folder, removed just before the row starts; only heavy-lock writes it, when it returns having run nothing. A
command's own exit 2, 3 or 127, whatever its last line, is a FAIL, and a light row is never BLOCKED by it; FAIL
otherwise. Its summary is the last non-empty line of its output, read as UTF-8 with replacement
characters, which is saved whole in <id>.log. gh's own stderr is never passed on.
A `gh pr checks` row (PR_CHECKS) that ran and wasn't refused is decided instead by its CodeQL and Analyze checks alone
(SCANNING, qa-gate-check.py's whole-name rule), whatever gh's exit and its other checks: PENDING naming each one
pending, else FAIL naming each one that didn't pass, else FAIL when there is none, else PASS naming each one.

After the last row and the evidence file, the head alone is read from gh again (the base is not); when it moved during
the run, the run is refused (exit 2) naming both commits, and no block is printed.

Output: the QA block for the PR body on stdout, one table row per matrix row, holding no local path (LOCAL_PATH, an
absolute or ~/ path, or a file: URL's path in any case (file:/, file:///, file://localhost/), becomes LOCAL_MARKER; each
CR and LF shows as \\r and \\n), then a blank line and the evidence file's path, outside the block. The evidence file,
evidence.md in the evidence folder, lists each row's command, note, head, exit, summary, result and output file. In the
PR form, evidence.md's `PR <n> at head <sha>.` line is followed by `Matrix from base <sha>.`, and the block's table by a
blank line and the same base line.
Both outputs also carry a UTC row timing table. Wait seconds come from an exact completed wrapper record in the
row's output; run minutes are row wall minus wait. Incomplete, ambiguous or invalid measurements remain unknown.
Round wall includes setup, rows and clone cleanup; wait/run totals sum unrounded rows. External waits are separate.

Exit codes: 0 every row passed; 1 a row failed, was blocked or is pending, exempt or not; 2, with one line on stderr
and no row run, a bad argument (USAGE), TMPDIR, an evidence folder, gh's answer, a git step, the base's project.json
(PR form) or the commit's (--ref form), the head's exemptions, or (with one line, after rows ran) an evidence or log
file that can't be written, a run folder moved or replaced, or a head that moved;
128 + N when signal N (SIGINT, SIGTERM or SIGHUP) stops it, the row it was running interrupted first.
"""
import collections
import contextlib
import datetime
import time
import errno
import json
import os
import runpy
import re
import shlex
import signal
import stat
import subprocess
import sys
import types
import uuid

ADAPTER_OPTIONS = ("--pool", "--worker-metadata", "--repository-metadata")  # given to the project adapter, never to a row
OPTIONS_VARIABLE = "QA_MATRIX_ADAPTER_OPTIONS"  # launch hands them to the supervised run here, as JSON, never in its vector
POOL_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
OPTIONS_TEXT = "[--pool <name>] [--worker-metadata <path>] [--repository-metadata <path>]"
USAGE = "usage: qa-matrix.sh %s <pr number>" % OPTIONS_TEXT
TIMING_HEADING = "Row timing"  # the `## ` headings of an evidence.md that aren't rows, written by timing_table;
WAITS_HEADING = "External waits"  # baseline-compare reads NON_ROW_HEADINGS so the two can't drift
NON_ROW_HEADINGS = (TIMING_HEADING, WAITS_HEADING)
REF_USAGE = "usage: qa-matrix.sh %s --ref <sha> --rows <id,...>" % OPTIONS_TEXT
PR_NUMBER = re.compile(r"[1-9][0-9]*")
OID = re.compile(r"[0-9a-f]{40}")  # an object name gh prints
ROW_ID = re.compile(r"[a-z0-9][a-z0-9-]*")
URL_OR_SCP = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://|[^/]*:")  # a scheme:// URL, or scp-like: a : before any /
FIELDS = ("id", "command", "cwd", "heavy", "note", "failures", "stream")  # stream: a unit row's stream
PLACEHOLDER = "<pr number>"
PROJECT = os.path.join(".process", "project.json")
RETIRED_OFFLINE_LAUNCHER = ".process/project/train-check.sh"
RETIRED_OFFLINE_TREE_ENTRY = "100644 blob 044c9575e83f219d3ef878cd91d8cc7133d8417c\t" + RETIRED_OFFLINE_LAUNCHER
EXEMPTIONS = os.path.join(".process-records", "notes", "qa-matrix-exemptions.md")
HEAVY_LOCK = os.path.join(".process", "scripts", "heavy-lock")
WAITED = re.compile(r"heavy-lock: waited ([0-9]+\.[0-9]) s for a slot \(waiting time, not working time\)")
WAIT_REFUSAL = re.compile(r"heavy-lock: refused after waiting ([0-9]+) s: .+")
WAITING = re.compile(r"heavy-lock: waiting up to [0-9]+ s: .+")
LOCK_REFUSALS = (2, 3, 127)  # heavy-lock's exit codes when it runs nothing; a command can exit them too
REFUSAL_VARIABLE = "HEAVY_LOCK_REFUSAL_FILE"  # heavy-lock.py's variable naming the file it writes its refusal line to
REFUSAL_BYTES = 65536  # the most of a refusal file that is read
PR_CHECKS = ["gh", "pr", "checks"]
SCANNING = re.compile(r"CodeQL|Analyze(?: \([^()]*\))?")  # a code-scanning check's whole name, as qa-gate-check.py's
STOP = 30  # seconds an interrupted row has to end before it is killed
LOCAL_PATH = re.compile(r"(?:(?i:file:)|(?<![\w.:/]))(?:~/|/)[^\s,;()'\"`]+")  # file:, any case: :/, :/// and ://host/
LOCAL_MARKER = "(local path)"  # no angle brackets: GitHub's markdown hides <...> in a table cell
FOLDER_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
ACL_OPEN = "is open to other users (ACL)"  # acl_refusal: a non-owner has effective access
ACL_UNVERIFIED = "has an ACL whose access can't be verified as private"  # acl_refusal: effective access is unknown
ACL_TYPE_EXTENDED = 0x100  # sys/acl.h: macOS's extended ACL
EVERYONE_UUID = "ABCDEFAB-CDEF-ABCD-EFAB-CDEF0000000C"  # the everyone group (gid 12): every credential
ACL_LINE = re.compile(r"(user|group):([0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}):([^:]*):(-?[0-9]+|)"
                      r":(allow|deny)((?:,[a-z_]+)*):([a-z_]+(?:,[a-z_]+)*)")  # one acl_to_text entry line
AclEntry = collections.namedtuple("AclEntry", "tag uuid name id kind flags rights")  # one parsed ACL_LINE
FILE_FLAGS = os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
TERMINATING = (signal.SIGTERM, signal.SIGHUP)  # handled like SIGINT: the row stops, the clone goes
CAUGHT = {signal.SIGINT} | set(TERMINATING)  # held while the clone is removed, so a second one can't cut it short
HERE = os.path.dirname(os.path.realpath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
LOCAL_KIT = os.path.basename(os.path.dirname(HERE)) == ".process" and not os.path.isfile(os.path.join(HERE, "..", "release-manifest.json"))
if not LOCAL_KIT:
    sys.path.insert(0,HERE)
    from train_project import project_file
    ROOT = os.path.dirname(os.path.dirname(project_file(HERE)))


class Failure(Exception):
    """Nothing can run; the message is the one line to print."""


def unique_keys(where):
    """A JSON object hook giving an object's dict and refusing a key given twice, naming project.json `where` ("at the
    head" or "at the base <sha>")."""
    def hook(pairs):
        found = {}
        for key, value in pairs:
            if key in found:
                raise Failure("qa-matrix: %s %s repeats the key %s" % (PROJECT, where, key))
            found[key] = value
        return found
    return hook


def regular_file(path, name):
    """An open text file to read `path`, a regular file or a link to one, opened without waiting on a FIFO or device;
    a Failure naming `name` otherwise ("Is a directory" for a folder)."""
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    mode = os.fstat(descriptor).st_mode
    if not stat.S_ISREG(mode):
        os.close(descriptor)
        raise Failure("qa-matrix: %s at the head can't be read: %s" % (
            name, os.strerror(errno.EISDIR) if stat.S_ISDIR(mode) else "not a regular file"))
    os.set_blocking(descriptor, True)
    return open(descriptor, encoding="utf-8")


def project_object(load, where):
    """The project.json `load(hook)` parses with `hook` as its object hook, as a dict; a Failure naming it `where`
    when it isn't JSON, repeats a key or isn't an object."""
    try:
        found = load(unique_keys(where))
    except ValueError:
        raise Failure("qa-matrix: %s %s is not JSON" % (PROJECT, where))
    if not isinstance(found, dict):
        raise Failure("qa-matrix: %s %s is not a JSON object" % (PROJECT, where))
    return found


def read_project(clone):
    """The head's project.json in the clone as a dict, read only in the --ref form; a Failure naming why it can't be
    used."""
    try:
        with regular_file(os.path.join(clone, PROJECT), PROJECT) as f:
            return project_object(lambda hook: json.load(f, object_pairs_hook=hook), "at the head")
    except OSError as error:
        raise Failure("qa-matrix: %s at the head can't be read: %s" % (PROJECT, error.strerror))


def read_base_project(clone, base):
    """The project.json of the PR's base commit `base`, read from the clone's object store (never its work tree, which
    is the head's), as a dict; a Failure naming the base when it is missing or can't be used."""
    where = "at the base %s" % base
    text = call(["git", "-C", clone, "cat-file", "blob", "%s:%s" % (base, PROJECT)],
                "%s %s can't be read: git cat-file" % (PROJECT, where))
    project = project_object(lambda hook: json.loads(text, object_pairs_hook=hook), where)
    rows = project.get("matrix")
    if not isinstance(rows, list):
        return project
    retired = []
    for row in rows:
        command = row.get("command") if isinstance(row, dict) else None
        if (isinstance(command, list) and len(command) == 3 and
                command[:2] == ["sh", RETIRED_OFFLINE_LAUNCHER] and row.get("cwd", ".") == "."):
            retired.append(row)
    if retired:
        def launcher_at(revision):
            return call(["git", "-C", clone, "ls-tree", revision, "--", RETIRED_OFFLINE_LAUNCHER],
                        "read offline launcher at " + revision).rstrip("\n")

        # Only this exact base launcher has a shared equivalent. The selected script and
        # all other row settings still come from the trusted base policy.
        if launcher_at(base) == RETIRED_OFFLINE_TREE_ENTRY and not launcher_at("HEAD"):
            for row in retired:
                row["command"] = ["@process/scripts/pnpm-offline-check", row["command"][2]]
    return project


def entry_problem(entry, seen):
    """Why the matrix entry `entry` can't be used, or None; `seen` holds the ids before it."""
    if not isinstance(entry, dict):
        return "must be an object"
    unknown = [key for key in entry if key not in FIELDS]
    if unknown:
        return "unknown field %s" % unknown[0]
    row_id = entry.get("id")
    if not (isinstance(row_id, str) and ROW_ID.fullmatch(row_id)):
        return "id must match %s" % ROW_ID.pattern
    if row_id in seen:
        return "id %s is a duplicate" % row_id
    command = entry.get("command")
    if not (isinstance(command, list) and command and
            all(isinstance(part, str) and part and "\0" not in part for part in command)):
        return "command must be a non-empty list of non-empty strings with no NUL"
    if "cwd" in entry and not relative_folder(entry["cwd"]):
        return "cwd must be a relative folder with no .. part or NUL"
    if "heavy" in entry and not isinstance(entry["heavy"], bool):
        return "heavy must be true or false"
    if "note" in entry and not (isinstance(entry["note"], str) and entry["note"]):
        return "note must be a non-empty string"
    if "failures" in entry and not failures_shape(entry["failures"]):
        return "failures must be an object holding only a parser and a path, each a non-empty string"
    if "stream" in entry and not (isinstance(entry["stream"], str) and entry["stream"]):
        return "stream must be a non-empty string"
    if not all(utf8(text) for text in command + [entry.get("cwd", ""), entry.get("note", "")]):
        return "command, cwd and note must be UTF-8 text"
    return None


def failures_shape(value):
    """Whether the declaration contains a nonempty parser name and report path."""
    return (isinstance(value, dict) and set(value) == {"parser", "path"}
            and all(isinstance(text, str) and text for text in value.values()))


def utf8(text):
    """Whether `text` encodes as UTF-8: no lone surrogate escape."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def relative_folder(value):
    """Whether `value` is a folder below the clone's root: relative, not empty, with no .. part and no NUL."""
    return (isinstance(value, str) and value != "" and "\0" not in value and not os.path.isabs(value)
            and ".." not in value.split("/"))


def read_matrix(project, where):
    """The checked matrix entries of the project.json read `where` ("at the head" or "at the base <sha>"); a Failure
    naming the first bad one."""
    settings = os.path.join(HERE, "..", "runtime", "settings.py")
    if os.path.isfile(settings):
        try:
            project = runpy.run_path(settings)["expand_qa"](project)
        except ValueError as error:
            raise Failure("qa-matrix: %s: %s" % (where, error)) from error
    entries = project.get("matrix")
    if not (isinstance(entries, list) and entries):
        raise Failure("qa-matrix: %s %s: matrix must be a non-empty list" % (PROJECT, where))
    seen = []
    checked = []
    for number, entry in enumerate(entries, 1):
        problem = entry_problem(entry, seen)
        if problem:
            raise Failure("qa-matrix: %s %s: matrix entry %d: %s" % (PROJECT, where, number, problem))
        seen.append(entry["id"])
        name = entry["id"] + ".playwright.json"
        if entry.get("failures") == {"parser": "playwright-json", "path": name}:
            split = project.get("codex", {}).get("splitRows", {}).get(entry["id"], {})
            variable = split.get("manifest", "PLAYWRIGHT_JSON_OUTPUT_FILE")
            if not isinstance(variable, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", variable):
                raise Failure("qa-matrix: invalid Playwright manifest environment variable for " + entry["id"])
            entry = {**entry, "reportVariable": variable}
        checked.append(entry)
    return checked


def read_exemptions(clone, ids):
    """{matrix id: ruling} from the head's exemptions table; none when the file is missing."""
    path = os.path.join(clone, EXEMPTIONS)
    if not os.path.lexists(path):
        path = os.path.join(clone, ".process", "project", "qa-matrix-exemptions.md")
        if not os.path.lexists(path):
            return {}
    name = os.path.basename(EXEMPTIONS)
    try:
        with regular_file(path, name) as f:
            lines = f.read().splitlines()
    except (OSError, ValueError) as error:
        raise Failure("qa-matrix: %s at the head can't be read: %s" % (name, getattr(error, "strerror", error)))
    found, table = {}, 0
    for number, line in enumerate(lines, 1):
        if not line.lstrip().startswith("|"):
            continue
        table += 1
        if table <= 2:
            continue  # the table's header and its separator
        cells = [cell.strip() for cell in line.split("|")]
        if not (len(cells) == 6 and cells[5] == "" and all(cells[1:5])):
            raise Failure("qa-matrix: %s line %d: needs 4 non-empty cells" % (name, number))
        row_id = cells[1][1:-1] if len(cells[1]) > 2 and cells[1][0] == cells[1][-1] == "`" else cells[1]
        if row_id not in ids:
            raise Failure("qa-matrix: %s line %d: %s is not a matrix id" % (name, number, row_id))
        if row_id in found:
            raise Failure("qa-matrix: %s line %d: %s is exempted twice" % (name, number, row_id))
        found[row_id] = "%s, until %s (%s)" % (cells[2], cells[3], cells[4])
    return found


def call(args, what):
    """The stdout of `args` run from ROOT; a Failure naming `what` when it fails."""
    try:
        done = subprocess.run(args, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True)
    except OSError as error:
        raise Failure("qa-matrix: %s can't start: %s" % (what, error.strerror))
    if done.returncode != 0:
        raise Failure("qa-matrix: %s failed with exit %d" % (what, done.returncode))
    return done.stdout


def pr_view(number, fields):
    """The answer of `gh pr view <number> --json <fields>`, None when it isn't JSON; a Failure when gh fails."""
    out = call(["gh", "pr", "view", number, "--json", fields], "gh pr view %s" % number)
    try:
        return json.loads(out)
    except ValueError:
        return None


def pr_commit(number, found, ref):
    """The commit `found` (gh's answer) names for `ref` ("head" or "base", its <ref>RefOid); a Failure when it names
    none."""
    commit = found.get(ref + "RefOid") if isinstance(found, dict) else None
    if not (isinstance(commit, str) and OID.fullmatch(commit)):
        raise Failure("qa-matrix: gh pr view %s gave no %s commit" % (number, ref))
    return commit


def pr_commits(number):
    """(head, base) of the PR from one gh call (headRefOid, baseRefOid); a Failure when gh fails or gives either no
    commit."""
    found = pr_view(number, "headRefOid,baseRefOid")
    return pr_commit(number, found, "head"), pr_commit(number, found, "base")


def promotion_commits(source, number, branch, base, head):
    """Read the broker's two captured refs inside a disconnected promotion worker."""
    def resolve(ref):
        return call(["git", "--no-replace-objects", "-C", str(source), "rev-parse",
                     "--verify", ref + "^{commit}"], "promotion source " + ref).strip()
    if (resolve("refs/pull/%s/head" % number) != head
            or resolve("refs/remotes/origin/" + branch) != base):
        raise Failure("qa-matrix: promotion source differs from the observed base or head")
    return head, base


def moved_head(number):
    """The PR's head, read again after the run; the base is not read again, so a moved base changes nothing."""
    return pr_commit(number, pr_view(number, "headRefOid"), "head")


def check_out(head, clone, base=None, source=None):
    """Clones this repository into `clone` and checks out `head` from its origin, detached; fetches `base` too, when
    given, so its project.json can be read."""
    origin = source or call(["git", "-C", ROOT, "remote", "get-url", "origin"], "git remote get-url origin")
    origin = origin[:-1] if origin.endswith("\n") else origin  # only get-url's own line end; spaces are the URL's
    if not (URL_OR_SCP.match(origin) or os.path.isabs(origin)):
        origin = os.path.join(ROOT, origin)  # a relative local path, as git reads it from ROOT
    call(["git", "-C", ROOT, "clone", "--quiet", "--no-checkout", source or ROOT, clone], "git clone")
    call(["git", "-C", clone, "remote", "set-url", "origin", origin], "git remote set-url")
    call(["git", "-C", clone, "fetch", "--quiet", "origin", head], "git fetch")
    if base:
        call(["git", "-C", clone, "fetch", "--quiet", "origin", base], "git fetch")
    call(["git", "-C", clone, "checkout", "--quiet", "--detach", head], "git checkout")


def evidence_parent(environ):
    """$TMPDIR/qa-matrix, made when missing; a Failure naming TMPDIR when it can't be."""
    tmpdir = environ.get("TMPDIR")
    if not tmpdir:
        raise Failure("qa-matrix: TMPDIR is unset or empty")
    if not os.path.isdir(tmpdir):
        raise Failure("qa-matrix: TMPDIR %s is not a folder" % tmpdir)
    parent = os.path.join(os.path.abspath(tmpdir), "qa-matrix")
    os.close(open_folder(parent, "qa-matrix: TMPDIR %s can't hold the evidence" % tmpdir))
    return parent


def libsystem():
    """libSystem's ACL and membership calls, with their argument and result types."""
    import ctypes
    lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    pointer = ctypes.c_void_p
    for name, result, arguments in (
            ("acl_get_fd_np", pointer, [ctypes.c_int, ctypes.c_int]),
            ("acl_to_text", pointer, [pointer, pointer]),
            ("acl_free", ctypes.c_int, [pointer]),
            ("mbr_uid_to_uuid", ctypes.c_int, [ctypes.c_uint32, ctypes.c_char_p]),
            ("mbr_check_membership", ctypes.c_int, [ctypes.c_char_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_int)])):
        function = getattr(lib, name)
        function.restype, function.argtypes = result, arguments
    return lib


def parse_acl(text):
    """The entries of acl_to_text's `text` after its `!#acl 1` line, in order, as AclEntry; None when a line doesn't
    parse (a wrong field count, an unknown tag, a kind not allow or deny, a malformed UUID)."""
    lines = text.splitlines()
    if lines[:1] != ["!#acl 1"]:
        return None
    entries = []
    for line in lines[1:]:
        found = ACL_LINE.fullmatch(line)
        if found is None:
            return None
        tag, guid, name, ident, kind, flags, rights = found.groups()
        entries.append(AclEntry(tag, guid.upper(), name, int(ident) if ident else None, kind,
                                frozenset(flags.split(",")[1:]), frozenset(rights.split(","))))
    return entries


def read_acl(descriptor):
    """The extended ACL of the open `descriptor` as parse_acl's entries: [] when it has none (ENOENT), None when it
    can't be read or parsed. Every ACL buffer is freed."""
    import ctypes
    lib = libsystem()
    ctypes.set_errno(0)
    acl = lib.acl_get_fd_np(descriptor, ACL_TYPE_EXTENDED)
    if not acl:
        return [] if ctypes.get_errno() == errno.ENOENT else None
    try:
        text = lib.acl_to_text(acl, None)
        if not text:
            return None
        try:
            return parse_acl(ctypes.string_at(text).decode("utf-8", "replace"))
        finally:
            lib.acl_free(text)
    finally:
        lib.acl_free(acl)


def owner_uuid(uid):
    """The UUID of the user `uid` (mbr_uid_to_uuid), as acl_to_text writes one; None when it can't be found."""
    import ctypes
    found = ctypes.create_string_buffer(16)
    if libsystem().mbr_uid_to_uuid(uid, found) != 0:
        return None
    return str(uuid.UUID(bytes=found.raw)).upper()


def check_membership(user, group):
    """Whether the user with UUID `user` is a member of the group with UUID `group` (mbr_check_membership, which needs
    no complete roster): True or False, None when it can't say."""
    import ctypes
    member = ctypes.c_int()
    if libsystem().mbr_check_membership(uuid.UUID(user).bytes, uuid.UUID(group).bytes, ctypes.byref(member)) != 0:
        return None
    return member.value != 0


def group_members(group):
    """(the member user UUIDs of the group with UUID `group`, whether that list is complete). macOS offers no call that
    proves a group's membership complete (nested groups and primary-group members), so this is ((), False) for every
    group, and a group allow not covered by an everyone deny or a deny to the same group always refuses."""
    return (), False


def user_grant(user, unresolved, naming, is_member):
    """None when an earlier deny of `naming` (each naming the right) covers the user with UUID `user`: a deny to that
    user, or to a group `is_member` puts it in; else ACL_UNVERIFIED when the user is `unresolved` or a membership is
    unknown, ACL_OPEN when it is a resolved non-owner left uncovered."""
    if any(deny.tag == "user" and deny.uuid == user for deny in naming):
        return None
    answers = [is_member(user, deny.uuid) for deny in naming if deny.tag == "group"]
    if True in answers:
        return None
    return ACL_UNVERIFIED if unresolved or None in answers else ACL_OPEN


def allow_grant(allow, naming, owner_uid, owner, members, is_member):
    """The refusal for the right of the `allow` entry that no everyone deny and no deny to the same principal covers,
    given the earlier denies `naming` that right; None when it reaches only the owner. `owner()` is the owner's UUID,
    None when it can't be found."""
    if allow.tag == "user":
        if allow.id == owner_uid:
            return None
        granted = user_grant(allow.uuid, not allow.name or allow.id is None, naming, is_member)
        if granted is None:
            return None  # a verified deny covers it, whoever the owner is
        mine = owner()
        if mine is None:
            return ACL_UNVERIFIED  # the owner can't be told apart
        return None if allow.uuid == mine else granted
    if allow.uuid == EVERYONE_UUID:
        return ACL_UNVERIFIED if naming else ACL_OPEN  # a user or group deny: whether it covers everyone is unknown
    listed, complete = members(allow.uuid)
    if not complete:
        return ACL_UNVERIFIED  # completeness is never inferred, from an empty list either
    mine = owner()
    if mine is None:
        return ACL_UNVERIFIED
    found = {user_grant(member.upper(), False, naming, is_member) for member in listed if member.upper() != mine}
    return ACL_OPEN if ACL_OPEN in found else ACL_UNVERIFIED if ACL_UNVERIFIED in found else None


def acl_refusal(descriptor, owner_uid, members=group_members, is_member=check_membership):
    """None when the extended ACL of the open folder `descriptor`, owned by `owner_uid`, shows no effective grant to
    anyone but the owner; else the one-line reason: ACL_OPEN when a non-owner has effective access, ACL_UNVERIFIED when
    that can't be determined (the ACL can't be read or parsed, an unresolved principal, unknown membership).

    Entries apply in order; an only_inherit entry applies only to descendants and is ignored. Each right of an allow
    is effective unless an earlier deny naming it covers the allow's principal: a deny to everyone or to the same tag
    and UUID covers anyone; otherwise a deny to a user covers that user, and a deny to a group a user `is_member` of
    covers that user. A group allow reaches the members `members` lists only when it says the list is complete.

    macOS only. Off macOS this reads nothing and returns None: on Linux a POSIX.1e access ACL's named user and group
    entries are limited by its mask, which stat reports as the group mode bits, and its other entry is the other bits,
    so the mode check (st_mode & 0o077 == 0) already proves no non-owner effective grant; a default ACL grants no
    access to the folder itself."""
    if sys.platform != "darwin":
        return None
    entries = read_acl(descriptor)
    if entries is None:
        return ACL_UNVERIFIED
    entries = [entry for entry in entries if "only_inherit" not in entry.flags]
    known = []

    def owner():
        if not known:
            known.append(owner_uuid(owner_uid))
        return known[0]
    found = set()
    for index, allow in enumerate(entries):
        if allow.kind != "allow":
            continue
        denies = [entry for entry in entries[:index] if entry.kind == "deny"]
        for right in allow.rights:
            naming = [deny for deny in denies if right in deny.rights]
            if any((deny.tag, deny.uuid) in (("group", EVERYONE_UUID), (allow.tag, allow.uuid)) for deny in naming):
                continue
            found.add(allow_grant(allow, naming, owner_uid, owner, members, is_member))
    return ACL_OPEN if ACL_OPEN in found else ACL_UNVERIFIED if ACL_UNVERIFIED in found else None


def open_folder(path, cant_make=None):
    """An open descriptor of the folder `path`, made (mode 0700) when missing; a Failure, `cant_make` or "<path> can't
    be made" when it can't be, and when it is a link, isn't a folder, can't be opened, isn't this user's or is open to
    other users, by its mode or, after the owner and mode checks, its extended ACL (acl_refusal). Follows
    heavy-lock.py's open_folder."""
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass  # an earlier run made it; what it is, its owner and its mode are checked below
    except OSError as error:
        raise Failure("%s: %s" % (cant_make or "qa-matrix: %s can't be made" % path, error.strerror))
    try:
        folder = os.open(path, FOLDER_FLAGS)
    except OSError as error:
        raise Failure("qa-matrix: %s can't be opened as a folder: %s" % (path, error.strerror))
    found = os.fstat(folder)
    reason = None
    if found.st_uid != os.getuid():
        reason = "isn't this user's"
    elif found.st_mode & 0o077:
        reason = "is open to other users (mode %04o)" % (found.st_mode & 0o7777)
    else:
        reason = acl_refusal(folder, found.st_uid)
    if reason:
        os.close(folder)
        raise Failure("qa-matrix: %s %s" % (path, reason))
    return folder


def private_file(folder, path, name):
    """The descriptor of the file `name` in the open folder `folder` (the folder `path`), opened to read and write and
    emptied, made mode 0600 when missing, never through a link; a Failure naming it when it can't be."""
    try:
        descriptor = os.open(name, FILE_FLAGS | os.O_NONBLOCK, 0o600, dir_fd=folder)
    except OSError as error:
        raise Failure("qa-matrix: %s can't be written: %s" % (os.path.join(path, name), error.strerror))
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        raise Failure("qa-matrix: %s can't be written: not a regular file" % os.path.join(path, name))
    os.set_blocking(descriptor, True)
    return descriptor


def remove_clone(folder):
    """Removes `clone` from the open run folder `folder`, through descriptors only, so never through a link, ignoring
    errors as shutil.rmtree(ignore_errors=True) did."""
    try:
        top = os.open("clone", FOLDER_FLAGS | os.O_NONBLOCK, dir_fd=folder)
    except OSError:  # gone, or not a folder: a link or file is unlinked, never followed
        with contextlib.suppress(OSError):
            os.unlink("clone", dir_fd=folder)
        return
    try:
        empty(top)
    finally:
        os.close(top)
    with contextlib.suppress(OSError):
        os.rmdir("clone", dir_fd=folder)


def empty(descriptor):
    """Removes everything in the open folder `descriptor`, through descriptors only, ignoring errors."""
    for name in os.listdir(descriptor):
        try:
            child = os.open(name, FOLDER_FLAGS | os.O_NONBLOCK, dir_fd=descriptor)
        except OSError:  # a file, a link or anything else that isn't a folder
            with contextlib.suppress(OSError):
                os.unlink(name, dir_fd=descriptor)
            continue
        try:
            empty(child)
        finally:
            os.close(child)
        with contextlib.suppress(OSError):
            os.rmdir(name, dir_fd=descriptor)


def check_in_place(path, folder):
    """A Failure when the path `path` no longer names the open folder `folder`: moved or deleted, or a link or anything
    else put in its place."""
    try:
        found = os.lstat(path)
    except OSError:
        found = None  # deleted, moved with nothing put in its place, or a folder above it replaced or closed
    if found is None or not os.path.samestat(found, os.fstat(folder)):
        raise Failure("qa-matrix: %s was moved or replaced during the run" % path)


@contextlib.contextmanager
def unblocked():
    """SIGINT, SIGTERM and SIGHUP delivered only inside this block; held again on the way out."""
    signal.pthread_sigmask(signal.SIG_UNBLOCK, CAUGHT)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_BLOCK, CAUGHT)


def shown(entry, command):
    """The command as the block and evidence show it: heavy-lock's relative path, its folder when not the root."""
    text = "`%s`" % shlex.join(([HEAVY_LOCK] if entry.get("heavy") else []) + command)
    return "in `%s`: %s" % (entry["cwd"], text) if "cwd" in entry else text

# G5: L407 -> L408-L410 L664-L665
def row_folder(entry, clone, cwd=None):
    """The folder a row runs in: `cwd` when given (on_fixture's), else its `cwd` in the clone, else the clone."""
    if cwd is not None:
        return cwd
    return os.path.join(clone, entry["cwd"]) if "cwd" in entry else clone

# G5: L414 -> L415-L415
def row_argv(entry, command, clone):
    """The row's command, after the head's heavy-lock when the row is heavy."""
    admission = os.path.join(clone,HEAVY_LOCK) if LOCAL_KIT else os.path.join(HERE,"heavy-lock")
    argv = []
    for word in command:
        if word.startswith("@process/"):
            match = re.fullmatch(r"@process/scripts/([A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*)", word)
            if not match:
                raise Failure("qa-matrix: invalid installed script reference: " + word)
            word = os.path.join(HERE, match.group(1))
        argv.append(word)
    return ([admission] if entry.get("heavy") else []) + argv

# G5: L419-L420 -> L421-L422
def start_row(args, cwd, out, environ):
    """The row's process, started in `cwd` in a session and process group of its own, standard input closed, output
    and error to `out`, row_signals set before it runs; an OSError when it can't start."""
    return subprocess.Popen(args, cwd=cwd, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                            start_new_session=True, preexec_fn=row_signals, env=environ)

# G5: L426-L427 -> L428-L433 L1041-L1044
def wait_row(process, interruptible):
    """The process's exit code, its signals unblocked while it runs when `interruptible`; an interrupt (SIGINT, or
    SIGTERM or SIGHUP through terminated()) stops it, then goes on."""
    try:
        with unblocked() if interruptible else contextlib.nullcontext():
            return process.wait()
    except BaseException:
        stop(process)
        raise

# G5: L437 -> L438-L439
def read_output(out):
    """The whole of the open log `out`, decoded as UTF-8 with replacement characters."""
    out.seek(0)
    return out.read().decode("utf-8", errors="replace")

# G5: L443 -> L444-L452
def refusal_line(folder, name):
    """Read the first line of heavy-lock's regular refusal file in the evidence directory."""
    try:
        descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    except OSError:
        return None
    with os.fdopen(descriptor, "rb") as found:
        if not stat.S_ISREG(os.fstat(found.fileno()).st_mode):
            return None
        text = found.read(REFUSAL_BYTES).decode("utf-8", errors="replace")
    return text.split("\n", 1)[0].strip() or None


def scanning_result(lines):
    """(summary, result) of gh pr checks' `lines` from its CodeQL and Analyze checks (SCANNING) alone: PENDING naming
    each one pending, else FAIL naming each one that didn't pass, else FAIL when there is none, else PASS naming
    each one."""
    checks = [(line.split("\t") + [""])[:2] for line in lines]
    found = [(name, state) for name, state in checks if SCANNING.fullmatch(name)]
    pending = [name for name, state in found if state == "pending"]
    failed = [name for name, state in found if state != "pass"]
    if pending:
        return "pending: %s" % ", ".join(pending), "PENDING: %s" % ", ".join(pending)
    if failed:
        return "failed: %s" % ", ".join(failed), "FAIL"
    if not found:
        return "no CodeQL or Analyze check", "FAIL"
    return "passed: %s" % ", ".join(name for name, _ in found), "PASS"

# G5: L464 -> L465-L473
def row_result(command, code, text, refusal):
    """(exit code, summary, result, wait seconds or None) of a row that ran, from its exit code and output `text`."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    waited = wait_seconds(text.splitlines())
    if refusal:
        return code, None, "BLOCKED: %s" % refusal, waited
    if command[:3] == PR_CHECKS:
        summary, result = scanning_result(lines)
        return code, summary, result, waited
    return code, lines[-1] if lines else None, "PASS" if code == 0 else "FAIL", waited

# G5: L478 -> L479-L500 L664-L665
def run_row(entry, command, clone, folder, path, environ=None, interruptible=True, cwd=None):
    """(exit code or None, summary or None, result, wait seconds or None) of one row, output written to <id>.log in the open
    folder `folder` (the folder `path`); it runs in `cwd` when given (on_fixture's), else in its `cwd` in the clone."""
    cwd = row_folder(entry, clone, cwd)
    if not os.path.isdir(cwd):
        return None, None, "BLOCKED: folder %s isn't at the head" % entry["cwd"], 0
    args = row_argv(entry, command, clone)
    # A row may run a separate matrix for its own PR.
    environ = dict(os.environ if environ is None else environ)
    environ.pop("PROCESS_MATRIX_EXPECTED_HEAD", None)
    environ.pop("PROCESS_MATRIX_PROMOTION", None)
    if "reportVariable" in entry:
        name = entry["failures"]["path"]
        os.close(private_file(folder, path, name))
        environ[entry["reportVariable"]] = os.path.join(path, name)
    if not LOCAL_KIT:
        # Every row now runs inside its own checked-out head or its verified fixture checkout.
        environ.pop("PROCESS_PROJECT_ROOT",None)
    refusal = entry["id"] + ".refusal"
    if entry.get("heavy"):
        try:
            os.unlink(refusal, dir_fd=folder)
        except FileNotFoundError:
            pass
        except OSError as error:
            return None, None, "BLOCKED: can't clear %s: %s" % (refusal, error.strerror), 0
        environ = dict(os.environ if environ is None else environ, **{REFUSAL_VARIABLE: os.path.join(path, refusal)})
    with os.fdopen(private_file(folder, path, entry["id"] + ".log"), "w+b") as out:
        try:
            process = start_row(args, cwd, out, environ)
        except OSError as error:
            return None, None, "BLOCKED: can't start %s: %s" % (args[0], error.strerror), 0
        code = wait_row(process, interruptible)
        text = read_output(out)
    line = refusal_line(folder, refusal) if entry.get("heavy") and code in LOCK_REFUSALS else None
    return row_result(command, code, text, line)


def wait_seconds(lines):
    """One completed wrapper wait, zero with no wait evidence, or None when attribution is unavailable.

    The raw row output is read once; summaries and child logs are never rescanned. A timeout refusal reports a
    configured limit, not measured elapsed time. Repeated records have no event identities: neither sum nor deduplicate
    them into an invented measurement. A non-heavy row can invoke a wrapper itself, so its records count too.
    """
    completed = [(index, float(found.group(1))) for index, line in enumerate(lines) if (found := WAITED.fullmatch(line))]
    announced = [index for index, line in enumerate(lines) if WAITING.fullmatch(line)]
    if len(completed) > 1 or len(announced) > len(completed) or any(WAIT_REFUSAL.fullmatch(line) for line in lines):
        return None
    if completed and announced and announced[-1] > completed[0][0]:
        return None
    return sum(seconds for _, seconds in completed)


def current_time():
    """An aware UTC timestamp; patched in-process by deterministic tests, never from external input."""
    return datetime.datetime.now(datetime.timezone.utc)


def timing_table(timings, started, ended):
    """Shared row/round timing and external-wait guidance for evidence and the PR block."""
    lines = ["## " + TIMING_HEADING, "", "Automatic wall includes setup, rows, and cleanup; wait/run totals sum rows.", "",
             "| Row | Start | End | Minutes waited | Minutes run | Result |",
             "| --- | --- | --- | --- | --- | --- |"]
    waits, runs, unknown = [], [], []
    for row_id, start, end, waited, result in timings:
        elapsed = (end - start).total_seconds() if start is not None and end is not None else None
        reason = None
        if elapsed is None:
            reason = "row was not attempted."
        elif waited is None:
            reason = "wrapper wait is incomplete or ambiguous."
        elif waited > elapsed:
            reason = "wrapper wait exceeds measured row wall."
        if reason:
            unknown.append("Timing unavailable for %s: %s" % (row_id, reason))
            wait_text = run_text = "unknown"
        else:
            waits.append(waited / 60)
            runs.append((elapsed - waited) / 60)
            wait_text, run_text = "%.3f" % waits[-1], "%.3f" % runs[-1]
        lines.append("| %s | %s | %s | %s | %s | %s |" % (
            row_id, start.isoformat() if start is not None else "unknown",
            end.isoformat() if end is not None else "unknown", wait_text, run_text, cell(result)))
    lines.append("| Total | %s | %s | %s | %s | Wall: %.3f minutes |" % (
        started.isoformat(), ended.isoformat(), "unknown" if unknown else "%.3f" % sum(waits),
        "unknown" if unknown else "%.3f" % sum(runs), (ended - started).total_seconds() / 60))
    lines += [""] + unknown if unknown else []
    return lines + ["", "## " + WAITS_HEADING, "",
                    "Record manual waits separately with reason, observed start/end and time zone, duration, and evidence source.",
                    "Unknown times remain unknown; external waits are excluded from automatic totals."]


def stop(process):
    """Interrupts a row's whole process group, waits up to STOP seconds for the row's process to end, then kills
    whatever is left of the group and reaps the row; a second SIGINT, SIGTERM or SIGHUP while it waits kills the group
    at once, reaps the row and goes on unwinding, so nothing the row started is left running."""
    signal_group(process, signal.SIGINT)
    try:
        with unblocked():
            process.wait(STOP)
    except subprocess.TimeoutExpired:
        pass  # still running: killed below
    finally:
        signal_group(process, signal.SIGKILL)
        process.wait()


def signal_group(process, number):
    """Sends signal `number` to the row's process group, passing over a group that has ended: one that is gone, or
    (macOS refuses it with EPERM) one left with only processes that have ended."""
    try:
        os.killpg(process.pid, number)
    except (ProcessLookupError, PermissionError):
        pass  # the group has already ended (reaped, or only unreaped zombies on macOS): nothing to signal


def cell(text):
    """`text` for a table cell of the block, on one line: no local path, pipes escaped, each CR and LF shown as \\r and
    \\n, "-" for none."""
    return "-" if text is None else LOCAL_PATH.sub(LOCAL_MARKER, str(text)).replace("|", "\\|").replace(
        "\r", "\\r").replace("\n", "\\n")


PROJECT_FOLDER = "tools"  # scripts.projectFolder of project.json: the repository folder of project-owned scripts


def set_project_folder(project):
    """Reads scripts.projectFolder (default "tools"), the repository folder matrixFixture.projectScript may name a file
    in besides project/; a Failure when it isn't a plain folder name."""
    global PROJECT_FOLDER
    name = (project.get("scripts") or {}).get("projectFolder", "tools") if isinstance(project.get("scripts"), dict) else "tools"
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", name) or name in ("project", ".process"):
        raise Failure("qa-matrix: scripts.projectFolder must be one plain folder name")
    PROJECT_FOLDER = name


def fixture_path(clone, script):
    """Resolve a project tool in the selected revision, including pre-migration checkouts."""
    if not isinstance(script, str) or not re.fullmatch(r"(?:%s|project)/[A-Za-z0-9_-]+\.py" % re.escape(PROJECT_FOLDER), script):
        raise Failure("qa-matrix: matrixFixture projectScript must name a Python file under %s/ or project/" % PROJECT_FOLDER)
    folder, filename = script.split("/")
    root = os.path.realpath(clone)
    parent = os.path.join(root, PROJECT_FOLDER) if folder == PROJECT_FOLDER else os.path.join(root, ".process", "project")
    source = os.path.join(parent, filename)
    if os.path.commonpath([os.path.realpath(source), parent]) != parent:
        raise Failure("qa-matrix: matrixFixture projectScript resolves outside " + folder + "/")
    return source


def read_fixture(project, entries, clone):
    """The optional project fixture contract, validated before any row starts."""
    if "matrixFixture" not in project:
        return None
    found = project["matrixFixture"]
    ids = {entry["id"] for entry in entries}
    if not isinstance(found, dict) or set(found) - {"optionVariables", "runDirectoryVariable"} != {"rows", "projectScript"}:
        raise Failure("qa-matrix: matrixFixture needs rows and projectScript")
    variable = found.get("runDirectoryVariable", "PROCESS_FIXTURE_RUN_DIRECTORY")
    if not isinstance(variable, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", variable):
        raise Failure("qa-matrix: matrixFixture runDirectoryVariable must name an environment variable")
    rows, script = found["rows"], found["projectScript"]
    if (not isinstance(rows, list) or not all(isinstance(value, str) and value in ids for value in rows)
            or len(set(rows)) != len(rows)):
        raise Failure("qa-matrix: matrixFixture rows must be unique matrix IDs")
    source = fixture_path(clone, script)
    try:
        with regular_file(source, source):
            pass
    except (OSError, Failure):
        raise Failure("qa-matrix: matrixFixture projectScript can't be read: " + source) from None
    return found

# G5: L620 -> L621-L644
@contextlib.contextmanager
def private_fixture_file(path):
    """Open the round's private environment file without following links; do not expose its values on failure."""
    descriptor, folder, root = None, None, None
    try:
        root = os.open(path, FOLDER_FLAGS | os.O_NONBLOCK)
        folder = os.open("fixture", FOLDER_FLAGS | os.O_NONBLOCK, dir_fd=root)
        info = os.fstat(folder)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("fixture folder is not private")
        if acl_refusal(folder, info.st_uid):
            raise ValueError("fixture folder's ACL is not private")
        descriptor = os.open("environment.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError("not private")
        with os.fdopen(descriptor, encoding="utf-8") as source:
            descriptor = None
            yield source
    except (OSError, ValueError, TypeError, Failure):
        raise Failure("qa-matrix: fixture/environment.json must be a private environment object") from None
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if folder is not None:
            os.close(folder)
        if root is not None:
            os.close(root)

# G5: L648 -> L649-L655
def fixture_environment(path):
    """Read all validated environment additions once, at provisioning."""
    with private_fixture_file(path) as source:
        found = json.load(source, object_pairs_hook=unique_keys("at the head"))
        if not isinstance(found, dict) or not all(
                re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) and isinstance(value, str)
                and "\0" not in value and utf8(value) for key, value in found.items()):
            raise ValueError("invalid environment")
        return found

# G5: L659-L662 -> L664-L665 L649-L655; L663 -> L664-L665 L649-L655,L664-L665,L788,L815 L649-L655
def on_fixture(run, environ, folder=None, provisioned=False):
    """(cwd, environment) of a row on the round fixture provisioned with `--repo <run>/clone --output <run>/fixture`
: `environ` plus every variable fixture_environment(run) returns, and the row's folder `folder` (relative, ""
    for the root) in <run>/clone, where the adapter wrote the settings files the row's build reads; the cwd is None when
    `folder` is None (a split worker, whose tests were built in the checkout before its fixture existed).
    Each provisioned row gets a copy of the snapshot validated after setup (qa-matrix.py:649–655,664–665,788,815)."""
    cwd = None if folder is None else os.path.join(run, "clone", folder)
    return cwd, dict(environ) if provisioned else dict(environ, **fixture_environment(run))

# G5: L669 -> L670-L671 L619-L633,L665,L670-L671
def inherited_fixture(run, environ, folder):
    """Verify the private fixture path before copying the supervisor's snapshot for a child (qa-matrix.py:619–633,665,670–671)."""
    with private_fixture_file(run):
        return on_fixture(run, environ, folder, provisioned=True)


def adapter_options(action, environ):
    """The adapter options for `action` from OPTIONS_VARIABLE, which launch set from --pool, --worker-metadata and
    --repository-metadata: provision gets all that were given, drop only the pool (it validates the pool's servers)."""
    options = []
    for name, value in json.loads((environ or {}).get(OPTIONS_VARIABLE, "[]")):
        if action == "provision" or name == "--pool":
            options += [name, value]
    return options


def option_variables():
    """{option: variable name} the running kit's project.json gives under matrixFixture.optionVariables: the variable each
    adapter option also sets in the environment of every child the run starts, so a row, or an adapter from an older
    revision, finds it with no argument. Empty when the kit names none."""
    try:
        with open(os.path.join(ROOT,PROJECT), encoding="utf-8") as source:
            found = json.load(source)["matrixFixture"]["optionVariables"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return {name: value for name, value in found.items() if name in ADAPTER_OPTIONS and isinstance(value, str)}


def take_options(args):
    """(the adapter options as (name, value) pairs in the order given, the other arguments) of `args`, or (None, the
    usage line of its form) when an option has no value or is repeated, or (None, the refusal line) for a bad value."""
    options, rest, words = {}, [], iter(args)
    usage = REF_USAGE if any(word in ("--ref", "--rows") for word in args) else USAGE
    for word in words:
        if word not in ADAPTER_OPTIONS:
            rest.append(word)
            continue
        value = next(words, None)
        if value is None or word in options:
            return None, usage
        options[word] = value
    for name, value in options.items():
        if name == "--pool" and not POOL_NAME.fullmatch(value):
            return None, "qa-matrix: --pool must be codex or a session pool name"
        if name != "--pool" and not (os.path.isabs(value) and "\0" not in value):
            return None, "qa-matrix: %s must be an absolute path" % name
    return list(options.items()), rest


def fixture_stage(action, fixture, clone, folder, path, timings, environ=None):
    """Run the project adapter in an owned process group and record its actual elapsed time."""
    repo = os.path.realpath(clone)
    script = fixture_path(repo, fixture["projectScript"])
    admission = runpy.run_path(os.path.join(os.path.dirname(os.path.realpath(__file__)), "heavy-lock.py"))
    interpreter = admission["native_process"](os.getpid())[0]
    options = adapter_options(action, environ)
    given = list(zip(options[::2], options[1::2]))
    # The options travel only in the child's environment: the project's heavy-run admission takes the nine-word command and
    # no other, and an adapter from an older revision takes no option argument.
    command = [interpreter, "-I", "-B", script, action, "--repo", repo,
               "--output", os.path.join(os.path.realpath(path), "fixture")]
    variables = option_variables()
    child = dict(environ if environ is not None else os.environ,
                 **{variables[name]: value for name, value in given if name in variables})
    start = time.monotonic()
    try:
        return run_row({"id": ".fixture-" + action, "heavy": True}, command, clone, folder, path,
                       environ=child if given else None, interruptible=action != "drop")
    finally:
        end = time.monotonic()
        timings.append("%s: %.3f seconds (start=%.3f, end=%.3f)" % (action, end - start, start, end))
        with os.fdopen(private_file(folder, path, "fixture-timing.log"), "w", encoding="utf-8") as out:
            out.write("\n".join(timings) + "\n")


def drop_fixture(fixture, clone, folder, path, timings, environ=None):
    """Cleanup failures remain visible without replacing an in-flight signal or exception."""
    try:
        check_in_place(path, folder)
        _, summary, result, _ = fixture_stage("drop", fixture, clone, folder, path, timings, environ)
        if result == "PASS":
            return True
        detail = summary or result
    except (Failure, OSError) as error:
        detail = str(error)
    print("qa-matrix: fixture cleanup failed: " + detail + "; remaining resources unverified; recovery: "
          + os.path.join(path, "fixture"), file=sys.stderr, flush=True)
    return False

# G5: L759-L760 -> L761-L762
def fixture_span(fixture, entries):
    """(the fixture's consumer row ids, the index of the last of them in `entries`, -1 when none is there); no consumer
    without a fixture."""
    consumers = set(fixture["rows"]) if fixture else set()
    return consumers, max((index for index, entry in enumerate(entries) if entry["id"] in consumers), default=-1)

# G5: L766-L767 -> L768-L770
def pooled_environment(environ):
    """`environ` with the --pool option's pool in the pool variable, which every row reads and no row types (Copilot
    r1); None without the option or its variable."""
    pool = dict(json.loads((environ or {}).get(OPTIONS_VARIABLE, "[]"))).get("--pool")
    variable = option_variables().get("--pool")
    return dict(environ, **{variable: pool}) if pool is not None and variable else None

# G5: L774 -> L775-L775 L96-L96
def row_command(entry, number):
    """The row's command with each PLACEHOLDER replaced by the PR number, left as it is without one."""
    return [part.replace(PLACEHOLDER, number or PLACEHOLDER) for part in entry["command"]]

# G5: L779 -> L780-L781
def print_note(entry):
    """Prints the row's note, when it has one, as one stderr line."""
    if "note" in entry:
        print("qa-matrix: %s: %s" % (entry["id"], entry["note"]), file=sys.stderr, flush=True)

# G5: L785 -> L786-L790
def provisioned(fixture, clone, folder, path, timings, environ, pooled):
    """The round's (environment snapshot, block reason) after provisioning."""
    code, summary, result, _ = fixture_stage("provision", fixture, clone, folder, path, timings, environ)
    if result == "PASS":
        _, snapshot = on_fixture(path, pooled or environ)
        return snapshot, None
    return None, "fixture provisioning failed: " + (summary or result)

# G5: L794 -> L795-L798 L786-L790
def provision_fixture(fixture, clone, folder, path, timings, environ, pooled):
    """provisioned's answer, or why every consumer is blocked when it raises a Failure or an OSError."""
    try:
        return provisioned(fixture, clone, folder, path, timings, environ, pooled)
    except (Failure, OSError) as error:
        return None, "fixture provisioning failed: " + str(error)

# G5: L802-L803 -> L804-L808
def unrun_result(entry, consumer, blocked, number):
    """The BLOCKED result of a row that isn't run: a consumer while the fixture is blocked, or a row that needs a PR
    number without one; else None."""
    if consumer and blocked:
        return "BLOCKED: " + blocked
    if number is None and any(PLACEHOLDER in part for part in entry["command"]):
        return "BLOCKED: needs a PR number"
    return None

# G5: L812-L813 -> L814-L817
def attempt_row(entry, command, consumer, clone, folder, path, snapshot, pooled):
    """(exit code, summary, result, start, end, wait seconds) of a row run: a consumer where on_fixture puts it with its
    environment, any other row in its folder with the pooled environment, timed around the run."""
    start = current_time()
    place, given = on_fixture(path, snapshot, entry.get("cwd", ""), provisioned=True) if consumer else (None, pooled)
    code, summary, result, waited = run_row(entry, command, clone, folder, path, environ=given, cwd=place)
    return code, summary, result, start, current_time(), waited

# G5: L821 -> L822-L822
def dirty_reason(entry, result):
    """Why the fixture is blocked after a consumer row's `result`: dirty after any result but PASS; else None."""
    return None if result == "PASS" else "fixture may be dirty after %s (%s)" % (entry["id"], result)

# G5: L826 -> L827-L827
def with_exemption(entry, result, exemptions):
    """The row's result, with EXEMPT and its ruling when the row is exempt."""
    return "%s; EXEMPT: %s" % (result, exemptions[entry["id"]]) if entry["id"] in exemptions else result

# G5: L831-L833 -> L834-L839
def run_entry(entry, command, consumer, blocked, number, clone, folder, path, snapshot, pooled):
    """(exit code, summary, result, start, end, wait seconds, the fixture's block after it) of one row: not run, its
    exit and times unknown, when unrun_result blocks it; else attempted, a consumer's result deciding whether the
    fixture is dirty."""
    result = unrun_result(entry, consumer, blocked, number)
    if result is not None:
        return None, None, result, None, None, None, blocked
    code, summary, result, start, end, waited = attempt_row(entry, command, consumer, clone, folder, path, snapshot,
                                                            pooled)
    return code, summary, result, start, end, waited, dirty_reason(entry, result) if consumer else blocked

# G5: L843-L844 -> L845-L850
def record_row(evidence, entry, command, outcome, exemptions):
    """Adds one row's `outcome` (exit code, summary, result, start, end, wait seconds) to `evidence` (rows, passed, row
    timings): whether it passed, its table line with its result marked exempt when it is, and its timing line."""
    rows, passed, row_timings = evidence
    code, summary, result, start, end, waited = outcome
    passed.append(result == "PASS")
    result = with_exemption(entry, result, exemptions)
    rows.append((entry, shown(entry, command), code, summary, result))
    row_timings.append((entry["id"], start, end, waited, result))

# G5: L854 -> L855-L877; L866 -> L867 L864-L877
def run_entries(entries, fixture, exemptions, number, clone, folder, path, environ, hosted_checks=None):
    """Execute ordered rows with a single fixture lifetime and no dirty-state reuse."""
    rows, passed, timings, row_timings = [], [], [], []
    consumers, last = fixture_span(fixture, entries)
    started, attempted, blocked, snapshot = False, False, None, None
    pooled = pooled_environment(environ)
    try:
        for index, entry in enumerate(entries):
            command = row_command(entry, number)
            print_note(entry)
            check_in_place(path, folder)
            consumer = entry["id"] in consumers
            if consumer and not attempted:
                started, attempted = True, True  # from here a drop is owed, whatever the provisioning does
                snapshot, blocked = provision_fixture(fixture, clone, folder, path, timings, environ, pooled)
            if hosted_checks and command==PR_CHECKS+[number] and not consumer:
                start=current_time()
                text=hosted_checks["output"]
                with os.fdopen(private_file(folder,path,entry["id"]+".log"),"wb") as output:
                    output.write(text.encode())
                code,summary,result,waited=row_result(command,hosted_checks["exit"],text,None)
                outcome=(code,summary,result,start,current_time(),waited)
            else:
                *outcome, blocked = run_entry(entry, command, consumer, blocked, number, clone, folder, path, snapshot,
                                              pooled)
            record_row((rows, passed, row_timings), entry, command, outcome, exemptions)
            if index == last and started:
                started = False
                passed.append(drop_fixture(fixture, clone, folder, path, timings, environ))
    finally:
        if started:
            drop_fixture(fixture, clone, folder, path, timings, environ)
    return rows, passed, row_timings


def run(number, environ, ref=None):
    """Preserve the caller's mask even when a signal handler interrupts a mask transition."""
    original = signal.pthread_sigmask(signal.SIG_BLOCK, [])
    try:
        return run_matrix(number, environ, ref)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, original)


def matrix_memory():
    rules = runpy.run_path(os.path.join(HERE, "launch-rules.py"))
    try:
        return rules["free_memory"](), rules["settings"]()["memoryFloorGiB"]
    except (rules["Failure"], rules["STATE"].Failure, ValueError, OSError, subprocess.SubprocessError) as error:
        raise Failure("qa-matrix: full matrix free memory could not be measured") from error


def check_matrix_memory(entries, selected):
    if entries and len(selected) == len(entries):
        free, floor = matrix_memory()
        if free < floor:
            raise Failure("qa-matrix: %.2f GiB free memory is below the %s GiB full matrix floor" % (free, floor))


def run_matrix(number, environ, ref=None):
    """The exit code of running every row of PR `number`'s base matrix at its head; a Failure when nothing can run. With
    `ref`, (commit,
    chosen ids) and no `number`: the chosen rows at that commit, in a new evidence folder, with no gh call."""
    started = current_time()
    parent = evidence_parent(environ)
    snapshot = environ.get("PROCESS_MATRIX_PROMOTION")
    source = ROOT if snapshot else None
    if ref:
        head, base = ref[0], None
        path = os.path.join(parent, "ref-%s-%d" % (head, os.getpid()))
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            raise Failure("qa-matrix: %s already exists" % path)
        except OSError:
            pass  # open_folder below names why it can't be made
    else:
        capture = json.loads(snapshot) if snapshot else []
        head, base = promotion_commits(source,number,*capture[:3]) if snapshot else pr_commits(number)
        expected = environ.get("PROCESS_MATRIX_EXPECTED_HEAD")
        if expected is not None and head != expected:
            raise Failure("qa-matrix: PR %s expected head %s, observed %s" % (number, expected, head))
        path = os.path.join(parent, "pr-%s-%s" % (number, head))
    clone = os.path.join(path, "clone")
    folder = open_folder(path)
    try:
        held = signal.pthread_sigmask(signal.SIG_BLOCK, CAUGHT)
        if os.path.lexists(clone):
            raise Failure("qa-matrix: %s already exists" % clone)
        try:
            with unblocked():
                if snapshot:
                    check_out(head,clone,base,source)
                else:
                    check_out(head, clone, base)
            if ref:
                project, where = read_project(clone), "at the head"
            else:
                project, where = read_base_project(clone, base), "at the base %s" % base
            set_project_folder(project)
            entries = read_matrix(project, where)
            fixture = read_fixture(project, entries, clone)
            if fixture and fixture["rows"] and os.path.lexists(os.path.join(path, "fixture")):
                raise Failure("qa-matrix: fixture output already exists: " + os.path.join(path, "fixture"))
            exemptions = read_exemptions(clone, [entry["id"] for entry in entries])
            selection = (base,capture[3:]) if snapshot and len(capture)>3 else ref
            selected = chosen_rows(entries, selection)
            check_matrix_memory(entries, selected)
            entries = selected
            extra = {}
            captured = os.path.join(os.path.dirname(os.path.dirname(HERE)), "process-scanning.json")
            if snapshot and not ref and os.path.isfile(captured):
                with open(captured,encoding="utf-8") as file:
                    checks=json.load(file)
                if (checks["pr"],checks["base"],checks["head"])!=(int(number),base,head):
                    raise Failure("qa-matrix: hosted scanning receipt differs from the measured PR")
                extra["hosted_checks"]=checks
            rows, passed, timings = run_entries(entries, fixture, exemptions, number, clone, folder, path, environ,**extra)
        finally:
            remove_clone(folder)
            signal.pthread_sigmask(signal.SIG_SETMASK, held)
        timing = timing_table(timings, started, current_time())
        subject = (["Commit %s." % head] if ref
                   else ["PR %s at head %s." % (number, head), "Matrix from base %s." % base])
        write_evidence(folder, path, subject, head, rows, timing)
        check_in_place(path, folder)
    finally:
        if ref:
            with contextlib.suppress(OSError):
                os.rmdir(path)  # only an empty folder goes: a run that wrote evidence keeps it
        os.close(folder)
    evidence = os.path.join(path, "evidence.md")
    # The promotion broker reobserves the hosted PR after the disconnected worker exits.
    moved = head if ref or snapshot else moved_head(number)
    if moved != head:
        raise Failure("qa-matrix: PR %s's head moved from %s to %s during the run" % (number, head, moved))
    block = ["## QA matrix", "", "| Row | Command | Head | Exit | Summary | Result |",
             "| --- | --- | --- | --- | --- | --- |"]
    block += ["| %s | %s | %s | %s | %s | %s |" % (entry["id"], cell(command), head, cell(code), cell(summary),
                                                    cell(result)) for entry, command, code, summary, result in rows]
    source = [] if ref else ["Matrix from base %s." % base, ""]
    print("\n".join(block + [""] + source + timing + ["", evidence]))
    return 0 if all(passed) else 1


def chosen_rows(entries, ref):
    """The matrix entries to run: all of them, or with `ref` only the chosen ids, in matrix order; a Failure naming the
    first id that isn't a matrix id at the commit."""
    if not ref:
        return entries
    known = {entry["id"] for entry in entries}
    for row_id in ref[1]:
        if row_id not in known:
            raise Failure("qa-matrix: --rows names %s, which is not a matrix id at %s" % (row_id, ref[0]))
    return [entry for entry in entries if entry["id"] in ref[1]]


def ref_arguments(args):
    """(commit, ids) of `--ref <sha> --rows <id,...>`, or None when `args` aren't exactly that form."""
    if not (len(args) == 4 and args[0] == "--ref" and args[2] == "--rows" and OID.fullmatch(args[1])):
        return None
    ids = args[3].split(",")
    return (args[1], ids) if all(ROW_ID.fullmatch(row_id) for row_id in ids) else None


def write_evidence(folder, path, subject, head, rows, timing):
    """Writes evidence.md in the open folder `folder` (the folder `path`), replacing it whole; `subject` is its head
    lines: "PR <number> at head <sha>." then "Matrix from base <sha>.", or "Commit <sha>."."""
    lines = ["# QA matrix evidence", ""] + subject
    for entry, command, code, summary, result in rows:
        lines += ["", "## %s" % entry["id"], "", "- Command: %s" % command]
        lines += ["- Note: %s" % entry["note"]] if "note" in entry else []
        lines += ["- Head: %s" % head, "- Exit: %s" % cell(code), "- Summary: %s" % cell(summary),
                  "- Result: %s" % result, "- Output: %s.log" % entry["id"]]
    lines += [""] + timing
    with os.fdopen(private_file(folder, path, "evidence.md.tmp"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    try:
        os.replace("evidence.md.tmp", "evidence.md", src_dir_fd=folder, dst_dir_fd=folder)
    except OSError as error:
        raise Failure("qa-matrix: %s can't be written: %s" % (os.path.join(path, "evidence.md"), error.strerror))


def main(args, environ):
    """The exit code of a run on `args`."""
    ref = None
    if args[:1] in (["--ref"], ["--rows"]):
        ref = ref_arguments(args)
        if not ref:
            print(REF_USAGE, file=sys.stderr)
            return 2
        repeated = [row_id for index, row_id in enumerate(ref[1]) if row_id in ref[1][:index]]
        if repeated:
            print("qa-matrix: --rows repeats %s" % repeated[0], file=sys.stderr)
            return 2
    elif len(args) != 1 or not PR_NUMBER.fullmatch(args[0]):
        print(USAGE, file=sys.stderr)
        return 2
    for number in CAUGHT:
        signal.signal(number, terminated)
    try:
        return run(None, environ, ref) if ref else run(args[0], environ)
    except Failure as refusal:
        print(str(refusal), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 128 + signal.SIGINT


def launch(args, environ):
    """Run matrix under the existing native supervisor so rows can verify their issuer. The adapter options are taken out of
    `args` first and travel in the environment, so the issuer's argument vector stays the eight words admission reads."""
    if args[:1] != ["--native-matrix"]:
        if "PROCESS_MATRIX_PROMOTION" in environ:
            environ = dict(environ)
            del environ["PROCESS_MATRIX_PROMOTION"]
        options, args = take_options(args)
        if options is None:
            print(args, file=sys.stderr)
            return 2
        if args[:1] in (["--offline-train"],["--offline-probe"]):
            probe = args[0]=="--offline-probe"
            if (len(args) != (6 if probe else 5) or (probe and not ROW_ID.fullmatch(args[5]))
                    or not args[1] or not all(OID.fullmatch(s) for s in args[2:4])
                    or not PR_NUMBER.fullmatch(args[4])):
                print("qa-matrix: expected branch, base SHA, head SHA, PR and one row for a probe",file=sys.stderr)
                return 2
            environ = dict(environ,PROCESS_MATRIX_PROMOTION=json.dumps(args[1:4]+args[5:]),
                           PROCESS_MATRIX_EXPECTED_HEAD=args[3])
            args = args[4:5]
        elif args[:1] == ["--expected-head"]:
            if len(args) < 3 or not OID.fullmatch(args[1]) or not PR_NUMBER.fullmatch(args[-1]):
                print("qa-matrix: --expected-head requires a full commit and PR number", file=sys.stderr)
                return 2
            environ = dict(environ, PROCESS_MATRIX_EXPECTED_HEAD=args[1])
            args = args[2:]
        if options:
            environ = dict(environ, **{OPTIONS_VARIABLE: json.dumps(options)})
    path = os.path.join(HERE, "heavy-lock.py")
    admission = types.ModuleType("heavy_lock")
    admission.__file__ = path
    try:
        with open(path, "rb") as source:
            exec(compile(source.read(), path, "exec"), admission.__dict__)
        if args[:1] != ["--native-matrix"]:
            if len(args) != 1 or not PR_NUMBER.fullmatch(args[0]):
                return main(args, environ)
            return admission.supervised(args, environ, os.path.realpath(__file__))
        for number in CAUGHT:
            signal.signal(number, terminated)
        proof = admission.native_launch(os.getpid(), os.path.realpath(__file__), "--native-matrix", "qa-matrix")
        if not proof:
            raise Failure("qa-matrix: native issuer proof is unavailable")
        if not admission.claim_start(proof[1][1][4]):
            return 128 + signal.SIGINT
        return main(args[1:], environ)
    except (OSError, ValueError, Failure, getattr(admission, "Failure", Failure)) as error:
        print("qa-matrix: %s" % error, file=sys.stderr)
        return 2


def terminated(number, frame):
    """SIGINT's, SIGTERM's and SIGHUP's handler: holds all three first, so a second one can't cut the unwinding short,
    then unwinds (KeyboardInterrupt for SIGINT), so the row is stopped and the clone removed, and exits 128 +
    `number`. Follows heavy-lock.py's terminated."""
    signal.pthread_sigmask(signal.SIG_BLOCK, CAUGHT)
    if number == signal.SIGINT:
        raise KeyboardInterrupt
    raise SystemExit(128 + number)


def row_signals():
    """A row process's start: SIGINT, SIGTERM and SIGHUP delivered to it as usual, not held as they are here."""
    signal.pthread_sigmask(signal.SIG_UNBLOCK, CAUGHT)


if __name__ == "__main__":
    sys.exit(launch(sys.argv[1:], os.environ))
