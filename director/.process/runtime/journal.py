"""Git snapshot journal. Each write proposes a single child; the remote rejects divergent writers."""

import collections
import json
import fcntl
import hashlib
import marshal
import os
from contextlib import contextmanager
from pathlib import Path
import re
import secrets
import shlex
import subprocess
import threading
import time

from . import remote_retry


_HOLD = threading.local()
HOLD_WAIT = 180


class Conflict(RuntimeError):
    pass


def settle(store, change, *, tries=8):
    """Read the journal, let `change(state)` edit what it read, and write it; the state written, or None.

    `change` returns False to write nothing. It runs again on the journal as it then reads whenever another writer
    got in first, so it must decide from the state it is given. A write that lost one turn takes the journal's
    writer hold for its next read and write: this host's other writers wait those few seconds, and a busy journal
    cannot starve it."""
    from contextlib import nullcontext
    hold = getattr(store, "hold", None)
    for turn in range(tries):
        with hold() if turn and hold else nullcontext():
            tip, state = store.read()
            if state is None or change(state) is False:
                return None
            try:
                store.append(tip, state)
                return state
            except Conflict:
                continue
    raise Conflict("journal busy: a write lost every turn")


# Turns a slow loop takes before its next one runs under the writer hold, and the seconds such a hold lasts
# at most. The hold makes every other writer of this host wait, so it is the last resort and it is short: a call to
# the tracker, Herdr or a container that hangs under it gives the journal back when the time is up.
HOLD_AFTER = 3
HELD_MAX = 20


def turns(store, tries=8, *, after=HOLD_AFTER, held=HELD_MAX, out=None):
    """The turns of a loop that reads the journal, measures something slow (the tracker, Herdr, a container) and
    writes what it found: `for _ in turns(store, 8): tip, state = store.read() ... store.append(tip, state)`.

    The first `after` turns run as any reader does: a loop comes to a later one by losing its writes, or by the
    steps of its own it took on the way. The later turns run under the journal's writer hold, as `settle` does: this host's other writers wait for the read, the measurement and the append, so
    a journal the broker keeps writing cannot use every turn up and end the pass in a Conflict with the outside
    effect already made. The hold is given back after `held` seconds whatever the slow call is doing, and the turn
    goes on unheld. Each hold taken is said in one line with its loop, its turn and how long it lasted, so a wait
    of the other writers is never without a known cause. The hold ends when the turn does, however the loop is left."""
    import sys
    hold = getattr(store, "hold", None)
    caller = sys._getframe(1)
    site = caller.f_globals.get("__name__", "?").rsplit(".", 1)[-1]+"."+caller.f_code.co_name
    del caller
    for turn in range(tries):
        if turn < after or not hold:
            yield turn
            continue
        try:
            context = hold(limit=held)
        except TypeError:
            # A hold that cannot be limited is not taken: the turn runs as the others did.
            yield turn
            continue
        started = time.monotonic()
        try:
            with context:
                yield turn
        finally:
            spent = time.monotonic()-started
            (out or (lambda line: print(line, file=sys.stderr, flush=True)))(
                f"Journal held for a retry: {site}, try {turn+1} of {tries}, held {min(spent, held):.1f} s"
                + (f"; the hold was given back at its limit of {held} s with the turn still running, which went on unheld"
                   if spent >= held else ""))


# A scheduled write that loses its turn to the broker and the lanes waits and tries again, instead of using eight turns up
# in a few milliseconds. Pauses grow from WAIT_FIRST to WAIT_LAST seconds, each stretched by up to half again at random
# so writers do not keep meeting; WAIT_TRIES turns bound the whole wait at about half a minute.
WAIT_TRIES = 30
WAIT_FIRST = 0.05
WAIT_LAST = 1.0


def waited(tries=WAIT_TRIES, *, sleep=None, rand=None):
    """The turns of a short journal write that is waited out: `for _ in waited(): tip, state = store.read() ...
    store.append(tip, state)`. The first turn runs at once; each later one follows a pause that doubles from 0.05 s to
    1 s with jitter. `sleep` and `rand` are injectable for tests."""
    import random
    for turn in range(tries):
        if turn:
            (sleep or time.sleep)(min(WAIT_LAST, WAIT_FIRST*2**(turn-1))*(1+0.5*(rand or random.random)()))
        yield turn


