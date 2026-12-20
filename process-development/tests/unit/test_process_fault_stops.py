"""A stop the process classes as its own defect never asks the owner and spends no Governor turn."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import description_rewrite, host_refusal, owner_park, owner_stop, question_duplicates, stop_kinds, stop_rulings
from kit.runtime.plans import save_bytes
from kit.runtime.stop_kinds import KINDS, asks_owner_of, kind, process_fault
from kit.runtime.workflow import closed_development
from test_effects import MemoryStore
from test_held_receipt_route import HEAD, routed_status, synthetic
from test_spent_stage import spent


def parked(words, **more):
    """Task #123's stop on `words` after the Governor's own turns were spent: what it becomes."""
    state = spent()
    task = state["tasks"]["7"]
    task["governorRulings"] = [dict(stage="stop", case="stop/task/c1/0", at=20, reason=stop_rulings.NO_TURNS)]
    own = dict(stage="conformance", resume="conformance", receipt="r" * 64, asked="c1", reason=words, **more)
    return state, task, stop_rulings.task_stop(state, 7, task, own, 30)


class RegistryTests(unittest.TestCase):
    def test_every_registered_stop_kind_asks_the_owner_only_when_it_is_no_fault_of_the_process(self):
        seen = set()
        for name, pattern, fault, sample in KINDS:
            with self.subTest(name):
                self.assertEqual(kind(sample), name)
                seen.add(name)
                _, _, own = parked(sample)
                self.assertEqual(process_fault(stopped=sample), fault)
                self.assertEqual(asks_owner_of(own), not fault)
                self.assertEqual((own.get("ask"), bool(own.get("defect")), own.get("governor")),
                                 (False, True, "stop") if fault else (True, False, None))
                self.assertEqual(bool(own.get("governorSpent")), not fault)
        self.assertEqual(len(seen), len(KINDS))
        self.assertTrue(any(fault for _, _, fault, _ in KINDS) and any(not fault for _, _, fault, _ in KINDS))

    def test_a_stop_the_process_wrote_with_its_own_defect_in_its_words_is_registered_as_one(self):
        for sample in (words for _, _, fault, words in KINDS if fault):
            self.assertTrue(process_fault(stopped=sample))
        self.assertTrue(process_fault(dict(defect=True, reason="anything")))
        self.assertTrue(process_fault(dict(reason="anything", refused="start")))
        self.assertFalse(process_fault(dict(reason="the development turn budget is used up")))

    def test_a_park_an_earlier_release_asked_the_owner_about_is_held_and_its_alert_is_withdrawn(self):
        sample = KINDS[0][3]
        state = spent()
        task = state["tasks"]["7"]
        task.update(stage="owner-decision")
        task["ownerDecision"] = dict(stage="qa", resume="qa", receipt="r" * 64, asked="c1", reason=sample + ", and "
                                     + stop_rulings.NO_TURNS, stopped=sample, ask=True, governorSpent=True, noticed=True,
                                     question="q" * 64, at=1)
        details = dict(action="owner-stop/" + "r" * 64)
        rec = dict(issue=7)
        self.assertTrue(stop_rulings.fault_asked(task["ownerDecision"]))
        self.assertFalse(owner_stop.stale(state, rec, details))
        owner_stop.restore_fault_hold(state, 7, task, 50)
        own = task["ownerDecision"]
        self.assertEqual((own["ask"], own["defect"], own["governor"], "question" in own), (False, True, "stop", False))
        self.assertTrue(owner_stop.stale(state, rec, details))
        self.assertFalse(stop_rulings.fault_asked(own))
        self.assertEqual(task["stage"], "owner-decision")

    def test_an_existing_pull_request_stop_on_a_fault_of_the_process_is_held_without_a_governor_case(self):
        state = spent()
        entry = dict(pr=81, head="h" * 40)
        own = stop_rulings.entry_stop(state, 7, entry, dict(pr=81, head="h" * 40, stage="qa", reason=KINDS[0][3]), 30)
        self.assertEqual((own["governor"], own["defect"], "ask" in own, "governorSpent" in own), ("stop", True, False, False))


