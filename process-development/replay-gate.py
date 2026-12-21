#!/usr/bin/env python3
"""Regression gate: replay a project's recorded journal state through two kits and compare what they say.

    python3 -B process-development/replay-gate.py --record <state.json> --baseline <kit dir> --candidate <kit dir>
                                                  [--terminals <hc-ls.json>] [--seats N] [--json]

A kit dir is a checkout's `.process` (baseline: the installed kit or a worktree at the installed head; candidate: the
worktree under test). The record is a COPY of a project's live state, as printed by
`process-broker state --config <cfg>` (top-level keys `revision` and `state`). Nothing here writes to it.

Each kit runs in a separate interpreter (two versions of the same modules never share one) with every outward effect
made impossible: no network, no child process (`gh`, `hc`, git, anything), no write outside a throw-away folder. An
attempt is not carried out; it is recorded as "would call <x>" and the code under replay is told the call failed.
For every open Task of the record a kit is asked, on an in-memory copy of the state:
  (a) its under-work row (foresee.waiting: stage, place, who, reason), as `process-broker under-work` builds it;
  (b) the step the router names (issue_team.team_status / owed_step) and whether the dispatch admission accepts
      that step (director_channel.dispatch_error): the process never names a step admission refuses;
  (c) the same two after ONE re-examination pass over the parked Tasks with the kit marked changed
      (stop_rulings.reopen, as the broker runs it when the release changes).
The candidate fails the gate (exit 1) when, against the baseline, a Task: was not parked and is now parked or held; has
its `who` turn to "owner"; moves to an earlier stage; has a named step admission refuses that was not refused; is
missing; or when computing a Task raised. Improvements are listed and never fail. Exit 2: the gate could not run."""
import argparse
import contextlib
import copy
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

ORDER = ("selected", "refinement", "plan", "start", "development", "conformance", "qa", "completion", "security",
         "publish-task-pr", "verify-task-completion", "complete")
STAGES = ("refinement", "plan", "development", "conformance", "qa", "completion", "security")
WAITING = ("parked", "held")
PHASES = ("before", "after")


# ---------------------------------------------------------------------------------------------- the code under replay
class Store:
    """The journal in memory, with the tip check of the real one. It is a copy: nothing is ever persisted."""

    def __init__(self, state):
        self.state, self.tip = state, 0

    def read(self):
        return self.tip, copy.deepcopy(self.state)

    def append(self, tip, state):
        from runtime.journal import Conflict
        if tip != self.tip:
            raise Conflict("project changed")
        self.state, self.tip = copy.deepcopy(state), self.tip + 1
        return self.tip


def shortened(argv):
    """An attempted call in a few words."""
    parts = argv if isinstance(argv, (list, tuple)) else str(argv).split()
    return " ".join(str(part) for part in parts[:4])[:120]