class RemoteUnavailable(RuntimeError):
    """The journal's remote gave no answer after every retry."""


# Git operations that open a connection to the remote.
NETWORK = {"ls-remote", "fetch", "push"}


REF = "refs/heads/process-state"
HEAD_RECORD = "process-head.json"
# Seconds a head this host read or wrote is shared with every reader of the same cache when the remote is GitHub.
# A broker and its tools asked the remote about once a second between them; GitHub refuses connections at that rate.
SHARE_HEAD = 20


class Journal:
    def __init__(self, cache, remote):
        self.cache = Path(cache).resolve()
        self.remote = remote
        github = re.fullmatch(
            r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:\.git)?", remote
        )
        rehearsal = re.fullmatch(
            r"ssh://[A-Za-z0-9][A-Za-z0-9.-]*/Users/[A-Za-z0-9_-]+/\.process/vetting/scratch/[a-zA-Z0-9_-]+/project\.git",
            remote,
        )
        if not (Path(remote).is_absolute() or github or rehearsal):
            raise ValueError("unsupported journal location")
        self.share_head = SHARE_HEAD if github else 0
        self.cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.cache / "process-init.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not (self.cache / "HEAD").is_file():
                self._run("init", "-q", "--bare")

    def _run(self, *args, stdin=None, check=True, env=None):
        # Suppress user-installed Git hooks in the private journal cache.
        cmd = [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "user.name=Process journal",
            "-c",
            "user.email=process@localhost",
            "--git-dir=" + str(self.cache),
            *args,
        ]
        if args[0] in NETWORK:
            # Asking for one ref takes under a second; one that has not answered in fifteen never reached the remote.
            quick = args[0] == "ls-remote"
            p = remote_retry.run(cmd, input=stdin, capture_output=True, text=True, timeout=15 if quick else 60,
                                 timeouts=3 if quick else 1, env=env)
        else:
            p = subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=60, env=env)
        if check and p.returncode:
            raise RuntimeError("journal Git operation failed: " + args[0])
        return p

    def writer_transport(self, *, commissioning=False):
        """Use only the repository deploy credential in this broker's private cache."""
        folder = self.cache / "process-writer"
        if not commissioning and not (folder / "enabled").is_file():
            return self.remote, None
        match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+/[\w.-]+)/?", self.remote)
        if not match:
            raise ValueError("broker writer requires a GitHub repository")
        ssh = ["ssh", "-F", os.devnull, "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
               "-o", "IdentityAgent=none", "-o", "HostKeyAlias=github.com", "-o", "StrictHostKeyChecking=yes",
               "-o", "GlobalKnownHostsFile=" + os.devnull,
               "-o", "UserKnownHostsFile=" + shlex.quote(str(folder / "known_hosts")),
               "-i", str(folder / "identity")]
        slug = match[1].removesuffix(".git")
        return f"ssh://git@ssh.github.com:443/{slug}.git", {**os.environ, "GIT_SSH_COMMAND": shlex.join(ssh)}

    def head(self, *, fresh=False):
        """The journal's head. Every writer of this host records the head it wrote or read beside the cache, so a
        reader within `share_head` seconds of that asks nobody. A write is still leased on its parent at the remote:
        a head that some other host moved is refused there, and the refusal reads the remote again."""
        if not fresh:
            known = self._known_head()
            if known is not None:
                return known[0]
        local = self._local_head()
        if local is not None:
            return local[0]
        try:
            probe = self._run("ls-remote", "--exit-code", self.remote, REF, check=False)
        except subprocess.TimeoutExpired as error:
            raise RemoteUnavailable("journal remote unavailable") from error
        if probe.returncode == 2:
            self._record_head(None)
            return None
        if probe.returncode:
            raise RemoteUnavailable("journal remote unavailable")
        oid = probe.stdout.split()[0]
        self._validate_oid(oid)
        self._record_head(oid)
        return oid

    def _local_head(self):
        """(head,) read straight from the ref files when the journal's remote is a plain bare repository on this host, else None
        (and the remote is asked). Asking a program for what a file holds took 50 ms of every read. Anything that is not
        the ordinary layout (another ref format, a symbolic ref, an unreadable or odd file) is left to Git."""
        remote = Path(self.remote)
        if not remote.is_absolute():
            return None
        try:
            if (not (remote / "HEAD").is_file() or (remote / "reftable").exists()
                    or (remote / "commondir").exists() or not (remote / "refs").is_dir()):
                return None
            try:
                text = (remote / REF).read_text().strip()
            except FileNotFoundError:
                text = None
            if text is None:
                # the loose ref is read before the packed ones: packing writes the packed file first and then removes the loose ref
                try:
                    packed = (remote / "packed-refs").read_text().splitlines()
                except FileNotFoundError:
                    packed = []
                for line in packed:
                    if line.endswith(" " + REF):
                        text = line.split()[0]
                        break
                else:
                    return (None,)
            self._validate_oid(text)
            if set(text) == {"0"}:
                return None
            return (text,)
        except (OSError, ValueError):
            return None

    def _known_head(self):
        """(head,) when this host recorded it within `share_head` seconds, else None."""
        if not self.share_head:
            return None
        try:
            record = json.loads((self.cache / HEAD_RECORD).read_text())
            head, at = record["head"], record["at"]
            if head is not None:
                self._validate_oid(head)
            if record["remote"] != self.remote or not 0 <= time.time() - at < self.share_head:
                return None
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return (head,)

    def _record_head(self, head):
        if not self.share_head:
            return
        try:
            scratch = self.cache / (HEAD_RECORD + "." + secrets.token_hex(8))
            scratch.write_text(json.dumps(dict(head=head, at=time.time(), remote=self.remote)))
            os.replace(scratch, self.cache / HEAD_RECORD)
        except OSError:
            pass

    def forget_head(self):
        """Make the next read ask the remote."""
        try:
            (self.cache / HEAD_RECORD).unlink()
        except OSError:
            pass

    @staticmethod
    def _validate_oid(oid):
        if not isinstance(oid, str) or not re.fullmatch(
            r"(?:[0-9a-f]{40}|[0-9a-f]{64})", oid
        ):
            raise ValueError("invalid Git object ID")

    def read(self, head=None):
        """The head and its state. A caller that has just asked for the head passes it, so it is asked for once."""
        oid = self.head() if head is None else head
        if head is not None:
            self._validate_oid(head)
        if oid is None:
            return None, None
        # Readers share the bare cache. FETCH_HEAD can be truncated by another live reader.
        # Fetch the exact observed commit without writing any mutable result ref.
        snapshot = self._run("show", oid + ":state.json", check=False)
        if snapshot.returncode:
            self._run("fetch", "-q", "--no-tags", "--no-write-fetch-head", self.remote, oid)
            snapshot = self._run("show", oid + ":state.json")
        return oid, json.loads(snapshot.stdout)

    def append(self, parent, state):
        if parent is not None:
            self._validate_oid(parent)
        payload = (
            json.dumps(state, sort_keys=True, allow_nan=False, separators=(",", ":"))
            + "\n"
        )
        blob = self._run("hash-object", "-w", "--stdin", stdin=payload).stdout.strip()
        tree = self._run(
            "mktree", stdin=f"100644 blob {blob}\tstate.json\n"
        ).stdout.strip()
        # Independent contenders can propose byte-identical state in the same second. Git treats
        # pushing an already-present commit as success. Give each proposal its own receipt so
        # exactly the winning writer is allowed to deliver an external effect.
        receipt = secrets.token_hex(16)
        args = (
            "commit-tree",
            tree,
            *(() if parent is None else ("-p", parent)),
            "-m",
            "Record transition " + receipt,
        )
        proposal = self._run(*args).stdout.strip()
        self._pushed = (proposal, payload)
        # Expected-old lease also rejects stale initialization/rollback; the proposed commit's sole
        # parent is exactly that old ID. This cannot replace an unrelated successful writer.
        target, environment = self.writer_transport()
        installed = self._run(
            "push",
            "--porcelain",
            "--force-with-lease=" + REF + ":" + (parent or ""),
            target,
            proposal + ":" + REF,
            check=False, env=environment,
        )
        if installed.returncode:
            actual = self.head(fresh=True)
            if actual == proposal:
                return proposal
            if actual != parent:
                raise Conflict("journal changed; read and recompute")
            raise RuntimeError("journal write refused")
        self._record_head(proposal)
        return proposal

    _pushed = None

    def pushed(self, head):
        """The exact bytes committed as `head` by this process's latest write, else None (a write since, or a head not written here)."""
        pushed = self._pushed
        return pushed[1] if pushed and pushed[0] == head else None