class AlertInvariantTests(unittest.TestCase):
    def test_a_task_that_waits_on_its_owner_without_a_live_alert_gets_a_new_one_after_two_minutes(self):
        state = spent()
        task = state["tasks"]["7"]
        task.update(stage="owner-decision", active=None)
        task["ownerDecision"] = dict(stage="conformance", resume="conformance", receipt="r" * 64, asked="c1",
                                     reason="the conformance turn budget is used up", ask=True, at=1, noticed=True)
        state["questions"] = {"k1": dict(issue=7, action="owner-stop/" + "r" * 64, state="answered", details="d")}
        store = MemoryStore()
        store.state = state
        clock = [100]
        sweep = lambda: owner_stop.check_alerts(store, store.read()[1], lambda: True, lambda: clock[0])
        own = lambda: store.state["tasks"]["7"]["ownerDecision"]
        with patch("builtins.print") as said:
            self.assertTrue(sweep())
            self.assertEqual(own()["alertGap"], 100)
            clock[0] = 219
            self.assertFalse(sweep())
            clock[0] = 220
            self.assertTrue(sweep())
        self.assertNotEqual(own()["receipt"], "r" * 64)
        self.assertEqual((own()["alertFaults"], "alertGap" in own(), "question" in own()), (1, False, False))
        self.assertIn("Alert fault:", said.call_args.args[0])
        store.state["questions"]["k2"] = dict(issue=7, action="owner-stop/" + own()["receipt"], state="pending", details="d")
        own()["alertGap"] = 5
        self.assertTrue(sweep())
        self.assertNotIn("alertGap", own())
        held = stop_rulings.fault_hold(state, 7, {}, "q" * 64, "c1", KINDS[0][3], 9)
        self.assertEqual(owner_stop.alert_owed(dict(stage="owner-decision", ownerDecision=held)), False)


class WhoWaitsTests(unittest.TestCase):
    def test_a_task_is_reported_as_waiting_on_its_owner_only_when_its_alert_exists_or_is_queued(self):
        state = spent()
        task = state["tasks"]["7"]
        task.update(stage="owner-decision", active=None)
        seen = {}
        for label, own in (("no decision yet", None),
                           ("a decision with no question", dict(stage="qa", resume="qa", receipt="r" * 64, ask=True, reason="x")),
                           ("a question queued", dict(stage="qa", resume="qa", receipt="r" * 64, ask=True, reason="x", question="q" * 64)),
                           ("a defect hold", stop_rulings.fault_hold(state, 7, {}, "r" * 64, "c1", KINDS[0][3], 9))):
            task.pop("ownerDecision", None)
            if own:
                task["ownerDecision"] = own
            seen[label] = placed(state)[1].startswith("waits for the owner")
        self.assertEqual(seen, {"no decision yet": False, "a decision with no question": False, "a question queued": True,
                                "a defect hold": False})
        task["ownerDecision"] = dict(stage="qa", resume="qa", receipt="s" * 64, ask=True, reason="x")
        state["questions"] = {"k": dict(issue=7, action="owner-stop/" + "s" * 64, state="open", details="d")}
        self.assertTrue(placed(state)[1].startswith("waits for the owner"))
        task["ownerDecision"]["alertGap"] = 3
        self.assertTrue(placed(state)[1].startswith("waits for the process"))


class RouterTests(unittest.TestCase):
    def test_a_named_dispatch_the_admission_refuses_becomes_the_named_wait(self):
        channel, state = synthetic("development", dict(conformance="none", qa="none", completion="none"), False, False)
        named = dict(next="dispatch-role", issue=123, role="development", reason="the gates failed")
        for refused, step, wait in ((None, named, None), ("stage is closed", None, "await-admission"),
                                    ("stage limit reached", None, "await-admission")):
            with patch("kit.runtime.base_merge.lead_step", return_value=named), \
                    patch("kit.runtime.director_channel.dispatch_refusal", return_value=refused):
                status = routed_status(channel, state, 123)
            self.assertEqual((status["nextAction"], (status["wait"] or {}).get("next")), (step, wait), refused)

    def test_a_task_at_a_closed_development_stage_with_its_head_published_goes_to_its_completion_check(self):
        channel, state = synthetic("development", dict(conformance="approved", qa="approved", completion="approved"), False, False)
        task = state["tasks"]["123"]
        task["publication"] = dict(pr=9, head=HEAD, merged=False)
        task["rechecks"] = {}
        self.assertEqual(stop_rulings_refusal(state), "stage is closed")
        self.assertTrue(closed_development(state, 123, task))
        for label, change in (("a correction is bound", lambda t: t.update(correction="c")), ("a worker is out", lambda t: t.update(active="x")),
                              ("another head is published", lambda t: t["publication"].update(head="b" * 40))):
            other = copy.deepcopy(task)
            change(other)
            self.assertFalse(closed_development(state, 123, other), label)


def placed(state):
    from kit.runtime.places import task_place
    return task_place(state, 7)


