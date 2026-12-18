"""A correction loop that used its turns with a review finding open is ruled by the Governor, never by the owner."""
import copy
import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import convergence, owner_stop
from kit.runtime.authority import canonical
from kit.runtime.convergence import DISMISS, GRANT_TURNS, PRODUCT, UNVERIFIABLE
from kit.runtime.dispatch import Refused
from kit.runtime.metadata_assessment import recorded
from kit.runtime.plans import read_plan, save_bytes
from test_effects import MemoryStore
from test_spent_stage import HEAD, spent

EARLIER = "a" * 40
FINDING = dict(kind="criterion-gap", criterion="AC1", expected="The phase uploads a FAT64 dSYM.",
               observed="At the head the CLI found 0 files in upload.sh for a FAT64 container.")


def gone_to_governor(state=None):
    """Issue 7 stopped for a Governor ruling: development is spent and conformance c1 still rejects the head."""
    state = state or spent()
    owner_stop.route_spent(state, 7, state["tasks"]["7"], 9)
    return state


def qa_spent(state=None):
    """Issue 7 whose QA approved EARLIER and then used its last turn rejecting HEAD."""
    state = state or spent()
    state["actions"]["c1"].update(disposition="approved")
    state["actions"]["c1"].pop("finding")
    rows = [("q1", "approved", EARLIER, 3), ("q2", "revision-required", HEAD, 4), ("q5", "exhausted", HEAD, 8)]
    for key, verdict, head, at in rows:
        state["actions"][key] = dict(id=key, issue=7, stage="qa", ordinal=int(key[1]), status="settled", epoch=1,
                                     disposition=verdict, inputHead=head, settledAt=at,
                                     **({} if verdict == "approved" else {"finding": "f" * 64}))
    state["stages"]["7/qa"] = ["q1", "q2", "q5"]
    state["tasks"]["7"].update(stage="owner-decision")
    return state


def ruled(test, state, choice, *, closure="The FAT64 dSYM is uploaded.", indeterminate=False, parent=None, now=20):
    """Run the ruling pass over `state` with a Governor that answers `choice`; returns the store and the cases seen."""
    folder = tempfile.TemporaryDirectory()
    test.addCleanup(folder.cleanup)
    root = Path(folder.name)
    cfg = dict(machine="m", project="r", witness=str(root / "head"), governorEvidence=str(root / "evidence"),
               targets=dict(convergence=dict(harness="claude", model="opus")))
    store = MemoryStore()
    store.state = state
    seen = []

    def evaluate(case):
        seen.append(json.loads(case["evidence"]))
        ruling = dict(case, actor="claude-governor", model="opus", indeterminate=indeterminate, choice=choice,
                      criterion="AC1", nextActor="developer", closure=closure)
        return dict(ruling=ruling, signature="signed")

    load = lambda action: FINDING
    packet = lambda *args: convergence.case_packet(*args, load=load, respond=lambda *a: None, repository=lambda *a: None)
    convergence.rule(cfg, store, Mock(), evaluate=evaluate, clock=lambda: now, parent=parent, packet=packet, load=load)
    return cfg, store, seen


