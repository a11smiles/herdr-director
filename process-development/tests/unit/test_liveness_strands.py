"""Liveness cases for strands the gate audit named: each runs the process's own code pass after pass with nobody
acting and fails while the Task (or what it waits on) can never move."""
import contextlib
import io
from contextlib import nullcontext
from copy import deepcopy
import hashlib
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

from kit.runtime import analyst
from kit.runtime.authority import canonical
from kit.runtime.plans import save_bytes
from test_effects import MemoryStore


from launched import past_interpreter  # noqa: E402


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

    def report(self, digest, **more):
        return save_bytes(self.archive, canonical(dict(
            more, digest=digest, questions=[], gaps=[], outcomes=[dict(issue=n, results=["Return the result."]) for n in (32, 601, 619)],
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

    def test_a_reviewed_prerequisite_stands_when_its_producer_is_delivered_and_its_edge_closes_with_it(self):
        # As it stood for #601: the review named #157's need of #602, #602 was delivered and its edge went with it.
        (self.root / "read.py").write_text('load("paths.json")\n')
        git = lambda *args: subprocess.run(["git", "-C", self.root, "-c", "user.name=F", "-c", "user.email=f@example.invalid",
                                            *args], check=True, capture_output=True, text=True).stdout.strip()
        git("add", "read.py")
        git("commit", "-qm", "source")
        edge = dict(repository="r", number=619, rule="same-parent-peer", state="open")
        self.context["tasks"][0]["dependencies"] = [edge]
        proof = dict(consumer=601, producer=619, needs="Implement.", delivers="Implement.", input="paths.json",
                     source=dict(path="read.py", blob=git("rev-parse", "HEAD:read.py"), quote='load("paths.json")'))
        digest = self.observe()["digest"]
        self.seed("a6", digest, 6, assessment=self.report(digest, prerequisites=[proof]))
        results, sent = self.passes()
        self.assertEqual(([found["next"] for found in results], sent), (["ready"] * 3, []))
        self.context["tasks"][0]["dependencies"] = []
        self.context["tasks"][1]["state"] = "closed"
        self.context["delivered"] = [619]
        results, sent = self.passes()
        self.assertEqual(([found["next"] for found in results], [found["gaps"] for found in results], sent),
                         (["ready"] * 3, [[]] * 3, []))
        # An edge that goes while its producer is still to be delivered was removed by a person: that is reviewed.
        self.context["tasks"][1]["state"] = "open"
        self.context["delivered"] = []
        results, sent = self.passes(1)
        self.assertEqual(([found["next"] for found in results], len(sent)), (["await-requirement-review"], 1))

    def test_a_stored_review_that_no_longer_verifies_is_followed_by_one_fresh_review_of_the_present_state(self):
        # The last review names a prerequisite the Requirement never held: the ready-check has no step for anyone.
        proof = dict(consumer=601, producer=619, needs="Implement.", delivers="Implement.", input="paths.json",
                     source=dict(path="read.py", blob="b" * 40, quote='load("paths.json")'))
        digest = self.observe()["digest"]
        self.seed("a6", digest, 6, assessment=self.report(digest, prerequisites=[proof]))
        with unittest.mock.patch("sys.stderr") as said:
            results, sent = self.passes()
        self.assertEqual(([found["next"] for found in results], len(sent)), (["await-requirement-review"] * 3, 1))
        lines = [call.args[0] for call in said.write.call_args_list if "no longer verifies" in call.args[0]]
        self.assertEqual(len(lines), 1)
        self.assertIn("#601 has no native dependency on #619", lines[0])
        self.assertIn("a fresh review of its present state is sent, " + sent[0][:12], lines[0])
        # Its answer is taken as any review's; five of one state, the stored one among them, end them for the owner.
        for turn in range(5):
            self.store.state["actions"][sent[-1]].update(status="settled", disposition="approved",
                                                         assessment=self.report(digest, prerequisites=[proof]))
            results, again = self.passes(1)
            sent += again
        self.assertEqual((results[0]["next"], results[0]["ready"], len(sent)), ("ready", True, 4))  # the exhausted review holds nobody

    def test_five_reviews_of_the_present_text_without_a_verdict_end_them_and_log_a_fault_once_asking_nobody(self):
        digest = self.observe()["digest"]
        for turn in range(1, 6):
            self.seed("b%d" % turn, digest, turn, disposition="interrupted")
        results, sent = self.passes()
        self.assertEqual(([found["next"] for found in results], [found["ready"] for found in results], sent),
                         (["ready"] * 3, [True] * 3, []))
        self.assertEqual(sorted(results[0]["taskCriteria"]), ["601", "619"])  # each Task starts on its own readiness
        self.assertTrue(all(found["reviewFault"] and not found["gaps"] for found in results))
        self.assertEqual(list(self.store.state.get("questions", {}).values()), [])
        self.assertEqual(self.store.state["requirementCorrections"]["32"]["reviewFault"], digest)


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
        self.assertEqual(own["refused"], "publish-task-pr", "the stop records the step a re-examination runs again")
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


K = [letter * 64 for letter in "abcd"]       # three delivery reviews and one security review


class SecurityAndDeliveryReviewsThatNeverSettle(unittest.TestCase):
    """Three delivery reviews and one security review whose workers stopped without a verdict, each in one of the
    ways a worker stops: idle in a live terminal, terminal finished, terminal gone, container gone."""

    def setUp(self):
        from kit.runtime.worker_receipts import action_area
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cfg = dict(machine="m", project="r", worktree=temp.name, checkoutRoot=temp.name, witness=str(Path(temp.name) / "head"))
        self.store = MemoryStore()
        self.store.state.update(project="r", owner=dict(machine="m", terminal="director"), epoch=1,
                                tasks={"9": dict(stage="security", active=K[3])})
        for key, issue, stage in ((K[0], 7, "delivery-review"), (K[1], 8, "delivery-review"), (K[2], 9, "delivery-review"),
                                  (K[3], 9, "security")):
            self.store.state["actions"][key] = dict(id=key, issue=issue, stage=stage, status="acknowledged", epoch=1, ordinal=1,
                                                    cause="c", terminal="t-" + key[:2], acknowledgedAt=1000)
            self.store.state["stages"]["%d/%s" % (issue, stage)] = [key]
            area = action_area(self.cfg, key)
            (area / "grant").mkdir(parents=True)
            (area / "outbox").mkdir()
            (area / "grant/hosted-interactive").touch()
        self.area = lambda key: action_area(self.cfg, key)

    def out(self, stage="delivery-review"):
        return sorted(key for key, row in self.store.state["actions"].items() if row["stage"] == stage and row["status"] != "settled")

    def test_each_is_ended_by_the_process_and_its_stage_is_free_again(self):
        from kit.runtime import container_watch, idle_worker, monitor
        info = {K[0]: dict(state="live", address="t-" + K[0][:2], status=dict(state="idle"), status_ms=1000_000),
                K[1]: dict(state="finished", address="t-" + K[1][:2], exit_code=0), K[2]: None}
        memory, sent, killed = {}, [], []
        with unittest.mock.patch("kit.runtime.worker_receipts.release_worker_grant", lambda *a, **k: None):
            for minute in range(1, 21):
                now = 1000 + 60 * minute
                idle_worker.attend(self.cfg, self.store, self.area(K[0]), K[0], clock=lambda: now, read=lambda *a: info[K[0]],
                                   send=lambda terminal, text: sent.append(terminal), run=lambda argv, **k: killed.append(argv[-1]))
                for key in (K[1], K[2]):
                    monitor.end_gone_review(self.cfg, self.store, key, lambda: True, memory, read=lambda *a, key=key: info[key],
                                            clock=lambda: now)
                if minute == 3:
                    self.assertEqual(self.out(), [K[0]])          # finished and absent terminals: ended on the second look
        self.assertEqual((self.out(), sent, killed), ([], ["t-" + K[0][:2]] * 2, ["t-" + K[0][:2]]))
        rows = self.store.state["actions"]
        self.assertEqual({rows[key]["disposition"] for key in (K[0], K[1], K[2])}, {"interrupted"})
        self.assertEqual((rows[K[1]]["idleClosed"]["workerGone"], rows[K[2]]["idleClosed"]["workerGone"]), ("finished", "absent"))
        # The security review's container is gone: the watch ends its turn and the Task is free for the next one.
        self.assertEqual(container_watch.end(self.store.state, rows[K[3]], 3000), "turn")
        self.assertEqual((self.out("security"), self.store.state["tasks"]["9"]["active"]), ([], None))


class RulingsThatNeverCome(unittest.TestCase):
    """Three Tasks stopped on a review finding: one whose case cannot be built, one the Governor never answers, one
    that needs no Governor. Passes of the review service for forty minutes, nobody acting."""

    def setUp(self):
        from kit.runtime import adjudication
        self.adjudication = adjudication
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cfg = dict(machine="m", project="r", witness=temp.name + "/head", governorEvidence=temp.name, governorScratch=temp.name,
                        governorSigningKey="k")
        self.store = MemoryStore()
        self.store.state.update(project="r", owner=dict(machine="m", terminal="t0"), epoch=1, tasks={
            str(n): dict(stage="conformance", reviewStop=dict(stage="conformance", receipt="r%d" % n, finding="f")) for n in (5, 6, 7)})
        self.clock = [1000]
        def case(cfg, state, issue, finding, source):
            if issue == 5:
                raise KeyError("stored review report is missing")
            return dict(action="review/%d" % issue, issue=issue,
                        options=["return-for-correction"] if issue == 7 else ["review-corrected-candidate", "return-for-correction"])
        adjudication.SAID.clear()
        adjudication.STEP_SAID.clear()
        for name, stub in dict(stopped_review_case=case, forward_owner_routes=lambda *a: [], rule_disputes=lambda *a: None,
                               applicable=lambda *a: [], candidate=lambda state, issue, stage: "head-%d" % issue,
                               decide_case=lambda *a, **k: dict(route="await-evidence", receipt=None),
                               apply_review_ruling=lambda *a, **k: None, queue_question=lambda *a, **k: None,
                               governor_target=lambda cfg: None).items():
            patcher = unittest.mock.patch.object(adjudication, name, stub)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_one_bad_task_holds_up_no_other_and_each_wait_for_a_ruling_ends_at_its_bound(self):
        import contextlib
        import io
        from kit.runtime.stop_rulings import STOP
        heard, seen = io.StringIO(), []
        with contextlib.redirect_stderr(heard), unittest.mock.patch("kit.runtime.stop_rulings.time.time", lambda: self.clock[0]):
            for minute in range(41):
                self.clock[0] = 1000 + 60 * minute
                self.adjudication.adjudicate_one(self.cfg, self.store, None, None, clock=lambda: self.clock[0])
                tasks = self.store.state["tasks"]
                seen.append((tasks["5"]["stage"], tasks["6"].get("reviewRoute"), tasks["7"].get("reviewRoute")))
        # The Task that needs no Governor is ruled in the first pass, though the Task before it fails every pass.
        self.assertEqual(seen[0], ("conformance", None, "return-for-correction"))
        bound = self.adjudication.NO_RULING // 60
        self.assertEqual(seen[bound - 1][:2], ("conformance", None))
        # At the bound the unanswered finding goes on to the review of its corrected candidate, and the Task whose
        # case cannot be built is stopped for the Governor's stop case and frees its seat.
        self.assertEqual(seen[-1], ("owner-decision", "review-corrected-candidate", "return-for-correction"))
        tasks = self.store.state["tasks"]
        self.assertEqual(tasks["6"]["reviewPermit"], dict(candidate="head-6", receipt="r6"))
        self.assertIn("the Governor gave no ruling on this finding for 30 minutes", tasks["6"]["reviewRouteReason"])
        self.assertEqual(tasks["5"]["ownerDecision"]["governor"], STOP)
        self.assertEqual(heard.getvalue().count("Task #5 ruling pending: KeyError"), 1)

    def test_a_failing_step_of_the_review_service_does_not_keep_the_stop_rulings_from_running(self):
        import contextlib
        import io
        ran, heard = [], io.StringIO()
        service = self.adjudication.ReviewService(self.cfg, self.store, None, lambda: True)
        self.addCleanup(service.close)
        with unittest.mock.patch.object(self.adjudication, "handle_choices", side_effect=KeyError("bad choice record")), \
                unittest.mock.patch.object(self.adjudication, "adjudicate_one", lambda *a: ran.append("reviews")), \
                unittest.mock.patch.object(self.adjudication, "deliver_branches", lambda *a: ran.append("branches")), \
                unittest.mock.patch("kit.runtime.convergence.rule", lambda *a: ran.append("convergence")), \
                unittest.mock.patch("kit.runtime.stop_rulings.rule", lambda *a: ran.append("stops")), \
                contextlib.redirect_stderr(heard):
            for _ in range(3):
                service.run()
        self.assertEqual(ran, ["branches", "reviews", "convergence", "stops"] * 3)
        self.assertEqual(heard.getvalue().count("Review service step implementation choices pending: KeyError"), 1)


class NotReadyWithEveryCriterionPassed(unittest.TestCase):
    """A finished registered Task whose delivery review said Not Ready with every criterion passed, three times, each
    after the process measured the named gates again and found them to hold. The hourly review for five hours."""

    def test_the_task_is_stopped_for_the_governor_in_the_first_hour_and_its_seat_is_freed(self):
        import contextlib
        import io
        from types import SimpleNamespace
        from kit.runtime.scheduled_review import ScheduledReview
        from kit.runtime.stop_rulings import STOP
        from test_delivery_review_rerun import AGAIN, CAUSE, HEAD, SLOT, completed
        state, _ = completed(disposition="revision-required")
        for number in (1, 2):
            key = "again%d" % number
            state["actions"][key] = dict(state["actions"]["r5"], id=key, cause=CAUSE + AGAIN + str(number))
            state["stages"]["12/delivery-review"].append(key)
        state["tasks"] = {"12": dict(stage="complete", publication=dict(pr=42, head=HEAD), gateRechecked="again2")}
        store = SimpleNamespace(read=lambda: ("tip", state), append=lambda tip, new: None)
        job = ScheduledReview(dict(machine="host", worktree="/nowhere", witness="/nowhere/w"), store, lambda: True)
        self.addCleanup(job.close)
        job.launch = job.publish = lambda *a: self.fail("no further review is run and no verdict is published")
        row, prepared = state["jobs"][SLOT]["candidates"][0], state["jobs"][SLOT]["preparations"]["12"]
        heard, moved = io.StringIO(), []
        with contextlib.redirect_stderr(heard):
            for hour in range(5):
                moved.append(job.continue_prepared(state, SLOT, state["jobs"][SLOT], row, prepared, (SLOT, 12)))
        task = state["tasks"]["12"]
        self.assertEqual(moved, [True, False, False, False, False])
        self.assertEqual((task["stage"], task["ownerDecision"]["governor"], task["ownerDecision"]["stage"]),
                         ("owner-decision", STOP, "delivery-review"))
        self.assertEqual(state["actions"]["lead"]["disposition"], "owner-decision")
        self.assertEqual(heard.getvalue().count("Task #12 stopped for a Governor ruling: the delivery review of PR #42"), 1)
        self.assertIn("was run 3 times and the gates its Not Ready named were measured again and hold", heard.getvalue())


class DefaultBranchMovedUnderAPassedSecurityReview(unittest.TestCase):
    """PR #440: its head passed security on one base and the default branch moved. A pass stands for its head: the
    metadata and the completion count it alike, and no review is made again for the base."""
    HEAD, OLD, NEW = "a"*40, "b"*40, "c"*40

    def state(self, digest):
        rows = {f"s{n}": dict(id=f"s{n}", issue=7, stage="security", cause=f"security/e{n}", status="settled", ordinal=n,
                              disposition="revision-required", head=str(n)*40, reviewBase=self.OLD) for n in range(1, 6)}
        rows["s6"] = dict(id="s6", issue=7, stage="security", cause="security/e6", status="settled", ordinal=6,
                          disposition="approved", head=self.HEAD, reviewBase=self.OLD, assessment="a")
        entry = dict(pr=8, head=self.HEAD, next="resume-existing-pr", verifyCompletion=True, evidence=digest,
                     completionSource=digest, planGate=dict(reason="no-record"),
                     completionCheck=dict(next="complete", pr=8, head=self.HEAD, status="Complete"),
                     securityReview=dict(action="s6", verdict="pass", head=self.HEAD, base=self.OLD, issue=7, review=5))
        return dict(project="r", epoch=3, owner=dict(machine="m", terminal="director"), actions=rows,
                    stages={"7/security": list(rows)}, tasks={}, jobs={}, migrationInventory={"7": entry})

    def test_a_pull_request_the_principal_review_does_not_cover_is_measured_again_and_its_review_on_the_new_base_costs_no_turn(self):
        from kit.runtime import dispatch, migration_completion, task_security
        with tempfile.TemporaryDirectory() as tmp:
            witness = Path(tmp)/"head"
            pull = dict(pr=8, head=self.HEAD, state="OPEN")
            digest = save_bytes(witness.with_suffix(".scope-evidence"), canonical(dict(inventory=dict(issue=7, pulls=[pull]))))
            store = MemoryStore()
            store.state.update(self.state(digest))
            binding = dict(branch="main", slug="r")
            migration_completion.MOVED.clear()
            migration_completion.OPEN.clear()
            migration_completion.COVERED.clear()
            measured, opened, afresh = [], [False], []
            def complete(binding, issue, pull, archive, fence):
                measured.append(pull["securityReview"]["base"])
                return dict(next="resolve-existing-pr-gates", pr=8, head=self.HEAD, failed=["security"], evidence="e")
            def refresh(cfg, store, binding, action, enabled):
                # the registration measures the delivery on the base as it is now and archives that measurement
                afresh.append((action["issue"], action["existingPr"], action["inputHead"]))
                again = save_bytes(witness.with_suffix(".scope-evidence"), canonical(dict(inventory=dict(issue=7, pulls=[pull]), base=self.NEW)))
                entry = store.state["migrationInventory"]["7"]
                for name in ("completionCheck", "completionSource"):
                    entry.pop(name)
                entry["evidence"] = again
            run = lambda base: migration_completion.advance_migrations(
                dict(machine="m", witness=str(witness)), store, binding, store.read()[1], lambda: True, complete=complete,
                secure=lambda *a, **k: False, live=lambda _: base, opened=lambda binding, pr, head: opened[0], refresh=refresh,
                covers=lambda *a: False)
            with unittest.mock.patch("sys.stderr"):
                run(self.OLD)
                self.assertEqual((measured, afresh), ([], []))    # the base has not moved: the completion stands
                run(self.NEW)
                self.assertEqual((measured, afresh), ([], []))    # a pull request that has merged is left alone
                migration_completion.MOVED.clear()
                opened[0] = True
                migration_completion.OPEN.clear()
                run(self.NEW)
                # the archived measurement is of the earlier base: the delivery is registered afresh first
                self.assertEqual((measured, afresh), ([], [(7, 8, self.HEAD)]))
                self.assertEqual(store.state["migrationInventory"]["7"]["completionBase"], self.NEW)
                run(self.NEW)
                run(self.NEW)
            self.assertEqual((measured, afresh), ([self.OLD], [(7, 8, self.HEAD)]))   # then measured once, not every pass
            self.assertFalse(migration_completion.on_base(dict(base=self.OLD), binding, lambda _: self.NEW))
            self.assertTrue(migration_completion.on_base(dict(base=self.NEW), binding, lambda _: self.NEW))
            state = store.state
            self.assertTrue(migration_completion.owed_security(state["migrationInventory"]["7"]))
            # the stage has had its six turns; the review of the same head on the new base is not one of them
            packet = dict(issue=7, pr=8, head=self.HEAD, base=self.NEW)
            action = task_security.admit_adopted_security(state, 7, "security", "security/ev", 3, packet=packet, evidence="ev")
            self.assertEqual((action["baseMove"], action["reviewBase"]), (dict(review="s6", base=self.OLD), self.NEW))
            self.assertTrue(dispatch.uncounted(action))
            # one review for a head and base: a second assignment is refused
            with self.assertRaises(dispatch.Refused):
                task_security.admit_adopted_security(state, 7, "security", "security/other", 3, packet=packet, evidence="other")

    def test_a_pull_request_the_principal_review_covers_costs_no_review_for_a_moved_base_and_its_completion_is_measured_again(self):
        from kit.runtime import migration_completion, task_security
        with tempfile.TemporaryDirectory() as tmp:
            witness = Path(tmp)/"head"
            pull = dict(pr=8, head=self.HEAD, state="OPEN")
            digest = save_bytes(witness.with_suffix(".scope-evidence"), canonical(dict(inventory=dict(issue=7, pulls=[pull]))))
            store = MemoryStore()
            store.state.update(self.state(digest))
            binding = dict(branch="main", slug="r")
            measured = []
            def complete(binding, issue, pull, archive, fence):
                measured.append(pull["securityReview"]["base"])
                return dict(next="complete", pr=8, head=self.HEAD, status="Complete")
            run = lambda: migration_completion.advance_migrations(
                dict(machine="m", witness=str(witness)), store, binding, store.read()[1], lambda: True, complete=complete,
                secure=lambda *a, **k: False, covers=lambda *a: True, live=lambda _: self.NEW,
                opened=lambda *a: True, refresh=lambda *a: measured.append('refreshed'))
            migration_completion.COVERED.clear()
            with unittest.mock.patch("sys.stderr"):
                # a completed delivery whose pass was made on an earlier base is left alone: nothing measures it again
                run()
                self.assertEqual(measured, [])
                # the live shape: its completion waits on the security gate while a pass for this head is recorded
                entry = store.state["migrationInventory"]["7"]
                entry["completionCheck"] = dict(next="resolve-existing-pr-gates", pr=8, head=self.HEAD, failed=["security"])
                run()
            self.assertEqual(measured, [self.OLD])    # measured with the recorded pass, whatever base the default branch is on
            self.assertEqual(store.state["migrationInventory"]["7"]["completionCheck"]["next"], "complete")
            self.assertNotIn("completionBase", store.state["migrationInventory"]["7"])
            self.assertEqual(store.state["migrationInventory"]["7"]["securityReview"]["base"], self.OLD)
            # no review is admitted for the unchanged head on the new base while a pass stands for it
            self.assertEqual(task_security.standing(store.state, 7, self.HEAD)["id"], "s6")
            self.assertIsNone(task_security.standing(store.state, 7, "d"*40))

    def test_the_pull_request_joins_no_train_and_a_train_that_carries_it_is_assembled_without_it(self):
        import io
        import test_train_candidates
        from kit.runtime import metadata_assessment, promotion, train_candidates
        fixture = test_train_candidates.TrainCandidateTests()
        a, b = fixture.pull(9), fixture.pull(3)
        nodes = [fixture.task(1, [a], ["Ready at "+a["headRefOid"]]), fixture.task(2, [b], ["Ready at "+b["headRefOid"]])]
        board = dict(items=[dict(issue=node["number"], node=node["id"]) for node in nodes], project="P", status="Ready")
        reason = "assessments.risk.level R3 needs a completed security review; securityReview is not-performed"
        # the validator: exit 1 naming the owed review for #9, and a read that failed for #3 excludes nothing
        replies = {"9": subprocess.CompletedProcess([], 1, "Invalid:\n- "+reason+"\n", ""), "3": subprocess.CompletedProcess([], 3, "", "x")}
        owed = lambda binding, rows: train_candidates.security_owed(
            binding, rows, run=lambda args, **kw: replies[past_interpreter(args)[1]], checkout=lambda binding: nullcontext(dict(root=".")))
        out = io.StringIO()
        train_candidates.OWED_SAID.clear()
        with unittest.mock.patch("kit.runtime.train_candidates.status_queue", return_value=board), unittest.mock.patch("sys.stderr", out):
            for _ in range(2):
                ready = train_candidates.train_inventory(
                    fixture.binding, "Ready", read=unittest.mock.Mock(return_value=dict(data=dict(nodes=nodes))),
                    comments=lambda binding, pr, read: 0, metadata=owed)
        self.assertEqual([row["pr"] for row in ready["candidates"]], [3])
        self.assertEqual(ready["excluded"], [dict(issue=1, pr=9, head=a["headRefOid"], reason="security-review-owed", detail=reason)])
        self.assertEqual(out.getvalue().count("PR #9 is held out of the train"), 1)
        # the train that carries it: its promotion assembles it again instead of waiting for a repair nobody owns
        train = dict(pr=17, head="d"*40, base="e"*40, merge=None, body="f"*64)
        record = dict(train="train/x", head=train["head"], base=train["base"], included=[dict(pr=9, head=a["headRefOid"])])
        binding = dict(fixture.binding, project=dict(matrix=[dict(id="lint")], train=dict(readyStatus="Ready")))
        prepared = promotion.prepare_open_train(
            binding, dict(branch="train/x", train=train), record=lambda *_: record, member_checks=lambda *_: {},
            metadata=lambda binding, pr, head: dict(pr=pr, head=head, current=True, valid=False, validationReport="- "+reason,
                                                evidence=dict(risk=dict(floor="R3"))),
            queue=lambda *_: ready)
        self.assertEqual(prepared, dict(next="refresh-train-assembly"))
        # and the sweep leaves a train's description alone while a build or promotion that names it has not ended
        sweep = metadata_assessment.MetadataSweep(None, None, lambda: True, clock=lambda: 1000)
        repaired = []
        jobs = {"b": dict(job="train-build", state="running", publication=dict(pr=17))}
        run = lambda: sweep.run(binding, dict(jobs=jobs), pulls=lambda *_: [(17, "d"*40, None, True)],
                                checkout=lambda binding: nullcontext(dict(root=".")),
                                train=lambda source, pr, head, **kw: repaired.append(pr) or "valid")
        with unittest.mock.patch("kit.runtime.metadata_assessment.announce"):
            self.assertEqual(run(), [])
            jobs["b"]["state"] = "complete"
            sweep.next_at = 0
            self.assertEqual(run(), [(17, "valid")])
        self.assertEqual(repaired, [17])


import test_promotion_steps


class MemberMetadataRefusedAtPromotion(test_promotion_steps.StepCase):
    """A train whose member's block was refused prepared itself afresh every pass, for as long as the member stayed
    Ready, with nobody owning the block."""
    STALE = "#9's pr-metadata block is stale at x: missing agent a"
    OWED = "assessments.risk.level R3 needs a completed security review; securityReview is not-performed"
    BROKEN = "the pr-metadata block isn't JSON"

    def blocked(self, reason):
        return dict(next="repair-included-metadata", invalidMetadata=[9], included=[dict(pr=9, head="9"*40)],
                    blockedMembers=[dict(pr=9, head="9"*40, issue=1, reasons=[reason])])

    def passes(self, reason, count):
        from kit.runtime import metadata_owners
        metadata_owners.SAID.clear()
        rewritten, previous, seen = [], {}, []
        for _ in range(count):
            previous = metadata_owners.settle(self.cfg, {}, {}, self.blocked(reason), previous,
                                              repair=lambda cfg, state, binding, member, fence: rewritten.append(member["pr"]) or "invalid")
            seen.append(previous["next"])
        return seen, rewritten, previous

    def test_the_process_repairs_its_own_part_and_a_block_it_cannot_repair_is_a_process_defect(self):
        import io
        from contextlib import redirect_stderr
        from kit.runtime import defects, metadata_owners
        said = io.StringIO()
        with redirect_stderr(said):
            seen, rewritten, last = self.passes(self.STALE, 3)
        # rewritten on every pass; at the third the member leaves this train, and nothing is returned to development
        self.assertEqual((seen, rewritten), (["repair-included-metadata"]*2+["refresh-train-assembly"], [9, 9, 9]))
        self.assertEqual(last, dict(next="refresh-train-assembly", metadataHeld={"9": dict(head="9"*40, owner="process", reason=self.STALE)}))
        self.assertEqual(said.getvalue().count("Train member PR #9 metadata refused"), 1)   # said once
        import json
        folder = Path(self.cfg["witness"]).with_suffix(".defects")
        [row] = [json.loads(path.read_text()) for path in folder.glob("*.json")]
        self.assertIn("Process defect: the process could not repair the metadata block of PR #9 at 999999999999 in 3 passes",
                      defects.line(row))
        self.assertIn("stays Ready", row["text"])
        # while the defect is open the next train build does not take the pull request at that head
        from kit.runtime import job_cli
        ready = dict(candidates=[dict(pr=9, head="9"*40, issues=[1]), dict(pr=3, head="3"*40, issues=[2])], excluded=[])
        queue = job_cli.train_queue(dict(tasks={}), dict(project=dict(train=dict(readyStatus="Ready"))), lambda *_: ready, None, self.cfg)
        self.assertEqual([row["pr"] for row in queue["candidates"]], [3])
        self.assertEqual(queue["excluded"], [dict(issue=1, pr=9, head="9"*40, reason="metadata-process-defect")])
        moved = dict(candidates=[dict(pr=9, head="8"*40, issues=[1])])
        self.assertEqual(metadata_owners.without_held(moved, metadata_owners.held(self.cfg)), moved)
        with redirect_stderr(said):
            metadata_owners.end_defect(self.cfg, 9)
        self.assertEqual(list(folder.glob("*.json")), [])

    def test_a_member_that_owes_a_role_its_turn_leaves_the_train_and_its_task_is_not_touched(self):
        import io
        from contextlib import redirect_stderr
        from kit.runtime import promotion_rebuild
        from kit.runtime.plans import read_plan
        with redirect_stderr(io.StringIO()) as said:
            seen, rewritten, last = self.passes(self.OWED, 1)
        # no drop, so no Not Ready and no development turn: the security review is the completion gate's to dispatch
        self.assertEqual((seen, rewritten), (["refresh-train-assembly"], []))
        self.assertEqual(last["metadataHeld"], {"9": dict(head="9"*40, owner="security", reason=self.OWED)})
        self.assertNotIn("failedMembers", last)
        self.assertIn("stays Ready; it rides a train once its security review has passed", said.getvalue())
        # the train is assembled again without it, though it is still Ready
        ready = dict(candidates=[dict(pr=9, head="9"*40), dict(pr=3, head="3"*40)])
        screen = dict(joined=[dict(pr=9, head="9"*40), dict(pr=3, head="3"*40)])
        captured = []
        run = promotion_rebuild._Run(candidate=last, storage=self.storage, fence=lambda: None, binding={}, lock=None, slot="s",
                                     observation=dict(branch="train/x"), train=dict(pr=7), riders=lambda *a: {},
                                     screen=lambda *a: dict(evidence=save_bytes(self.storage, canonical(dict(ready=ready, screen=screen)))),
                                     capture=lambda binding, slot, rows, **kw: captured.append(rows) or dict(prs=[dict(pr=r["pr"], head=r["head"]) for r in rows]))
        _, after = promotion_rebuild._refresh_step(run)
        self.assertEqual(([row["pr"] for row in captured[0]], after["next"]), ([3], "assemble-promotion"))

    def test_what_only_the_author_can_correct_returns_the_member_with_the_reason_in_the_same_pass(self):
        import io
        from contextlib import redirect_stderr
        with redirect_stderr(io.StringIO()):
            seen, rewritten, last = self.passes(self.BROKEN, 1)
            self.assertEqual((seen, rewritten), (["drop-failed-member-checks"], []))
            row = last["failedMembers"]["9"]
            self.assertEqual({key: row[key] for key in ("pr", "issue", "head", "owner")}, dict(pr=9, issue=1, head="9"*40, owner="author"))
            self.assertIn("only the description's author can correct: "+self.BROKEN, row["message"])
            # the promotion runs the drop in the pass that decides it
            ran = []
            run = self.run_for(prepare=unittest.mock.Mock(return_value=self.blocked(self.BROKEN)))
            with unittest.mock.patch.object(self.service, "step_for", return_value=lambda run, candidate: ran.append(candidate["next"]) or True):
                self.assertTrue(self.service.prepare_train(run))
        self.assertEqual(ran, ["drop-failed-member-checks"])
        self.assertEqual(list(run.preparation["failedMembers"]), ["9"])


class DefaultBranchMovedUnderAFinishedRegisteredTask(unittest.TestCase):
    """A registered Task at complete, Ready and waiting for a train, whose security review is on an earlier base. The
    review stands for its head: the Task is not measured again for the base, and one an earlier rule sent back to its
    completion check for a review on the new base returns to complete without anyone editing the journal."""
    HEAD, OLD, NEW = "a"*40, "b"*40, "c"*40

    def state(self, stage="complete", check=None):
        task = dict(stage=stage, active=None, artifact="dev", publication=dict(pr=12, head=self.HEAD), rechecks={},
                    completionCheck=check or dict(next="complete", head=self.HEAD, pr=12, status="Ready"),
                    completionBase=self.NEW,
                    securityReview=dict(action="s1", verdict="pass", head=self.HEAD, base=self.OLD, issue=7, review=5))
        review = dict(id="s1", issue=7, stage="security", cause="security/e1", status="settled", ordinal=1,
                      disposition="approved", head=self.HEAD, reviewBase=self.OLD, pr=12)
        return dict(project="o/n", epoch=1, owner=dict(machine="m"), tasks={"7": task}, issueTeams={}, stages={"7/security": ["s1"]},
                    actions=dict(dev=dict(head=self.HEAD), s1=review))

    def advance(self, state, complete, base, covered=True):
        import io
        import json
        from kit.runtime import task_publication as tp
        store = unittest.mock.Mock()
        store.read.side_effect = lambda: ("tip", json.loads(json.dumps(state)))
        store.append.side_effect = lambda tip, live: state.update(live)
        with tempfile.TemporaryDirectory() as tmp:
            service = tp.TaskPublication(dict(machine="m", witness=tmp+"/head", worktree=tmp), store, lambda: True)
            self.addCleanup(service.close)
            service.pull_open = lambda binding, pr, head: True
            service.covered = lambda binding, pr, head: covered
            with unittest.mock.patch.object(tp, "project_binding", return_value=dict(slug="o/n", branch="main")), \
                    unittest.mock.patch.object(tp.TaskPublication, "_follow_up"), \
                    unittest.mock.patch("kit.runtime.base_merge.default_head", side_effect=lambda binding: base), \
                    unittest.mock.patch("sys.stderr", io.StringIO()) as said:
                service.advance(publish=unittest.mock.Mock(), complete=complete)
            return said.getvalue()

    def test_a_moved_base_does_not_send_a_covered_complete_task_back_to_its_completion_check(self):
        state = self.state()
        complete = unittest.mock.Mock(return_value=dict(next="review-task-security", head=self.HEAD, pr=12))
        for base in (self.OLD, self.NEW, "d"*40):
            said = self.advance(state, complete, base)
            complete.assert_not_called()
            self.assertEqual(state["tasks"]["7"]["stage"], "complete")
            self.assertNotIn("security review", said)

    def test_a_covered_task_an_earlier_rule_sent_back_for_a_review_on_the_new_base_recovers_to_complete(self):
        owed = dict(next="review-task-security", head=self.HEAD, pr=12)
        done = dict(next="complete", head=self.HEAD, pr=12, status="Ready")
        state = self.state("verify-task-completion", owed)
        # the completion check now counts the recorded pass for the head: it answers complete on the next pass
        complete = unittest.mock.Mock(return_value=done)
        self.advance(state, complete, self.NEW)
        task = state["tasks"]["7"]
        self.assertEqual((task["stage"], task["completionCheck"]), ("complete", done))
        self.assertEqual(task["securityReview"]["base"], self.OLD)       # the review is the one that was made
        self.assertEqual(state["stages"]["7/security"], ["s1"])          # and nothing was dispatched for the base
        calls = complete.call_count
        self.advance(state, complete, self.NEW)
        self.assertEqual(complete.call_count, calls)                     # finished again: not measured every pass

    def test_a_task_the_principal_review_does_not_cover_waits_for_the_review_on_the_new_base_at_no_seat_and_no_turn(self):
        state = self.state()
        state["tasks"]["7"].pop("completionBase")
        owed = dict(next="review-task-security", head=self.HEAD, pr=12)
        complete = unittest.mock.Mock(return_value=owed)
        said = self.advance(state, complete, self.OLD, covered=False)
        complete.assert_not_called()                        # the base has not moved: Ready, waiting for its train
        said = self.advance(state, complete, self.NEW, covered=False)
        task = state["tasks"]["7"]
        self.assertEqual((task["stage"], task["completionCheck"], task["completionBase"]), ("verify-task-completion", owed, self.NEW))
        self.assertIn("its completion waits for the security review on that base", said)
        self.assertFalse({"gateCorrection", "correction", "ownerDecision"} & set(task))
        from kit.runtime import task_security
        packet = dict(issue=7, pr=12, head=self.HEAD, base=self.NEW)
        action = task_security.admit_security(state, 7, "security", "security/e2", 1, packet=packet, evidence="e2")
        self.assertEqual((action["baseMove"], action["reviewBase"]), (dict(review="s1", base=self.OLD), self.NEW))

    def test_a_changed_head_owes_its_review_again(self):
        state = self.state("verify-task-completion", dict(next="complete", head=self.HEAD, pr=12, status="Ready"))
        state["tasks"]["7"]["publication"] = dict(pr=12, head="e"*40)
        owed = dict(next="review-task-security", head="e"*40, pr=12)
        complete = unittest.mock.Mock(return_value=owed)
        self.advance(state, complete, self.NEW)
        self.assertEqual(state["tasks"]["7"]["completionCheck"], owed)
        self.assertEqual(state["tasks"]["7"]["stage"], "verify-task-completion")


class CompletionWaitsWithNoEnder(unittest.TestCase):
    """A published Task whose completion check keeps giving an answer nothing ends (audit S19), and Task #340: one
    sentence of a superseded QA report that fails the provenance check outside the current report. The process's own
    gate pass every minute, with nobody acting."""

    def setUp(self):
        from kit.runtime import gate_findings
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.gates, self.storage, self.head = gate_findings, Path(temp.name) / "head.pr-evidence", "a" * 40
        self.task = dict(stage="verify-task-completion", active=None, artifact="dev", prReceipt="handoff",
                         publication=dict(pr=656, head=self.head))
        self.state = dict(project="r", epoch=1, tasks={"340": self.task}, actions=dict(dev=dict(head=self.head)), stages={})

    def passes(self, result, minutes, seen=None):
        """Run the gate pass once a minute; the first journal change, and the minute it came."""
        seen = {} if seen is None else seen
        for minute in range(minutes):
            changes = self.gates.route(dict(slug="o/r"), self.state, 340, self.storage, result, reran=set())
            if changes is None:
                changes = self.gates.stalled(self.state, 340, self.storage, result, seen, minute * 60)
            if changes:
                return changes, minute
        return None, minutes

    def test_checks_that_never_finish_a_status_and_criteria_that_never_reconcile_are_decided_at_the_bound(self):
        for result, gate, said in (
                (dict(next="await-task-checks", head=self.head, checks=[], rollup=None), "checks", "no check has reported"),
                (dict(next="await-task-checks", head=self.head, checks=["validate"]), "checks", "have not finished: validate"),
                (dict(next="reconcile-task-status", head=self.head, status="Todo"), "delivery-check", "status of the Task is Todo"),
                (dict(next="reconcile-task-criteria", head=self.head), "criteria", "differ from the criteria of its QA report")):
            with self.subTest(result["next"], checks=result.get("checks")):
                changes, minute = self.passes(result, 300)
                self.assertIsNotNone(changes, "five hours of passes and the wait never ended")
                self.assertEqual((changes["stage"], changes["gateDecision"]["gate"], minute),
                                 ("adjudicate-delivery-gate", gate, self.gates.WAIT_BOUND // 60))
                self.assertIn(said, changes["gateDecision"]["reason"])
        moving, seen = dict(next="await-task-checks", head=self.head, checks=["validate"]), {}
        self.assertEqual(self.passes(moving, 50, seen)[0], None)
        self.assertEqual(self.passes(dict(moving, checks=["build"]), 50, seen)[0], None, "a wait that changes starts its bound again")

    def test_a_head_its_code_reviewer_never_reviews_is_decided_once_both_requests_went_unanswered(self):
        from kit.runtime import review_threads
        result, heard, asked, decided = dict(next="resolve-task-gates", head=self.head, failed=["reviewed"]), [], None, None
        for minute in range(300):
            asked = review_threads.ask_review(asked, self.head, minute * 60, lambda: "reviewer[bot]", heard.append, "Task #340: PR #656")
            decided = self.gates.stalled(self.state, 340, self.storage, result, {}, minute * 60)
            self.task["reviewAsked"] = asked
            if decided:
                break
        self.assertIsNotNone(decided, "Ready stayed held for five hours with nobody to end it")
        self.assertEqual((asked["count"], minute), (2, 2 * review_threads.REVIEW_WAIT // 60 + 1))
        self.assertEqual(decided["stage"], "adjudicate-delivery-gate")
        self.assertIn("reviewed (the code reviewer gave no review of this head after 2 requests)", decided["gateDecision"]["reason"])
        self.assertEqual(len([line for line in heard if "requested it" in line]), 2)
        self.task["reviewAsked"] = dict(asked, head="b" * 40)
        self.assertIsNone(self.gates.stalled(self.state, 340, self.storage, result, {}, 10 ** 6), "another head is asked afresh")

    def test_a_failed_sentence_outside_the_qa_report_goes_to_the_architect_at_once_and_is_decided_when_it_fails_again(self):
        import json
        body = "## Summary\n\nCloses #340\n\n## QA matrix\n\nOld report. Both trees are %s.\n\nCurrent report.\n" % ("e" * 40)
        start = body.index("e" * 40)
        claim = dict(id="C47", kind="sha", role="other", text="e" * 40, sentence="Both trees are %s." % ("e" * 40), line=7,
                     start=start, end=start + 40, verdict="FAILED", reason="no such commit")
        packet = dict(pull=dict(body=body), provenance=dict(exit=2, claims=[claim, dict(claim, id="C1", verdict="VERIFIED")]))
        result = dict(next="resolve-task-gates", head=self.head, failed=["provenance"],
                      evidence=save_bytes(self.storage, canonical(packet)))
        changes, minute = self.passes(result, 300)
        self.assertEqual((minute, changes["stage"]), (0, "completion"), "it has an owner in the first pass, not after the stall bound")
        finding = json.loads(self.gates.read_plan(self.storage, changes["rechecks"]["completion"]))
        self.assertEqual((finding["gate"], [row["id"] for row in finding["claims"]], finding["claims"][0]["where"],
                          finding["claims"][0]["reason"]), ("provenance", ["C47"], 'line 7, under "## QA matrix"', "no such commit"))
        self.assertIn("outside the current QA report", finding["instruction"])
        # The architect handed off again, the head was published again, and the same sentence is still there.
        self.task.update(provenanceReturned=changes["provenanceReturned"], rechecks={})
        again, minute = self.passes(result, 300)
        self.assertEqual((minute, again["stage"], again["gateDecision"]["gate"]), (0, "adjudicate-delivery-gate", "provenance"))
        self.assertEqual(again["gateDecision"]["attempts"][0], changes["rechecks"]["completion"])
        self.assertIn("the same sentence failed the provenance check again after its correction", again["gateDecision"]["reason"])
        self.assertNotIn("rechecks", again, "no third lap")


class FilesHeldByATaskThatEditsNothing(unittest.TestCase):
    """Audit S18: a Task waits for files whose holder is at a stage the process carries on a delivered head, for as
    long as that stage lasts."""

    def test_a_holder_whose_head_is_delivered_or_that_waits_on_other_tasks_holds_no_files(self):
        from kit.runtime import admission
        files = dict(launchAdmission=dict(writeFiles=["apps/a.ts"], hotFiles=[]))
        for stage in ("publish-task-pr", "verify-task-completion", "await-split-delivery", "adjudicate-delivery-gate"):
            with self.subTest(stage):
                state = dict(tasks={"1": dict(files, stage=stage, active=None), "2": dict(files, stage="development")},
                             landedTasks={}, actions={}, fileWaits={}, issueTeams={})
                try:
                    for hour in range(5):
                        admission.claim_conflict(state, 2)
                except admission.FilesHeld as held:
                    self.fail("Task #2 waits as long as #1 sits at %s: %s" % (stage, held))
        for holder in (dict(files, stage="verify-task-completion", active="turn"), dict(files, stage="development"),
                       dict(files, stage="recover-development")):
            # a claim holds only while a turn writes: the turn of a Task in (recovery of) development is out
            turns = {"t": dict(issue=1, stage=holder["stage"], status="sent")} if holder["stage"] != "verify-task-completion" else {}
            state = dict(tasks={"1": holder, "2": dict(files, stage="development")}, landedTasks={}, actions=turns, fileWaits={},
                         issueTeams={})
            with self.assertRaises(admission.FilesHeld, msg="a Task whose work is out or being recovered keeps its files"):
                admission.claim_conflict(state, 2)


class NotReadyOnAHeadTheProcessDidNotPublish(unittest.TestCase):
    """Audit S20: a finished Task whose branch another writer moved. The hourly review judges the head as it is and
    says Not Ready; that head is no stage's, so nothing was routed and the Task stayed finished and Not Ready."""

    def test_the_verdict_is_decided_instead_of_leaving_the_task_finished_with_nobody_to_act(self):
        from kit.runtime.delivery_publish import route_rejected_delivery
        from kit.runtime.plans import read_plan
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        storage = Path(temp.name) / "head.pr-evidence"
        task = dict(stage="complete", active=None, artifact="dev", publication=dict(pr=42, head="a" * 40))
        state = dict(tasks={"12": task}, actions=dict(dev=dict(head="a" * 40)), issueTeams={})
        receipt = dict(issue=12, pr=42, head="b" * 40, action="review", assessment="x", status="Not Ready")
        assessment = dict(criteria=[dict(criterion="It works.", result="failed", evidence="e")])
        for hour in range(5):
            route_rejected_delivery(state, receipt, assessment, storage)
        self.assertEqual(task["stage"], "adjudicate-delivery-gate", "five hours on, the Task is still finished and Not Ready")
        decided = task["gateDecision"]
        self.assertEqual((decided["gate"], decided["head"], decided["receipt"]), ("delivery-review", "b" * 40, "review"))
        self.assertIn("is not the head aaaaaaaaaaaa the process published", decided["reason"])
        self.assertEqual(__import__("json").loads(read_plan(storage, decided["digest"]))["published"], "a" * 40)
        late = dict(stage="complete", active=None, artifact="dev", publication=dict(pr=42, head="a" * 40))
        state = dict(tasks={"12": late}, actions=dict(dev=dict(head="a" * 40), old=dict(issue=12, stage="development", head="b" * 40)))
        route_rejected_delivery(state, receipt, assessment, storage)
        self.assertEqual(late["stage"], "complete", "a late verdict on a head the Task itself delivered earlier is not a moved branch")
        own = dict(stage="complete", active=None, artifact="dev", publication=dict(pr=42, head="b" * 40))
        state = dict(tasks={"12": own}, actions=dict(dev=dict(head="b" * 40)), issueTeams={}, stages={})
        route_rejected_delivery(state, receipt, assessment, storage)
        self.assertEqual(own["stage"], "development", "a Not Ready on the published head goes to its developer as before")


class SessionThatWouldNotClose(unittest.TestCase):
    """Audit S26: a developer idle past its reminders whose session did not close when the process closed it. The
    turn was marked closed in the journal, so the developer was never looked at again and its refill never saw an exit."""

    def test_the_session_is_closed_again_each_pass_until_it_is_gone(self):
        from kit.runtime import idle_worker
        from kit.runtime.worker_receipts import action_area
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cfg = dict(machine="m", project="r", worktree=temp.name, checkoutRoot=temp.name, witness=str(Path(temp.name) / "head"))
        store, key = MemoryStore(), K[0]
        store.state.update(project="r", owner=dict(machine="m", terminal="director"), epoch=1, tasks={"7": dict(stage="development", active=key)})
        store.state["actions"][key] = dict(id=key, issue=7, stage="development", status="acknowledged", epoch=1, ordinal=1,
                                             cause="c", terminal="t9", acknowledgedAt=1000)
        store.state["stages"]["7/development"] = [key]
        area = action_area(cfg, key)
        (area / "grant").mkdir(parents=True)
        (area / "outbox").mkdir()
        (area / "grant/hosted-interactive").touch()
        live = dict(state="live", address="t9", status=dict(state="idle"), status_ms=1000_000)
        open_session, kills = [True], []

        def kill(argv, **kw):
            kills.append(argv)
            if len(kills) >= 3:     # the first two closes fail
                open_session[0] = False
        with unittest.mock.patch.object(idle_worker, "terminal_identity", lambda state, key: (key, None)):
            for minute in range(1, 41):
                idle_worker.attend(cfg, store, area, key, clock=lambda: 1000 + 60 * minute, send=lambda *a: None, run=kill,
                                   read=lambda *a: live if open_session[0] else None)
        self.assertFalse(open_session[0], "the session is still open forty minutes on and nothing looks at it")
        self.assertEqual((len(kills), kills[0]), (3, ["hc", "kill", "t9"]))
        self.assertTrue(store.state["actions"][key]["idleClosed"])



def dispatch_development(state, issue=31):
    """The development dispatch as the broker authorizes it, for a lead or for the process."""
    from kit.runtime.workflow import authorize_stage
    return authorize_stage(state, issue, "development", 1)


class CorrectionResumedAfterItsDeveloperReferredIt(unittest.TestCase):
    """Task #339 as it stood: a gate correction its developer referred, the Governor's ruling to resume it, and the
    same correction owed again. Its lead dispatched development twice and was answered with the turn that had
    stopped; nobody was sent and the seat went after fifteen idle minutes."""

    def test_the_dispatch_of_the_resumed_correction_sends_a_developer_and_is_one_turn_however_often_it_is_asked(self):
        from kit.runtime import owner_stop
        from kit.runtime.dispatch import acknowledge, new_state
        from kit.runtime.workflow import finish_stage
        from test_owner_stop import HEAD, delivered
        state = new_state("project")
        state["epoch"] = 1
        task = delivered(state)
        digest = "d" * 64
        task.update(stage="development", correction=digest, gateCorrection=dict(digest=digest, head=HEAD), active=None)
        stopped = dispatch_development(state)
        acknowledge(state, stopped["id"], 1, "t2")
        finish_stage(state, 31, stopped["id"], 1, "referred-to-owner")
        owner_stop.forward_or_park(state, 31, task, 100)
        owner_stop.resume(state, 31, task, grant=1)
        self.assertEqual((task["stage"], task["correction"], task["ownerReopened"]), ("development", digest, [stopped["id"]]))
        # Passes with nobody acting but the dispatch the step names: the lead's, or the process's for an idle lead.
        sent = [dispatch_development(state) for _ in range(3)]
        self.assertEqual(len({turn["id"] for turn in sent}), 1)
        self.assertNotEqual(sent[0]["id"], stopped["id"])
        self.assertEqual((sent[0]["status"], sent[0]["cause"], sent[0]["ordinal"], task["active"]),
                         ("reserved", "correction/" + digest, stopped["ordinal"] + 1, sent[0]["id"]))
        self.assertEqual((stopped["status"], stopped["disposition"]), ("settled", "referred-to-owner"))
        # Referred again and resumed again, it takes one more turn: each resume is followed by exactly one.
        acknowledge(state, sent[0]["id"], 1, "t3")
        finish_stage(state, 31, sent[0]["id"], 1, "referred-to-owner")
        owner_stop.forward_or_park(state, 31, task, 200)
        owner_stop.resume(state, 31, task, grant=1)
        third = dispatch_development(state)
        self.assertEqual((third["status"], third["id"] in (stopped["id"], sent[0]["id"])), ("reserved", False))


class ScopeDecisionItsLeadLeftUnmade(unittest.TestCase):
    """Task #341 as it stood: a developer's correction needed files outside the plan, the process refused its handoff
    as the lead's plan scope decision, and the lead's fifteen idle minutes were counted from the developer's start. The
    seat yielded a minute after the step became the lead's, the lead was never told, the decision was unmade, and the
    stage was to be given to another developer who would meet the same refusal."""

    LEAD, DEV, PLAN_TEXT = "1" * 64, "2" * 64, "# Plan\n## Criterion 1\nIt works. Build it.\n## Scope\n- `app/gate.ts`\n"
    FILES = ["app/offline/queue.ts", "app/offline/sync.ts", "app/offline/db.test.ts"]
    START = 100_000

    def setUp(self):
        import json
        from kit.runtime.scope_amendment import MARK
        from kit.runtime.worker_receipts import action_area
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.cfg = dict(machine="m", project="r", worktree="/w", checkoutRoot=str(root), witness=str(root / "head"),
                        governorEvidence=str(root / "evidence"), targets=dict(convergence=dict(harness="claude", model="opus")))
        plan = save_bytes(root / "head.plans", self.PLAN_TEXT.encode())
        # The refusal's wording was cut inside the last path; the developer's referral names every file.
        cut = MARK + ", ".join(self.FILES)[:-9]
        refused = self.START + 900
        lead = dict(id=self.LEAD, issue=341, stage="issue-team", status="acknowledged", epoch=1, terminal="t2", acknowledgedAt=50)
        dev = dict(id=self.DEV, issue=341, stage="development", status="acknowledged", epoch=1, terminal="t3", plan=plan,
                   ordinal=1, reservedAt=self.START - 60, acknowledgedAt=self.START, head="h" * 40,
                   receiptRefusal=dict(reason=cut, count=3, at=refused),
                   scopeRefusal=dict(reason=cut, files=[name.strip() for name in cut[len(MARK):].split(", ")]))
        self.store = MemoryStore()
        self.store.state.update(
            project="r", epoch=1, owner=dict(machine="m", terminal="d"), actions={self.LEAD: lead, self.DEV: dev},
            issueTeams={"341": self.LEAD}, stages={"341/development": [self.DEV]}, landedTasks={},
            tasks={"341": dict(stage="development", active=self.DEV, approvedPlan=plan, criteria=["It works."], slotEpoch=1,
                               resources=dict(files=["app/gate.ts"], sql=False, heavy=False))})
        area = action_area(self.cfg, self.DEV) / "outbox"
        area.mkdir(parents=True)
        (area / "referral.json").write_text(json.dumps({"class": "scope", "files": self.FILES, "reason": "Thread 5 is right."}))
        self.lead_area = root / "lead"
        (self.lead_area / "outbox").mkdir(parents=True)
        (self.lead_area / "grant/team-replies").mkdir(parents=True)
        self.channel = __import__("types").SimpleNamespace(cfg=self.cfg, enabled=lambda: True, store=self.store)
        self.refused, self.said = refused, []

    def minute(self, now):
        from kit.runtime import seat_yield
        state = self.store.read()[1]
        lead = state["actions"][self.LEAD]
        idle = dict(state="live", address="t2", status=dict(state="idle"), status_ms=(self.START - 30) * 1000)
        with unittest.mock.patch("kit.runtime.herdr.worker_launch_parent", return_value=None):
            return seat_yield.yield_idle_seat(self.channel, self.lead_area, state, lead, clock=lambda: now,
                                              observe=lambda *a: idle, close=lambda *a: None, out=self.said.append)

    def govern(self, choice, now):
        import json
        from kit.runtime import stop_rulings
        seen = []

        def evaluate(case):
            seen.append(dict(json.loads(case["evidence"]), options=case["options"]))
            return dict(ruling=dict(case, actor="claude-governor", model="opus", indeterminate=False, choice=choice,
                                    criterion=case["criteria"][0], nextActor="developer", closure="The criteria need them."),
                        signature="signed")

        build = lambda *args, **more: stop_rulings.case(*args, **dict(more, words=lambda cfg, key: "{}", load=lambda action: {}))
        with unittest.mock.patch("builtins.print"):
            stop_rulings.rule(self.cfg, self.store, unittest.mock.Mock(), evaluate=evaluate, clock=lambda: now, build=build)
        return seen

    def test_the_lead_has_its_own_fifteen_minutes_and_then_the_governor_decides_the_scope(self):
        from kit.runtime import container_watch, seat_yield
        state = self.store.read()[1]
        step = seat_yield.idle_step(self.channel, state, state["actions"][self.LEAD])
        self.assertIn("process-director amend-plan-scope 341 --add app/offline/queue.ts", step, "the step names the command and files")
        self.assertIsNone(container_watch.end(state, state["actions"][self.DEV], self.refused + 60),
                          "the stage is not given again while the decision is open")
        # The developer worked fifteen minutes before its handoff was refused: none of that is the lead's idle time.
        # Nor is any time before the step was delivered to the lead: until then the seat is not judged at all.
        self.assertFalse(self.minute(self.refused + 5000), "a lead that was never told its step keeps its seat")
        told = self.refused + 60
        self.store.state["actions"][self.LEAD]["idleReminders"] = dict(step=hashlib.sha256(step.encode()).hexdigest()[:16],
                                                                      count=1, at=told, first=told)
        for now in range(told + 60, told + 900, 60):
            self.assertFalse(self.minute(now), "the seat is not given up before the lead had its bound")
        self.assertTrue(self.minute(told + 900))
        state = self.store.read()[1]
        task, own = state["tasks"]["341"], state["tasks"]["341"]["ownerDecision"]
        self.assertEqual((task["stage"], task["active"], task.get("seatYields"), own["scope"]),
                         ("owner-decision", None, None, self.FILES), "the decision is not yielded with: it goes to the Governor")
        self.assertEqual([(state["actions"][key]["status"], state["actions"][key]["disposition"]) for key in (self.DEV, self.LEAD)],
                         [("settled", "interrupted"), ("settled", "owner-decision")])
        self.assertIn("the Governor can grant the scope", self.said[0])
        seen = self.govern("grant-plan-scope", self.refused + 1000)
        self.assertEqual((seen[0]["options"][0], seen[0]["scopeRequest"]["files"], seen[0]["scopeRequest"]["reason"]),
                         ("grant-plan-scope", self.FILES, "Thread 5 is right."))
        task = self.store.read()[1]["tasks"]["341"]
        self.assertEqual((task["stage"], "ownerDecision" in task, "approvedPlan" in task, task["resources"]["files"]),
                         ("plan", False, False, sorted(["app/gate.ts", *self.FILES])), "the Task is at plan for its successor")
        self.assertEqual((task["scopeAmendments"][0]["files"], task["scopeAmendments"][0]["handoff"]), (self.FILES, self.DEV))

    def test_a_plan_the_governor_widened_as_often_as_it_may_stands_and_the_next_developer_is_told_so_instead_of_a_stop(self):
        from kit.runtime import referral, scope_amendment
        state = self.store.state
        state["actions"][self.LEAD].update(status="settled", disposition="interrupted", seatYield=dict(step="s", at=self.refused + 60))
        state["actions"][self.DEV]["idleClosed"] = dict(at=self.refused + 100, containerGone=True, terminal="t3", reminders=0)
        state["tasks"]["341"].update(slotWait=self.refused + 60, slotYielded=self.refused + 60,
                                     scopeAmendments=[dict(files=["x%d.ts" % n], governor="case", at=1) for n in range(referral.CASES)])
        write = lambda store, snapshot, enabled, key, task, change: change(store.state, store.state["tasks"][key]) or True
        self.assertTrue(scope_amendment.sweep(self.cfg, self.store, self.store.read()[1], lambda: True, write=write,
                                              clock=lambda: self.refused + 200, out=self.said.append))
        task = self.store.state["tasks"]["341"]
        self.assertEqual((task["stage"], task.get("active"), "ownerDecision" in task, task["scopeDeclined"]),
                         ("development", None, False, sorted(self.FILES)))
        self.assertEqual(self.store.state["actions"][self.DEV]["status"], "settled")
        self.assertEqual(self.store.state["actions"][self.DEV]["scopeKept"]["files"], self.FILES)

    def test_a_lead_that_already_gave_up_its_seat_leaves_the_decision_to_the_governor_and_a_ruling_without_the_files_ends_it(self):
        from kit.runtime import referral, scope_amendment
        from kit.runtime.dispatch import Refused
        state = self.store.state
        state["actions"][self.LEAD].update(status="settled", disposition="interrupted", seatYield=dict(step="s", at=self.refused + 60))
        state["actions"][self.DEV]["idleClosed"] = dict(at=self.refused + 100, containerGone=True, terminal="t3", reminders=0)
        state["tasks"]["341"].update(slotWait=self.refused + 60, slotYielded=self.refused + 60)
        write = lambda store, snapshot, enabled, key, task, change: change(store.state, store.state["tasks"][key]) or True
        self.assertTrue(scope_amendment.sweep(self.cfg, self.store, self.store.read()[1], lambda: True, write=write,
                                              clock=lambda: self.refused + 200, out=self.said.append))
        task = self.store.state["tasks"]["341"]
        self.assertEqual((task["stage"], task["ownerDecision"]["scope"], self.store.state["actions"][self.DEV]["status"]),
                         ("owner-decision", self.FILES, "settled"))
        self.assertIn("the stage is not given again meanwhile", self.said[0])
        self.govern("resume-with-turns", self.refused + 300)
        task = self.store.read()[1]["tasks"]["341"]
        self.assertEqual((task["stage"], task["scopeDeclined"]), ("development", sorted(self.FILES)))
        # The next developer that refers the same files is not sent to a lead again: its referral goes through.
        state = self.store.read()[1]
        again = dict(id="3" * 64, issue=341, stage="development", status="acknowledged", epoch=1, plan=task["approvedPlan"])
        state["tasks"]["341"]["active"] = again["id"]
        said = {"class": "scope", "files": self.FILES, "reason": "Still thread 5."}
        referral.lead_decides(self.cfg, state, again, dict(target="referred-to-owner"), read=lambda cfg, key: said)
        with self.assertRaises(Refused):
            referral.lead_decides(self.cfg, state, again, dict(target="referred-to-owner"),
                                  read=lambda cfg, key: dict(said, files=["app/other.ts"]))

    def test_what_the_refused_turn_had_committed_is_kept_and_given_to_the_next_developer(self):
        from kit.runtime import scope_amendment
        from kit.runtime.plans import read_plan
        from kit.runtime.worker_receipts import action_area
        checkout = action_area(self.cfg, self.DEV) / "checkout"
        git = lambda *args: subprocess.run(["git", "-C", str(checkout), "-c", "user.name=D", "-c", "user.email=d@example.invalid", *args],
                                           check=True, capture_output=True, text=True).stdout.strip()
        subprocess.run(["git", "init", "-q", str(checkout)], check=True)
        git("commit", "--allow-empty", "-qm", "the head the turn was given")
        base = git("rev-parse", "HEAD")
        for name, subject in (("gate.test.ts", "test: failing stub"), ("gate.ts", "fix: threads 1-4 corrected")):
            (checkout / name).write_text(subject + "\n")
            git("add", name)
            git("commit", "-qm", subject)
        head = git("rev-parse", "HEAD")
        state = self.store.state
        state["actions"][self.DEV]["inputHead"] = base
        state["actions"][self.LEAD].update(status="settled", disposition="interrupted", seatYield=dict(step="s", at=self.refused + 60))
        write = lambda store, snapshot, enabled, key, task, change: change(store.state, store.state["tasks"][key]) or True
        self.assertTrue(scope_amendment.sweep(self.cfg, self.store, self.store.read()[1], lambda: True, write=write,
                                              clock=lambda: self.refused + 200, out=self.said.append))
        task = self.store.state["tasks"]["341"]
        kept = task["carriedWork"]
        self.assertEqual((kept["turn"], kept["base"], kept["head"], [line.split(" ", 1)[1] for line in kept["commits"]]),
                         (self.DEV, base, head, ["test: failing stub", "fix: threads 1-4 corrected"]),
                         "the commits of the ended turn are recorded with the stop")
        self.assertIn(b"fix: threads 1-4 corrected", read_plan(Path(self.cfg["witness"]).with_suffix(".pr-evidence"), kept["patch"]))
        # The next development turn that starts on the same commit is given them; one on another start is not.
        self.assertIsNone(scope_amendment.carried_work(task, "f" * 40))
        turn = dict(id="4" * 64, issue=341, stage="development", carriedWork=scope_amendment.carried_work(task, base))
        said, packet = scope_amendment.work_brief(self.cfg, turn, dict(gate="threads", instruction="Answer thread 5."))
        self.assertIn("apply it with git am before anything else", said)
        self.assertIn("fix: threads 1-4 corrected", said)
        self.assertEqual((packet["gate"], packet["carriedWork"]["head"]), ("threads", head))
        # The patch applies on the start the next developer is given.
        fresh = checkout.parent / "fresh"
        subprocess.run(["git", "clone", "-q", str(checkout), str(fresh)], check=True)
        subprocess.run(["git", "-C", str(fresh), "reset", "-q", "--hard", base], check=True)
        subprocess.run(["git", "-C", str(fresh), "-c", "user.name=N", "-c", "user.email=n@example.invalid", "am", "-q"],
                       input=packet["carriedWork"]["patch"], text=True, check=True, capture_output=True)
        self.assertEqual(sorted(path.name for path in fresh.iterdir() if path.name != ".git"), ["gate.test.ts", "gate.ts"])


class CommitsOfATurnThatAlreadyEnded(ScopeDecisionItsLeadLeftUnmade):
    """Task #341 after its lead kept the plan: the developer could not be told to revert, its referral went through,
    the turn settled as referred and its tree was removed half an hour later with two commits in it."""

    test_the_lead_has_its_own_fifteen_minutes_and_then_the_governor_decides_the_scope = None
    test_a_lead_that_already_gave_up_its_seat_leaves_the_decision_to_the_governor_and_a_ruling_without_the_files_ends_it = None
    test_what_the_refused_turn_had_committed_is_kept_and_given_to_the_next_developer = None

    def test_they_are_kept_in_the_pass_after_it_ended_and_a_turn_with_nothing_is_looked_at_once(self):
        from kit.runtime import scope_amendment
        from kit.runtime.worker_receipts import action_area
        checkout = action_area(self.cfg, self.DEV) / "checkout"
        git = lambda *args: subprocess.run(["git", "-C", str(checkout), "-c", "user.name=D", "-c", "user.email=d@example.invalid", *args],
                                           check=True, capture_output=True, text=True).stdout.strip()
        subprocess.run(["git", "init", "-q", str(checkout)], check=True)
        git("commit", "--allow-empty", "-qm", "the head the turn was given")
        base = git("rev-parse", "HEAD")
        (checkout / "gate.ts").write_text("fixed\n")
        git("add", "gate.ts")
        git("commit", "-qm", "fix: threads 1-4 corrected")
        state = self.store.state
        turn = state["actions"][self.DEV]
        for field in ("receiptRefusal", "scopeRefusal", "head"):
            turn.pop(field)     # a turn that referred its correction delivered no head
        turn.update(status="settled", disposition="referred-to-owner", settledAt=self.refused + 300, scopeReverts=1, inputHead=base)
        state["tasks"]["341"].update(stage="owner-decision", active=None)
        write = lambda store, snapshot, enabled, key, task, change: change(store.state, store.state["tasks"][key]) or True
        keep = lambda: scope_amendment.keep_ended(self.cfg, self.store, self.store.read()[1], lambda: True, write=write,
                                                  out=self.said.append)
        self.assertTrue(keep())
        kept = self.store.state["tasks"]["341"]["carriedWork"]
        self.assertEqual((kept["turn"], kept["base"], [line.split(" ", 1)[1] for line in kept["commits"]]),
                         (self.DEV, base, ["fix: threads 1-4 corrected"]))
        self.assertIn("they are kept and given to the next developer", self.said[0])
        self.assertFalse(keep(), "kept once")
        # A turn that committed nothing, or whose tree is already gone, is looked at once and costs nothing after.
        other = dict(turn, id="5" * 64, workChecked=False)
        other.pop("workChecked")
        state["actions"][other["id"]] = other
        state["stages"]["341/development"].append(other["id"])
        self.assertTrue(keep())
        self.assertEqual((state["actions"][other["id"]]["workChecked"], self.store.state["tasks"]["341"]["carriedWork"]["turn"]),
                         (True, self.DEV), "nothing was there to keep and what was kept before stays")
        self.assertFalse(keep())

    def test_a_repair_turn_s_commits_are_kept_on_the_turn_and_go_with_the_next_repair_packet_on_that_head(self):
        """PRs #461 and #432: repair turns of an existing pull request that referred and delivered no head. Such a
        pull request may have no Task record, so nothing looked at what the turn had committed."""
        import json
        from kit.runtime import scope_amendment
        from kit.runtime.authority import canonical
        from kit.runtime.worker_receipts import action_area
        first, second = "6" * 64, "7" * 64
        checkout = action_area(self.cfg, first) / "checkout"
        git = lambda *args: subprocess.run(["git", "-C", str(checkout), "-c", "user.name=D", "-c", "user.email=d@example.invalid", *args],
                                           check=True, capture_output=True, text=True).stdout.strip()
        checkout.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(checkout)], check=True)
        git("commit", "--allow-empty", "-qm", "the pull request head")
        base = git("rev-parse", "HEAD")
        (checkout / "push.ts").write_text("ordered\n")
        git("add", "push.ts")
        git("commit", "-qm", "fix: order the registration")
        state = self.store.state
        state["actions"][first] = dict(id=first, issue=451, stage="development", status="settled", epoch=1, repairPr=461,
                                       disposition="referred-to-owner", inputHead=base, settledAt=self.START)
        state["stages"]["451/development"] = [first]
        keep = lambda: scope_amendment.keep_repairs(self.cfg, self.store, self.store.read()[1], lambda: True, out=self.said.append)
        self.assertTrue(keep())
        turn = self.store.state["actions"][first]
        self.assertEqual((turn["workChecked"], turn["keptWork"]["base"], len(turn["keptWork"]["commits"])), (True, base, 1))
        self.assertIn("PR #461 of Task #451: the repair turn " + first[:12], self.said[-1])
        self.assertFalse(keep(), "looked at once")
        packet = canonical(dict(ciFailure="x", files=["push.ts"]))
        follows = dict(id=second, issue=451, stage="development", status="reserved", epoch=1, repairPr=461, inputHead=base)
        given = json.loads(scope_amendment.repair_packet(self.cfg, self.store.state, follows, packet))
        self.assertEqual((given["ciFailure"], given["carriedWork"]["base"]), ("x", base))
        self.assertIn("fix: order the registration", given["carriedWork"]["patch"])
        self.assertRegex(given["carriedWork"]["note"], r"before its turn ended without delivering them: \w+ fix: order the registration\..*"
                                                       r"carriedWork\.patch in this packet.*git am")
        # a repair that starts on another head, or on another pull request, gets its packet as it was
        for other in (dict(follows, inputHead="9" * 40), dict(follows, repairPr=462)):
            self.assertEqual(scope_amendment.repair_packet(self.cfg, self.store.state, other, packet), packet)

    def test_a_lead_that_keeps_the_plan_keeps_the_commits_and_the_next_developer_is_told_what_was_refused(self):
        from kit.runtime import scope_amendment
        from kit.runtime.worker_receipts import action_area
        checkout = action_area(self.cfg, self.DEV) / "checkout"
        git = lambda *args: subprocess.run(["git", "-C", str(checkout), "-c", "user.name=D", "-c", "user.email=d@example.invalid", *args],
                                           check=True, capture_output=True, text=True).stdout.strip()
        subprocess.run(["git", "init", "-q", str(checkout)], check=True)
        git("commit", "--allow-empty", "-qm", "the head the turn was given")
        base = git("rev-parse", "HEAD")
        (checkout / "gate.ts").write_text("fixed\n")
        git("add", "gate.ts")
        git("commit", "-qm", "fix: threads 1-4 corrected")
        state = self.store.state
        state["actions"][self.DEV]["inputHead"] = base
        state["actions"][self.DEV].pop("terminal", None)
        heard = __import__("io").StringIO()
        asked = dict(revert=True, reason="the queue is another Task's work")
        with contextlib.redirect_stderr(heard), unittest.mock.patch.object(scope_amendment, "read_decision", return_value=asked):
            result = scope_amendment.decide(self.channel, None, state, state["actions"][self.LEAD], dict(id="p" * 64))
        self.assertEqual((result["next"], result["told"]), ("await-developer-handoff", False))
        task, turn = self.store.state["tasks"]["341"], self.store.state["actions"][self.DEV]
        self.assertEqual((task["carriedWork"]["turn"], task["carriedWork"]["base"]), (self.DEV, base),
                         "what it had committed is kept although it could not be told")
        self.assertEqual(turn["scopeKept"]["reason"], "the queue is another Task's work")
        # The developer that follows is told the files, the decision and the Question, and how to go on.
        self.store.state.setdefault("productQuestions", {})["q"] = dict(issue=341, status="filed", number=700)
        after = dict(id="6" * 64, issue=341, stage="development", carriedWork=task["carriedWork"])
        said = scope_amendment.scope_history(self.cfg, self.store.state, after)
        for words in (", ".join(turn["scopeKept"]["files"]), "The Task's lead kept the plan as approved: the queue is another Task's work",
                      "Product Question #700", "take those changes out again", "write referral.json naming them"):
            self.assertIn(words, said)
        self.assertTrue(turn["scopeKept"]["files"])
        # A Task nobody was refused on says nothing, and files a later decision granted are no longer named.
        self.assertEqual(scope_amendment.scope_history(self.cfg, dict(self.store.state, stages={}), after), "")
        task["scopeAmendments"] = [dict(files=list(turn["scopeKept"]["files"]))]
        self.assertEqual(scope_amendment.scope_history(self.cfg, self.store.state, after), "")


class StepItsLeadWasToldAndLeftUndone(unittest.TestCase):
    """A seated lead that owes a step only it can take, checked minute by minute as the process does: the seat is
    judged first, then the reminder. The seat is never given to the queue with the step owed and nobody sent."""

    DECISION = "resolve-existing-pr-verification: read it, correct what it names or report it as a blocker"

    def test_its_idle_time_starts_when_the_step_is_delivered_and_at_the_bound_the_governor_has_it(self):
        from kit.runtime import issue_team, seat_yield
        from test_seat_yield import Store, seated
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        area = Path(temp.name)
        (area / "outbox").mkdir()
        (area / "grant/team-replies").mkdir(parents=True)
        store = Store(seated())
        # The worker's turn ended long ago and the lead has sat still since: none of that is counted before it is told.
        channel = __import__("types").SimpleNamespace(cfg=dict(worktree="/w"), enabled=lambda: True, store=store)
        said, sent, start = [], [], 50_000
        still = dict(state="live", address="t2", status=dict(state="idle"), status_ms=(start - 5000) * 1000)

        def minute(now):
            state = store.read()[1]
            lead = state["actions"]["lead"]
            with unittest.mock.patch.object(issue_team, "owed_step", return_value=self.DECISION), \
                    unittest.mock.patch.object(issue_team, "team_status", return_value=dict(
                        selfStage=False, nextAction=dict(next="resolve-existing-pr-verification"))), \
                    unittest.mock.patch.object(seat_yield, "idle_step", return_value=self.DECISION), \
                    unittest.mock.patch.object(issue_team, "worker_launch_parent", return_value=None), \
                    unittest.mock.patch("kit.runtime.herdr.worker_launch_parent", return_value=None):
                if seat_yield.yield_idle_seat(channel, area, state, lead, clock=lambda: now, observe=lambda *a: still,
                                              close=lambda *a: None, out=said.append):
                    return "seat judged"
                if issue_team.send_owed_dispatch(channel, area, state, lead, clock=lambda: now, observe=lambda *a: still):
                    return "sent"
                return "told" if issue_team.remind_idle_lead(channel, area, state, lead, clock=lambda: now, observe=lambda *a: still,
                                                             send=lambda *a: sent.append(a)) else None

        self.assertEqual(minute(start), "told", "the step is delivered in the first check, and nothing is judged before")
        self.assertIn("waits on you: " + self.DECISION, sent[0][1])
        first = store.state["actions"]["lead"]["idleReminders"]["first"]
        seen = [minute(now) for now in range(start + 60, start + seat_yield.IDLE_AFTER, 60)]
        self.assertEqual(set(seen) - {None, "told"}, set(), "nothing is taken from the lead inside its bound")
        self.assertEqual(store.state["actions"]["lead"]["idleReminders"]["first"], first, "a second reminder restarts no clock")
        store.state["tasks"]["7"]["idleReplacements"] = {store.state["tasks"]["7"]["stage"]: seat_yield.IDLE_REPLACEMENTS}
        self.assertEqual(minute(first + seat_yield.IDLE_AFTER), "seat judged")
        task, lead = store.state["tasks"]["7"], store.state["actions"]["lead"]
        self.assertEqual((task["stage"], "slotWait" in task, lead["disposition"]), ("owner-decision", False, "owner-decision"))
        self.assertIn("its lead was told this step and left it undone for 15 idle minutes", task["ownerDecision"]["reason"])
        self.assertEqual((task["ownerDecision"]["governor"], task["ownerDecision"]["ask"]), ("stop", False))
        self.assertIn("stopped for a Governor ruling: its lead lead was told its step", said[-1])


class StepThatIsOneDispatchWithItsRoleKnown(unittest.TestCase):
    """Every step that is one dispatch with its role known is sent by the process in the check where its lead is
    idle. The step and its role come from the real status of each state; only the request to the broker and the
    terminal's idleness are supplied. A step that needs the lead's judgement is not sent."""

    HEAD = "a" * 40

    def existing(self, **entry):
        from kit.runtime.dispatch import new_state
        state = new_state("o/r")
        state.update(epoch=2, owner=dict(machine="m", terminal="d"), issueTeams={"412": "lead"},
                     migrationInventory={"412": dict(next="resume-existing-pr", pr=442, head=self.HEAD, **entry)})
        state["actions"].update(
            lead=dict(id="lead", issue=412, stage="issue-team", status="acknowledged", epoch=2, terminal="t4"),
            qa=dict(id="qa", issue=412, stage="qa", status="settled", disposition="approved", epoch=2, existingPr=442,
                    inputHead=self.HEAD))
        return state

    def carried(self):
        from kit.runtime.dispatch import new_state
        from kit.runtime.workflow import finish_stage
        from test_owner_stop import delivered, referred_correction, with_lead
        state = new_state("project")
        state["epoch"] = 1
        task = delivered(state)
        action = referred_correction(state)
        finish_stage(state, 31, action["id"], 1, "referred-to-owner")
        task["scope_evidence"] = "s"
        with_lead(state)
        return state

    def sent(self, state):
        from kit.runtime import issue_team
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        area = Path(temp.name)
        (area / "outbox").mkdir()
        (area / "grant/team-replies").mkdir(parents=True)
        targets = dict(development=dict(role="developer"), qa=dict(role="qa"), conformance=dict(role="reviewer"),
                       security=dict(role="security-analyst"))
        channel = __import__("types").SimpleNamespace(cfg=dict(machine="m", worktree="/w", targets=targets), enabled=lambda: True,
                                                      broker=__import__("types").SimpleNamespace(capacity=None))
        issue = int(next(iter(state["issueTeams"])))
        lead = state["actions"][state["issueTeams"][str(issue)]]
        asked, said = [], []
        idle = dict(state="live", address=lead["terminal"], status=dict(state="idle"), status_ms=9_000_000)
        with unittest.mock.patch.object(issue_team, "member_request", side_effect=lambda c, a, s, l, packet: asked.append(packet) or dict(id="turn" + "0" * 60)), \
                unittest.mock.patch.object(issue_team, "worker_launch_parent", return_value=None), \
                unittest.mock.patch("builtins.print", side_effect=lambda *a, **k: said.append(a[0])):
            step = issue_team.owed_step(channel, state, lead)
            done = issue_team.send_owed_dispatch(channel, area, state, lead, clock=lambda: 10_000, observe=lambda *a: idle)
        return step, done, [(packet["operation"], packet["issue"], packet["role"]) for packet in asked], said

    def test_each_is_sent_by_the_process_for_an_idle_lead_and_a_decision_is_left_to_the_lead(self):
        gates = lambda *failed: dict(completionCheck=dict(next="resolve-existing-pr-gates", pr=442, head=self.HEAD, failed=list(failed)))
        refused = dict(verificationRefusal=dict(count=9, head=self.HEAD, reason="its evidence does not verify"), verifyCompletion=True,
                       completionCheck=dict(next="await-publication-verification", head=self.HEAD))
        table = [
            ("correct-existing-pr-base", self.existing(delivery=dict(mergeable="CONFLICTING")), 412, "developer"),
            ("correct-existing-pr-threads", self.existing(**gates("threads", "security")), 412, "developer"),
            ("resolve-existing-pr-gates", self.existing(**gates("security")), 412, "security-analyst"),
            ("dispatch-review-of-delivered-head", self.carried(), 31, "reviewer"),
        ]
        for kind, state, issue, role in table:
            with self.subTest(kind):
                step, done, asked, said = self.sent(state)
                self.assertTrue(step and step.startswith(kind + ": "), step)
                self.assertEqual((done, asked), (True, [("dispatch-role", issue, role)]))
                self.assertIn(f"Dispatch for #{issue} ({role}) sent by the process for its idle lead", said[-1])
        with self.subTest("a step that needs the lead's judgement"):
            step, done, asked, _ = self.sent(self.existing(**refused))
            self.assertTrue(step and step.startswith("resolve-existing-pr-verification: "), step)
            self.assertEqual((done, asked), (False, []))


class GateHeldUnderAnEarlierRelease(unittest.TestCase):
    """Task #340 as it stood: its provenance gate failed on a sentence the checker of that release could not verify,
    the gate was held and the Task stopped for the Governor seven minutes before a release that verifies the
    sentence was installed. Nothing measured the gate again: the Task stayed stopped and Governor turns were spent."""

    HEAD = "1" * 40

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.cfg = dict(machine="m", project="r", witness=str(root / "head"), governorEvidence=str(root / "evidence"),
                        targets=dict(convergence=dict(harness="claude", model="opus")))
        held = dict(gate="provenance", head=self.HEAD, digest="d" * 64, receipt="e" * 64, exhausted=[],
                    reason="delivery gates stayed failed: provenance", held="The delivery provenance gate failed")
        stop = dict(governor="stop", ask=False, noticed=True, at=50, stage="completion", resume="verify-task-completion",
                    asked="d" * 64, receipt="f" * 64, stopped="its delivery gate is held and the process has no route left",
                    reason="its delivery gate is held and the process has no route left, and the Governor decides how it goes on")
        self.store = MemoryStore()
        self.store.state.update(
            project="r", epoch=1, owner=dict(machine="m", terminal="d"), actions={}, issueTeams={}, stages={}, landedTasks={},
            tasks={"340": dict(stage="owner-decision", active=None, criteria=["It works."], gateDecision=held, ownerDecision=stop,
                               publication=dict(pr=656, head=self.HEAD),
                               completionCheck=dict(head=self.HEAD, next="resolve-task-gates", failed=["provenance"]),
                               governorRulings=[dict(stage="stop", case="stop/task/" + "d" * 64 + "/0", at=40, outage=True,
                                                     reason="governor invocation failed", ran=0)])})
        self.asked = []

    def rule(self, release, now):
        import json
        from kit.runtime import stop_rulings

        def evaluate(case):
            self.asked.append(case["action"])
            return dict(ruling=dict(case, actor="claude-governor", model="opus", indeterminate=False, choice="hold-for-process-repair",
                                    criterion=case["criteria"][0], nextActor="developer", closure="Held."), signature="signed")

        build = lambda *args, **more: stop_rulings.case(*args, **dict(more, words=lambda cfg, key: "{}", load=lambda action: {}))
        with unittest.mock.patch.object(stop_rulings, "kit_release", return_value=release), \
                unittest.mock.patch("builtins.print") as said:
            stop_rulings.rule(self.cfg, self.store, unittest.mock.Mock(), evaluate=evaluate, clock=lambda: now, build=build)
        return " ".join(str(call.args[0]) for call in said.call_args_list if call.args)

    def test_the_gate_is_measured_again_by_the_new_release_before_any_governor_turn_and_only_once(self):
        said = self.rule("release-2", 1000)
        task = self.store.read()[1]["tasks"]["340"]
        self.assertEqual((task["stage"], "gateDecision" in task, "ownerDecision" in task, self.asked, len(task["governorRulings"])),
                         ("verify-task-completion", False, False, [], 1), "the completion check has it again and no turn was spent")
        self.assertEqual((task["gateRemeasured"]["kit"], task["gateRemeasured"]["gate"]), ("release-2", "provenance"))
        self.assertIn("its held delivery gate is measured again by the kit release that runs now", said)
        # The gate fails again under this release and is held by it: now it is the Governor's, and it is not measured
        # a second time on the same release however often the stop is looked at.
        state = self.store.state
        state["tasks"]["340"].update(stage="owner-decision", gateDecision=dict(
            gate="provenance", head=self.HEAD, digest="d" * 64, receipt="e" * 64, exhausted=[], reason="again",
            held="The delivery provenance gate failed", kit="release-2"),
            ownerDecision=dict(governor="stop", ask=False, noticed=True, at=1100, stage="completion",
                               resume="verify-task-completion", asked="d" * 64, receipt="f" * 64, stopped="held", reason="held"))
        self.rule("release-2", 1200)
        task = self.store.read()[1]["tasks"]["340"]
        self.assertEqual((task["stage"], len(self.asked)), ("verify-task-completion", 1),
                         "a gate this release held goes to the Governor, whose hold is filed as debt and measures the gate again")
        # A hold the owner or the Governor chose is nobody's to measure away.
        from kit.runtime import stop_rulings
        from kit.runtime.adjudication import GATE_HELD
        for kept in (dict(ownerAnswer="hold"), dict(held=GATE_HELD[2] + ": keep it")):
            chosen = dict(stage="owner-decision", publication=dict(pr=656, head=self.HEAD),
                          gateDecision=dict(dict(gate="provenance", head=self.HEAD, held="The delivery provenance gate failed"), **kept))
            self.assertIsNone(stop_rulings.remeasure_gate({}, 340, chosen, 5, release=lambda: "release-3"))


class ProductQuestionTheGovernorRaisedOnAStop(unittest.TestCase):
    """Task #341 as it stood: the Governor ruled ask-product-question on its stop, the Question was queued with only
    its question, why it matters and its options, and the project's writer refused that body on every pass with its
    reason cut from the log. The Task waited on a Question that was never filed and no owner was asked."""

    def setUp(self):
        from kit.runtime.stop_rulings import PRODUCT
        from test_stop_rulings import harness, ruled, stopped_task
        self.cfg, self.store = harness(self, stopped_task())
        ruled(self.cfg, self.store, PRODUCT, closure="May the header change, or is it (a) kept or (b) renamed?", parent=lambda issue: 9)
        self.identity = self.store.state["tasks"]["7"]["ownerDecision"]["productQuestion"]
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store.state["owner"] = dict(self.store.state.get("owner") or {}, machine="m")
        self.binding = dict(slug="r", root=folder.name, project=dict(labels=dict(area=["profile"], stream=["stream:web"], question="question")))
        self.parent = dict(number=9, state="open", type=dict(name="Requirement"), milestone=dict(title="MVP"),
                           labels=[dict(name="stream:web"), dict(name="enhancement")])

    def writer(self, checked):
        """The registered writer itself, asked to check what it is given and create nothing."""
        from kit.runtime import debt_filing
        from test_new_issue_options import SCRIPTS

        def write(binding, identity, spec, kind, parent, row):
            with unittest.mock.patch.object(debt_filing, "registered_program", return_value=str(SCRIPTS / "new-issue.sh")):
                debt_filing.file_native(binding, identity, spec, kind, parent, row, check_only=True)
            checked.append((kind, parent, spec["milestone"], spec["labels"], spec["body"]))
            self.store.state.setdefault("filedProductQuestions", {})[
                hashlib.sha256(canonical([spec["parent"], spec["title"], spec["body"]])).hexdigest()] = dict(number=55)
            return 55
        return write

    def test_it_is_filed_under_the_tasks_requirement_with_every_section_the_writer_requires(self):
        from kit.runtime import product_questions
        checked = []
        product_questions.advance_question_filing(self.cfg, self.store, self.binding, self.identity, lambda: True,
                                                  self.writer(checked), read=lambda args: self.parent)
        kind, parent, milestone, labels, body = checked[0]
        self.assertEqual((kind, parent, milestone, labels), ("Question", 9, "MVP", ["question", "stream:web"]))
        self.assertEqual(re.findall(r"(?m)^### (.+)$", body), ["Question", "Why it matters", "Options", "Synthetic example",
                                                                 "What it blocks", "Earlier product-owner words", "Context"])
        self.assertIn("### What it blocks\n\n#7\n", body)
        self.assertIn("- Parent: #9\n- Status: Asked", body)
        row = self.store.state["productQuestions"][self.identity]
        self.assertEqual((row["status"], row["number"], row["parent"]), ("filed", 55, 9))

    def test_it_is_reserved_and_created_once_while_other_writers_keep_moving_the_journal(self):
        """As it stood after the body was completed: the placement check ran between each journal read and its write,
        the journal moved every few seconds, and eight reservations in a row were refused as out of date. Nothing was
        created and the pass ended on "Question filing needs journal reconciliation"."""
        from kit.runtime import product_questions
        from kit.runtime.dispatch import Refused
        hosted, visible, created, checked = [], [], [], []

        def moved(*_args, **_kw):
            # Another writer of this host lands while the slow measurement runs.
            self.store.tip += 1

        def prepare(*_args, **_kw):
            moved()
            return 7, {}

        def create(binding, parent, fields, body, *, kind):
            created.append(parent)
            hosted.append(dict(number=31, body=body, type=dict(name=kind), user=dict(id=7)))

        def read(args):
            return [list(visible)] if "--paginate" in args else self.parent

        def write(binding, identity, spec, kind, parent, row):
            self.writer(checked)(binding, identity, spec, kind, parent, row)   # the real writer, creating nothing
            self.store.state["filedProductQuestions"].clear()
            return product_questions.open_question(self.cfg, self.store, binding, identity, spec, lambda: True, read=read,
                                                   prepare=prepare, send=create, placement=moved)["number"]

        def advance():
            product_questions.advance_question_filing(self.cfg, self.store, self.binding, self.identity, lambda: True, write, read=read)
        # The create lands; the host does not list it yet. The pass ends there and nothing is created again.
        with self.assertRaisesRegex(Refused, "awaits a unique hosted receipt"):
            advance()
        self.assertEqual(created, [9])
        reserved = dict(self.store.state["filedProductQuestions"])
        write = lambda binding, identity, spec, kind, parent, row: product_questions.open_question(
            self.cfg, self.store, binding, identity, spec, lambda: True, read=read, prepare=prepare, send=create, placement=moved)["number"]
        visible.extend(hosted)
        advance()
        self.assertEqual(created, [9])
        self.assertEqual(list(self.store.state["filedProductQuestions"]), list(reserved))
        row = self.store.state["productQuestions"][self.identity]
        self.assertEqual((row["status"], row["number"], row["parent"]), ("filed", 31, 9))

    def test_a_reserved_question_whose_create_never_landed_is_sent_again_under_the_same_token(self):
        """A reservation is in the journal and the create failed outright: no issue carries its token. Every later
        pass used to refuse with "awaits a unique hosted receipt" and never send again."""
        from kit.runtime import product_questions
        from kit.runtime.dispatch import Refused
        visible, bodies, said = [], [], io.StringIO()

        def create(binding, parent, fields, body, *, kind):
            bodies.append(body)
            if len(bodies) == 1:
                raise Refused("Task creation needs hosted readback")

        def read(args):
            return [list(visible)] if "--paginate" in args else self.parent

        def write(binding, identity, spec, kind, parent, row):
            return product_questions.open_question(self.cfg, self.store, binding, identity, spec, lambda: True, read=read,
                                                   prepare=lambda *a, **k: (7, {}), send=create, placement=lambda *a: None)["number"]

        def advance():
            with contextlib.redirect_stderr(said):
                product_questions.advance_question_filing(self.cfg, self.store, self.binding, self.identity, lambda: True, write, read=read)
        with self.assertRaisesRegex(Refused, "needs hosted readback"):
            advance()
        for _ in range(product_questions.RESEND_AFTER - 1):
            with self.assertRaisesRegex(Refused, "awaits a unique hosted receipt"):
                advance()
            self.assertEqual(len(bodies), 1)
        # The third look-up finds none: the create goes again, with the token it was reserved under.
        with self.assertRaisesRegex(Refused, "awaits a unique hosted receipt"):
            advance()
        self.assertEqual((len(bodies), bodies[0]), (2, bodies[1]))
        # Both creates turn out to have landed. The first is the Question; the second is said once and left alone.
        visible.extend(dict(number=n, body=bodies[0], type=dict(name="Question"), user=dict(id=7)) for n in (32, 31))
        advance()
        advance()
        row = self.store.state["productQuestions"][self.identity]
        self.assertEqual((len(bodies), row["status"], row["number"]), (2, "filed", 31))
        self.assertEqual(said.getvalue().count("#32 carry the same filing and are left for the owner to close"), 1)

    def test_a_refusal_for_its_arguments_is_said_once_with_the_writers_reason_and_not_sent_again_each_pass(self):
        from kit.runtime import debt_filing, product_questions
        said, calls = [], []

        def filing(cfg, store, binding, identity, enabled, write):
            calls.append(identity)
            # The body as it was queued, without its completion: what the installed process sent on every pass.
            raw = dict(product_questions.report_for(cfg, store.state["productQuestions"][identity]), milestone="MVP", labels=["question"])
            self.writer([])(self.binding, identity, raw, "Question", 9, raw)

        def checkout(_binding):
            yield dict(root=self.binding["root"])
        service = debt_filing.DebtService(dict(self.cfg, worktree=self.binding["root"]), self.store, lambda: True, None)
        with unittest.mock.patch("kit.runtime.config.project_binding", return_value=self.binding), \
                unittest.mock.patch("kit.runtime.pull_review.review_checkout", contextlib.contextmanager(checkout)), \
                unittest.mock.patch.object(debt_filing, "advance_question_filing", filing), \
                unittest.mock.patch.object(debt_filing, "board_action_enabled", return_value=False), \
                unittest.mock.patch("builtins.print", side_effect=lambda *a, **k: said.append(" ".join(map(str, a)))):
            for _ in range(5):
                service.advance()
            self.assertEqual((len(calls), len(said)), (1, 1), said)
            self.assertIn('cannot be filed: registered product Question writer needs readback (exit 2): new-issue: body is '
                          'missing section "### Synthetic example"', said[0])
            self.assertIn("Product Question for Task #7", said[0])
            self.assertTrue(said[0].endswith("This is a defect in the process"))
            with unittest.mock.patch.object(debt_filing.time, "time", return_value=__import__("time").time() + debt_filing.QUESTION_RETRY + 1):
                service.advance()
            self.assertEqual((len(calls), len(said)), (2, 1), "tried again later, and the same reason is not said twice")


class ReceiptOfAFinishedRepair(unittest.TestCase):
    """Task #447 as it stood: its developer finished the merge of PR #454 with main, and the log said
    "Worker receipt pending 928fe175… KeyError" and then "repair requires readback of the corrected PR head". The
    first names no cause; the second was the host still reporting the old head a moment after it took the push."""

    def test_an_error_that_is_no_refusal_is_said_with_the_key_it_missed_and_its_place(self):
        from kit.runtime import worker_receipts
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cfg = dict(project="o/r", checkoutRoot=temp.name)
        action = "a" * 64
        area = Path(temp.name) / (hashlib.sha256(b"o/r").hexdigest() + "-" + action)
        (area / "outbox").mkdir(parents=True)
        (area / "outbox/settle.json").write_text("{}")

        # The real receipt path on a journal that lacks what it reads: the fault is the process's own.
        store = __import__("types").SimpleNamespace(read=lambda: (1, dict(project="o/r")))
        said = []
        with unittest.mock.patch("builtins.print", side_effect=lambda *a, **k: said.append(" ".join(map(str, a)))):
            collector = worker_receipts.ReceiptCollector(cfg, store, clock=lambda: 100)
            collector.poll()
        self.assertRegex(said[0], rf"^Worker receipt pending {action} KeyError 'actions' at worker_receipts\.py:\d+ in receive$")
        self.assertFalse([line for line in said if re.search(r"(KeyError|TypeError|ValueError|RuntimeError|OSError)$", line)], said)

    def test_the_pushed_head_is_read_again_until_the_host_reports_it(self):
        from kit.runtime import review_repair
        from kit.runtime.dispatch import Refused
        binding = dict(slug="o/r", branch="main", project={})
        action = dict(issue=447, repairPr=454, inputHead="a" * 40, head="b" * 40)
        row = lambda head: dict(pr=454, state="OPEN", head=head, branch="task-447", base="main", headRepository="o/r", baseRepository="o/r")
        for stale, outcome in ((2, "published"), (review_repair.READBACKS, "refused")):
            with self.subTest(outcome):
                reads, pushed, waited = [], [], []

                def observe(binding, issue):
                    reads.append(1)
                    # The first read is before the push; the host then reports the old head `stale` more times.
                    return dict(pulls=[row("a" * 40 if len(reads) <= 1 + stale else "b" * 40)])
                run = lambda: review_repair.publish_repair(binding, action, observe, lambda *a: pushed.append(a), wait=waited.append)
                if outcome == "published":
                    run()
                    self.assertEqual((len(pushed), len(reads), waited), (1, 4, [review_repair.READBACK_WAIT] * 2))
                else:
                    with self.assertRaisesRegex(Refused, "repair requires readback of the corrected PR head"):
                        run()
                    self.assertEqual((len(pushed), len(reads)), (1, 1 + review_repair.READBACKS))
        with self.subTest("another head after the push is refused at once"):
            heads = iter(["a" * 40, "c" * 40])
            with self.assertRaisesRegex(Refused, "readback"):
                review_repair.publish_repair(binding, action, lambda b, i: dict(pulls=[row(next(heads))]), lambda *a: None, wait=lambda s: None)


class ScopeAGovernorGrantedAnExistingPullRequest(unittest.TestCase):
    """Task #451 (existing PR #461) as it stood: the Governor granted its repair five files of the API and the
    contracts. The pull request was measured again, its record was written afresh without the grant, and the next two
    developers were held to apps/mobile, referred the same files and met a stop no ruling was left for."""

    GRANTED = ["apps/api/src/services/push.ts", "packages/contracts/src/bodies.ts"]
    CFG = dict(project="o/r")

    def setUp(self):
        import json
        import test_referral
        from kit.runtime import referral, stop_rulings
        self.state = test_referral.journal()
        self.store = test_referral.Store(self.state)
        self.asked = {"dev8": dict(test_referral.SCOPE)}
        self.read = lambda cfg, action: self.asked.get(action)
        patcher = unittest.mock.patch.object(referral, "written", self.read)
        patcher.start()
        self.addCleanup(patcher.stop)
        write = lambda store, snapshot, enabled, key, entry, change: change(self.store.state, self.store.state["migrationInventory"][key]) or True
        referral.reopen({}, self.store, self.state, lambda: True, write=write, clock=lambda: 50, read=self.read, out=lambda text: None)
        entry = self.store.state["migrationInventory"]["451"]
        packet = stop_rulings.case(dict(project="o/r"), self.store.state, 451, entry, entry["ownerDecision"], entry=True,
                                   words=lambda *a: None, load=lambda *a: None, thread=lambda *a, **k: None)
        self.row = stop_rulings.apply_entry(dict(project="o/r"), self.store, 3, 451, packet,
                                            dict(route="implement", choice="grant-plan-scope", criterion="c", closure="Needed."), 60)

    def later_turn(self, ident, at, files):
        state = self.store.state
        state["actions"][ident] = dict(id=ident, issue=451, stage="development", status="settled", disposition="referred-to-owner",
                                       repairPr=461, inputHead="4e9ed416", epoch=3, approvedRepairFiles=["apps/mobile"], reservedAt=at)
        state["stages"]["451/development"].append(ident)
        self.asked[ident] = {"class": "scope", "files": files, "reason": "Needs the server."}

    def test_the_grant_stays_with_the_pull_request_when_it_is_measured_again(self):
        from kit.runtime import review_repair
        from kit.runtime.scope_intake import carry_history
        entry = self.store.state["migrationInventory"]["451"]
        self.assertEqual((self.row["files"], review_repair.granted_files(self.store.state, 451)), (self.GRANTED, self.GRANTED))
        afresh = dict(pr=461, head="4e9ed416")
        carry_history(afresh, entry, dict(next="plan-only"), None, self.store.state, 451)
        self.store.state["migrationInventory"]["451"] = afresh
        self.assertEqual(review_repair.granted_files(self.store.state, 451), self.GRANTED)

    def test_a_grant_the_record_lost_is_put_back_and_turns_issued_without_it_are_corrected_in_the_pass(self):
        from kit.runtime import dispatch, owner_park, referral, review_repair
        state = self.store.state
        entry = state["migrationInventory"]["451"]
        # As it stood: the record written afresh had the ruling and not its files.
        entry.pop("scopeGrants")
        entry["governorRulings"][-1].pop("files")
        entry["next"] = "resume-existing-pr"
        self.later_turn("dev9", 100, [self.GRANTED[0], "apps/api/src/services/ports.ts"])
        self.later_turn("dev10", 200, [*self.GRANTED, "apps/api/src/adapters/local.ts"])
        entry["ownerDecision"] = dict(pr=461, head="4e9ed416", stage="development", governor="stop", defect=True,
                                      stopped=owner_park.REFERRED, reason=owner_park.REFERRED + ", and the Governor's own turns are used up")
        heard = __import__("io").StringIO()
        with contextlib.redirect_stderr(heard):
            self.assertTrue(owner_park.park_exhausted(self.CFG, self.store, dict(slug="o/r", root="."), self.store.read()[1], lambda: True,
                                                      post=unittest.mock.Mock(), head=unittest.mock.Mock(), clock=lambda: 300))
        entry = self.store.state["migrationInventory"]["451"]
        self.assertEqual(review_repair.granted_files(self.store.state, 451), sorted(self.GRANTED))
        self.assertEqual(("ownerDecision" in entry, entry["ruledReferral"], entry["slotWait"]), (False, "dev10", 300),
                         "the stop ends and the referral no longer closes the head")
        self.assertEqual([self.store.state["actions"][key].get("scopeWithheld") for key in ("dev9", "dev10")], [True, True],
                         "neither turn is counted (dispatch.outage_turns leaves such a turn out)")
        self.assertFalse(owner_park.referred(self.store.state, 451, entry, "development"))
        self.assertEqual(len(entry["governorRulings"]), 1, "no Governor turn is spent")
        for words in ("put back after its record was written without them", "2 development turn(s) were issued without them",
                      "No Governor turn is spent"):
            self.assertIn(words, heard.getvalue())
        # The turn the ruling itself decided, issued before the grant, is not one of them; and it is done once.
        self.assertNotIn("scopeWithheld", self.store.state["actions"]["dev8"])
        self.assertEqual(referral.correct_withheld(self.CFG, self.store.state, 451, entry, 400), ([], []))

    def test_a_turn_that_had_the_granted_files_and_asks_for_others_is_a_decision_and_not_a_fault(self):
        from kit.runtime import referral
        entry = self.store.state["migrationInventory"]["451"]
        self.later_turn("dev9", 100, ["apps/api/src/services/ports.ts"])
        self.store.state["actions"]["dev9"]["approvedRepairFiles"] = ["apps/mobile", *self.GRANTED]
        self.assertEqual(referral.withheld(self.CFG, self.store.state, 451, entry), [])
        self.assertEqual(referral.correct_withheld(self.CFG, self.store.state, 451, entry, 400), ([], []))

    def test_other_files_get_their_own_case_the_same_files_are_refused_and_the_fourth_decision_is_the_owners(self):
        from kit.runtime import referral, stop_rulings
        from kit.runtime.dispatch import Refused
        state = self.store.state
        entry = state["migrationInventory"]["451"]
        self.assertEqual(entry["governorRulings"][-1]["scopeFiles"], sorted(self.GRANTED))
        # A developer that had the granted files asks for others on the same head: a new scope decision.
        more = ["apps/api/src/services/ports.ts", "packages/contracts/src/routeSchemas.ts"]
        self.later_turn("dev9", 100, more)
        state["actions"]["dev9"]["approvedRepairFiles"] = ["apps/mobile", *self.GRANTED]
        self.assertEqual(referral.scope_referral(self.CFG, state, 451, entry)["files"], more)
        entry["ownerDecision"] = dict(pr=461, head="4e9ed416", stage="development", governor="stop", stopped="it referred", reason="r")
        packet = stop_rulings.case(self.CFG, state, 451, entry, entry["ownerDecision"], entry=True,
                                   words=lambda *a: None, load=lambda *a: None, thread=lambda *a, **k: None)
        self.assertEqual((packet["options"][0], json_of(packet)["scopeRequest"]["files"]), ("grant-plan-scope", more))
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        row = stop_rulings.apply_entry(dict(self.CFG, witness=folder.name + "/head"), self.store, 3, 451, packet,
                                       dict(route="implement", choice="dismiss-as-debt", criterion="c", closure="The port stays as it is."),
                                       120, debt=dict(title="t", observed="o"))
        self.assertEqual((row["choice"], row["scopeFiles"]), ("dismiss-as-debt", sorted(more)))
        state = self.store.state
        entry = state["migrationInventory"]["451"]
        # The same set again: no second case, and the developer's referral is refused with the decision.
        self.later_turn("dev10", 200, list(reversed(more)))
        turn = state["actions"]["dev10"]
        turn.update(approvedRepairFiles=["apps/mobile", *self.GRANTED], status="acknowledged", disposition=None)
        self.assertIsNone(referral.scope_referral(self.CFG, state, 451, entry))
        with self.assertRaisesRegex(Refused, "already decided for this pull request.*The port stays as it is"):
            referral.already_decided(self.CFG, state, turn, dict(target="referred-to-owner"))
        referral.already_decided(self.CFG, state, turn, dict(target="approved"))
        # Three decisions were made: a further set is put to the owner and the Governor is not asked.
        entry["governorRulings"].append(dict(stage="stop", case="c3", scopeCase="4e9ed416", choice="dismiss-as-debt", scopeFiles=["x/y.ts"]))
        self.assertTrue(referral.bound_reached(entry))
        turn.update(status="settled", disposition="referred-to-owner")
        self.asked["dev10"] = {"class": "scope", "files": ["apps/api/src/adapters/local.ts"], "reason": "The local hub."}
        entry["ownerDecision"] = dict(pr=461, head="4e9ed416", stage="development", governor="stop", stopped="it referred", reason="r", at=300)
        asked, evaluate = [], unittest.mock.Mock()
        with unittest.mock.patch.object(referral, "ask_owner", lambda cfg, store, state, issue, packet, result: asked.append(result) or True), \
                unittest.mock.patch.object(stop_rulings, "ruling_target", lambda cfg: None), \
                unittest.mock.patch.object(stop_rulings, "decide") as decide:
            stop_rulings.rule(dict(self.CFG, machine="m"), self.store, None, evaluate=evaluate, clock=lambda: 400, binding=dict(slug="o/r"),
                              thread=lambda *a, **k: None)
        decide.assert_not_called()
        self.assertEqual(asked, [dict(route="owner", reason="3 scope decisions were already made for this pull request")])


class DescriptionLineTheDeliveryCheckFaulted(unittest.TestCase):
    """Task #340 as it stood: the delivery check of an earlier release faulted a hash in the description of PR #656
    (a tree id). The gates stood failed, a developer was sent on that measurement after a release that accepts the
    hash was installed, and it referred "PR #656 body (Head: line)" as a file outside its plan. The process refused
    the handoff three times as a plan scope decision about a text no checkout holds."""

    HEAD = "1" * 40
    PROBLEM = "the body names e5dc156ae7d3eeccc60083371b30a1791004e94b, which isn't a commit in this repository"
    SAID = {"class": "scope", "files": ["PR #656 body (Head: line)"],
            "reason": "The PR body is not a file in the checkout or the plan scope."}

    def test_a_referral_that_names_the_description_ends_the_turn_and_the_published_head_is_measured_again(self):
        from kit.runtime import referral
        from kit.runtime.dispatch import acknowledge, new_state
        from kit.runtime.workflow import finish_stage
        from test_owner_stop import HEAD, delivered
        store = MemoryStore()
        state = store.state
        state.update(new_state("project"))
        state["epoch"] = 1
        task = delivered(state)
        digest = "d" * 64
        task.update(stage="development", correction=digest, gateCorrection=dict(digest=digest, head=HEAD), active=None,
                    publication=dict(pr=656, head=HEAD), resources=dict(files=["packages/domain/src/formSave.ts"]))
        turn = dispatch_development(state)
        acknowledge(state, turn["id"], 1, "t2")
        turn["scopeRefusal"] = dict(files=list(self.SAID["files"]), reason="an earlier release refused it for plan scope")
        request = dict(target="referred-to-owner")
        read = lambda cfg, ident: self.SAID
        self.assertEqual(referral.classify(self.SAID, ["packages/domain/src/formSave.ts"])["class"], "other")
        self.assertEqual(referral.classify(dict(self.SAID, files=["apps/web/lib/x.ts", "PR #656 body"]))["files"], ["apps/web/lib/x.ts"])
        referral.lead_decides({}, state, turn, request, read=read)  # no plan scope refusal
        referral.note_body({}, store, state, turn, request, read=read)
        state = store.state
        turn, task = state["actions"][turn["id"]], state["tasks"]["31"]
        self.assertEqual((turn["bodyReferral"]["named"], "scopeRefusal" in turn), (["PR #656 body (Head: line)"], False))
        finish_stage(state, 31, turn["id"], 1, "referred-to-owner")
        self.assertEqual((task["stage"], task["correction"], task.get("gateCorrection"), task["active"], task["bodyReferred"]["head"]),
                         ("verify-task-completion", None, None, None, HEAD))
        self.assertNotIn("ownerDecision", task)
        # had its lead's bound passed under the earlier release, the Task stood stopped for a scope ruling: lifted
        from kit.runtime import scope_amendment
        stopped = MemoryStore()
        stopped.state.update(deepcopy(state))
        parked = stopped.state["tasks"]["31"]
        parked.update(stage="owner-decision", correction=digest, gateCorrection=dict(digest=digest, head=HEAD),
                      ownerDecision=dict(governor="stop", scope=list(self.SAID["files"]), scopeHandoff=dict(id=turn["id"])))
        stopped.state["owner"] = dict(machine="m", terminal="d")
        said = []
        self.assertTrue(scope_amendment.lift_no_file_stops({}, stopped, deepcopy(stopped.state), lambda: True, out=said.append))
        parked = stopped.state["tasks"]["31"]
        self.assertEqual((parked["stage"], "ownerDecision" in parked, parked.get("gateCorrection")), ("verify-task-completion", False, None))
        self.assertIn("names the description of its pull request and no file", said[0])
        self.assertIsNone(scope_amendment.refused_handoff(
            dict(epoch=1, actions=dict(x=dict(issue=31, epoch=1, status="acknowledged", scopeRefusal=dict(files=list(self.SAID["files"]), reason="r")))), 31))
        # a referral that also needs a real file stays the lead's plan scope decision
        other = dict(turn, id="9" * 64, status="acknowledged")
        task.update(active=other["id"], approvedPlan=other.get("plan"))
        with self.assertRaisesRegex(Exception, "plan scope: apps/web/lib/x.ts$"):
            referral.lead_decides({}, state, other, request, read=lambda cfg, ident: dict(self.SAID, files=["apps/web/lib/x.ts", "PR #656 body"]))

    def test_a_scope_amendment_that_names_no_file_is_refused_and_one_already_recorded_is_withdrawn(self):
        """12:18Z: before the fix was installed the lead of #340 ran the command it had been told, the plan scope
        was widened by "PR #656 body (Head: line)" (decision 50fc11811dbf) and the Task went to plan for a successor."""
        from kit.runtime import scope_amendment
        name, plan, draft, decided = self.SAID["files"][0], "4" * 64, "9" * 64, "5" * 64
        files = ["apps/web/lib/useSave.ts", "packages/domain/src/formSave.ts"]
        with self.assertRaisesRegex(Exception, "lists files of the repository, and this names none: PR #656 body"):
            scope_amendment.checked(dict(add=[name], reason="the delivery check reads it"))
        with self.assertRaisesRegex(Exception, "names none"):
            scope_amendment.grant_handoff({}, dict(tasks={"340": {}}), 340, dict(scope=[name], scopeHandoff={}), "s", "Governor", 1, governor="c")
        self.assertEqual(scope_amendment.checked(dict(add=[name, files[0]], reason="r"))["add"], [name, files[0]])

        def task(**more):
            decision = dict(approved=plan, criteria=["It saves."], reason="r", source="lead", resources=dict(files=sorted([name, *files]), sql=False, heavy=False))
            return dict(dict(stage="plan", active=draft, candidatePlan=None, criteria=["It saves."], correction=None,
                             gateCorrection=dict(digest="d" * 64, head=self.HEAD), publication=dict(pr=656, head=self.HEAD),
                             resources=dict(decision["resources"]), scopeDecision=decided, scopeDecisions={decided: decision}, resolved=[],
                             scopeAmendments=[dict(decision=decided, files=[name], handoff="8" * 64, lead="1" * 64, at=5,
                                                   kept=dict(started=dict(branch="issue-340-form-save-hook", plan=plan)))]), **more)

        store = MemoryStore()
        store.state.update(project="r", epoch=1, owner=dict(machine="m", terminal="d"), landedTasks={}, tasks={"340": task()},
                           stages={"340/refinement": [draft]},
                           actions={draft: dict(id=draft, issue=340, stage="refinement", status="acknowledged", epoch=1, terminal="t9")})
        said = []
        sweep = lambda: scope_amendment.withdraw_void({}, store, store.read()[1], lambda: True, clock=lambda: 900, out=said.append)
        self.assertTrue(sweep())
        live, turn = store.state["tasks"]["340"], store.state["actions"][draft]
        self.assertEqual((live["stage"], live["approvedPlan"], live["candidatePlan"], live["active"], live["resources"]["files"],
                          "scopeDecision" in live, live["scopeDecisions"], live.get("gateCorrection"), live["started"]["branch"]),
                         ("verify-task-completion", plan, plan, None, files, False, {}, None, "issue-340-form-save-hook"))
        self.assertEqual((live["scopeAmendments"][0]["void"]["at"], turn["status"], turn["disposition"], turn["idleClosed"]["refusedHandoff"]),
                         (900, "settled", "interrupted", True))
        self.assertRegex(said[0], r"^Task #340 scope decision 555555555555 withdrawn: PR #656 body \(Head: line\) names no file of the "
                                  r"repository; the plan 444444444444 stands as approved, the refinement turn 999999999999 ends uncounted")
        self.assertFalse(sweep(), "withdrawn once")
        # a successor plan that was approved with the non-file in its resources stands: only that name goes
        successor = "6" * 64
        store.state["tasks"]["340"] = task(stage="development", active=None, approvedPlan=successor, candidatePlan=successor)
        self.assertTrue(sweep())
        live = store.state["tasks"]["340"]
        self.assertEqual((live["stage"], live["approvedPlan"], live["resources"]["files"], live["scopeDecision"], bool(live["scopeAmendments"][0]["void"])),
                         ("development", successor, files, decided, True))
        self.assertIn("its resources lose PR #656 body (Head: line); the plan stands", said[-1])
        # 12:35Z: the successor was approved with the name in its scope and nothing was built on it. Its dispatch was
        # refused, the Task stopped as a process defect. The published head was reviewed against the plan before it:
        # that plan stands again, the stop and the successor's start record go, and the head is measured again.
        built = "b" * 64
        store.state["actions"][built] = dict(id=built, stage="development", plan=plan, head=self.HEAD, disposition="approved")
        store.state["tasks"]["340"] = task(stage="owner-decision", active=None, approvedPlan=successor, candidatePlan=successor,
                                           artifact=built, started=dict(branch="issue-340-form-save-hook", plan=successor),
                                           launchAdmission=dict(requiresStart=True, writeFiles=sorted([name, *files])),
                                           ownerDecision=dict(governor="stop", defect=True, stage="development"))
        self.assertTrue(sweep())
        live = store.state["tasks"]["340"]
        self.assertEqual((live["stage"], live["approvedPlan"], live["started"]["plan"], "ownerDecision" in live, live.get("gateCorrection"),
                          live["launchAdmission"]["writeFiles"], "scopeDecision" in live),
                         ("verify-task-completion", plan, plan, False, None, files, False))
        self.assertIn("the plan 444444444444 stands as approved, and the published head is measured again", said[-1])
        # the amendment of 12:18Z kept no start record: it is read back from the handoff and the approving review
        import json
        review = "3" * 64
        state = dict(stages={"340/plan": [review, "2" * 64]},
                     actions={review: dict(id=review, plan=plan, disposition="approved"), "2" * 64: dict(id="2" * 64, plan="7" * 64, disposition="revision-required")})
        lost = dict(publication=dict(pr=656, head=self.HEAD, handoff="h"), launchAdmission=dict(source=dict(revision="c" * 40)))
        read = lambda storage, digest: json.dumps(dict(branch="issue-340-form-save-hook")).encode()
        self.assertEqual(scope_amendment.start_record(dict(witness="/w/head"), state, "340", lost, plan, read=read),
                         dict(plan=plan, receipt=review, head="c" * 40, branch="issue-340-form-save-hook", status="In Progress", restored=True))
        self.assertIsNone(scope_amendment.start_record(dict(witness="/w/head"), state, "340", lost, "0" * 64, read=read))
        # an amendment that names a file is nobody's to withdraw
        store.state["tasks"]["340"] = task()
        store.state["tasks"]["340"]["scopeAmendments"][0]["files"] = [files[0]]
        self.assertFalse(sweep())

    def test_a_void_amendment_is_withdrawn_before_its_defect_hold_is_examined_again_or_put_to_the_governor(self):
        """13:06Z: the release that withdraws the amendment was installed, and the ruling service ran first. It saw a
        defect hold under a changed kit, opened it again and spent a Governor turn on a stop the release itself ends:
        "hold-for-process-repair ... the process still refuses the development dispatch it named itself"."""
        from unittest.mock import Mock
        from kit.runtime import stop_rulings
        name, plan, successor, decided, built = self.SAID["files"][0], "4" * 64, "a" * 64, "5" * 64, "b" * 64
        files = ["apps/web/lib/useSave.ts", "packages/domain/src/formSave.ts"]
        scope = dict(files=sorted([name, *files]), sql=False, heavy=False)
        reason = ("the process named dispatching development as the lead's step and refused that dispatch (delivery gate correction "
                  "belongs to another task head); no step is left to the team, which is a defect in the process, and the Governor held it for process repair")
        store = MemoryStore()
        store.state.update(project="r", epoch=1, owner=dict(machine="m", terminal="d"), landedTasks={}, stages={},
                           actions={built: dict(id=built, issue=340, stage="development", status="settled", plan=plan, head=self.HEAD, disposition="approved")},
                           tasks={"340": dict(
                               stage="owner-decision", active=None, approvedPlan=successor, candidatePlan=successor, artifact=built,
                               criteria=["It saves."], correction=None, gateCorrection=dict(digest="d" * 64, head=self.HEAD),
                               publication=dict(pr=656, head=self.HEAD, merged=False), resources=dict(scope), resolved=[],
                               started=dict(branch="issue-340-form-save-hook", head=self.HEAD, plan=successor, receipt="7" * 64, status="In progress"),
                               launchAdmission=dict(requiresStart=True, writeFiles=list(scope["files"])),
                               scopeDecision=decided, scopeDecisions={decided: dict(approved=plan, criteria=["It saves."], reason="r", source="lead", resources=dict(scope))},
                               scopeAmendments=[dict(at=5, decision=decided, files=[name], handoff="8" * 64, head=None, lead="1" * 64,
                                                     kept=dict(started=dict(branch="issue-340-form-save-hook", plan=plan)))],
                               ownerDecision=dict(ask=False, asked="c" * 64, at=6, defect=True, examined=dict(kit="an earlier release", mark="0" * 16),
                                                  governor="stop", reason=reason, receipt="e" * 64, resume="development", stage="development", stopped=reason))})
        held = deepcopy(store.state["tasks"]["340"])
        evaluate, lines = Mock(side_effect=AssertionError("no Governor turn is spent on a stop the release ends")), io.StringIO()
        with contextlib.redirect_stderr(lines):
            stop_rulings.rule(dict(machine="m", witness="/nonexistent/w"), store, Mock(), evaluate=evaluate, clock=lambda: 900)
        live = store.state["tasks"]["340"]
        self.assertEqual((live["stage"], live["approvedPlan"], live["started"]["plan"], "ownerDecision" in live, live.get("gateCorrection"),
                          live["launchAdmission"]["writeFiles"], live["resources"]["files"], bool(live["scopeAmendments"][0]["void"])),
                         ("verify-task-completion", plan, plan, False, None, files, files, True))
        self.assertIn("Task #340 scope decision 555555555555 withdrawn", lines.getvalue())
        self.assertNotIn("examined again", lines.getvalue())
        evaluate.assert_not_called()
        # without the release's repair the same hold is what the installed pass made of it: opened again under the new kit
        store.state["tasks"]["340"] = dict(held, scopeAmendments=[dict(held["scopeAmendments"][0], files=[files[0]])])
        with contextlib.redirect_stderr(lines):
            stop_rulings.rule(dict(machine="m", witness="/nonexistent/w"), store, Mock(), evaluate=Mock(return_value=dict(route="await-evidence")), clock=lambda: 900)
        self.assertIn("Task #340 was held as a process defect and is examined again: the kit release changed", lines.getvalue())

    def test_a_scope_stop_for_a_referral_loop_that_was_undone_without_a_decision_is_recorded_again_at_once(self):
        """13:09Z: the stop for four files was written and the next owner-decision pass refunded the Task back to its
        conformance review. The turns the stop had set aside no longer added up to a stop."""
        from kit.runtime import owner_stop, scope_amendment
        head, plan = "e" * 40, "4" * 64
        asked = ["infra/tests/keyvault_wiring.tftest.hcl", "infra/modules/compute/README.md"]
        said = {"class": "scope", "files": asked, "reason": "The test needs a file outside the plan."}
        turns = {name: dict(id=name, issue=432, stage="development", status="settled", disposition="referred-to-owner", inputHead=head, plan=plan, ordinal=index)
                 for index, name in enumerate(("d1", "d2", "d3"), 5)}
        review = dict(id="c5", issue=432, stage="conformance", status="settled", disposition="revision-required", finding="f", ordinal=5,
                      cause="recheck/d3", inputHead=head, settledAt=9)
        state = dict(project="r", epoch=1, landedTasks={}, actions=dict(turns, c5=review),
                     stages={"432/development": ["d1", "d2", "d3"], "432/conformance": ["c5"]},
                     tasks={"432": dict(stage="conformance", active=None, approvedPlan=plan, slotWait=7,
                                        resources=dict(files=["infra/main.tf"], sql=False, heavy=False))})
        task, read, cfg = state["tasks"]["432"], (lambda cfg, ident: said), dict(machine="m")
        self.assertIsNone(scope_amendment.looped(cfg, state, "432", task, read=read), "an ordinary review after referrals is nobody's stop yet")
        turns["d2"]["referralLoop"], turns["d3"]["referralLoop"], review["referralLoop"] = "d3", "d2", "d2"
        last, found, extra = scope_amendment.looped(cfg, state, "432", task, read=read)
        self.assertEqual((last["id"], found["files"], [turn["id"] for turn in extra]), ("d3", asked, ["d2", "d3"]))
        self.assertEqual(scope_amendment.unloop(cfg, state, "432", task, 900, read=read), asked)
        own = task["ownerDecision"]
        self.assertEqual((task["stage"], own["scope"], own["governor"], own["resume"]), ("owner-decision", asked, "stop", "development"))
        self.assertIsNone(owner_stop.refundable(state, 432, task), "the stop is not refunded back to the review a second time")
        self.assertIsNone(scope_amendment.looped(cfg, state, "432", task, read=read), "stopped once")
        # a review of that head that is out is left to end first
        task.update(stage="conformance", active="c6")
        task.pop("ownerDecision")
        self.assertIsNone(scope_amendment.looped(cfg, state, "432", task, read=read))

    def test_a_gate_correction_left_by_a_succeeded_plan_never_refuses_the_dispatch_the_process_names(self):
        """A scope decision clears the Task's correction and leaves its gate finding. The development dispatch after
        the successor was approved was refused: "delivery gate correction belongs to another task head"."""
        from kit.runtime.dispatch import new_state
        from test_owner_stop import HEAD, delivered
        from kit.runtime import scope_amendment
        digest = "d" * 64
        state = new_state("project")
        state["epoch"] = 1
        task = delivered(state)
        task.update(stage="development", correction=None, gateCorrection=dict(digest=digest, head=HEAD), active=None)
        turn = dispatch_development(state)
        self.assertEqual((turn["status"], turn["cause"], turn["gateEvidence"], task["correction"]),
                         ("reserved", "correction/" + digest, digest, digest))
        # found on a head the Task has since replaced: closed by the sweep, and the published head is measured again
        store = MemoryStore()
        store.state.update(new_state("project"))
        store.state.update(epoch=1, owner=dict(machine="m", terminal="d"))
        stale = delivered(store.state)
        stale.update(stage="development", correction=None, gateCorrection=dict(digest=digest, head="0" * 40), active=None,
                     publication=dict(pr=656, head=HEAD))
        said = []
        sweep = lambda: scope_amendment.settle_gates({}, store, store.read()[1], lambda: True, out=said.append)
        self.assertTrue(sweep())
        live = store.state["tasks"]["31"]
        self.assertEqual((live["stage"], "gateCorrection" in live, digest in live["resolved"]), ("verify-task-completion", False, True))
        self.assertIn("is closed: it was found on 000000000000, which the Task has replaced", said[0])
        self.assertFalse(sweep())
        # found on the head that stands, with the correction cleared: the sweep binds it again without a dispatch
        live.update(stage="development", gateCorrection=dict(digest="e" * 64, head=HEAD))
        self.assertTrue(sweep())
        self.assertEqual(store.state["tasks"]["31"]["correction"], "e" * 64)

    def test_a_faulted_description_goes_back_to_its_architect_once_and_no_developer_is_sent(self):
        from kit.runtime import gate_findings
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        storage = Path(temp.name) / "head.pr-evidence"
        task = dict(stage="verify-task-completion", active=None, artifact="dev", prReceipt="handoff",
                    publication=dict(pr=656, head=self.HEAD), ownerTurns={})
        state = dict(project="r", epoch=1, tasks={"340": task}, actions=dict(dev=dict(head=self.HEAD)), stages={})
        result = dict(next="resolve-task-gates", pr=656, head=self.HEAD, failed=["delivery-check"], problems=[self.PROBLEM])
        changes = gate_findings.route(dict(slug="o/r"), state, 340, storage, result, reran=set())
        self.assertEqual((changes["stage"], changes["descriptionReturned"][0]["problems"], "gateCorrection" in changes),
                         ("completion", [self.PROBLEM], False))
        import json
        packet = json.loads(gate_findings.read_plan(storage, changes["rechecks"]["completion"]))
        self.assertIn("write the commit, not the id of its tree", packet["instruction"])
        self.assertIn(self.PROBLEM, packet["instruction"])
        task.update(changes, stage="verify-task-completion")
        # faulted again after the architect's correction: decided, with both attempts named, never a third return
        again = gate_findings.route(dict(slug="o/r"), state, 340, storage, result, reran=set())
        self.assertEqual((again["stage"], again["gateDecision"]["gate"]), ("adjudicate-delivery-gate", "delivery-check"))
        self.assertIn("again after its correction", again["gateDecision"]["reason"])
        # a fault that is not in the description is not the architect's: it stands and is decided as before
        commit = dict(result, problems=[self.PROBLEM, "commit 1bf53127 has no Refs #340 line"])
        task.pop("descriptionReturned")
        self.assertIsNone(gate_findings.route(dict(slug="o/r"), state, 340, storage, commit, reran=set()))

    def test_a_decision_an_earlier_release_measured_is_measured_again_before_anybody_is_asked_or_sent(self):
        from kit.runtime import adjudication, gate_findings
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        cfg = dict(machine="m", project="r", witness=str(root / "head"), governorEvidence=str(root / "evidence"))
        digest = save_bytes(root / "head.pr-evidence", b"delivery gates stayed failed: delivery-check")
        decision = dict(gate="delivery-check", head=self.HEAD, digest=digest, receipt="e" * 64, exhausted=[],
                        reason="delivery gates stayed failed: delivery-check", kit="old")
        store = MemoryStore()
        store.state.update(project="r", epoch=1, owner=dict(machine="m", terminal="d"), actions={}, stages={},
                           tasks={"340": dict(stage="adjudicate-delivery-gate", active=None, criteria=["It works."],
                                              publication=dict(pr=656, head=self.HEAD), gateDecision=decision)})
        asked = unittest.mock.Mock(side_effect=AssertionError("the Governor is asked on an old measurement"))
        with unittest.mock.patch.object(gate_findings, "release", return_value="new"), contextlib.redirect_stderr(io.StringIO()) as said:
            adjudication.adjudicate_gate(cfg, store, deepcopy(store.state), 340, None, asked)
            task = store.state["tasks"]["340"]
            self.assertEqual((task["stage"], "gateDecision" in task, task["gateRemeasured"]["kit"]), ("verify-task-completion", False, "new"))
            self.assertIn("measured again before any decision", said.getvalue())
            # it fails again under this release: that decision is this release's own and is not measured a third time
            task.update(stage="adjudicate-delivery-gate", gateDecision=dict(decision, kit="new"))
            self.assertFalse(gate_findings.measured_before(task, "new"))
            # a decision recorded before releases were named counts as an earlier one, once for this head and gate
            task["gateDecision"].pop("kit")
            self.assertFalse(gate_findings.measured_before(task, "new"))
            task.pop("gateRemeasured")
            self.assertTrue(gate_findings.measured_before(task, "new"))
            self.assertFalse(gate_findings.measured_before(dict(task, gateDecision=dict(decision, reason="stage limit")), "new"))


def json_of(packet):
    import json
    return json.loads(packet["evidence"])



    def test_a_pr_read_with_a_field_null_or_missing_is_an_incomplete_read_that_is_refused_and_read_again(self):
        """Straight after a push the host can answer with a PR, its head, its page or its list null. Each was a
        TypeError in the reader, logged as a bare name."""
        from kit.runtime.dispatch import Refused
        from kit.runtime.migration import linked_pull_inventory
        pr = dict(number=8, headRefOid="a" * 40, headRefName="work", baseRefName="main", state="OPEN", isDraft=False,
                  mergeCommit=None, headRepository=None, baseRepository=None)

        def answer(**change):
            page = dict(totalCount=1, nodes=[pr], pageInfo=dict(hasNextPage=False, endCursor=None))
            page.update({key: value for key, value in change.items() if key in page})
            if "pr" in change:
                page["nodes"] = [change["pr"]]
            task = dict(number=7, id="I_1", state="OPEN", issueType=dict(name="Task"), closedByPullRequestsReferences=page)
            if "references" in change:
                task["closedByPullRequestsReferences"] = change["references"]
            return dict(data=dict(repository=dict(nameWithOwner="o/r", defaultBranchRef=dict(name="main"), issue=task)))
        binding = dict(slug="o/r", branch="main")
        self.assertEqual(linked_pull_inventory(binding, 7, read=lambda args: answer())["pulls"][0]["head"], "a" * 40)
        shapes = dict(node=dict(pr=None), head=dict(pr=dict(pr, headRefOid=None)), page=dict(pageInfo=None),
                      list=dict(nodes=None), references=dict(references=None),
                      missing=dict(pr={key: value for key, value in pr.items() if key != "headRefOid"}))
        for name, change in shapes.items():
            with self.subTest(name), self.assertRaisesRegex(Refused, r"incomplete migration PR inventory: the host left out \w+Error .*at migration\.py:\d+"):
                linked_pull_inventory(binding, 7, read=lambda args: answer(**change))
        # A branch name that is null left the collector's pass as an AttributeError nobody caught.
        for name in ("headRefName", "baseRefName"):
            with self.subTest(name), self.assertRaisesRegex(Refused, "ambiguous migration PR inventory"):
                linked_pull_inventory(binding, 7, read=lambda args: answer(pr=dict(pr, **{name: None})))


class SameReferralOfAnUnchangedHeadAgain(ScopeDecisionItsLeadLeftUnmade):
    """Task #432 as it stood: its plan had been widened twice, so the lead had no scope decision left and each
    developer's referral for four more files went through. The process carried every referral forward to a new
    review of the unchanged head, the review rejected it, and the next developer referred the same files: five
    development turns and five reviews in twenty-five minutes, then a stop nobody could rule on."""

    test_the_lead_has_its_own_fifteen_minutes_and_then_the_governor_decides_the_scope = None
    test_a_lead_that_already_gave_up_its_seat_leaves_the_decision_to_the_governor_and_a_ruling_without_the_files_ends_it = None
    test_what_the_refused_turn_had_committed_is_kept_and_given_to_the_next_developer = None

    HEAD = "e" * 40

    def turn(self, ident, stage, disposition, **more):
        state = self.store.state
        plan = state["tasks"]["341"]["approvedPlan"]
        state["actions"][ident] = dict(dict(id=ident, issue=341, stage=stage, status="settled", disposition=disposition, epoch=1,
                                            plan=plan, inputHead=self.HEAD, cause="c", ordinal=1), **more)
        state["stages"].setdefault(f"341/{stage}", []).append(ident)
        return state["actions"][ident]

    def as_it_stood(self, turns=3):
        """Development turns that each referred the same files on the unchanged head, a review after each."""
        import json
        from kit.runtime.worker_receipts import action_area
        state = self.store.state
        first = state["actions"][self.DEV]
        for name in ("receiptRefusal", "scopeRefusal", "head"):
            first.pop(name)
        first.update(status="settled", disposition="referred-to-owner", inputHead=self.HEAD)
        names = [self.DEV]
        self.turn("b0" * 32, "conformance", "revision-required", cause="recheck/" + self.DEV)
        for count in range(1, turns):
            name = f"a{count}" * 32
            self.turn(name, "development", "referred-to-owner")
            self.turn(f"b{count}" * 32, "conformance", "exhausted" if count == turns - 1 else "revision-required", cause="recheck/" + name)
            area = action_area(self.cfg, name) / "outbox"
            area.mkdir(parents=True)
            (area / "referral.json").write_text(json.dumps({"class": "scope", "files": self.FILES, "reason": "Still thread 5."}))
            names.append(name)
        state["actions"][self.LEAD].update(status="settled", disposition="owner-decision")
        state["tasks"]["341"].update(stage="owner-decision", active=None, ownerDecision=dict(
            stage="conformance", resume="conformance", receipt="x" * 64, governor=f"b{turns - 1}" * 32, ask=False, at=1, noticed=True,
            reason="the conformance turns are used up with a conformance finding open, and the Governor rules on it"))
        return names

    def test_the_loop_is_put_to_its_decider_once_its_turns_are_not_counted_and_a_grant_reaches_the_plan(self):
        from kit.runtime import scope_amendment
        names = self.as_it_stood()
        write = lambda store, snapshot, enabled, key, task, change: change(store.state, store.state["tasks"][key]) or True
        sweep = lambda: scope_amendment.sweep(self.cfg, self.store, self.store.read()[1], lambda: True, write=write,
                                              clock=lambda: self.refused + 500, out=self.said.append)
        self.assertTrue(sweep())
        task = self.store.state["tasks"]["341"]
        own = task["ownerDecision"]
        self.assertEqual((task["stage"], own["governor"], own["scope"], own["scopeHandoff"]["id"]),
                         ("owner-decision", "stop", self.FILES, names[-1]))
        self.assertIn("3 development turns in a row referred the unchanged head eeeeeeeeeeee", own["reason"])
        self.assertIn("the 2 turn(s) after the first and their reviews are not counted", self.said[0])
        flagged = sorted(key[:2] for key, row in self.store.state["actions"].items() if row.get("referralLoop"))
        self.assertEqual(flagged, ["a1", "a2", "b1", "b2"], "the first referral and its one review stand")
        self.assertFalse(sweep(), "decided once: the stop is the scope decision now")
        # The Governor is asked the scope kind for exactly these files, and its grant returns the Task to its plan.
        seen = self.govern("grant-plan-scope", self.refused + 600)
        self.assertEqual((seen[0]["options"][0], seen[0]["scopeRequest"]["files"]), ("grant-plan-scope", self.FILES))
        task = self.store.read()[1]["tasks"]["341"]
        self.assertEqual(task["stage"], "plan")
        self.assertEqual(task["scopeDecisions"][task["scopeDecision"]]["resources"]["files"], sorted(["app/gate.ts", *self.FILES]),
                         "the plan that follows, and its developer, have the granted files")
        self.assertEqual(task["governorRulings"][-1]["scopeFiles"], sorted(self.FILES))

    def test_a_referral_its_lead_cannot_decide_stops_for_the_scope_and_is_not_reviewed_and_the_same_head_is_forwarded_once(self):
        from kit.runtime import owner_stop, referral, workflow
        state = self.store.state
        task, dev = state["tasks"]["341"], state["actions"][self.DEV]
        for name in ("receiptRefusal", "scopeRefusal", "head"):
            dev.pop(name)
        task["scopeAmendments"] = [dict(decision="a", files=["x"]), dict(decision="b", files=["y"])]    # the lead's bound
        ask = dict(target="referred-to-owner")
        referral.lead_decides(self.cfg, self.store.read()[1], dev, ask)      # the lead is not asked a third time
        referral.note_scope(self.cfg, self.store, self.store.read()[1], dev, ask)
        dev = self.store.state["actions"][self.DEV]
        self.assertEqual(dev["scopeAsked"]["files"], self.FILES)
        task = self.store.state["tasks"]["341"]
        delivered = self.turn("a0", "development", "approved", head=self.HEAD, inputHead=None)
        task.update(artifact=delivered["id"], stage="owner-decision", active=None)
        dev.update(status="settled", disposition="referred-to-owner", inputHead=self.HEAD)
        self.store.state["stages"]["341/development"] = ["a0", self.DEV]
        self.assertFalse(workflow.forward_referral(self.store.state, 341, dev), "no review decides a scope")
        owner_stop.forward_or_park(self.store.state, 341, task, self.refused + 50)
        own = task["ownerDecision"]
        self.assertEqual((own["governor"], own["scope"], own["scopeHandoff"]["id"], own["resume"]), ("stop", self.FILES, self.DEV, "development"))
        # A referral that is no scope decision is reviewed once on the head it left unchanged, and not a second time.
        dev.pop("scopeAsked")
        task.pop("ownerDecision")
        self.assertTrue(workflow.forward_referral(self.store.state, 341, dev))
        again = self.turn("d1", "development", "referred-to-owner")
        self.assertFalse(workflow.forward_referral(self.store.state, 341, again))
        self.assertEqual(again["referralLoop"], self.DEV)
        task.update(stage="owner-decision", active=None)
        self.assertIn("as the turn before it did on the same head", owner_stop.describe(self.store.state, 341, task, again, 9)["reason"])

    def test_the_same_files_after_their_decision_are_refused_and_the_owners_grant_returns_the_task_to_its_plan(self):
        from kit.runtime import referral, scope_amendment
        from kit.runtime.dispatch import Refused
        self.as_it_stood()
        write = lambda store, snapshot, enabled, key, task, change: change(store.state, store.state["tasks"][key]) or True
        sweep = lambda: scope_amendment.sweep(self.cfg, self.store, self.store.read()[1], lambda: True, write=write,
                                              clock=lambda: self.refused + 500, out=self.said.append)
        sweep()
        # The owner is asked and grants: the answer is carried out in the next pass, with the plan store.
        state = self.store.state
        own = state["tasks"]["341"]["ownerDecision"]
        action = referral.owner_action(own, 341)
        own.update(ownerChoice=action, scopeAsked=dict(files=self.FILES, finding="", reason=""))
        rec = dict(issue=341)
        referral.apply(state, rec, dict(action=action, options=[referral.GRANT_FILES, referral.AS_DEBT, referral.KEEP]),
                       referral.GRANT_FILES, clock=lambda: self.refused + 550)
        self.assertEqual((rec["applied"], "ownerGrant" in state["tasks"]["341"]["ownerDecision"]), (True, True))
        self.assertTrue(sweep())
        task = self.store.state["tasks"]["341"]
        row = task["governorRulings"][-1]
        self.assertEqual((task["stage"], row["owner"], row["choice"], row["scopeFiles"]), ("plan", True, "grant-plan-scope", sorted(self.FILES)))
        self.assertIn("app/offline/queue.ts", task["scopeDecisions"][task["scopeDecision"]]["resources"]["files"])
        # A later developer that asks for exactly a decided set is told the decision instead of opening a case.
        task["governorRulings"].append(dict(stage="stop", case="c", choice="resume-with-turns", scopeCase="k", scopeFiles=["app/other.ts"],
                                            statement="Leave the other file."))
        later = dict(id="9" * 64, issue=341, stage="development", status="acknowledged", epoch=1)
        task["active"] = later["id"]
        with self.assertRaisesRegex(Refused, "already decided for this Task.*Leave the other file"):
            referral.note_scope(self.cfg, self.store, self.store.state, later, dict(target="referred-to-owner"),
                                read=lambda cfg, key: {"class": "scope", "files": ["app/other.ts"], "reason": "r"})


class NoBareExceptionNameIsAReason(unittest.TestCase):
    """A log line or a recorded reason that is only an exception's name tells nobody the cause. Every place the
    runtime puts an error into words goes through seat_yield.fault."""

    def test_the_runtime_names_an_error_only_through_fault_and_fault_names_the_key_and_the_place(self):
        from kit.runtime import seat_yield
        from kit.runtime.dispatch import Refused
        runtime = Path(seat_yield.__file__).parent
        found = []
        for path in sorted(runtime.glob("*.py")):
            inside = None
            for number, line in enumerate(path.read_text().splitlines(), 1):
                indent = len(line) - len(line.lstrip())
                if inside is not None and line.strip() and indent <= inside:
                    inside = None
                if line.strip() in ("def fault(error):", "def failure_words(error):"):
                    # fault itself, its copy in a file the host supervisor runs outside the package, and the train
                    # build's own wording, which always gives the kind, the words and the place.
                    inside = indent
                if inside is None and re.search(r"type\([^()]*(\(\))?\)\.__name__|__class__\.__name__", line):
                    found.append(f"{path.name}:{number}")
            relative = set(re.findall(r"(?m)^from (\.\S*) import", path.read_text()))
            if path.name in ("hosted_worker.py", "temp_cleanup.py") or relative <= {".seat_yield"}:
                # A file with no other tie to the package is run or loaded by its path (the host supervisor runs
                # hosted_worker.py, which loads temp_cleanup.py): an unguarded relative import stops every launch.
                ran = subprocess.run([sys.executable, "-IB", "-c", "import runpy,sys;runpy.run_path(sys.argv[1])", str(path)],
                                     capture_output=True, text=True, timeout=60)
                self.assertEqual((ran.returncode, ran.stderr), (0, ""), path.name)
        self.assertEqual(found, [], "an exception is put into words with fault(error), never with its bare type name")

        def lookup():
            return dict(pr=454)["head"]
        for raised, wanted in ((lookup, r"^KeyError 'head' at test_liveness_strands\.py:\d+ in lookup$"),
                               (lambda: [][3], r"^IndexError list index out of range at test_liveness_strands\.py:\d+ in <lambda>$"),
                               (lambda: int("worker words"), r"^ValueError at test_liveness_strands\.py:\d+ in <lambda>$")):
            try:
                raised()
            except Exception as error:
                self.assertRegex(seat_yield.fault(error), wanted)
        # A refusal is the process's own answer: its caller prints its words beside the name.
        self.assertEqual(seat_yield.fault(Refused("no seat")), "Refused")