def credited(state, stage):
    from kit.runtime.dispatch import process_fault_turns
    return process_fault_turns(state, 7, stage)


def stop_rulings_refusal(state):
    from kit.runtime.workflow import stage_refusal
    return stage_refusal(state, 123, "development")


class CreditTests(unittest.TestCase):
    def test_every_round_a_host_refused_gate_finding_opened_is_credited_with_its_governor_rulings(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        storage = Path(folder.name) / "evidence"
        packet = dict(gate="checks", checks=[dict(url="https://github.com/o/r/actions/runs/1/job/77")], threads=[])
        digest = save_bytes(storage, json.dumps(packet).encode())
        state = spent()
        task = state["tasks"]["7"]
        state["actions"]["d6"] = dict(id="d6", issue=7, stage="development", ordinal=6, status="settled", epoch=1,
                                      disposition="approved", head="k" * 40, inputHead=HEAD, cause="correction/" + digest)
        state["stages"]["7/development"].append("d6")
        state["actions"]["c2"] = dict(id="c2", issue=7, stage="conformance", ordinal=2, status="settled", epoch=1,
                                      disposition="revision-required", inputHead="k" * 40)
        state["stages"]["7/conformance"].append("c2")
        read = Mock(side_effect=lambda args: dict(conclusion="failure", steps=[]) if "jobs/77" in args[1]
                    else [dict(annotation_level="failure", message="payments have failed")])
        found = host_refusal.refused_rounds(state, "7", task, storage, "o/r", read=read)
        self.assertEqual(found, ["d6", "c2"])
        task["processFaultTurns"] = list(found)
        self.assertEqual(host_refusal.refused_rounds(state, "7", task, storage, "o/r", read=read), [])
        self.assertEqual((credited(state, "development"), credited(state, "conformance")), (1, 1))
        task["governorRulings"] = [dict(stage="stop", choice="resume-with-turns", case="stop/task/c2/1", at=5)]
        self.assertEqual(credited(state, "governor"), 1)
        elsewhere = dict(gate="checks", checks=[dict(url="https://github.com/o/r/actions/runs/1/job/78", excerpt="FAIL x")], threads=[])
        self.assertFalse(host_refusal.refused_packet(storage, "o/r", save_bytes(storage, json.dumps(elsewhere).encode()), read=read))


class QuestionTests(unittest.TestCase):
    def test_a_conflict_worded_again_or_citing_an_open_question_is_that_question_and_a_duplicate_is_never_asked(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        cfg = dict(witness=str(Path(folder.name) / "head"))
        first = dict(parent=456, title="Requirement #456: criterion 2 requires timed sets", body="### Options\nA. Criterion 6 of #456 stands.")
        digest = save_bytes(Path(cfg["witness"]).with_suffix(".incidental-evidence"), json.dumps(first).encode())
        state = dict(productQuestions={"one": dict(issue=789, status="filed", digest=digest, number=813)})
        again = dict(title="Requirement #456: The page cannot both include timed sets (open Question #813).", body="x")
        self.assertEqual(question_duplicates.matching(cfg, state, 456, again["title"], again["body"]), "one")
        other = dict(title="Requirement #456: reworded", body="### Options\nA. Criterion 6 of #456 stands as written.")
        self.assertEqual(question_duplicates.matching(cfg, state, 456, other["title"], other["body"]), "one")
        self.assertIsNone(question_duplicates.matching(cfg, state, 457, other["title"], other["body"]))
        self.assertIsNone(question_duplicates.matching(cfg, state, 456, "Requirement #456: another", "### Options\nA. Criterion 7 of #456."))
        store = MemoryStore()
        store.state = dict(state, project="o/r", epoch=1, owner=dict(machine="m"))
        with patch("kit.runtime.description_rewrite.owned_state", side_effect=lambda *args: (None, store.state)):
            got = description_rewrite.raise_question(cfg, store, {}, lambda: True, 789, "rcpt", dict(requirement=dict(number=456)), again,
                                                     conflict="new-key")
        self.assertEqual((got, len(store.state["productQuestions"])), ("one", 1))
        twin = dict(title="Requirement #456: The page cannot both include timed sets (open Question #813).", body="y")
        self.assertEqual(question_duplicates.duplicate_of(cfg, state, 819, twin, {813, 819}), 813)
        self.assertIsNone(question_duplicates.duplicate_of(cfg, state, 813, first, {813, 819}))
        self.assertIsNone(question_duplicates.duplicate_of(cfg, state, 819, twin, {819}))


if __name__ == "__main__":
    unittest.main()