class StopTests(unittest.TestCase):
    def test_a_spent_loop_stops_for_the_governor_and_the_owner_is_not_asked(self):
        state = gone_to_governor()
        task, lead = state["tasks"]["7"], state["actions"]["lead"]
        own = task["ownerDecision"]
        self.assertEqual((task["stage"], own["stage"], own["resume"], own["governor"], own["ask"], lead["disposition"]),
                         ("owner-decision", "development", "conformance", "c1", False, "owner-decision"))
        store, post, ask = MemoryStore(), Mock(), Mock()
        store.state = state
        self.assertFalse(owner_stop.advance({}, store, None, copy.deepcopy(state), lambda: True, post=post, ask=ask))
        self.assertEqual((post.call_count, ask.call_count), (0, 0))
        with self.subTest("a QA review that used its last turn stops the same way"):
            state = qa_spent()
            owner_stop.forward_or_park(state, 7, state["tasks"]["7"], 9)
            own = state["tasks"]["7"]["ownerDecision"]
            self.assertEqual((own["stage"], own["resume"], own["governor"], own["ask"]), ("qa", "qa", "q5", False))
        with self.subTest("a stage that ran out without a review finding is the Governor's stop case, not the owner's"):
            state = qa_spent()
            state["actions"]["q5"].pop("finding")
            owner_stop.forward_or_park(state, 7, state["tasks"]["7"], 9)
            own = state["tasks"]["7"]["ownerDecision"]
            self.assertEqual((own["stopped"], own["governor"], own["ask"]), ("the qa turn budget is used up", "stop", False))

    def test_a_finding_answered_twice_without_a_change_goes_to_the_governor_with_turns_left(self):
        def unchanged():
            state = spent(turns=3)
            for key in ("d2", "d3"):
                state["actions"][key].update(cause="correction/" + key, inputHead=HEAD)
            state["actions"]["c1"]["settledAt"] = 5
            return state
        state = unchanged()
        task = state["tasks"]["7"]
        self.assertEqual(convergence.unchanged_loop(state, 7, task)["id"], "c1")
        for label, change in (("the head changed", lambda s: s["actions"]["d3"].update(inputHead=EARLIER)),
                              ("only one answer", lambda s: s["actions"]["d2"].update(cause="initial")),
                              ("the developer disputed it", lambda s: s["tasks"]["7"].update(disputedReview=dict(stage="qa"))),
                              ("a ruling gave it turns", lambda s: s["tasks"]["7"].update(governorBinding=dict(receipt="c1"))),
                              ("the review approved", lambda s: s["actions"]["c1"].update(disposition="approved"))):
            with self.subTest(label):
                other = unchanged()
                change(other)
                self.assertIsNone(convergence.unchanged_loop(other, 7, other["tasks"]["7"]))
        store, nobody = MemoryStore(), Mock(side_effect=AssertionError("nobody is asked"))
        store.state = state
        self.assertTrue(owner_stop.advance({}, store, None, copy.deepcopy(state), lambda: True, post=nobody, ask=nobody))
        task, own = store.state["tasks"]["7"], store.state["tasks"]["7"]["ownerDecision"]
        self.assertEqual((task["stage"], own["governor"], own["resume"], own["ask"], store.state["actions"]["lead"]["disposition"]),
                         ("owner-decision", "c1", "conformance", False, "owner-decision"))
        self.assertEqual(own["reason"], "development answered the conformance finding twice without changing the head, and the "
                                        "Governor rules on it")
        with self.subTest("the turn that returns the same head a second time registers no review again"):
            from kit.runtime import workflow
            state = unchanged()
            task = state["tasks"]["7"]
            state["actions"]["d3"].update(status="acknowledged", disposition=None)
            task.update(stage="development", active="d3", correction="x" * 64, resolved=[], rechecks={})
            with patch.object(workflow, "settle", side_effect=lambda s, key, epoch, outcome: s["actions"][key].update(
                    status="settled", disposition="approved")):
                workflow.finish_stage(state, 7, "d3", 1, {})
            self.assertEqual((task["stage"], task["spentStage"]["receipt"], task["spentStage"]["unchanged"]), ("owner-decision", "c1", True))

    def test_a_park_that_asked_the_owner_about_turns_is_withdrawn_for_a_ruling(self):
        state = spent()
        task = state["tasks"]["7"]
        task.update(stage="owner-decision", spentStage=dict(stage="development", back="conformance", receipt="c1"),
                    ownerDecision=dict(stage="development", resume="conformance", receipt="c1", ask=True, noticed=True,
                                       question="q" * 64, reason="the development turn budget is used up", at=5))
        state["actions"]["lead"].update(status="settled", disposition="owner-decision")
        asked = dict(action="owner-stop/c1", options=[owner_stop.RESUME, owner_stop.HOLD])
        self.assertFalse(owner_stop.stale(state, dict(issue=7), asked))
        store, post, ask = MemoryStore(), Mock(), Mock()
        store.state = state
        self.assertTrue(owner_stop.advance({}, store, None, copy.deepcopy(state), lambda: True, post=post, ask=ask))
        own = store.state["tasks"]["7"]["ownerDecision"]
        self.assertEqual((own["governor"], own["ask"], "question" in own), ("c1", False, False))
        self.assertTrue(owner_stop.stale(store.state, dict(issue=7), asked))
        self.assertTrue(owner_stop.advance({}, store, None, copy.deepcopy(store.state), lambda: True, post=post, ask=ask))
        self.assertFalse(owner_stop.advance({}, store, None, copy.deepcopy(store.state), lambda: True, post=post, ask=ask))
        self.assertIn("no answer is needed", post.call_args.args[2])
        self.assertEqual((post.call_count, ask.call_count), (1, 0))
        with self.subTest("a park the owner chose to keep stays"):
            task["ownerDecision"]["held"] = True
            self.assertIsNone(convergence.owed_ruling(state, 7, task, 9))


