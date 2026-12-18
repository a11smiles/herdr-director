"""Files are claimed only by Tasks that edit now, a dispatch refused for files is sent by the process when they are
free, and every lead is seated through one admission in one order."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import admission, issue_team, owner_park
from kit.runtime.admission import FilesHeld, LaunchHeld
from kit.runtime.broker import CapacityFull, require_project_resources
from kit.runtime.director import occupied_issues, require_slot, seat_held, slot_queue
from kit.runtime.dispatch import Refused, new_state
from kit.runtime.scope_intake import free_slots
from test_effects import MemoryStore


def claims(root):
    """Task 1 develops a.ts; Task 2 claimed b.ts and is complete; lead L seats issue 9."""
    state = new_state("r")
    state.update(epoch=1, owner=dict(machine="host", terminal="t1"))
    grant = lambda *files: dict(policy="launch-rules", hotFiles=[], writeFiles=list(files))
    state["tasks"] = {"1": dict(stage="development", active=None, slotEpoch=1, scope_evidence="e", launchAdmission=grant("a.ts")),
                      "2": dict(stage="complete", active=None, slotEpoch=1, scope_evidence="e", launchAdmission=grant("b.ts"))}
    state["issueTeams"] = {"9": "L"}
    state["actions"]["L"] = dict(id="L", issue=9, stage="issue-team", epoch=1, status="acknowledged", terminal="t9")
    return state, dict(root=root, project={})


def channel_for(state):
    store = MemoryStore()
    store.state = state
    return SimpleNamespace(store=store, cfg=dict(machine="host", targets=dict(development=dict(role="developer"))),
                           enabled=lambda: True)


def seated(state):
    return occupied_issues(state, set())


def wanted(binding, state, issue, names):
    return admission.check_files(binding, state, issue, names)


def waiting(state):
    return slot_queue(state)


def owed(channel, state, lead):
    return issue_team.owed_step(channel, state, lead)


def admit(channel, state, issue):
    return issue_team.admit_team(channel, state, issue, 1)


def seats():
    state = new_state("r")
    state.update(epoch=1, owner=dict(machine="host", terminal="t1"))
    state["tasks"] = {str(n): dict(stage="development", active=None, slotEpoch=1, scope_evidence="e") for n in (1, 2)}
    return state


class FileClaimTests(unittest.TestCase):
    def test_a_task_that_edits_nothing_now_holds_no_file(self):
        with tempfile.TemporaryDirectory() as root:
            state, binding = claims(root)
            with self.assertRaises(FilesHeld) as held:
                wanted(binding, state, 9, ["a.ts"])
            self.assertEqual((str(held.exception), held.exception.files), ("write scope overlaps task #1", ["a.ts"]))
            self.assertIsInstance(held.exception, LaunchHeld)
            # complete, parked or held for its owner, and waiting for a slot: each releases
            self.assertEqual(wanted(binding, state, 9, ["b.ts"]), (["b.ts"], []))
            for change in (dict(stage="owner-decision"), dict(stage="qa", slotWait=5), dict(stage="done")):
                state["tasks"]["1"].update(stage="development", slotWait=None)
                state["tasks"]["1"].update(change)
                self.assertEqual(wanted(binding, state, 9, ["a.ts"]), (["a.ts"], []))
            # a Task under review still holds: its correction edits the same files
            state["tasks"]["1"].update(stage="qa", slotWait=None)
            with self.assertRaises(FilesHeld):
                wanted(binding, state, 9, ["a.ts"])

    def test_a_released_claim_is_taken_again_only_when_nobody_took_the_files(self):
        with tempfile.TemporaryDirectory() as root:
            state, _ = claims(root)
            state["tasks"]["2"]["stage"] = "development"
            require_project_resources(state, 2, "development", None, None)
            # while Task 2 was complete a repair of issue 9 took b.ts
            state["actions"]["r"] = dict(id="r", issue=9, stage="development", epoch=1, status="acknowledged", repairPr=4,
                                         repairFiles=["b.ts"])
            with self.assertRaises(FilesHeld) as held:
                require_project_resources(state, 2, "development", None, None)
            self.assertIn("overlaps repair for task #9", str(held.exception))
            state["actions"]["r"]["status"] = "settled"
            state["tasks"]["3"] = dict(stage="development", launchAdmission=dict(writeFiles=["b.ts"], hotFiles=[]))
            with self.assertRaises(FilesHeld):
                admission.claim_conflict(state, 2)
            state["tasks"]["3"]["stage"] = "complete"
            admission.claim_conflict(state, 2)
            # review stages are not development: nothing is claimed for them
            state["tasks"]["3"]["stage"] = "development"
            require_project_resources(state, 2, "qa", None, None)

    def test_files_go_to_the_dispatch_that_waited_longest(self):
        with tempfile.TemporaryDirectory() as root:
            state, binding = claims(root)
            state["issueTeams"]["8"] = "M"
            state["actions"]["M"] = dict(id="M", issue=8, stage="issue-team", epoch=1, status="acknowledged")
            state["fileWaits"] = {"9": dict(lead="L", role="developer", files=["a.ts", "c.ts"], since=10),
                                  "8": dict(lead="M", role="developer", files=["c.ts"], since=20)}
            self.assertEqual([issue for issue, _ in admission.file_waits(state)], [9, 8])
            # c.ts is free, and issue 8 and a new Task still wait behind issue 9, which asked first
            for issue in (8, 30):
                with self.assertRaises(FilesHeld) as held:
                    wanted(binding, state, issue, ["c.ts"])
                self.assertIn("is next for task #9, which has waited for it longer", str(held.exception))
            self.assertEqual(admission.waiting_ahead(state, 9, ["c.ts"]), None)
            self.assertEqual(wanted(binding, state, 30, ["d.ts"]), (["d.ts"], []))
            # a wait whose lead is gone holds nobody
            state["actions"]["L"]["status"] = "settled"
            self.assertEqual(wanted(binding, state, 8, ["c.ts"]), (["c.ts"], []))

    def test_a_dispatch_refused_for_files_is_queued_once_and_sent_by_the_process_when_they_are_free(self):
        with tempfile.TemporaryDirectory() as root:
            state, _ = claims(root)
            channel = channel_for(state)
            lead = state["actions"]["L"]
            area = Path(root) / "area"
            (area / "outbox").mkdir(parents=True)
            (area / "grant/team-replies").mkdir(parents=True)
            (area / "outbox/request").write_text(json.dumps(dict(nonce="n1", operation="dispatch-role", issue=9, role="developer")))
            held = FilesHeld("write scope overlaps task #1", ["a.ts"])
            said = []
            with patch.object(issue_team, "member_request", side_effect=held), \
                    patch("kit.runtime.director_channel.request_at", lambda path: json.loads(path.read_text())), \
                    patch("builtins.print", lambda *words, **_: said.append(" ".join(map(str, words)))):
                issue_team.service_request(channel, area, state, lead)
                reply = json.loads((area / "grant/team-replies/n1").read_text())
                self.assertEqual((reply["accepted"], reply["stop"]["next"]), (False, "await-project-admission"))
                self.assertIn("the process sends it by itself", reply["stop"]["reason"])
                wait = channel.store.state["fileWaits"]["9"]
                self.assertEqual((wait["lead"], wait["role"], wait["files"]), ("L", "developer", ["a.ts"]))
                # the lead is not asked again, and a second refusal keeps the place and says nothing more
                self.assertIsNone(owed(channel, channel.store.state, lead))
                self.assertFalse(issue_team.send_waiting_dispatch(channel, area, channel.store.state, lead))
                self.assertEqual((channel.store.state["fileWaits"]["9"]["since"], len(said)), (wait["since"], 1))
                self.assertIn("Dispatch for #9 (developer) waits for files: write scope overlaps task #1", said[0])
            sent = []
            def member(channel_, area_, state_, lead_, packet):
                sent.append((packet["operation"], packet["role"], packet["issue"]))
                return dict(id="d" * 64, status="reserved")
            with patch.object(issue_team, "member_request", member), \
                    patch("builtins.print", lambda *words, **_: said.append(" ".join(map(str, words)))):
                self.assertTrue(issue_team.send_waiting_dispatch(channel, area, channel.store.state, lead))
                self.assertFalse(issue_team.send_waiting_dispatch(channel, area, channel.store.state, lead))
            self.assertEqual((sent, "fileWaits" in channel.store.state), ([("dispatch-role", "developer", 9)], False))
            self.assertIn("sent by the process once its files were free", said[-1])

    def test_a_refusal_from_before_the_queue_is_adopted_once_and_a_changed_step_ends_the_wait(self):
        with tempfile.TemporaryDirectory() as root:
            state, _ = claims(root)
            channel = channel_for(state)
            lead = state["actions"]["L"]
            area = Path(root) / "area"
            (area / "grant/team-replies").mkdir(parents=True)
            (area / "grant/team-replies/old").write_text(json.dumps(dict(nonce="old", accepted=False,
                                                                         stop=dict(reason="write scope overlaps task #2"))))
            with patch("builtins.print", lambda *_, **__: None):
                self.assertTrue(issue_team.adopt_refused_wait(channel, area, channel.store.state, lead, clock=lambda: 50))
                self.assertEqual(channel.store.state["fileWaits"]["9"], dict(since=50, lead="L", role="developer", files=[],
                                                                           reason="write scope overlaps task #2"))
                with patch.object(issue_team, "member_request", side_effect=Refused("the step moved on")):
                    self.assertFalse(issue_team.send_waiting_dispatch(channel, area, channel.store.state, lead))
                self.assertNotIn("fileWaits", channel.store.state)
                # the same old reply queues nothing a second time; any other refusal never does
                self.assertFalse(issue_team.adopt_refused_wait(channel, area, channel.store.state, lead))
                (area / "file-wait-adopted").unlink()
                (area / "grant/team-replies/old").write_text(json.dumps(dict(accepted=False, stop=dict(reason="stage is closed"))))
                self.assertFalse(issue_team.adopt_refused_wait(channel, area, channel.store.state, lead))


class SeatOrderTests(unittest.TestCase):
    def test_an_owner_resumed_existing_pr_waits_for_a_slot_and_goes_before_the_other_released_tasks(self):
        state = seats()
        state["tasks"]["7"] = dict(stage="qa", active=None, slotEpoch=1, scope_evidence="e", slotWait=5)
        entry = dict(next="resume-existing-pr", pr=40, head="h" * 40, ownerDecision=dict(pr=40, head="h" * 40, stage="qa", reason="x"))
        state["migrationInventory"] = {"13": entry}
        state["actions"]["old"] = dict(id="old", issue=13, stage="qa", epoch=1, status="settled", disposition="approved", existingPr=40)
        details = dict(action=owner_park.ALERT + "40/" + "h" * 40, options=[owner_park.RESUME, "keep-parked"])
        with patch.object(owner_park, "stale", lambda *_: False):
            owner_park.apply(state, dict(issue=13), details, owner_park.RESUME)
        self.assertEqual(("ownerDecision" in entry, entry["slotResumed"], bool(entry["slotWait"])), (False, True, True))
        # its earlier work is no seat, and it queues ahead of the Task released before it
        self.assertEqual((seated(state), waiting(state), seat_held(state, 13)), ({1, 2}, [13, 7], False))
        take = lambda issue, cap=3: require_slot(state, seated(state), cap, issue)
        take(13)
        for issue in (7, 99):
            with self.assertRaises(CapacityFull):
                take(issue)
        # a Task a held Task waits on comes before it
        state["tasks"]["6"] = dict(stage="owner-decision", active=None, slotEpoch=1, scope_evidence="e",
                                   ownerDecision=dict(waitsOnTasks=[60], ask=False))
        take(60)
        with self.assertRaises(CapacityFull) as waits:
            take(13)
        self.assertIn("after Task #60, which Task #6 waits on", str(waits.exception))
        # a selection that names no Task yet still runs: it is what seats the blocker and the resumed PR
        take(None)
        take(13, cap=4)

    def test_a_lead_for_an_issue_that_only_did_earlier_work_is_admitted_like_a_new_team(self):
        state = seats()
        state["tasks"]["6"] = dict(stage="owner-decision", active=None, slotEpoch=1, scope_evidence="e",
                                   ownerDecision=dict(waitsOnTasks=[60], ask=False))
        state["migrationInventory"] = {"13": dict(next="resume-existing-pr", pr=40, head="h" * 40)}
        state["actions"]["old"] = dict(id="old", issue=13, stage="qa", epoch=1, status="settled", disposition="approved", existingPr=40)
        # the settled review of this epoch still counts the PR as under way, which once let its lead past the cap rules
        self.assertEqual((seated(state), seat_held(state, 13), seat_held(state, 1)), ({1, 2, 13}, False, True))
        channel = SimpleNamespace(enabled=lambda: True, cfg=dict(machine="host"), broker=SimpleNamespace(capacity=lambda: (3, set())))
        with self.assertRaises(CapacityFull) as kept:
            admit(channel, state, 13)
        self.assertIn("kept for Task #60, which Task #6 waits on", str(kept.exception))
        # a running worker of its own is a seat: its lead is replaced without a free slot
        state["actions"]["w"] = dict(id="w", issue=13, stage="development", epoch=1, status="acknowledged", terminal="t3")
        self.assertTrue(seat_held(state, 13))
        admit(channel, state, 13)
        self.assertEqual(state["actions"][state["issueTeams"]["13"]]["status"], "reserved")

    def test_new_tasks_are_counted_after_the_kept_slot_and_the_waiting_tasks(self):
        state = seats()
        cap = lambda: (4, set())
        self.assertEqual((free_slots(state, cap), free_slots(state, cap, 30)), (2, 2))
        state["tasks"]["7"] = dict(stage="qa", active=None, slotEpoch=1, scope_evidence="e", slotWait=5)
        self.assertEqual(free_slots(state, cap, 30), 1)
        state["tasks"]["6"] = dict(stage="owner-decision", active=None, slotEpoch=1, scope_evidence="e",
                                   ownerDecision=dict(waitsOnTasks=[60], ask=False))
        with self.assertRaises(CapacityFull):
            free_slots(state, cap, 30)
        self.assertEqual(free_slots(state, cap, 60), 1)
        with self.assertRaises(CapacityFull):
            free_slots(state, lambda: (2, set()))


if __name__ == "__main__":
    unittest.main()