def seal(allowed, would):
    """Make every outward effect impossible, before the kit is imported: a child process, the network, a write outside
    `allowed`. Each attempt is added to `would` and fails the way the real call would fail."""
    import builtins
    import io as io_module
    import socket
    import subprocess as sub

    def note(text):
        if text not in would:
            would.append(text)

    def run(argv, *args, **kwargs):
        note("would call " + shortened(argv))
        if kwargs.get("check"):
            raise sub.CalledProcessError(1, argv, "" if kwargs.get("text") else b"", "replay: blocked")
        text = kwargs.get("text") or kwargs.get("universal_newlines")
        return sub.CompletedProcess(argv, 1, "" if text else b"", "replay: blocked" if text else b"replay: blocked")

    def popen(argv, *args, **kwargs):
        note("would call " + shortened(argv))
        raise OSError("replay: blocked")

    def output(argv, *args, **kwargs):
        note("would call " + shortened(argv))
        raise sub.CalledProcessError(1, argv, b"", b"replay: blocked")

    sub.run, sub.Popen, sub.check_output, sub.check_call, sub.call = run, popen, output, output, output

    def refuse(label):
        def blocked(*args, **kwargs):
            note("would call " + label + " " + shortened(args[:1] if label.startswith("os.") else args[1:2]))
            raise OSError("replay: blocked")
        return blocked

    for name in ("system", "popen", "execv", "execvp", "execl", "execlp", "spawnv", "spawnl", "fork", "posix_spawn"):
        if hasattr(os, name):
            setattr(os, name, refuse("os." + name))
    socket.socket.connect = refuse("network")
    socket.socket.connect_ex = refuse("network")
    socket.create_connection = refuse("network")
    socket.getaddrinfo = refuse("network")

    root = os.path.realpath(allowed)

    def inside(path):
        try:
            return os.path.realpath(os.fspath(path)).startswith(root)
        except (TypeError, ValueError):
            return True  # a file descriptor

    def writing(mode):
        return any(letter in mode for letter in "wax+")

    opened = builtins.open

    def guarded_open(file, mode="r", *args, **kwargs):
        if writing(mode if isinstance(mode, str) else "r") and not inside(file):
            note("would write " + str(file)[:120])
            raise PermissionError("replay: blocked write")
        return opened(file, mode, *args, **kwargs)

    builtins.open = io_module.open = guarded_open
    low = os.open

    def guarded_low(path, flags, *args, **kwargs):
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC) and not inside(path):
            note("would write " + str(path)[:120])
            raise PermissionError("replay: blocked write")
        return low(path, flags, *args, **kwargs)

    os.open = guarded_low
    for name in ("rename", "replace", "remove", "unlink", "rmdir", "mkdir", "symlink", "link", "chmod", "truncate"):
        if hasattr(os, name):
            def make(real, label):
                def guarded(*args, **kwargs):
                    if args and not all(inside(arg) for arg in args if isinstance(arg, (str, bytes, os.PathLike))):
                        note("would write " + label + " " + shortened([str(arg) for arg in args[:1]]))
                        raise PermissionError("replay: blocked write")
                    return real(*args, **kwargs)
                return guarded
            setattr(os, name, make(getattr(os, name), name))


def unstub(modules, name, replacement):
    """Replace a function in every runtime module that holds it (the project binding reads git and the host)."""
    found = {}
    for module in modules:
        for label, item in list(vars(module).items()):
            if label == name and callable(item):
                found[module] = item
    for module in found:
        setattr(module, name, replacement)


def tail(error):
    return [line for line in traceback.format_exception(type(error), error, error.__traceback__)[-4:] for line in line.rstrip().splitlines()][-6:]


def trimmed(text, size=240):
    return " ".join(str(text).split())[:size] if text else None


def router(foresee, desk, state, issue):
    """The step the router names for this Task and whether the dispatch admission accepts it."""
    from runtime.director_channel import dispatch_error
    from runtime.dispatch_wait import seated_lead
    from runtime.issue_team import owed_step, team_status
    status = team_status(desk, state, issue)
    named = status.get("stage")
    found = dict(stage=named, next=(status.get("nextAction") or {}).get("next"), wait=(status.get("wait") or {}).get("next"),
                 owed=None, refused=None)
    lead = seated_lead(state, issue)
    if lead:
        found["owed"] = trimmed(owed_step(desk, state, lead))
    if not found["next"] and not found["wait"] and named in desk.cfg.get("targets", {}):
        found["refused"] = foresee.said(dispatch_error(desk, state, issue, named))
    return found