def _refused(self, *args, **kwargs):
    raise TypeError("a view of the journal's state cannot be changed: read() it for a copy of your own")


class FrozenDict(dict):
    """A dict that shows a parsed journal state and refuses every change to it."""
    __setitem__ = __delitem__ = clear = pop = popitem = setdefault = update = __ior__ = _refused
    def __copy__(self): return dict(self)
    def __deepcopy__(self, memo): return _thaw(self)
    def __reduce__(self): return (dict, (_thaw(self),))


class FrozenList(list):
    __setitem__ = __delitem__ = __iadd__ = __imul__ = append = extend = insert = pop = remove = clear = sort = reverse = _refused
    def __copy__(self): return list(self)
    def __deepcopy__(self, memo): return _thaw(self)
    def __reduce__(self): return (list, (_thaw(self),))


def _freeze(value):
    if type(value) is dict:
        return FrozenDict({key: _freeze(item) for key, item in value.items()})
    if type(value) is list:
        return FrozenList([_freeze(item) for item in value])
    return value


def _thaw(value):
    if isinstance(value, dict):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_thaw(item) for item in value]
    return value


def look(store):
    """`(tip, state)` for a caller that only looks: the store's frozen view when it can show one (nothing is copied, and a use that
    changes the state raises TypeError), else its read."""
    return store.view() if getattr(type(store), "view", None) else store.read()


