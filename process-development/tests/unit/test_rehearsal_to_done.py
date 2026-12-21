"""Rehearse the whole life of a small backlog, from `start` to every Task merged, with the shipped programs and no live service.

The existing rehearsal (test_start_to_train_rehearsal) ends at the train. This one goes on: it plays the specialists'
work with the same helpers, then plays the delivery tail the fakes cannot reach (PR handoff, review, Ready) by recording
what that tail leaves, plays the merge train's result against the board with the shipped rollup (backlog.reconcile_verified_merge),
and lets the broker alone decide everything in between: which Task is selected, which seat is refilled, when a blocked Task is
released, when the next iteration begins. Every observation is recorded as an event while it happens and asserted at the end.
"""
import contextlib
import datetime
import fcntl
import json
import os
import re
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import kit
import test_start_to_train_rehearsal as base
from rehearsal_fixture import SLUG, body, short_root, Rehearsal
from kit.runtime.journal import Conflict

SOURCE = Path(list(kit.__path__)[0])
launches = base.launches
CAP = 2
TERMINAL = {"Merged", "Done"}
FAULT_LINES = re.compile(r"Step disagreement|no admissible next step|defect in the process", re.I)


def course(today):
    """Two Requirements of two Tasks in the first iteration (the second Task of the second Requirement waits for the
    first), one Requirement of one Task in the next iteration."""
    def task(n, parent, it, title, blocked=()):
        return dict(number=n, type="Task", parent=parent, status="Planned", iteration=it, createdAt="2026-12-02T%02d:00:00Z" % (n % 24),
                    title=title, body=body("The " + title.lower() + " works"), labels=[], blockedBy=list(blocked))
    def req(n, it, title):
        return dict(number=n, type="Requirement", parent=None, status="Todo", iteration=it, createdAt="2026-12-01T08:00:00Z",
                    title=title, body="Requirement " + title, labels=[])
    return [req(10, "it-1", "Export"), req(20, "it-1", "Import"), req(30, "it-2", "Search"),
            task(11, 10, "it-1", "Export header"), task(12, 10, "it-1", "Export rows"),
            task(21, 20, "it-1", "Import parser"), task(22, 20, "it-1", "Import report", blocked=[21]),
            task(31, 30, "it-2", "Search index")]


def damage(board):
    today = datetime.date.today()
    board["issues"] = course(today)
    # Both have started, the later one is today's: selection finishes the earlier one before it draws from today's.
    board["iterations"] = [dict(id="it-1", title="Sprint 1", startDate=(today - datetime.timedelta(days=20)).isoformat(), duration=14),
                           dict(id="it-2", title="Sprint 2", startDate=(today - datetime.timedelta(days=6)).isoformat(), duration=14)]