class RulingTests(unittest.TestCase):
    def test_granted_turns_bind_the_loop_to_the_governor_statement(self):
        cfg, store, seen = ruled(self, gone_to_governor(), GRANT_TURNS)
        task = store.state["tasks"]["7"]
        self.assertEqual((task["stage"], task["ownerTurns"], "ownerDecision" in task, "slotResumed" in task, task["slotWait"]),
                         ("conformance", dict(development=3), False, False, 20))
        self.assertEqual(store.state["actions"]["lead"]["disposition"], "interrupted")
        row, bound = task["governorRulings"][0], task["governorBinding"]
        self.assertEqual((row["choice"], row["case"], bound["statement"]),
                         (GRANT_TURNS, "convergence/conformance/c1/0", "The FAT64 dSYM is uploaded."))
        self.assertEqual((seen[0]["writtenCriteria"], seen[0]["openFinding"]["finding"], seen[0]["reviews"][0]["verdict"]),
                         (["AC1"], FINDING, "revision-required"))
        case = next(iter(store.state["governorCases"].values()))
        self.assertEqual((store.state["actions"][case]["stage"], store.state["actions"][case]["assignedAgent"]),
                         ("governor", dict(harness="claude", model="opus")))
        review = dict(id="c2", issue=7, stage="conformance", ordinal=2)
        with self.assertRaisesRegex(Refused, "Judge only that"):
            convergence.check_review_finding(cfg, store.state, review, dict(FINDING, criterion="AC2"))
        convergence.check_review_finding(cfg, store.state, review, FINDING)
        told = convergence.brief_lines(cfg, store.state, task, dict(issue=7, stage="development"))
        self.assertIn("What must be true: The FAT64 dSYM is uploaded.", told)
        with self.subTest("a ruling on a stop without a finding tells every worker what the turn must do"):
            bound.update(kind="stop", statement="Rename the header.")
            self.assertIn("What this turn must do: Rename the header.",
                          convergence.brief_lines(cfg, store.state, task, dict(issue=7, stage="development")))
            convergence.check_review_finding(cfg, store.state, review, dict(FINDING, criterion="AC2"))
            bound.pop("kind")
        with self.subTest("the binding ends when the review approves"):
            store.state["actions"]["c2"] = dict(review, status="settled", disposition="approved", settledAt=30)
            store.state["stages"]["7/conformance"].append("c2")
            self.assertIsNone(convergence.binding(store.state, task, "conformance"))

    def test_a_dismissed_finding_becomes_debt_and_the_review_is_settled_by_the_ruling(self):
        state = qa_spent()
        owner_stop.forward_or_park(state, 7, state["tasks"]["7"], 9)
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        earlier = dict(issue=7, head=EARLIER, plan="p", criteria=[dict(criterion="AC1", evidence="The stub got one upload.")],
                       report="r", confidence=dict(level="C3"))
        with patch.object(convergence, "save_bytes", side_effect=lambda folder, data: save_bytes(Path(root.name) / Path(folder).name, data)), \
                patch.object(convergence, "read_plan", side_effect=lambda folder, digest: read_plan(Path(root.name) / Path(folder).name, digest)):
            state["actions"]["q1"]["assessment"] = save_bytes(Path(root.name) / "head.qa-evidence", json.dumps(earlier).encode())
            cfg, store, _ = ruled(self, state, UNVERIFIABLE, closure="Run the Release phase in CI on macOS.")
        task, review = store.state["tasks"]["7"], store.state["actions"]["q5"]
        self.assertEqual((task["stage"], task["qaReceipt"], "ownerDecision" in task, review["disposition"], "finding" in review),
                         ("completion", "q5", False, "approved", False))
        self.assertEqual((review["governorRuling"], review["ruledFinding"]), ("convergence/qa/q5/0", "f" * 64))
        report = json.loads(read_plan(Path(root.name) / "head.qa-evidence", review["assessment"]))
        self.assertEqual((report["head"], report["plan"], report["confidence"]), (HEAD, "p", dict(level="C3")))
        self.assertIn("The stub got one upload.", report["criteria"][0]["evidence"])
        self.assertIn("settled by a Governor ruling", report["criteria"][0]["evidence"])
        debt = next(iter(store.state["incidentalFindings"].values()))
        filed = json.loads(read_plan(Path(root.name) / "head.incidental-evidence", debt["digest"]))
        self.assertEqual((debt["issue"], debt["source"], debt["status"]), (7, "governor-ruling/q5", "awaiting-architect"))
        self.assertTrue(filed["title"].startswith("Verify in CI/macOS for Task #7"))
        self.assertIn("Run the Release phase in CI on macOS.", filed["observed"])
        with self.subTest("the ruling is stated with the confidence the pull request records"):
            cfg["targets"].update(qa=dict(harness="codex", role="qa"), conformance=dict(harness="codex", role="reviewer"))
            assess, _ = recorded(cfg, store.state, 7, HEAD, dict(risk=dict(floor="low"), confidence=dict(ceiling="C3")),
                                 load=lambda folder, digest: read_plan(Path(root.name) / Path(folder).name, digest))
            self.assertEqual(assess["confidence"]["level"], "C3")
            self.assertIn("could not be verified in the worker environment", assess["confidence"]["limitations"][0])
            told = convergence.brief_lines(cfg, store.state, task, dict(issue=7, stage="completion", inputHead=HEAD))
            self.assertIn("Keep this sentence in the PR description", told)
        with self.subTest("a finding outside the criteria is filed as its own backlog work"):
            state = gone_to_governor()
            with patch.object(convergence, "save_bytes", return_value="d" * 64):
                _, store, _ = ruled(self, state, DISMISS)
            self.assertEqual((store.state["tasks"]["7"]["stage"], store.state["actions"]["c1"]["disposition"]), ("qa", "approved"))

    def test_an_ambiguity_becomes_a_product_question_and_rulings_are_bounded(self):
        with patch.object(convergence, "save_bytes", return_value="d" * 64):
            _, store, _ = ruled(self, gone_to_governor(), PRODUCT, closure="Must FAT64 upload?", parent=lambda issue: 3)
        task = store.state["tasks"]["7"]
        identity, row = next(iter(store.state["productQuestions"].items()))
        self.assertEqual((row["issue"], row["status"], task["ownerDecision"]["productQuestion"], task["ownerDecision"]["ask"]),
                         (7, "pending", identity, False))
        report = convergence.question_report(7, 3, dict(stage="qa"), dict(statement="Must FAT64 upload?", criterion="AC1"), FINDING)
        self.assertEqual((report["parent"], report["body"].count("### ")), (3, 3))
        row.update(status="filed", number=44)
        with patch("kit.runtime.question_hold.describe", return_value=[dict(number=44, title="Must FAT64 upload?", url="u")]):
            self.assertTrue(convergence.hand_to_question({}, store, 1, 7, 30))
        own = store.state["tasks"]["7"]["ownerDecision"]
        self.assertEqual((own["waitsOn"], own["resume"], own["ask"]), ([44], "conformance", True))
        with self.subTest("an answer recorded before the hold began sends the Task back to be judged"):
            waiting = gone_to_governor()
            waiting["tasks"]["7"]["ownerDecision"]["productQuestion"] = "k"
            waiting["productQuestions"] = dict(k=dict(issue=7, status="filed", number=44, applied=True))
            store.state = waiting
            self.assertTrue(convergence.hand_to_question({}, store, 1, 7, 30))
            self.assertEqual((store.state["tasks"]["7"]["stage"], "ownerDecision" in store.state["tasks"]["7"]), ("conformance", False))
        with self.subTest("a Governor that returns no ruling is asked again, then the Task is held as a process defect"):
            state = gone_to_governor()
            for number in range(convergence.CASES):
                _, store, _ = ruled(self, state, GRANT_TURNS, indeterminate=True, now=20 + number * convergence.RETRY)
                _, store, seen = ruled(self, store.state, GRANT_TURNS, now=21 + number * convergence.RETRY)
                self.assertEqual(seen, [], "the next case waits")
                state = store.state
            own = state["tasks"]["7"]["ownerDecision"]
            self.assertEqual((len(state["tasks"]["7"]["governorRulings"]), own["defect"], own["ask"]), (4, True, False))
            _, store, seen = ruled(self, state, GRANT_TURNS, now=99999)
            self.assertEqual(seen, [])
        with self.subTest("two rulings on one review stage are the bound"):
            state = gone_to_governor()
            state["tasks"]["7"]["governorRulings"] = [dict(stage="conformance", choice=GRANT_TURNS)] * 2
            own = convergence.ruling_stop(state, 7, state["tasks"]["7"], None, 9)
            self.assertTrue(own["defect"])
            self.assertIn("defect in the process", "\n".join(convergence.notice_lines(own)))
            store, post, ask = MemoryStore(), Mock(), Mock()
            state["tasks"]["7"]["ownerDecision"] = own
            store.state = state
            with patch("builtins.print") as said:
                owner_stop.advance({}, store, None, copy.deepcopy(state), lambda: True, post=post, ask=ask)
            self.assertIn("This is a defect in the process", said.call_args.args[0])
            self.assertEqual((post.call_count, ask.call_count), (1, 0))