class Held:
    """The parsed state of one verified head, kept as immutable history: `private()` is a copy its caller may change (a third of the time a deep
    copy takes, from the packed form), `shown()` is the one frozen tree every looker shares."""
    def __init__(self, state):
        self.packed = marshal.dumps(state if type(state) is dict else _thaw(state))
        self._shown = None
        self._turn = threading.Lock()

    def private(self):
        return marshal.loads(self.packed)

    def shown(self):
        shown = self._shown
        if shown is None:
            with self._turn:
                shown = self._shown
                if shown is None:
                    shown = self._shown = _freeze(marshal.loads(self.packed))
        return shown


# How many verified heads a process keeps. A reader asks for the head on every read, so only the newest two are ever asked for again.
KEEP_HEADS = 2
_TABLE = threading.Lock()


class SignedJournal:
    """Bind each trusted snapshot to its project and actual parent commit."""

    def __init__(self, journal, project, authority, signing_key=None, witness=None):
        self.journal = journal
        self.project = project
        self.authority = authority
        self.signing_key = signing_key
        self.witness = witness

    def _observe(self, head, *, commission=False):
        if self.witness:
            self.witness.observe(self.project, head, lambda old, new: self.journal._run(
                "merge-base", "--is-ancestor", old, new, check=False
            ).returncode == 0, commission=commission)

    @contextmanager
    def _observation_order(self):
        if self.witness is None:
            yield
            return
        # Compare and observe in the same host-local order as the remote reads. A newer
        # local read must never publish its witness between an older read and its observation.
        path = self.witness.path
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with path.with_name(path.name+".observation-lock").open("a+b") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            yield

    @contextmanager
    def hold(self, limit=None):
        """Keep every other writer of this host out while one slow read, measurement and append runs. Each append
        waits here, so a writer that measures for longer than the others take between writes still lands. With
        `limit` the hold is given back after that many seconds though its holder is still at work: the others
        write again and the holder goes on unheld."""
        if self.witness is None or getattr(_HOLD, "held", False):
            yield
            return
        path = self.witness.path
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with path.with_name(path.name+".writer-lock").open("a+b") as lock:
            # A holder that never returns must not stop the journal: after the wait the writer goes on unheld.
            deadline = time.monotonic()+HOLD_WAIT
            while True:
                try:
                    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(0.05)
            def give_back():
                try:
                    fcntl.flock(lock, fcntl.LOCK_UN)
                except (OSError, ValueError):
                    pass
            timer = threading.Timer(limit, give_back) if limit else None
            if timer:
                timer.daemon = True
                timer.start()
            _HOLD.held = True
            try:
                yield
            finally:
                _HOLD.held = False
                if timer:
                    timer.cancel()

    # Seconds a verified read is shared with this process's other readers. Every read asks the remote under one
    # host-wide lock, so a serving broker whose services each read every second queues them for minutes and
    # nothing is admitted. A writer still verifies the parent itself, and a caller holding the journal reads afresh.
    # The share ends the moment any process of this host observes a newer head: each one records what it reads and
    # writes in the witness, so a reader here never measures from a state a local writer has already passed.
    share_reads = 0
    _shared = None

    def _shared_read(self, view=False):
        shared = self._shared
        if shared and time.monotonic()-shared[0] < self.share_reads and self._still_witnessed(shared[1]):
            if shared[2] is None:
                return shared[1], None
            return shared[1], (shared[2].shown() if view else shared[2].private())
        return None

    def _still_witnessed(self, head):
        """Whether `head` is still the newest head this host has observed. Without a witness only time ends a share."""
        path = getattr(self.witness, "path", None)
        if path is None:
            return True
        try:
            return json.loads(Path(path).read_text()).get("head") == head
        except (OSError, ValueError, AttributeError):
            return False

    def _remember(self, head, held):
        """Share `head` with this process's other readers for `share_reads` seconds: `held` is the canonical parse of that head (None for
        an empty journal). Nothing else is ever remembered: a caller's own object differs from what every other process parses."""
        if self.share_reads:
            self._shared = (time.monotonic(), head, held)

    def read(self):
        """The head and a copy of its state that the caller may change."""
        return self._timed(False)

    def view(self):
        """The head and its state for a caller that only looks: nothing is copied, and every attempt to change it raises TypeError."""
        return self._timed(True)

    def _timed(self, view):
        from .step_clock import charge
        begun = time.monotonic()
        try:
            return self._read(view)
        finally:
            charge("journal", time.monotonic()-begun)

    def _read(self, view=False):
        sharing = self.share_reads and not getattr(_HOLD, "held", False)
        hit = sharing and self._shared_read(view)
        if hit:
            return hit
        with self._observation_order():
            # A reader ahead in the queue may have observed the journal while this one waited.
            hit = sharing and self._shared_read(view)
            if hit:
                return hit
            head, state = self._read_verified(view=True) if view else self._read_verified()
            self._remember(head, None if state is None else self._held(head) or Held(state))
            return head, state

    def read_fresh(self):
        """Observe the journal now. For a reader whose shared read lacks a record another process has just written."""
        self._shared = None
        forget = getattr(self.journal, "forget_head", None)
        if forget:
            forget()
        return self.read()

    # The heads this process has verified, newest last (KEEP_HEADS of them), each with its parsed state. A commit id names its content,
    # so what was verified for one id stands for it: an unchanged head costs no fetch, no parse, no signature check and no provenance
    # check, and any other id is read and verified in full. The head is still asked for on every read (the ref itself, or the shared head
    # record or the remote) and only an identical id reuses the parse. The signers the owner trusts are part of the key: the reuse ends
    # the moment that file differs from the one the head was verified against, so a key the owner removed stops vouching for a head it
    # signed.
    _heads = None

    def _trusted(self):
        """The digest of the trust file as it is now, or None when it cannot be read (nothing is reused then)."""
        try:
            return hashlib.sha256(Path(self.authority.allowed_signers).read_bytes()).hexdigest()
        except (OSError, TypeError, ValueError, AttributeError):
            return None

    def _trust_stamp(self):
        """When and how the trust file was last written, or None: two equal stamps and digests mean it was not rewritten in between."""
        try:
            seen = Path(self.authority.allowed_signers).stat()
            return seen.st_mtime_ns, seen.st_ino, seen.st_size
        except (OSError, TypeError, ValueError, AttributeError):
            return None

    def _held(self, head, trusted=None):
        """The kept parse of `head` verified against the trust file as it is now (or `trusted`), else None."""
        trusted = self._trusted() if trusted is None else trusted
        with _TABLE:
            held = (self._heads or {}).get((head, trusted)) if trusted is not None else None
            if held is not None:
                self._heads.move_to_end((head, trusted))
            return held

    def _keep(self, head, trusted, held):
        if trusted is None:
            return
        with _TABLE:
            if self._heads is None:
                self._heads = collections.OrderedDict()
            self._heads[(head, trusted)] = held
            self._heads.move_to_end((head, trusted))
            while len(self._heads) > KEEP_HEADS:
                self._heads.popitem(last=False)

    def _read_verified(self, view=False, want=True):
        stamp = self._trust_stamp()
        trusted = self._trusted()
        current = self.journal.head() if trusted is not None else None
        held = self._held(current, trusted) if trusted is not None else None
        if held is not None:
            self._observe(current)
            return current, (None if not want else held.shown() if view else held.private())
        head, envelope = self.journal.read(current) if trusted is not None else self.journal.read()
        if head is None:
            self._observe(None)
            return None, None
        if not isinstance(envelope, dict) or set(envelope) != {"event", "signature"}:
            raise ValueError("unsigned project state")
        event = envelope["event"]
        from .contracts import journal_event
        journal_event(event)
        self.authority.verify(event, envelope["signature"], "process-journal")
        parents = self.journal._run("show", "-s", "--format=%P", head).stdout.strip().split()
        if (event.get("version") != 1 or event.get("project") != self.project
                or event.get("purpose") != "project-state" or len(parents) > 1
                or event.get("parent") != next(iter(parents), None)
                or event.get("state", {}).get("project") != self.project):
            raise ValueError("invalid journal provenance")
        self._observe(head)
        if trusted is None:
            return head, (None if not want else _freeze(event["state"]) if view else event["state"])
        held = Held(event["state"])
        # Kept only under the trust file this verification really ran against: one that was rewritten meanwhile (even back to
        # what it was) may have vouched for another file, so the head is verified again at the next read.
        if self._trust_stamp() == stamp and self._trusted() == trusted:
            self._keep(head, trusted, held)
        return head, (None if not want else held.shown() if view else event["state"])

    def append(self, parent, state):
        from .step_clock import charge
        begun = time.monotonic()
        try:
            return self._append(parent, state)
        finally:
            charge("journal", time.monotonic()-begun)

    def _append(self, parent, state):
        try:
            with self.hold(), self._observation_order():
                head, held = self._append_verified(parent,state)
        except BaseException:
            # A refused write means the shared read is out of date: the retry observes the journal again.
            self._shared = None
            raise
        # Without the canonical parse of what was pushed nothing is remembered: the next read verifies from the remote.
        if held is None:
            self._shared = None
        else:
            self._remember(head, held)
        return head

    def _append_verified(self, parent, state):
        if not self.signing_key or state.get("project") != self.project:
            raise ValueError("journal signing authority required")
        # Never sign state on top of an untrusted or unrelated predecessor.
        stamp = self._trust_stamp()
        trusted = self._trusted()
        observed, _ = self._read_verified(want=False)
        if observed != parent:
            raise Conflict("journal parent changed")
        event = {"version": 1, "project": self.project, "purpose": "project-state",
                 "parent": parent, "state": state}
        from .contracts import journal_event
        journal_event(event)
        signature = self.authority.sign(event, self.signing_key)
        self.authority.verify(event,signature,"process-journal")
        head = self.journal.append(parent, {"event": event, "signature": signature})
        self._observe(head, commission=parent is None)
        # This process has just signed, verified and pushed exactly this event on the parent it verified: the head is as good as one
        # read, and what is kept is the parse of the very bytes that were committed (never the caller's object, never a second
        # serialisation of it). With no such bytes, or a trust file rewritten meanwhile, nothing is kept.
        pushed = getattr(self.journal, "pushed", lambda _: None)(head)
        if pushed is None or trusted is None or self._trust_stamp() != stamp or self._trusted() != trusted:
            return head, None
        held = Held(json.loads(pushed)["event"]["state"])
        self._keep(head, trusted, held)
        return head, held