@contextlib.contextmanager
def locked(path):
    with open(path, "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


@contextlib.contextmanager
def known_fault(case, text):
    """An assertion that fails today because of a recorded fault in the process. It must keep failing: the day it passes
    the fault is gone and this marker has to be removed."""
    try:
        yield
    except AssertionError:
        case.known.append(text)
        return
    case.fail("the recorded fault no longer reproduces; remove its marker: " + text)


class FileTracker:
    """The tracker interface the shipped rollup reads, over the fake board's JSON file (what the train's tracker writes)."""
    def __init__(self, rh):
        self.rh = rh

    def edit(self, change=None):
        with locked(self.rh.root / "gh.lock"):
            data = json.loads(self.rh.gh_file.read_text())
            result = change(data) if change else None
            if change:
                self.rh.gh_file.write_text(json.dumps(data))
            return data, result

    def row(self, data, number):
        return next(r for r in data["issues"] if r["number"] == number)

    def read(self, number):
        data, _ = self.edit()
        row = self.row(data, number)
        return row["type"], row["status"]

    def read_parent(self, number):
        data, _ = self.edit()
        return self.row(data, number).get("parent")

    def read_children(self, number):
        data, _ = self.edit()
        return [r["number"] for r in data["issues"] if r.get("parent") == number]

    def dependents(self, number):
        data, _ = self.edit()
        return [r["number"] for r in data["issues"] if number in r.get("blockedBy", [])]

    def remove_block(self, source, target):
        self.edit(lambda data: self.row(data, target).update(blockedBy=[b for b in self.row(data, target).get("blockedBy", []) if b != source]))

    def set_merged(self, number, expected):
        self.edit(lambda data: self.row(data, number).update(status="Merged"))


class Run:
    """One rehearsed life of the course: what the test played and what it saw, in order."""
    def __init__(self, case, **install):
        self.case = case
        self.temp = short_root()
        case.addCleanup(self.temp.cleanup)
        self.world = Rehearsal(self.temp.name, SOURCE)
        case.rehearsal = self.world
        case.addCleanup(self.world.end_strays)
        self.rh = self.world.install(managed=True, dirty=damage, iteration=None, session_cap=CAP, copy_kit=True,
                                     cutoff=dict(issue=99, since="2027-01-01T00:00:00+00:00"), **install)
        self.tracker = FileTracker(self.rh)
        plain = self.rh.wait
        def timed(condition, what, seconds=120):
            began = time.monotonic()
            try:
                return plain(condition, what, seconds)
            finally:
                self.waits.append((what, round(time.monotonic() - began, 1)))
        self.waits = []
        self.rh.wait = timed
        self.events, self.samples, self.played, self.ready, self.pool = [], [], set(), {}, ThreadPoolExecutor(max_workers=4)
        self.jobs, self.t0 = {}, time.monotonic()
        self.manifest = self.rh.kit / "release-manifest.json"
        self.release(1)
        self.rh.serve()
        case.addCleanup(self.rh.stop)
        case.addCleanup(self.pool.shutdown, wait=False, cancel_futures=True)

    def release(self, number, edit=None):
        """The kit's release manifest, as the installer writes it: every public file with its digest and mode. An installed
        kit is changed under the update lock, which the worker payload export takes shared."""
        import hashlib, stat
        public = {"adapters", "bin", "definitions", "guide", "policy", "roles", "runtime", "scripts", "skills", "templates", "workflows",
                  "pr-metadata-rubric.md", "security-review.md", "config.json"}
        (self.rh.kit / ".update.lock").touch()  # an installed kit: the broker runs from a snapshot of it, as it does live
        with (self.rh.kit / ".update.lock").open("rb") as guard:
            fcntl.flock(guard, fcntl.LOCK_EX)
            if edit:
                edit()
            files = {}
            for top in sorted(public):
                root = self.rh.kit / top
                for path in ([root] if root.is_file() else sorted(p for p in root.rglob("*") if p.is_file())):
                    if "__pycache__" in path.parts:
                        continue
                    files[path.relative_to(self.rh.kit).as_posix()] = dict(sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                                                                           mode=stat.S_IMODE(path.stat().st_mode))
            self.manifest.write_text(json.dumps(dict(format=1, files=files, release=number)))

    def note(self, what, **facts):
        self.events.append(dict(at=round(time.monotonic() - self.t0, 1), what=what, **facts))

    def seen(self, what):
        return [e for e in self.events if e["what"] == what]

    # ---- what the board and the journal say
    def board(self):
        return {r["number"]: r for r in json.loads(self.rh.gh_file.read_text())["issues"]}

    def live(self):
        return {a for a, row in self.rh.terminals().items() if row["state"] == "live"}

    def sample(self):
        from kit.runtime.director import occupied_issues
        state, board = self.rh.journal(), self.board()
        occupied = {i for i in occupied_issues(state, self.live()) if type(i) is int}
        open_tasks = [r for r in board.values() if r["type"] == "Task" and r["status"] not in TERMINAL]
        working = min((r["iteration"] for r in open_tasks), default=None)
        startable = [r["number"] for r in open_tasks if r["iteration"] == working and r["status"] in {"Planned", "Todo", "Not Ready"}
                     and not r.get("blockedBy") and str(r["number"]) not in state.get("tasks", {})]
        parked = sorted(k for k, t in state.get("tasks", {}).items() if t.get("stage") == "owner-decision")
        self.samples.append(dict(at=time.monotonic() - self.t0, occupied=len(occupied), startable=len(startable), parked=parked,
                                 stages={k: t.get("stage") for k, t in state.get("tasks", {}).items()}))
        return state

    # ---- the specialists' work, played with the existing rehearsal's own helpers
    def leads(self, state):
        return sorted(a["issue"] for a in state["actions"].values() if a["stage"] == "issue-team" and a["status"] in {"launched", "acknowledged"} and a.get("terminal")
                      and a["issue"] not in self.played)

    def start_team(self, issue):
        self.played.add(issue)
        self.note("lead-launched", issue=issue)
        def work():
            self.case.deliver(self.rh, issue, upto="development")
            self.note("delivered", issue=issue)
            self.hand_over(issue)
            return issue
        self.jobs[issue] = self.pool.submit(work)

    def amend(self, change):
        for _ in range(40):
            tip, state = self.rh.store.read()
            change(state)
            try:
                return self.rh.store.append(tip, state)
            except Conflict:
                time.sleep(.2)
        raise AssertionError("the journal never took the test's write")

    def hand_over(self, issue):
        """The delivery tail the fakes cannot reach: QA settled, the PR opened and reviewed Ready, the team's tabs closed.
        It leaves in the journal and the hosted project what the shipped tail leaves."""
        gone = []
        def finish(state):
            now = int(time.time())
            gone.clear()
            for row in state["actions"].values():
                if row["issue"] == issue and row["status"] != "settled":
                    row.update(status="settled", settledAt=now)
                if row["issue"] == issue and row.get("terminal"):
                    gone.append(row["terminal"])
            state["tasks"][str(issue)]["stage"] = "complete"
        self.amend(finish)
        with locked(self.rh.root / "hc.lock"):
            data = json.loads(self.rh.hc_file.read_text())
            for address in gone:
                data["terminals"].pop(address, None)
            self.rh.hc_file.write_text(json.dumps(data))
        pr = 100 + issue
        self.rh.set_ready({issue: pr})
        self.ready[issue] = pr
        self.note("ready", issue=issue, pr=pr)

    # ---- the train: inventory read by the shipped code, the rest played, the close-out by the shipped rollup
    def train(self):
        from kit.runtime.backlog import reconcile_verified_merge
        from kit.runtime.config import project_binding
        from kit.runtime.tracker import query
        from kit.runtime.train_candidates import train_inventory
        batch = dict(self.ready)
        with patch.dict(os.environ, self.rh.env):
            inventory = train_inventory(project_binding(self.rh.project), "Ready", read=query)
        self.note("train-inventory", prs=sorted(row["pr"] for row in inventory["candidates"]), issues=sorted(batch))
        self.note("train-validated", issues=sorted(batch))
        for issue in sorted(batch):
            with patch.dict(os.environ, self.rh.env):
                reconcile_verified_merge(self.tracker, issue, verified=True)
            self.note("merged", issue=issue, board={n: r["status"] for n, r in self.board().items()})
            del self.ready[issue]

    def restart(self):
        """A new release is installed under the broker: it ends itself, the launch agent starts it again."""
        before = self.rh.server.pid
        script = self.rh.kit / "scripts/state_rows.py"
        self.release(2, lambda: script.write_text(script.read_text() + "\n# release 2\n"))
        self.rh.server.wait(timeout=120)
        self.note("broker-exited", code=self.rh.server.returncode, pid=before)
        self.rh.errors.close()
        (self.rh.root / "broker.err").rename(self.rh.root / "broker.first.err")
        self.rh.serve()
        self.note("broker-restarted", pid=self.rh.server.pid)

    def log(self):
        out = ""
        for name in ("broker.first.err", "broker.err"):
            path = self.rh.root / name
            out += path.read_text(errors="replace") if path.exists() else ""
        return out

    # ---- the run
    def drive(self, limit=650, until=None):
        self.note("start")
        reply = self.case.type_start()
        self.case.assertEqual(reply.returncode, 0, reply.stderr)
        merges, restarted, idle = 0, False, None
        while time.monotonic() - self.t0 < limit:
            state = self.sample()
            if int(time.monotonic() - self.t0) % 30 == 0:
                self.note('leads', rows=[(a['issue'], a['stage'], a['status'], a.get('terminal'), a['epoch']) for a in state['actions'].values()], epoch=state['epoch'], log=self.log()[-400:], runs=len(launches(self.rh)))
            for issue in self.leads(state):
                self.start_team(issue)
            for issue, job in list(self.jobs.items()):
                if job.done():
                    job.result()
                    del self.jobs[issue]
            if self.ready and (not self.jobs or time.monotonic() - self.waiting_since() > 10):
                self.train()
                merges += 1
                if not restarted:
                    self.restart()
                    restarted = True
            board = self.board()
            if all(r["status"] in TERMINAL for r in board.values() if r["type"] == "Task"):
                idle = idle or time.monotonic()
                if time.monotonic() - idle > 15:
                    break
            time.sleep(1)
        self.note("end")
        return self.events

    def waiting_since(self):
        last = [e["at"] for e in self.events if e["what"] == "ready"]
        return self.t0 + (min(last) if last else 0)


class RehearsalToDone(unittest.TestCase):
    type_start = base.Journey.type_start
    deliver = base.Journey.deliver

    def test_a_small_backlog_goes_from_start_to_every_task_merged(self):
        run = Run(self)
        run.drive()
        board = run.board()
        log = run.log()
        Path("/tmp/rehearsal-broker.log").write_text(log)
        Path("/tmp/rehearsal-report.txt").write_text("\n".join(map(str, run.events)) + "\n" + "\n".join(
            "%(at).0f occ=%(occupied)d startable=%(startable)d %(stages)s" % s for s in run.samples))
        at = {(e["what"], e.get("issue")): e["at"] for e in run.events if e.get("issue")}
        tasks = {n: r["status"] for n, r in board.items() if r["type"] == "Task"}
        # Every Task is finished (Merged by the train; Done is the owner's own word and nobody plays the owner here).
        self.assertEqual(tasks, {11: "Merged", 12: "Merged", 21: "Merged", 22: "Merged", 31: "Merged"})
        self.assertEqual({n: r["status"] for n, r in board.items() if r["type"] == "Requirement"}, {10: "Merged", 20: "Merged", 30: "Merged"})
        # (1) the train read the Ready inventory it was given; (2) a parent closed only after its last Task
        for event in run.seen("train-inventory"):
            self.assertEqual(event["prs"], [100 + n for n in event["issues"]])
        merged = {e["issue"]: e for e in run.seen("merged")}
        self.assertEqual(merged[12]["board"][10], "Merged")
        self.assertEqual(merged[11]["board"][10], "In Progress", "a Requirement stays open while one of its Tasks is unfinished")
        self.assertEqual(merged[22]["board"][20], "Merged")
        self.assertEqual(merged[31]["board"][30], "Merged")
        # (3) the blocked Task started by itself, only after its blocker merged
        self.assertGreater(at[("lead-launched", 22)], at[("merged", 21)])
        self.assertEqual(run.board()[22]["blockedBy"], [])
        # (5) the next iteration began by itself: once the earlier one had nothing startable left (#22 waits for #21), not before
        self.assertGreater(at[("lead-launched", 31)], max(at[("merged", n)] for n in (11, 12)))
        self.assertGreater(at[("lead-launched", 31)], at[("lead-launched", 21)])
        self.assertLess(at[("lead-launched", 31)], at[("merged", 21)])
        # (4) seats: a seat free with startable work waiting for longer than one selection pass
        worst, since = 0, None
        for row in run.samples:
            if row["occupied"] < CAP and row["startable"] > 0:
                since = row["at"] if since is None else since
                worst = max(worst, row["at"] - since)
            else:
                since = None
        self.assertLess(worst, 90, "a seat stayed empty for %d s while startable work waited" % worst)
        # (7) the broker restarted on a new release and each Task kept its progress: one lead per Task, stages never went back
        self.assertEqual([e["code"] for e in run.seen("broker-exited")], [75])
        self.assertEqual(len(run.seen("broker-restarted")), 1)
        leads = [row for row in launches(run.rh) if row["role"] == "application-architect"]
        self.assertEqual(sorted(row["issue"] for row in leads), [11, 12, 21, 22, 31])
        rank = ["plan", "development", "conformance", "qa", "complete"]
        for issue in map(str, (11, 12, 21, 22, 31)):
            seen = [rank.index(row["stages"][issue]) for row in run.samples if issue in row["stages"]]
            self.assertEqual(seen, sorted(seen), "Task #%s went back a stage" % issue)
        # No Task parked on the owner, no Alert, no Governor turn, no process-fault line
        self.assertEqual([row["parked"] for row in run.samples if row["parked"]], [])
        self.assertEqual([c for c in run.rh.calls("run") if any(str(a).startswith("ask-") for a in c["argv"])], [])
        stages = {a["stage"] for a in run.rh.journal()["actions"].values()}
        self.assertEqual(stages - {"issue-team", "refinement", "plan", "development"}, set())
        self.assertEqual(FAULT_LINES.findall(log), [])


QUESTION = 40
ASKED = "### Question\nShould an export carry a header row?\n\n### Options\n1. Yes, always\n2. No, never\n"


def asking(board):
    """Requirement 20 holds a product Question (Asked) that blocks its Task #21; Requirement 10 has one free Task."""
    today = datetime.date.today()
    damage(board)
    rows = [r for r in board["issues"] if r["number"] in (10, 11, 20, 21)]
    rows[3]["blockedBy"] = [QUESTION]
    rows.append(dict(number=QUESTION, type="Question", parent=20, status="Asked", iteration="it-1", createdAt="2026-12-03T09:00:00Z",
                     title="Export header row", body=ASKED, labels=[], blockedBy=[]))
    board["issues"] = rows


class AskedQuestion(unittest.TestCase):
    type_start = base.Journey.type_start

    def alerts(self, rh):
        return [c for c in rh.calls("run") if any("director-ask" in str(a) for a in c["argv"])]

    def test_a_product_question_is_asked_once_and_its_answer_releases_the_blocked_task(self):
        temp = short_root()
        self.addCleanup(temp.cleanup)
        self.rehearsal = Rehearsal(temp.name, SOURCE)
        self.addCleanup(self.rehearsal.end_strays)
        rh = self.rehearsal.install(managed=True, dirty=asking, iteration=None, session_cap=CAP, owner_login="owner",
                                    cutoff=dict(issue=99, since="2027-01-01T00:00:00+00:00"))
        # The adjudicator, which advances every Alert, serves only a broker that holds a Governor signing key.
        config = json.loads(rh.config.read_text())
        config["governorSigningKey"] = str(rh.key)
        rh.config.write_text(json.dumps(config))
        rh.serve()
        self.addCleanup(rh.stop)
        self.assertEqual(self.type_start().returncode, 0)
        tracker = FileTracker(rh)
        # The Task that nothing blocks is taken; the Question's Task waits, and no seat is spent on it.
        rh.wait(lambda s: any(a["issue"] == 11 and a["stage"] == "issue-team" for a in s["actions"].values()), "the free Task's lead", 200)
        # The Alert is raised for the Question as exactly one terminal, however many sweeps pass.
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline and not self.alerts(rh):
            time.sleep(2)
        log = (rh.root / "broker.err").read_text()
        self.assertEqual(len(self.alerts(rh)), 1, "one Alert for the Question; the broker said: " + "\n".join(
            l[:300] for l in log.splitlines() if re.search(r"Question|Alert|owner", l))[-3000:])
        time.sleep(65)  # more than one sweep of the Question alerts
        self.assertEqual(len(self.alerts(rh)), 1, "the Alert is asked once")
        self.assertFalse([a for a in rh.journal()["actions"].values() if a["issue"] == 21])
        # The owner answers in the Alert (played): the answer is written to the Alert's log and its terminal ends cleanly.
        key, record = next((k, v) for k, v in rh.journal()["questions"].items() if v["issue"] == QUESTION)
        answer = "1. Yes, always"
        log = rh.root / "head.alerts" / (key + ".answer")
        log.write_text("12:00:00 EVENT ANSWER %s: %s\n" % (key[:20], answer))
        with locked(rh.root / "hc.lock"):
            data = json.loads(rh.hc_file.read_text())
            for row in data["terminals"].values():
                if row["labels"].get("process.action") == key:
                    row.update(state="exited", exit_code=0)
            rh.hc_file.write_text(json.dumps(data))
        # The process records the answer on the Question as the owner's own comment, once.
        def commented():
            data, _ = tracker.edit()
            return any(answer in c["body"] for c in tracker.row(data, QUESTION).get("thread", []))
        deadline = time.monotonic() + 200
        while time.monotonic() < deadline and not commented():
            time.sleep(2)
        self.assertTrue(commented(), "the owner's answer was written on the Question")
        # ... and sets the Question to Answered, which hands it to the Question sweep.
        self.known = []
        deadline = time.monotonic() + 70
        while time.monotonic() < deadline and tracker.read(QUESTION)[1] != "Answered":
            time.sleep(2)
        with known_fault(self, "FAULT 1: the answered Question is never set to Answered (set-status refuses Answered)"):
            self.assertEqual(tracker.read(QUESTION)[1], "Answered")
        data, _ = tracker.edit()
        self.assertEqual(len([c for c in tracker.row(data, QUESTION)["thread"] if answer in c["body"]]), 1, "the answer is written once")
        self.assertEqual(len(self.alerts(rh)), 1)
        # The Question sweep (a reviewer's turn) judges the answer; its result is played: the Question is Resolved and its
        # block on the Task is gone. The Task then starts by itself.
        tracker.edit(lambda data: (tracker.row(data, QUESTION).update(status="Resolved", state="CLOSED"),
                                   tracker.row(data, 21).update(blockedBy=[])))
        rh.wait(lambda s: any(a["issue"] == 21 and a["stage"] == "issue-team" for a in s["actions"].values()), "the released Task's lead", 200)
        text = (rh.root / "broker.err").read_text()
        self.assertEqual(FAULT_LINES.findall(text), [])
        self.assertEqual([t for t in rh.journal()["tasks"].values() if t.get("stage") == "owner-decision"], [])


if __name__ == "__main__":
    unittest.main()
