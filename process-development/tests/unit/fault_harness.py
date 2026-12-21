"""The machinery of the fault injection: scenarios (a recorded world and the pass it is driven with), the recording of
every external call site a clean pass makes, the injection of one failure at one site, and the invariant checks.

A call site is one distinct shape of external effect together with the runtime function that makes it:
  run  <argv[0..2]> @ function   a command the runtime starts (gh, hc, docker, git ...)
  file <operation> @ function    a read or write of a file by the runtime
  journal read|append @ function the journal of the project
  seam <name>                    a stubbed host answer (publish, start, complete ...) of the publication sweep
Every scenario is replayed from its first pass, so a fault at pass P meets exactly the state the clean run met."""
import builtins
import contextlib
import copy
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time

import liveness_world as lw

HERE = os.path.dirname(os.path.abspath(__file__))
PAYLOADS = {
    "empty string": "",
    "null": "null",
    "truncated JSON": '{"data": {"repository": {"pullRequest": {"number": 4, "headRefOid": "ab',
    "HTML": "<!DOCTYPE html><html><body><h1>Unicorn!</h1></body></html>",
    "502 body": '{"message":"Server Error","documentation_url":"https://docs.github.com"}',
    "list missing keys": '[{"unrelated": true}, {}]',
    "string for an int": '{"number": "forty-two", "totalCount": "3", "id": "x", "data": {"repository": {"issues": {"totalCount": "many"}}}}',
}
RAISES = {
    "raises OSError": lambda argv=None: OSError(5, "injected input/output error"),
    "raises RuntimeError": lambda argv=None: RuntimeError("injected"),
    "raises TimeoutExpired": lambda argv=None: subprocess.TimeoutExpired(argv or ["x"], 1),
    "raises CalledProcessError": lambda argv=None: subprocess.CalledProcessError(1, argv or ["x"], "", "injected failure"),
}
FAILURES = [*RAISES, *("returns " + name for name in PAYLOADS)]


def caller():
    """The innermost runtime function on the stack, as module:function, or None when the runtime is not the caller."""
    frame = sys._getframe(2)
    while frame is not None:
        name = frame.f_code.co_filename
        if "/runtime/" in name and "/kit/" in name:
            return "%s:%s" % (os.path.basename(name)[:-3], frame.f_code.co_name)
        frame = frame.f_back
    return None


class Probe:
    """Records every call site and fires one injected failure at one site during one pass."""

    def __init__(self):
        self.pass_no, self.seen, self.target, self.failure, self.fired, self.active = 0, {}, None, None, None, False
        self.lock = threading.Lock()

    def site(self, key, passthrough, *, argv=None, kind="call", text=True):
        with self.lock:
            self.seen.setdefault(key, self.pass_no)
            fire = self.active and self.target == key and self.fired is None
            if fire:
                self.fired = self.pass_no
        if not fire:
            return passthrough()
        failure = self.failure
        if failure in RAISES:
            raise RAISES[failure](argv)
        body = PAYLOADS[failure[len("returns "):]]
        if kind == "run":
            rc = 1 if "502" in failure else 0
            err = "gh: HTTP 502 Bad Gateway" if rc else ""
            return subprocess.CompletedProcess(argv, rc, body if text else body.encode(), err if text else err.encode())
        if kind == "read-text":
            return body
        if kind == "read-bytes":
            return body.encode()
        if kind == "journal":
            return body
        return passthrough()  # a write has no returned value to corrupt


@contextlib.contextmanager
def files(probe, roots):
    """Route the runtime's file reads and writes through the probe."""
    def under(path):
        text = str(path)
        return any(text.startswith(root) for root in roots) and not text.endswith((".py", ".pyc"))
    saved = dict(read_text=pathlib.Path.read_text, read_bytes=pathlib.Path.read_bytes, write_text=pathlib.Path.write_text,
                 write_bytes=pathlib.Path.write_bytes, open=builtins.open, replace=os.replace)
    def wrap(name, kind):
        original = saved[name]
        def inner(self, *args, **kwargs):
            who = caller()
            if who is None or not under(self):
                return original(self, *args, **kwargs)
            return probe.site(("file", name, who), lambda: original(self, *args, **kwargs), kind=kind)
        return inner
    for name, kind in (("read_text", "read-text"), ("read_bytes", "read-bytes"), ("write_text", "write"), ("write_bytes", "write")):
        setattr(pathlib.Path, name, wrap(name, kind))
    def opened(file, mode="r", *args, **kwargs):
        who = caller() if isinstance(file, (str, os.PathLike)) else None
        if who is None or not under(file):
            return saved["open"](file, mode, *args, **kwargs)
        kind = "write" if any(c in str(mode) for c in "wax+") else "read-text" if "b" not in str(mode) else "read-bytes"
        return probe.site(("file", "open-" + ("w" if kind == "write" else "r"), who), lambda: saved["open"](file, mode, *args, **kwargs), kind=kind)
    def replaced(src, dst, *args, **kwargs):
        who = caller()
        if who is None or not under(dst):
            return saved["replace"](src, dst, *args, **kwargs)
        return probe.site(("file", "replace", who), lambda: saved["replace"](src, dst, *args, **kwargs), kind="write")
    builtins.open, os.replace = opened, replaced
    try:
        yield
    finally:
        for name in ("read_text", "read_bytes", "write_text", "write_bytes"):
            setattr(pathlib.Path, name, saved[name])
        builtins.open, os.replace = saved["open"], saved["replace"]


