"""Serialize launch reservations across project journals sharing a machine."""
import fcntl
from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile

from .dispatch import Refused
from .broker import CapacityFull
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
    director = state.get("directorLaunch")
    if director and director["machine"] == machine:
        slots[director["id"]] = director.get("terminal")
    if (state.get("owner") or {}).get("machine") == machine:
        for action in state["actions"].values():
            if action["status"] != "settled" and action["epoch"] == state["epoch"]:
                slots[action["id"]] = action.get("terminal")
    for key, question in state.get("questions",{}).items():
        if question.get("machine") == machine and question["state"] in {"reserved","open"}:
            slots[key] = question.get("terminal")
    return slots


class MachineJournal:
    """A machine-local booking precedes the signed project CAS. An uncertain write keeps its slot."""

    def __init__(self, store, directory, project, machine, observe, *, stopped_director=None):
        self.store = store
        self.directory = Path(directory)
        self.project = project
        self.machine = machine
        self.observe = observe
        self.stopped_director = stopped_director

    def read(self):
        return self.store.read()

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
        with self._lock():
            revision, current = self.store.read()
            if parent != revision:
                raise Conflict("project changed during machine admission")
            rows, prior = self._synchronize(current)
            next_slots = reservations(proposed, self.machine)
            claiming = any(row.get("transport")=="send-claimed" and
                           (current or {}).get("actions",{}).get(key,{}).get("transport")=="not-sent"
                           for key,row in proposed.get("actions",{}).items())
            if next_slots.keys() - prior.keys() or claiming:
                cap, live = self.observe()
                if type(cap) is not int or cap < 1:
                    raise Refused("invalid machine session cap")
                rows[self.project] = next_slots
                booked = {terminal or action for slots in rows.values() for action, terminal in slots.items()}
                if len(booked.union(live)) > cap and self.stopped_director:
                    booked = set()
                    for project, slots in rows.items():
                        stale = None
                        if project != self.project and any(t and t not in live for t in slots.values()):
                            stale = self.stopped_director(project, slots)
                        booked.update(t or key for key,t in slots.items() if key != stale)
                if len(booked.union(live)) > cap:
                    raise CapacityFull("machine session cap reached")
                self._save(rows)
            result = self.store.append(parent, proposed)
            if rows.get(self.project, {}) != next_slots:
                rows[self.project] = next_slots
                self._save(rows)
            return result
