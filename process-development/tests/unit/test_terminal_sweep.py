"""Finished terminals the process leaves behind are removed a few each pass, and only the ones nobody reads any more."""
import copy
import json
import subprocess
import unittest

from kit.runtime import terminal_sweep
from kit.runtime.journal import Conflict

DONE, OPEN, LEAD, STRAY, OTHER = "a" * 64, "b" * 64, "c" * 64, "d" * 64, "e" * 64
NOW = 1_800_000_000
CFG = dict(project="a11smiles/glory", machine="m", worktree="/w/glory")


class Store:
    def __init__(self, state):
        self.state = state

    def read(self):
        return 0, copy.deepcopy(self.state)


def journal():
    row = lambda key, status, **more: dict(dict(id=key, status=status, issue=1, stage="development"), **more)
    return dict(project=CFG["project"], epoch=1, owner=dict(machine="m", terminal="t0"),
                actions={DONE: row(DONE, "settled"), OPEN: row(OPEN, "acknowledged"),
                         LEAD: row(LEAD, "launched", stage="issue-team"),
                         "f" * 64: row("f" * 64, "acknowledged", architectRequest=dict(selfStage="plan", lead=STRAY))})


def worker(address, receipt, *, project=CFG["project"], age=7200, state="finished", name="developer-488", **more):
    labels = {"process.action": receipt, "process.project": project}
    return dict(dict(address=address, name=name, state=state, cwd="/w/glory", labels=labels, keep=True, rm=False,
                     finished_ms=(NOW - age) * 1000, reason="exited", exit_code=0), **more)


def start(address, *, age=7200, name="start-glory", cwd="/w/glory"):
    return dict(address=address, name=name, state="finished", cwd=cwd, labels={"where": "glory / 1"}, finished_ms=(NOW - age) * 1000,
                argv=["/usr/bin/python3", "/h/director/bin/director-start", "--follow", "/s/x.log", "5"])


class Hc:
    """`hc ls --all --json`, `hc get` and `hc rm` over a fixed set of terminals."""

    def __init__(self, *terminals):
        self.terminals = {t["address"]: t for t in terminals}
        self.removed = []

    def __call__(self, argv, **how):
        if argv[:2] == ["hc", "ls"]:
            rows = [{k: t[k] for k in ("address", "name", "state", "cwd") if k in t} for t in self.terminals.values()]
            return subprocess.CompletedProcess(argv, 0, json.dumps(dict(hidden_finished=0, terminals=rows)), "")
        if argv[:2] == ["hc", "get"]:
            return subprocess.CompletedProcess(argv, 0, json.dumps(self.terminals[argv[-1]]), "")
        if argv[:2] == ["hc", "rm"]:
            self.removed.append(argv[2])
            self.terminals.pop(argv[2])
            return subprocess.CompletedProcess(argv, 0, "{}", "")
        raise AssertionError(argv)


class TerminalSweep(unittest.TestCase):
    def pass_(self, hc, memory=None, **more):
        said = []
        removed = terminal_sweep.sweep(CFG, Store(journal()), {} if memory is None else memory, clock=lambda: NOW, run=hc,
                                       out=said.append, **more)
        return removed, said

    def test_a_settled_worker_an_old_stranger_and_an_old_start_are_removed_and_nothing_else(self):
        hc = Hc(worker("t1", DONE), worker("t2", OPEN), worker("t3", LEAD), worker("t4", STRAY), worker("t5", OTHER),
                worker("t6", "9" * 64, age=60), worker("t7", "8" * 64, project="o/other"), worker("t8", DONE, state="live"),
                worker("t9", DONE, name="ask-q1"), start("t10"), start("t11", age=60), start("t12", cwd="/elsewhere"),
                worker("t13", DONE, name=""))
        removed, said = self.pass_(hc)
        self.assertEqual(sorted(hc.removed), ["t1", "t10", "t5"])
        self.assertEqual(len(said), 1)
        self.assertTrue(said[0].startswith("Removed 3 finished terminals: "))

    def test_a_pass_removes_at_most_twenty_and_is_quiet_when_idle_or_not_yet_due(self):
        hc = Hc(*[worker(f"w{n}", DONE) for n in range(45)])
        memory = {}
        removed, said = self.pass_(hc, memory)
        self.assertEqual((len(removed), len(hc.removed)), (20, 20))
        self.assertEqual(self.pass_(hc, memory)[0], [])             # not due again for three minutes
        memory["due"] = 0
        self.assertEqual(len(self.pass_(hc, memory)[0]), 20)
        memory["due"] = 0
        self.assertEqual(len(self.pass_(hc, memory)[0]), 5)
        memory["due"] = 0
        self.assertEqual(self.pass_(hc, memory), ([], []))

    def test_a_terminal_that_cannot_be_read_or_removed_ends_only_its_own_turn(self):
        class Flaky(Hc):
            def __call__(self, argv, **how):
                if argv[:3] == ["hc", "get", "--json"] and argv[-1] == "t1":
                    raise subprocess.TimeoutExpired(argv, 15)
                return super().__call__(argv, **how)
        flaky = Flaky(worker("t1", DONE), worker("t2", DONE))
        removed, _ = self.pass_(flaky)
        self.assertEqual(flaky.removed, ["t2"])
        self.assertEqual(removed[0].split()[0], "t2")


if __name__ == "__main__":
    unittest.main()


class SettledNextPass(unittest.TestCase):
    def test_a_finished_terminal_of_an_open_action_is_read_again_the_next_pass_and_removed_once_it_settles(self):
        state, hc, memory = journal(), Hc(worker("t1", OPEN), worker("t2", OTHER, age=60)), {}
        store = Store(state)
        terminal_sweep.sweep(CFG, store, memory, clock=lambda: NOW, run=hc, out=lambda text: None)
        self.assertEqual(memory["skip"], {"t1": NOW + terminal_sweep.EVERY, "t2": NOW + terminal_sweep.RECHECK})
        state["actions"][OPEN]["status"] = "settled"
        removed = terminal_sweep.sweep(CFG, store, memory, clock=lambda: NOW + terminal_sweep.EVERY, run=hc, out=lambda text: None)
        self.assertEqual(removed, ["t1 developer-488 (settled)"])
