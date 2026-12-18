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
    def test_finished_parent_review_leaves_third_slot_for_an_eligible_task(self):
        from kit.runtime.broker import require_capacity
        state = dict(epoch=1, actions={
            "parent":dict(stage="requirement-review",issue=634,terminal="t1",status="settled"),
            "first":dict(stage="development",issue=635,terminal="t2",status="acknowledged"),
            "second":dict(stage="refinement",issue=637,terminal="t3",status="acknowledged")})
        require_capacity(state,lambda:(3,{"t1","t2","t3"}),636)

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

    def test_two_projects_racing_for_their_own_last_slot_both_succeed(self):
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
            self.assertCountEqual(pool.map(compete, ["a", "b"]), ["reserved", "reserved"])

    def test_directors_do_not_consume_project_worker_slots(self):
        first, second = self.project("first"), self.project("second")
        revision,state = first.read()
        state["directorLaunch"] = dict(machine="mac",id="director",terminal="t3")
        first.append(revision,state)
        self.live.add("t1")
        self.reserve(first)
        self.reserve(second)
        with self.assertRaises(Refused):
            revision,state = second.read()
            reserve(state, 2, "plan", "start", 1)
            second.append(revision,state)
        # the booking passes the signed journal's writer hold through, and takes it before its own lock
        from contextlib import contextmanager
        order=[]
        @contextmanager
        def hold():
            order.append("hold")
            yield
        first.store.hold=hold
        with first.hold():
            revision,state = first.read()
            first.append(revision,state)
        self.assertEqual(order,["hold","hold"])

    def test_projects_fill_independently_to_their_configured_issue_limits(self):
        projects=[(self.project("glory"),3),(self.project("multipli"),4)]
        for store,limit in projects:
            store.observe=lambda limit=limit: (limit,set())
            revision,state=store.read()
            state["directorLaunch"]=dict(machine="mac",id="director",terminal="t1")
            store.append(revision,state)
        for store,limit in projects:
            for number in range(1,limit+2):
                tip,state=store.read()
                reserve(state,number,"plan","start",1)
                if number<=limit:
                    store.append(tip,state)
                else:
                    with self.assertRaisesRegex(Refused,"project issue cap"):
                        store.append(tip,state)
            tip,state=store.read()
            reserve(state,1,"qa","verify",1)
            store.append(tip,state)
            self.assertEqual(len(store.read()[1]["actions"]),limit+1)

    def test_a_fresh_read_observes_the_signed_journal_now_or_reads_a_journal_that_shares_nothing(self):
        store = self.project("first")
        self.assertEqual(store.read_fresh(), store.read())
        store.store.read_fresh = lambda: ("observed now", {"project": "first"})
        self.assertEqual(store.read_fresh(), ("observed now", {"project": "first"}))

    def test_ambiguous_write_survives_restart_until_signed_project_is_reconciled(self):
        self.live.add("t1")
        first, second = self.project("first"), self.project("second")
        append = first.store.append
        def interrupt(*args):
            raise TimeoutError()
        first.store.append = interrupt
        with self.assertRaises(TimeoutError):
            self.reserve(first)
        self.reserve(second)
        first.store.append = append
        first.recover()
        self.reserve(second)

    def test_a_project_over_its_cap_still_sends_work_for_a_team_it_has_seated(self):
        store=self.project("glory")
        state=store.store.state
        state["epoch"]=1
        def row(key,issue,stage,status="acknowledged",**fields):
            state["actions"][key]=dict(id=key,issue=issue,stage=stage,status=status,epoch=1,cause=key,**fields)
        # Two teams fill the cap of two, and a Task that was parked came back as a third occupant with no lead.
        row("lead1",1,"issue-team")
        row("lead2",2,"issue-team")
        row("dev3",3,"development")
        state["issueTeams"]={"1":"lead1","2":"lead2"}
        for key,issue,stage in (("qa1",1,"qa"),("lead3",3,"issue-team"),("qa3",3,"qa")):
            row(key,issue,stage,status="reserved",transport="not-sent")
        def claim(key):
            revision,live=store.read()
            live["actions"][key]["transport"]="send-claimed"
            return store.append(revision,live)
        claim("qa1")
        self.assertEqual(store.read()[1]["actions"]["qa1"]["transport"],"send-claimed")
        for key in ("lead3","qa3"):
            with self.subTest(key),self.assertRaisesRegex(Refused,"project issue cap"):
                claim(key)
        # A registered Task that kept its slot while its lead was interrupted gets its replacement lead.
        state=store.read()[1]
        state["tasks"]={"3":dict(stage="conformance",slotEpoch=1)}
        store.store.state=state
        claim("lead3")
        self.assertEqual(store.read()[1]["actions"]["lead3"]["transport"],"send-claimed")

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
        with self.assertRaisesRegex(Refused,"project issue cap"):
            send_reserved(first,action["id"],1,send)
        self.assertEqual((sent,first.read()[1]["actions"][action["id"]]["transport"]),([],"not-sent"))
        # A train review names no issue and backlog filing holds no team slot: both send over a full project.
        for extra in (dict(stage="train-review"),dict(stage="backlog-filing",issue=9),dict(stage="principal-review",issue=502),
                      dict(stage="promotion-provenance",issue=502),dict(stage="train-provenance",issue=502)):
            revision,state=first.read()
            state["actions"]["side"]=dict(extra,id="side",status="reserved",transport="not-sent",epoch=1)
            first.append(revision,state)
            revision,state=first.read()
            state["actions"]["side"]["transport"]="send-claimed"
            first.append(revision,state)
            revision,state=first.read()
            del state["actions"]["side"]
            first.append(revision,state)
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
        revision,state=second.read()
        reserve(state, 2, "plan", "start", 1)
        with self.assertRaises(Refused):
            second.append(revision,state)
        self.live.remove("t2")
        second.append(revision,state)
