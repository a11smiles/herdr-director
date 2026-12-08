import concurrent.futures
from pathlib import Path
import os
import shutil
import subprocess
import sys
from threading import Barrier
import tempfile
import unittest

from kit.runtime.dispatch import Refused, reserve
from kit.runtime.machine_capacity import MachineJournal
from test_effects import MemoryStore


class MachineCapacityTests(unittest.TestCase):
    def test_two_project_prs_with_the_same_number_take_distinct_onboarding_slots(self):
        from kit.runtime.machine_capacity import reservations
        def reservation(project):
            state = {"project":project, "onboardingReviewAttempts":{"onboarding/7":{"machine":"host","running":True,"turns":4}}}
            return reservations(state,"host")
        self.assertEqual(len({**reservation("org/a"), **reservation("org/b")}),2)

    def test_historical_reservation_expires_when_the_status_file_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            legacy=root/"reserve.py"
            shutil.copyfile(Path(__file__).resolve().parents[1]/"fixtures/admission/reserve.py.txt",legacy)
            command=[sys.executable,"-IB",legacy]
            subprocess.run([*command,"add","12",root],check=True)
            self.assertEqual(subprocess.check_output([*command,"count"]).strip(),b"1")
            status=root/".plans/director/status.md"
            status.parent.mkdir(parents=True)
            status.write_text("fixture")
            later=status.stat().st_mtime+5
            os.utime(status,(later,later))
            self.assertEqual(subprocess.check_output([*command,"count"]).strip(),b"0")

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.directory = Path(scratch.name) / "admission"
        self.live = set()

    def project(self, slug):
        backing = MemoryStore()
        backing.state.update(project=slug, owner={"machine": "mac", "terminal": "t1"})
        return MachineJournal(backing, self.directory, slug, "mac", lambda: (2, self.live))

    def reserve(self, store):
        revision, state = store.read()
        item = reserve(state, 1, "plan", "start", 1)
        store.append(revision, state)
        return item["id"]

    def test_two_projects_racing_for_last_slot_admit_only_one(self):
        self.live.add("t1")
        start = Barrier(2)
        def compete(slug):
            store = self.project(slug)
            start.wait(timeout=5)
            try:
                self.reserve(store)
                return "reserved"
            except Refused:
                self.assertFalse(store.read()[1]["actions"])
                return "refused"
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(compete, ["a", "b"]), ["reserved", "refused"])

    def test_confirmed_stopped_foreign_director_frees_only_its_own_slot(self):
        first, second = self.project("first"), self.project("second")
        revision,state = first.read()
        state["directorLaunch"] = dict(machine="mac",id="director",terminal="t3")
        first.append(revision,state)
        self.live.add("t1")
        with self.assertRaises(Refused):
            self.reserve(second)
        second.stopped_director = lambda project,slots: "director" if project=="first" else None
        self.reserve(second)
        with self.assertRaises(Refused):
            revision,state = second.read()
            reserve(state, 2, "plan", "start", 1)
            second.append(revision,state)

    def test_ambiguous_write_survives_restart_until_signed_project_is_reconciled(self):
        self.live.add("t1")
        first, second = self.project("first"), self.project("second")
        append = first.store.append
        def interrupt(*args):
            raise TimeoutError()
        first.store.append = interrupt
        with self.assertRaises(TimeoutError):
            self.reserve(first)
        with self.assertRaises(Refused):
            self.reserve(second)
        first.store.append = append
        first.recover()
        self.reserve(second)

    def test_existing_reservation_cannot_send_into_a_newly_occupied_machine_slot(self):
        from kit.runtime.effects import send_reserved
        first=self.project("first")
        revision,state=first.read()
        action=reserve(state,1,"plan","start",1)
        action["transport"]="not-sent"
        first.append(revision,state)
        self.live.update(["t1","t2"])
        sent=[]
        def send(row):
            sent.append(row["id"])
            return "t3"
        with self.assertRaisesRegex(Refused,"machine session cap"):
            send_reserved(first,action["id"],1,send)
        self.assertEqual((sent,first.read()[1]["actions"][action["id"]]["transport"]),([],"not-sent"))
        self.live.remove("t2")
        for _ in range(2):
            self.assertEqual(send_reserved(first,action["id"],1,send)["terminal"],"t3")
        self.assertEqual(sent,[action["id"]])

    def test_terminal_receipt_counts_once_and_settled_live_terminal_still_counts(self):
        self.live.add("t1")
        first, second = self.project("first"), self.project("second")
        key = self.reserve(first)
        revision, state = first.read()
        state["actions"][key].update(status="launched", terminal="t2")
        self.live.add("t2")
        first.append(revision, state)
        self.live.remove("t1")
        self.reserve(second)
        revision, state = first.read()
        state["actions"][key].update(status="settled")
        first.append(revision, state)
        third = self.project("third")
        with self.assertRaises(Refused):
            self.reserve(third)
        self.live.remove("t2")
        self.reserve(third)
