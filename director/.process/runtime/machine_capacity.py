"""Serialize launch reservations across project journals sharing a machine."""
import fcntl
from contextlib import contextmanager,nullcontext
import json
import os
from pathlib import Path
import tempfile

from .dispatch import Refused
from .broker import CapacityFull
from .director import BESIDE_TEAMS,occupied_issues,teamed_issues
from .journal import Conflict


def reservations(state, machine):
    if not state:
        return {}
    slots = {}
    for attempts in ("onboardingReviewAttempts","taskPRReviewAttempts"):
        for key, review in state.get(attempts,{}).items():
            if review.get("machine")==machine and review.get("running"):
                slot = state["project"] + "/" + key if attempts == "onboardingReviewAttempts" and key.startswith("onboarding/") else key
                slots[slot]=None
    if (state.get("owner") or {}).get("machine") == machine:
        for action in state["actions"].values():
            if action["status"] != "settled" and action["epoch"] == state["epoch"]:
                slots[action["id"]] = action.get("terminal")
    return slots


class MachineJournal:
    """A machine-local booking precedes the signed project CAS. An uncertain write keeps its slot."""

    def __init__(self, store, directory, project, machine, observe):
        self.store = store
        self.directory = Path(directory)
        self.project = project
        self.machine = machine
        self.observe = observe

    def read(self):
        return self.store.read()

    def read_fresh(self):
        """The signed journal observed now, for a reader its shared read may not serve."""
        return getattr(self.store, "read_fresh", self.store.read)()

    def hold(self, limit=None):
        """The signed journal's writer hold, for a caller that measures and then appends through this booking."""
        hold = getattr(self.store, "hold", None)
        return (hold(limit=limit) if limit else hold()) if hold else nullcontext()

    def _save(self, rows):
        with tempfile.NamedTemporaryFile(mode="w", dir=self.directory, delete=False) as output:
            try:
                json.dump(rows, output)
                output.flush()
                os.fsync(output.fileno())
                os.replace(output.name, self.directory / "reservations.json")
                directory_fd = os.open(self.directory, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            finally:
                Path(output.name).unlink(missing_ok=True)

    @contextmanager
    def _lock(self):
        self.directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        if self.directory.is_symlink() or self.directory.stat().st_mode & 0o077 or self.directory.stat().st_uid != os.getuid():
            raise Refused("machine reservation directory must be owner-private")
        with (self.directory / "admission.lock").open("a+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def _synchronize(self, current):
        path = self.directory / "reservations.json"
        rows = json.loads(path.read_text()) if path.exists() else {}
        prior = reservations(current, self.machine)
        if rows.get(self.project, {}) != prior:
            rows[self.project] = prior
            self._save(rows)
        return rows, prior

    def recover(self):
        with self._lock():
            _, current = self.store.read()
            self._synchronize(current)

    def append(self, parent, proposed):
        # The writer hold is always taken before the machine lock, so a caller that already holds the journal
        # and a writer that waits for it never wait on each other.
        with self.hold(), self._lock():
            revision, current = self.store.read()
            if parent != revision:
                raise Conflict("project changed during machine admission")
            rows, prior = self._synchronize(current)
            next_slots = reservations(proposed, self.machine)
            claimed = [row for key,row in proposed.get("actions",{}).items() if row.get("transport")=="send-claimed" and
                       (current or {}).get("actions",{}).get(key,{}).get("transport")=="not-sent"]
            claiming = bool(claimed)
            # A train review names no issue, and an hourly review or backlog filing holds no team slot.
            # Nor does a worker for an issue whose team is already seated: a project that went over its cap, as when
            # a parked Task resumes, still finishes the teams it has. Only a new team waits for a free slot.
            teamed = teamed_issues(current)
            # A lead seats a new team, unless its registered Task already holds the slot: a Task whose lead was
            # interrupted keeps its slot, and its replacement lead is what lets it finish and free that slot.
            held = occupied_issues(dict(current or {},actions={}),())
            seating = any(type(row.get("issue")) is int and row.get("stage") not in BESIDE_TEAMS
                          and row["issue"] not in (held if row.get("stage")=="issue-team" else teamed) for row in claimed)
            if next_slots.keys() - prior.keys() or claiming:
                cap, live = self.observe()
                if type(cap) is not int or cap < 1:
                    raise Refused("invalid project issue cap")
                rows[self.project] = next_slots
                booked=occupied_issues(proposed,live)
                # A send for work that adds no issue-team occupant proceeds even when the project is over its cap.
                if len(booked)>cap and (seating or booked-occupied_issues(current or {},live)):
                    raise CapacityFull("project issue cap reached")
                self._save(rows)
            result = self.store.append(parent, proposed)
            if rows.get(self.project, {}) != next_slots:
                rows[self.project] = next_slots
                self._save(rows)
            return result