def measure(foresee, cfg, state, capacity, now):
    """{issue: row} for every Task under work: its under-work row, its routed step and what raised."""
    desk = foresee.channel(cfg, state, capacity=capacity, clock=lambda: now)
    rows, failed = {}, {}
    try:
        under = {row["issue"]: row for row in foresee.waiting(state, now)}
    except Exception as error:  # one unreadable Task must not hide the rest: read them one at a time
        under = {}
        for key in sorted({*state.get("tasks", {}), *state.get("migrationInventory", {})}, key=int):
            alone = dict(state, tasks={k: v for k, v in state.get("tasks", {}).items() if k == key},
                         migrationInventory={k: v for k, v in state.get("migrationInventory", {}).items() if k == key})
            try:
                under.update({row["issue"]: row for row in foresee.waiting(alone, now)})
            except Exception as one:
                failed[int(key)] = ["under-work: " + type(one).__name__ + ": " + trimmed(one, 160), *tail(one)]
    for issue, row in under.items():
        found = dict(stage=row["stage"], place=row["place"], who=row["who"], reason=trimmed(row["reason"]), step=None, errors=[])
        if row["place"] != "parked":
            try:
                found["step"] = router(foresee, desk, copy.deepcopy(state), issue)
            except Exception as error:
                found["errors"] = ["step: " + type(error).__name__ + ": " + trimmed(error, 160), *tail(error)]
        rows[str(issue)] = found
    for issue, lines in failed.items():
        rows.setdefault(str(issue), dict(stage=None, place=None, who=None, reason=None, step=None, errors=lines))
        rows[str(issue)]["errors"] = lines
    return rows


def replay(kit, record, terminals, seats, now):
    """Run one kit over the record. Called only in the worker's own interpreter."""
    would = []
    home = tempfile.mkdtemp(prefix="replay-gate-")
    os.environ.update(HOME=home, TMPDIR=home)
    tempfile.tempdir = home
    os.chdir(home)
    seal(home, would)
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(kit))
    import importlib
    import pkgutil
    import runtime
    for found in pkgutil.iter_modules(runtime.__path__):
        try:
            importlib.import_module("runtime." + found.name)
        except Exception:  # a module this host cannot load takes no part in the replay
            pass
    from runtime import config, foresee, herdr, seat_yield, stop_rulings
    state = copy.deepcopy(record["state"])
    cfg = dict(project=state["project"], machine=(state.get("owner") or {}).get("machine"), worktree=home + "/wt",
               checkoutRoot=home + "/co", witness=home + "/w/head", directorSigningKey="none",
               targets={stage: dict(role=stage + "-role", harness="none") for stage in STAGES},
               acknowledgmentDeadlineSeconds=1800, governorEvidence=home + "/w/ev", governorScratch=home + "/w/g",
               cache=home + "/w/cache")
    binding = dict(slug=cfg["project"], root=cfg["worktree"], branch="main",
                   project=dict(repository=dict(slug=cfg["project"], defaultBranch="main")))
    unstub([module for name, module in list(sys.modules.items()) if name.startswith("runtime")], "project_binding",
           lambda *args, **kwargs: binding)
    capacity = None
    if terminals is not None:
        held = herdr.ProjectTerminals(herdr.address(row["address"]) for row in terminals["terminals"])
        capacity = lambda: (seats, held)
    store = Store(state)
    out = dict(kit=str(kit), before=measure(foresee, cfg, state, capacity, now), reexamined={}, after=None)
    stop_rulings.examined = lambda current, issue: dict(kit="replay-kit-changed", mark=seat_yield.mark(current, issue))
    _, live = store.read()
    held = [(key, task, False) for key, task in live.get("tasks", {}).items() if task.get("stage") == "owner-decision"]
    held += [(key, item, True) for key, item in live.get("migrationInventory", {}).items() if key not in live.get("tasks", {})]
    for key, record_of, entry in held:
        if key in live.get("landedTasks", {}):
            continue
        try:
            said = stop_rulings.reexamine(live, int(key), copy.deepcopy(record_of), now, entry=entry)
            if said:
                stop_rulings.reopen(store, live["epoch"], key, now, entry, None)
                out["reexamined"][key] = trimmed(said, 300)
        except Exception as error:
            out["reexamined"][key] = "raised " + type(error).__name__ + ": " + trimmed(error, 160)
    out["after"] = measure(foresee, cfg, store.state, capacity, now)
    out["would"] = would
    return out


