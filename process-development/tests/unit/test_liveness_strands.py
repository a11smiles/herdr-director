"""Liveness cases for strands the gate audit named: each runs the process's own code pass after pass with nobody
acting and fails while the Task (or what it waits on) can never move."""
from contextlib import nullcontext
from copy import deepcopy
import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest
import unittest.mock

from kit.runtime import analyst
from kit.runtime.authority import canonical
from kit.runtime.plans import save_bytes
from test_effects import MemoryStore


class RequirementReviewOfANewWrittenState(unittest.TestCase):
    """Requirement #32 as it stood: five answered reviews of five earlier written states, a Task delivered since,
    two Tasks the process filed in another iteration and no slot left for them. Passes with nobody acting."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        subprocess.run(["git", "init", "-q", self.root], check=True)
        subprocess.run(["git", "-C", self.root, "-c", "user.name=F", "-c", "user.email=f@example.invalid",
                        "commit", "--allow-empty", "-qm", "fixture"], check=True)
        self.store = MemoryStore()
        self.store.state.update(project="r", owner=dict(machine="m", terminal="t1"), epoch=1)
        self.cfg = dict(witness=str(self.root / "head"), project="r", machine="m",
                        targets={"requirement-review": dict(harness="codex", role="business-analyst", model="fixture-model")})
        self.context = dict(
            repository="r", requirement=dict(number=32, criteria=["Return the result."]), feature=dict(number=1), questions=[],
            tasks=[dict(number=n, state="open", criteria=["Implement."], dependencies=[], ownerComments=[]) for n in (601, 619)],
            size=dict(ready=False, proposedCount=2, otherIteration=[619], iteration="i"),
            capacity=dict(fits=False, availableSlots=0, additionalTasks=[619], durationDays=14))
        self.archive = self.root / "head.requirement-evidence"
        for turn in range(1, 6):
            key, digest = "a%d" % turn, "%064x" % turn
            # Each earlier review was of other written criteria on #601.
            earlier = deepcopy(self.context)
            earlier["tasks"][0]["criteria"] = ["Implement, draft %d." % turn]
            self.seed(key, digest, turn, cause="requirement/" + digest + ("/after/a%d" % (turn - 1) if turn > 1 else ""),
                      assessment=self.report(digest), context=dict(earlier, digest=digest))
        self.said = []

    def report(self, digest):
        return save_bytes(self.archive, canonical(dict(
            digest=digest, questions=[], gaps=[], outcomes=[dict(issue=n, results=["Return the result."]) for n in (32, 601, 619)],
            criteria=[dict(criterion=1, expected="The result is returned.", implementation=[dict(task=601, criterion=1)],
                           verification=[dict(task=619, criterion=1)], existing=dict(implementation=[], verification=[]))])))

    def seed(self, key, digest, ordinal, **row):
        self.store.state["actions"][key] = dict(
            dict(id=key, issue=32, stage="requirement-review", status="settled", disposition="approved", epoch=1, ordinal=ordinal,
                 contextDigest=digest, transport="send-claimed", terminal="t" + key, cause="requirement/" + digest + "/after/" + key,
                 evidence=save_bytes(self.archive, canonical(dict(context=row.pop("context", self.observe()), head="h")))), **row)
        self.store.state["stages"].setdefault("32/requirement-review", []).append(key)

    def observe(self, *_):
        return dict(deepcopy(self.context), digest=hashlib.sha256(canonical(self.context)).hexdigest())

    def passes(self, count=3):
        sent = []
        def send(cfg, store, enabled, source, head, spec, command, files, row, **how):
            sent.append(row["id"])
            return "t9"
        return [analyst.assess(self.cfg, self.store, dict(slug="r", root=str(self.root)), 32, lambda: True, lambda: (3, []),
                               observe=self.observe, checkout=lambda _: nullcontext(dict(root=str(self.root))), send=send,
                               comment=lambda issue, text: self.said.append((issue, text)))
                for _ in range(count)], sent

    def test_the_state_written_since_is_reviewed_and_its_size_is_said_once_and_holds_nothing(self):
        results, sent = self.passes()
        self.assertEqual([found["next"] for found in results], ["await-requirement-review"] * 3)
        self.assertIn("Requirement #32: its review %s is out" % sent[0][:12], results[0]["waits"])
        row = self.store.state["actions"][sent[0]]
        self.assertEqual((len(sent), row["ordinal"], row["contextDigest"]), (1, 1, self.observe()["digest"]))
        # The reviewer answers: no gap. What the process measures about size and placement is advice, said once.
        row.update(status="settled", disposition="approved", assessment=self.report(row["contextDigest"]))
        results, again = self.passes()
        self.assertEqual(([found["next"] for found in results], again), (["ready"] * 3, []))
        self.assertEqual([found["gaps"] for found in results], [[]] * 3)
        (issue, text), = self.said
        self.assertEqual(issue, 32)
        for words in ("Program manager: ", "Iteration has 0 available Task slots for 1 additional Tasks",
                      "Requirement sizing failed (2 Tasks, other iteration [619])", "splits, moves and closes none of them",
                      "<!-- process-requirement-advisory:"):
            self.assertIn(words, text)
        self.assertEqual(len(self.store.state["requirementAdvisories"]["32"]["lines"]), 2)
        # Since then the process comments on a Task, a Task is delivered and the edge on it closes with it: that is
        # no new writing, so the Requirement stands as reviewed and no review is sent.
        self.context["tasks"][0].update(dependencies=[], ownerComments=[dict(id=1, body="Ready at abc. <!-- review-verdict head=abc -->"),
                                                       dict(id=2, body="The process set `Lane: Standard` on this Task because it had no Lane line, so")])
        self.context["tasks"][1]["state"] = "closed"
        self.context["delivered"] = [619]
        self.context["workload"] = dict(longestKnownChain=[601])
        results, again = self.passes()
        self.assertEqual(([found["next"] for found in results], again), (["ready"] * 3, []))
        # A comment the owner writes under the same login is writing: it is reviewed.
        self.context["tasks"][0]["ownerComments"].append(dict(id=3, body="Use the recorded value instead."))
        results, again = self.passes(1)
        self.assertEqual(([found["next"] for found in results], len(again)), (["await-requirement-review"], 1))

    def test_five_reviews_of_the_present_text_without_a_verdict_end_them_and_ask_the_owner_once(self):
        digest = self.observe()["digest"]
        for turn in range(1, 6):
            self.seed("b%d" % turn, digest, turn, disposition="interrupted")
        results, sent = self.passes()
        self.assertEqual(([found["next"] for found in results], sent), (["resolve-requirement-review"] * 3, []))
        self.assertIn("five reviews of its present text ended without a verdict; its owner is asked", results[0]["waits"])
        self.assertEqual([row["action"] for row in self.store.state["questions"].values()], ["requirement-review/32"])


class PublicationRefusedForTheSameReason(unittest.TestCase):
    """A registered Task whose publication the process keeps being refused: passes for 40 minutes, nobody acting."""

    def test_it_is_said_once_tried_every_pass_and_stopped_for_the_governor_at_its_bound(self):
        import contextlib
        import io
        from unittest.mock import Mock, patch
        from kit.runtime import task_publication as tp
        from kit.runtime.dispatch import Refused
        from kit.runtime.stop_rulings import STOP
        from test_task_publication_flow import AdvanceTests as Flow
        flow = Flow("test_publication_records_the_receipt_or_imports_a_landed_task_and_isolates_failures")
        flow.setUp()
        self.addCleanup(flow.doCleanups)
        flow.store.state.update(epoch=1, actions=dict(lead=dict(id="lead", issue=7, stage="issue-team", status="acknowledged", epoch=1)),
                                issueTeams={"7": "lead"}, stages={})
        flow.task()
        refuse = Mock(side_effect=Refused("project PR opener needs readback (exit 1, log none)"))
        job, heard, clock, held = flow.job(), io.StringIO(), [1000], []
        with patch.object(tp.time, "time", side_effect=lambda: clock[0]), contextlib.redirect_stderr(heard), \
                patch.object(tp.TaskPublication, "_base_moved", return_value=None):
            for minute in range(40):
                clock[0] = 1000 + 60 * minute
                job.advance(publish=refuse, materialize=Mock())
                task = flow.store.state["tasks"]["7"]
                held.append((task["stage"], flow.store.state["actions"]["lead"]["status"]))
        bound = tp.PUBLICATION_BOUND // 60
        self.assertEqual(set(held[:bound]), {("publish-task-pr", "acknowledged")})
        self.assertEqual(set(held[bound:]), {("owner-decision", "settled")})          # the seat is free from the bound on
        self.assertEqual(refuse.call_count, bound + 1)
        own = flow.store.state["tasks"]["7"]["ownerDecision"]
        self.assertEqual((own["governor"], own["resume"]), (STOP, "publish-task-pr"))
        self.assertIn("publish-task-pr has been refused for 30 minutes for the same reason", own["reason"])
        self.assertNotIn("publicationError", flow.store.state["tasks"]["7"])      # a ruling back to the step starts the bound anew


class LaunchFailedAfterItsSendWasClaimed(unittest.TestCase):
    """A send that fails with anything but a refused executable: the watch's passes for ten minutes, nobody acting."""

    def test_the_claimed_launch_is_released_uncounted_and_the_task_is_free_for_the_next(self):
        from kit.runtime import effects, monitor
        from kit.runtime.dispatch import new_state, unstarted
        store = MemoryStore()
        store.state = dict(new_state("r"), epoch=1, owner=dict(machine="m", terminal="t0"))
        store.state["tasks"] = {"7": dict(stage="development", active=None, criteria=["Do it."])}
        def admit(state, issue, stage, cause, epoch):
            row = dict(id="a1", issue=issue, stage=stage, cause=cause, epoch=epoch, status="reserved", ordinal=1)
            state["actions"]["a1"] = row
            state["stages"].setdefault("7/development", []).append("a1")
            state["tasks"]["7"]["active"] = "a1"
            return row
        def timed_out(action):
            raise subprocess.TimeoutExpired(["hc", "run"], 30)
        clock = [1000]
        with self.assertRaises(subprocess.TimeoutExpired), unittest.mock.patch.object(effects.time, "time", lambda: clock[0]):
            effects.deliver(store, 7, "development", "plan-approved", 1, timed_out, admit=admit)
        row = store.state["actions"]["a1"]
        self.assertEqual((row["status"], row["transport"], store.state["tasks"]["7"]["active"]), ("reserved", "send-claimed", "a1"))
        held = []
        with tempfile.TemporaryDirectory() as root, unittest.mock.patch.object(effects.time, "time", lambda: clock[0]):
            cfg = dict(worktree=root, witness=root + "/head", machine="m", project="r")
            effects.SENDING.add("a1")           # while the send is still preparing its worker nothing is released
            self.assertFalse(monitor.release_lost_send(cfg, store, "a1", find=lambda *a: None, clock=lambda: 9000))
            effects.SENDING.discard("a1")
            for minute in range(1, 11):
                clock[0] = 1000 + 60 * minute
                monitor.release_lost_send(cfg, store, "a1", find=lambda *a: None, clock=lambda: clock[0])
                held.append((store.state["actions"]["a1"]["status"], store.state["tasks"]["7"]["active"]))
        self.assertEqual(held[:4], [("reserved", "a1")] * 4)
        self.assertEqual(set(held[4:]), {("settled", None)})                 # released at five minutes, for good
        self.assertTrue(unstarted(store.state["actions"]["a1"]))                # no turn is counted