class ApprovedWorkTests(unittest.TestCase):
    def test_qa_may_only_reject_what_changed_since_it_approved(self):
        state = qa_spent()
        review = dict(id="q6", issue=7, stage="qa", ordinal=6, inputHead=HEAD)
        scope = lambda *args: (EARLIER, ["ios/upload.sh", "ios/project.pbxproj"])
        convergence.check_review_finding({}, state, review, FINDING, scope=scope)
        with self.assertRaisesRegex(Refused, "Cite the changed lines.*naming their file"):
            convergence.check_review_finding({}, state, review, dict(FINDING, observed="The Android mapping is not uploaded."),
                                             scope=scope)
        with self.assertRaisesRegex(Refused, "no file"):
            convergence.check_review_finding({}, state, review, FINDING, scope=lambda *args: (HEAD, []))
        convergence.check_review_finding({}, state, review, FINDING, scope=lambda *args: None)
        self.assertEqual(convergence.approved_before(state, 7, review)["id"], "q1")
        self.assertIn("must cite the changed lines", convergence.brief_lines({}, state, state["tasks"]["7"], review, scope=scope))
        with tempfile.TemporaryDirectory() as tmp:
            git = lambda *args: subprocess.run(["git", "-C", tmp, "-c", "user.name=t", "-c", "user.email=t@t", *args],
                                               check=True, capture_output=True, text=True).stdout.strip()
            git("init", "-q")
            heads = []
            for name in ("a.txt", "upload.sh"):
                (Path(tmp) / name).write_text(name)
                git("add", name)
                git("commit", "-q", "-m", name)
                heads.append(git("rev-parse", "HEAD"))
            self.assertEqual(convergence.changed_files(tmp, *heads), ["upload.sh"])
            self.assertIsNone(convergence.changed_files(tmp, "0" * 40, heads[1]))
            state["actions"]["q1"]["inputHead"], state["actions"]["q5"]["inputHead"] = heads
            packet = convergence.case_packet(dict(project="r"), state, 7, state["tasks"]["7"], state["actions"]["q5"],
                                             load=lambda action: FINDING, respond=lambda *a: "The developer disputes it.",
                                             repository=lambda *a: tmp)
        facts = json.loads(packet["evidence"])
        self.assertEqual((facts["approvedEarlier"]["changedSince"], facts["approvedEarlier"]["findingCites"]),
                         (["upload.sh"], ["upload.sh"]))
        self.assertIn("upload.sh", facts["diff"]["patch"])
        self.assertEqual([row["verdict"] for row in facts["reviews"]], ["approved", "approved", "revision-required", "exhausted"])
        self.assertEqual(facts["development"][0]["response"], "The developer disputes it.")
        self.assertEqual((packet["options"], packet["measurement"]),
                         (convergence.OPTIONS, hashlib.sha256(packet["evidence"].encode()).hexdigest()))


if __name__ == "__main__":
    unittest.main()