def worker(arguments):
    record = json.loads(Path(arguments.record).read_text())
    terminals = json.loads(Path(arguments.terminals).read_text()) if arguments.terminals else None
    quiet = io.StringIO()
    with contextlib.redirect_stdout(quiet), contextlib.redirect_stderr(quiet):
        result = replay(Path(arguments.kit), record, terminals, arguments.seats, arguments.now)
    sys.__stdout__.write(json.dumps(result))
    return 0


# ---------------------------------------------------------------------------------------------- the comparison
def index(stage):
    return ORDER.index(stage) if stage in ORDER else None


def step_text(row):
    step = (row or {}).get("step")
    if not step:
        return ""
    return " | step %s%s%s" % (step.get("stage"), " REFUSED: " + step["refused"] if step.get("refused") else "",
                               " wait" if step.get("wait") else "")


def summary(row):
    if row is None:
        return "(absent)"
    if row.get("errors") and not row.get("place"):
        return "EXCEPTION " + row["errors"][0]
    return "%s/%s/%s: %s%s%s" % (row["stage"], row["place"], row["who"], (row.get("reason") or "")[:70], step_text(row),
                                 " + EXCEPTION " + row["errors"][0] if row.get("errors") else "")


def disagrees(row):
    return bool(((row or {}).get("step") or {}).get("refused"))


def judge(base, cand):
    """(regressions, improvements) of one Task: its row under the baseline and under the candidate."""
    bad, good = [], []
    if cand is None:
        return ["missing from the candidate"], good
    if cand.get("errors"):
        bad.append("raised: " + cand["errors"][0])
    if base is None or not base.get("place") or not cand.get("place"):
        return bad, good
    if (cand["place"] == "parked" and base["place"] != "parked") or (cand["place"] == "held" and base["place"] not in WAITING):
        bad.append("%s -> %s" % (base["place"], cand["place"]))
    if base["place"] in WAITING and cand["place"] not in WAITING:
        good.append("%s -> %s" % (base["place"], cand["place"]))
    if cand["who"] == "owner" and base["who"] != "owner":
        bad.append("who becomes owner")
    if base["who"] == "owner" and cand["who"] != "owner":
        good.append("no longer waits for the owner")
    before, after = index(base["stage"]), index(cand["stage"])
    if before is not None and after is not None:
        if after < before:
            bad.append("moves to an earlier stage: %s -> %s" % (base["stage"], cand["stage"]))
        elif after > before:
            good.append("moves forward: %s -> %s" % (base["stage"], cand["stage"]))
    if disagrees(cand) and not disagrees(base):
        bad.append("step disagreement: named %s, admission refuses: %s" % (cand["step"]["stage"], cand["step"]["refused"]))
    if disagrees(base) and not disagrees(cand):
        good.append("step disagreement gone")
    return bad, good


def compare(base, cand):
    """The gate's verdict from two replays: {phase: {issue: dict(base, cand, regressions, improvements)}}, differing rows only."""
    found = {}
    for phase in PHASES:
        rows, others = base.get(phase) or {}, cand.get(phase) or {}
        for issue in sorted({*rows, *others}, key=int):
            if issue not in rows:
                continue  # a Task only the candidate sees is not a regression of anything the baseline had
            bad, good = judge(rows[issue], others.get(issue))
            same = rows[issue] == others.get(issue) or (summary(rows[issue]) == summary(others.get(issue)))
            if bad or good or not same:
                found.setdefault(phase, {})[issue] = dict(base=rows[issue], cand=others.get(issue), regressions=bad, improvements=good)
    return found