def projection(state):
    """What every Task stands at, without clocks: per issue its stage, its seat and the turns it has out or settled."""
    out = {}
    issues = set(state.get("tasks", {})) | {str(row.get("issue")) for row in state["actions"].values() if row.get("issue") is not None}
    for issue in sorted(issues):
        task = state.get("tasks", {}).get(issue) or {}
        rows = sorted((row.get("stage"), row.get("status"), row.get("disposition"))
                      for row in state["actions"].values() if str(row.get("issue")) == issue)
        owner = task.get("ownerDecision") or {}
        out[issue] = dict(stage=task.get("stage"), team=issue in state.get("issueTeams", {}), rows=rows,
                          decision=sorted(k for k in owner if k in ("ask", "governor", "waitsOn", "waitsOnTasks")),
                          landed=issue in state.get("landedTasks", {}), pr=sorted((state.get("migrationInventory", {}).get(issue) or {}).keys())[:0])
    return out


class Killed(BaseException):
    """The broker is killed right after a journal write (not an Exception: no sweep may swallow it)."""


class Run:
    """One scenario run: a fresh world, the pass driven N times, with an optional fault at one pass."""

    def __init__(self, scenario, passes, probe=None, inject=None, kill_at=None, resume=None):
        self.scenario, self.passes, self.probe, self.inject = scenario, passes, probe or Probe(), inject
        self.kill_at, self.resume, self.snapshots, self.killed, self.appends = kill_at, resume, {}, None, 0
        self.projections, self.failed, self.writes, self.unowned, self.log = [], [], [], [], []

    def go(self):
        probe = self.probe
        with tempfile.TemporaryDirectory() as root:
            world = self.scenario.build(root)
            original = world.run
            def run(argv, *args, **kwargs):
                argv = [str(part) for part in argv]
                key = ("run", " ".join(argv[:3]) if argv[0] != "hc" else " ".join(argv[:2]), caller() or "?")
                return probe.site(key, lambda: original(argv, *args, **kwargs), argv=argv, kind="run", text=bool(kwargs.get("text")))
            world.run = run
            store = world.store
            read, append = store.read, store.append
            def journal_read():
                got = probe.site(("journal", "read", caller() or "?"), read, kind="journal")
                return (store.tip, got) if isinstance(got, str) else got
            def journal_append(tip, state):
                who = caller() or "?"
                got = probe.site(("journal", "append", who), lambda: append(tip, state))
                self.appends += 1
                self.snapshots[self.appends] = (copy.deepcopy(store.state), store.tip, world.now, probe.pass_no, who)
                if self.kill_at == self.appends:
                    self.killed = self.snapshots[self.appends]
                    raise Killed()
                return got
            store.read, store.append = journal_read, journal_append
            if self.resume:
                state, tip, now = self.resume[0][:3]
                store.state, store.tip, world.now = copy.deepcopy(state), tip, now
                for name, value in self.resume[1].items():
                    setattr(world, name, value)
            self.scenario.seams(world, probe)
            with files(probe, (root, str(HERE))), world.installed():
                first = self.resume[0][3] if self.resume else 1
                if self.resume and hasattr(world, "passno"):
                    world.passno = first - 1
                for number in range(first, self.passes + 1):
                    probe.pass_no = number
                    probe.active = self.inject == number
                    before = store.writes
                    try:
                        failed = self.scenario.one_pass(world)
                    except Killed:
                        self.carry = {name: getattr(world, name) for name in ("checks", "acts", "began") if hasattr(world, name)}
                        return self
                    probe.active = False
                    self.failed.append(failed)
                    self.writes.append(store.writes - before)
                    self.projections.append(copy.deepcopy(projection(store.state)))
                    held = unowned(world, store.state)
                    self.unowned.append(held)
                self.state = copy.deepcopy(store.state)
                self.log = list(world.log) + world.heard.getvalue().splitlines()
        return self


def unowned(world, state):
    """Issues whose seat is held with no step owed and no named wait (the liveness rehearsal's `unowned`)."""
    out = []
    for issue in sorted({int(k) for k in state.get("tasks", {})} | {int(k) for k in state.get("issueTeams", {})}):
        try:
            held, why = lw.seat_state(world.channel, state, issue, world.now)
        except Exception as error:  # a Task the standing cannot be read for is itself a finding
            out.append((issue, "standing unreadable: %s" % type(error).__name__))
            continue
        if held and why is None:
            out.append((issue, "seat held with nothing owed"))
    return out


def describe(a, b, issue):
    one, two = a.get(issue) or {}, b.get(issue) or {}
    return "#%s injected stage=%s team=%s turns=%s | clean stage=%s team=%s turns=%s" % (
        issue, one.get("stage"), one.get("team"), [tuple(x or "-" for x in r) for r in one.get("rows", [])][-3:],
        two.get("stage"), two.get("team"), [tuple(x or "-" for x in r) for r in two.get("rows", [])][-3:])


def differing(a, b):
    return sorted(issue for issue in set(a) | set(b) if a.get(issue) != b.get(issue))