def report(base, cand, found):
    """(lines, number of regressions)."""
    lines = ["replay gate: baseline %s -> candidate %s" % (base["kit"], cand["kit"])]
    failures = 0
    for phase, label in (("before", "as the kits read the record"), ("after", "after one re-examination pass with the kit marked changed")):
        rows = found.get(phase) or {}
        lines.append("")
        lines.append("== %s: %d Task(s) differ ==" % (label, len(rows)))
        for issue, row in rows.items():
            verdict = "REGRESSION" if row["regressions"] else "improved" if row["improvements"] else "changed"
            failures += len(row["regressions"])
            lines.append("#%s [%s] %s" % (issue, verdict, "; ".join(row["regressions"] + row["improvements"])))
            lines.append("    baseline : " + summary(row["base"]))
            lines.append("    candidate: " + summary(row["cand"]))
            for source in (row["cand"],):
                for error in (source or {}).get("errors", [])[1:]:
                    lines.append("        " + error)
    for name, replayed in (("baseline", base), ("candidate", cand)):
        flagged = [(phase, issue, replayed[phase][issue]["errors"]) for phase in PHASES for issue in replayed.get(phase) or {}
                   if replayed[phase][issue].get("errors")]
        if flagged and name == "baseline":
            lines.append("")
            lines.append("baseline also raised for: " + ", ".join("#%s (%s)" % (issue, phase) for phase, issue, _ in flagged))
        if replayed.get("would"):
            lines.append("")
            lines.append("%s kit tried (blocked): %s" % (name, "; ".join(replayed["would"][:12])))
    for name, replayed in (("baseline", base), ("candidate", cand)):
        if replayed.get("reexamined"):
            lines.append("%s re-examined: %s" % (name, "; ".join("#%s %s" % (key, text[:90]) for key, text in replayed["reexamined"].items())))
    lines.append("")
    lines.append("FAIL: %d regression(s)" % failures if failures else "PASS: no regression")
    return lines, failures


# ---------------------------------------------------------------------------------------------- the entry
def run_kit(kit, arguments, now):
    command = [sys.executable, "-B", str(Path(__file__).resolve()), "--worker", "--kit", str(kit), "--record", arguments.record,
               "--seats", str(arguments.seats), "--now", str(now)]
    if arguments.terminals:
        command += ["--terminals", arguments.terminals]
    env = dict(PATH=os.environ.get("PATH", "/usr/bin:/bin"), PYTHONDONTWRITEBYTECODE="1")
    done = subprocess.run(command, capture_output=True, text=True, env=env, timeout=900)
    try:
        return json.loads(done.stdout)
    except ValueError:
        raise SystemExit("the replay of %s failed (exit %s):\n%s" % (kit, done.returncode, (done.stderr or done.stdout)[-1500:]))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--record")
    parser.add_argument("--baseline")
    parser.add_argument("--candidate")
    parser.add_argument("--terminals")
    parser.add_argument("--seats", type=int, default=5, help="seats the machine allows when --terminals is given")
    parser.add_argument("--now", type=int, default=None)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--kit")
    arguments = parser.parse_args(argv)
    now = arguments.now or int(time.time())
    if arguments.worker:
        return worker(arguments)
    for name in ("record", "baseline", "candidate"):
        if not getattr(arguments, name):
            parser.error("--%s is required" % name)
    for path in (arguments.baseline, arguments.candidate):
        if not (Path(path) / "runtime" / "__init__.py").is_file():
            raise SystemExit("not a kit folder (no runtime/): " + path)
    record = json.loads(Path(arguments.record).read_text())
    if not isinstance(record.get("state"), dict):
        raise SystemExit("the record has no `state`: " + arguments.record)
    base, cand = run_kit(arguments.baseline, arguments, now), run_kit(arguments.candidate, arguments, now)
    found = compare(base, cand)
    lines, failures = report(base, cand, found)
    if arguments.json:
        print(json.dumps(dict(passed=not failures, regressions=failures, differing=found, baseline=base, candidate=cand), indent=1))
    else:
        print("\n".join(lines))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
