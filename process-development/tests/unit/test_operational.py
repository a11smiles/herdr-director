"""A Task whose approved plan changes no repository file is never started: its owner verifies it by hand from one
Alert, "Verified" closes it in the process with no pull request, and any other answer returns it to planning."""
import json
import os
import runpy
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from kit.runtime import alerts, operational, owner_stop, places
from kit.runtime.dispatch import Refused, acknowledge, new_state, settle
from kit.runtime.operational import NOT_MET, VERIFIED
from kit.runtime.plans import extract_scope, no_change, read_plan, save_bytes
from kit.runtime.worker_receipts import action_area, issue_grant
from kit.runtime.workflow import authorize_draft, authorize_stage, begin_task, finish_stage
from test_effects import MemoryStore

CRITERIA = ["The live environments deploy only from main.", "The checked-in check passes against the live repository."]
WHY = "the criteria are settings of the hosted repository"
PLAN = ("## Criterion 1\nThe live environments deploy only from main. The owner reads the three environments.\n"
        "## Criterion 2\nThe checked-in check passes against the live repository. The owner runs the check.\n"
        "## Scope\nNo repository change: " + WHY + "\n")
PROBE = dict(id="env-live-check", criterion=CRITERIA[1], entry="pnpm check:environments", actions=["pnpm test:infra"],
             environments=["a checkout of main with gh signed in"], target="the hosted repository's environments",
             postcondition="exit 0 and the line check-github-environments: ok", prerequisites=[], teardownActions=[],
             windows=["any"], redRequired=False)
NATIVE = runpy.run_path(str(Path(operational.__file__).resolve().parents[1] / "scripts/plan_review.py"))


def native_scope(text):
    return NATIVE["scope_paths"](text)


def archived_scope(text):
    return extract_scope(text, CRITERIA)


def draft_turn(state, issue=7):
    action = authorize_draft(state, issue, 1)
    acknowledge(state, action["id"], 1, "t1")
    return action


def deliver(state, plan, issue=7, reason=WHY):
    """The refinement turn delivers `plan` as the candidate, as the broker records it."""
    action = draft_turn(state, issue)
    settle(state, action["id"], 1, "approved")
    task = state["tasks"][str(issue)]
    task.update(active=None, candidatePlan=plan, probeContracts=[PROBE])
    operational.record_draft(task, dict(plan=plan, noChange=reason))
    return action


def approve(state, plan, issue=7, now=50):
    """The plan reviewer approves the candidate, as the broker records it."""
    action = authorize_stage(state, issue, "plan", 1)
    action["plan"] = plan
    acknowledge(state, action["id"], 1, "t2")
    finish_stage(state, issue, action["id"], 1, "approved")
    state["tasks"][str(issue)]["approvedPlan"] = plan
    operational.park(state, action, now)
    return action


def world():
    store = MemoryStore()
    state = store.state
    state.update(owner=dict(machine="m", terminal="t0"), issueTeams={"7": "lead"})
    state["actions"]["lead"] = dict(id="lead", epoch=1, issue=7, stage="issue-team", status="acknowledged", terminal="t5")
    begin_task(state, 7, CRITERIA)
    return store, state, state["tasks"]["7"]


def answered(state, key, details, answer, digest="w" * 64):
    rec = dict(issue=7, answer=digest)
    alerts.apply_answer(state, rec, key, details, answer)
    return rec


def said(state):
    return places.task_place(state, 7, seated=set())


def review_turn(state):
    return authorize_stage(state, 7, "plan", 1)


def develop(state):
    return authorize_stage(state, 7, "development", 1)


def register(state):
    return begin_task(state, 7, CRITERIA)


class ScopeTests(unittest.TestCase):
    def test_the_one_line_is_a_scope_of_no_path_for_the_archive_and_the_native_record(self):
        self.assertEqual(no_change(PLAN), WHY)
        self.assertEqual(archived_scope(PLAN), [])
        self.assertEqual(native_scope(PLAN), [])
        listed = PLAN.replace("No repository change: " + WHY, "- `infra/README.md`")
        self.assertIsNone(no_change(listed))
        self.assertEqual(archived_scope(listed), ["infra/README.md"])

    def test_the_line_is_refused_beside_a_path_without_a_reason_or_when_absent(self):
        for name, text, parsed in (("beside a path", PLAN + "- `a.txt`\n", "malformed"), ("no reason", PLAN.replace(WHY, ""), "malformed"),
                                   ("empty", PLAN.replace("No repository change: " + WHY, ""), "missing plan scope|lists no path")):
            with self.subTest(name):
                self.assertIsNone(no_change(text))
                with self.assertRaisesRegex(Refused, parsed):
                    archived_scope(text)
                with self.assertRaisesRegex(Exception, parsed):
                    native_scope(text)

    def test_the_worker_command_signs_a_draft_with_the_line_and_refuses_it_beside_a_path(self):
        with tempfile.TemporaryDirectory() as scratch:
            cfg = dict(project="fixture/palette", checkoutRoot=scratch, workerImage="fixture")
            action = dict(issue=7, epoch=1, id="b" * 64, stage="refinement")
            area = action_area(cfg, action["id"])
            area.mkdir()
            issue_grant(cfg, action, ["docker", "run", "fixture", "worker"], criteria=CRITERIA)
            grant, out, report = area / "grant", area / "outbox", Path(scratch) / "draft.json"
            tools = Path(scratch) / "tools"
            tools.mkdir()
            for tool in ("node", "ssh-keygen"):
                (tools / tool).symlink_to(shutil.which(tool))
            env = dict(os.environ, PATH=str(tools), PROCESS_WORKER_GRANT=str(grant), PROCESS_WORKER_OUTBOX=str(out))
            def submit(text):
                report.write_text(json.dumps(dict(issue=7, previous=None, text=text)))
                return subprocess.run([grant / "process-worker", "settle", "approved", report], env=env, text=True, capture_output=True)
            mixed = submit(PLAN + "- `a.txt`\n")
            self.assertNotEqual(mixed.returncode, 0)
            self.assertIn("has that one line alone", mixed.stderr)
            self.assertFalse((out / "settle.json").exists())
            signed = submit(PLAN)
            self.assertEqual(signed.returncode, 0, signed.stderr)
            self.assertTrue((out / "settle.json").is_file())


class EmptyDeliveryTests(unittest.TestCase):
    def state(self, handed):
        key = lambda letter: letter * 64
        actions = {key("p"): dict(id=key("p"), issue=123, stage="plan", epoch=1, status="settled", disposition="approved", plan="plan"),
                   key("c"): dict(id=key("c"), issue=123, stage="completion", epoch=1, status="settled", disposition="approved",
                                  inputHead=handed),
                   key("l"): dict(id=key("l"), issue=123, stage="issue-team", epoch=1, status="acknowledged")}
        task = dict(stage="publish-task-pr", active=None, approvedPlan="plan", prReceipt=key("c"), criteria=["It builds."],
                    started=dict(head="a" * 40, branch="issue-123", plan="plan"), launchAdmission=dict(writeFiles=["site/build.ts"]),
                    publicationError=dict(stage="publish-task-pr", error="Refused"))
        return dict(project="o/r", epoch=1, actions=actions, stages={"123/plan": [key("p")]}, issueTeams={"123": key("l")},
                    tasks={"123": task})

    def test_a_handed_off_head_that_is_the_branch_start_parks_the_task_for_its_owner_and_frees_its_seat(self):
        state = self.state("a" * 40)
        self.assertEqual(operational.empty_delivery(state, 123, state["tasks"]["123"]), "a" * 40)
        self.assertTrue(operational.park_delivered(state, 123, 50))
        task, lead = state["tasks"]["123"], state["actions"]["l" * 64]
        own = task["ownerDecision"]
        self.assertEqual((task["stage"], task["publicationError"], lead["status"], lead["disposition"], operational.waits(task)),
                         ("owner-decision", None, "settled", "owner-decision", True))
        self.assertEqual((own["receipt"], own["resume"], own["verify"]["delivered"], own["ask"]), ("p" * 64, "plan", "a" * 40, True))
        packet = operational.packet(state, 123, task, own, "Site build")
        self.assertEqual((packet["options"], packet["action"]), ([VERIFIED, NOT_MET], operational.PREFIX + "p" * 64))
        for words in ("delivered no change", "aaaaaaaaaaaa", "(1) It builds", "site/build.ts", "closes #123 in the process with no PR"):
            self.assertIn(words, packet["evidence"])
        self.assertIn("delivered no change", owner_stop.notice(own))

    def test_a_delivery_with_a_commit_or_a_published_task_is_left_to_publication(self):
        state = self.state("b" * 40)
        self.assertFalse(operational.park_delivered(state, 123, 50))
        state = self.state("a" * 40)
        state["tasks"]["123"]["publication"] = dict(pr=5, head="a" * 40)
        self.assertFalse(operational.park_delivered(state, 123, 50))
        self.assertEqual(state["tasks"]["123"]["stage"], "publish-task-pr")


class ParkTests(unittest.TestCase):
    def setUp(self):
        self.store, self.state, self.task = world()
        deliver(self.state, "p" * 64)

    def test_a_plan_with_no_change_needs_a_probe_and_only_the_declared_candidate_parks(self):
        with self.assertRaisesRegex(Refused, "names the commands its owner runs by hand"):
            operational.require_probe(WHY, [])
        operational.require_probe(WHY, [PROBE])
        operational.require_probe(None, [])
        self.assertEqual(operational.declared(self.task, "p" * 64), WHY)
        self.assertIsNone(operational.declared(self.task, "q" * 64))
        other = dict(issue=7, stage="plan", disposition="approved", plan="q" * 64, id="x")
        self.assertFalse(operational.park(self.state, other, 50))
        self.assertEqual(self.task["stage"], "plan")

    def test_approval_parks_the_task_with_no_seat_and_nothing_is_started_or_reminded(self):
        review = approve(self.state, "p" * 64)
        own = self.task["ownerDecision"]
        self.assertEqual((self.task["stage"], self.task["active"], own["ask"], own["receipt"]),
                         ("owner-decision", None, True, review["id"]))
        self.assertEqual((self.state["actions"]["lead"]["status"], self.state["actions"]["lead"]["disposition"]),
                         ("settled", "owner-decision"))
        self.assertTrue(operational.waits(self.task))
        self.assertEqual(said(self.state)[:2], ("parked", "waits for the owner: verify by hand: its approved plan changes no "
                                                "repository file"))
        with self.assertRaisesRegex(Refused, "stage is not eligible"):
            develop(self.state)
        with self.assertRaisesRegex(Refused, "does not need a new plan draft"):
            authorize_draft(self.state, 7, 1)
        post, ask = Mock(), Mock(return_value="q" * 64)
        for _ in range(3):
            owner_stop.advance({}, self.store, dict(slug="o/r", root="."), self.store.read()[1], lambda: True, post=post,
                               ask=ask, clock=lambda: 100)
        own = self.store.state["tasks"]["7"]["ownerDecision"]
        self.assertEqual((post.call_count, ask.call_count, own["question"], own.get("governor")), (1, 1, "q" * 64, None))
        notice = post.call_args.args[2]
        self.assertIn("changes no repository file (" + WHY + ")", notice)
        self.assertIn("closes #7 in the process with no PR; you set it Done on the board", notice)

    def test_the_alert_stands_alone_and_goes_through_the_owner_alert_queue(self):
        approve(self.state, "p" * 64)
        sent = []
        def herdr(argv, **kwargs):
            argv = [str(part) for part in argv]
            sent.append(argv)
            reply = dict(address="t7") if argv[:2] == ["hc", "run"] else dict(terminals=[], hidden_finished=0)
            return subprocess.CompletedProcess(argv, 0, json.dumps(reply), "")
        with tempfile.TemporaryDirectory() as scratch:
            cfg = dict(project="r", machine="m", witness=str(Path(scratch) / "head"), worktree=scratch, installedHerdr=scratch)
            own = self.task["ownerDecision"]
            named = lambda state, issue: "Protect\nthe environments"
            key = operational.question(cfg, self.store, self.store.read()[1], 7, self.task, own, title=named)
            self.assertEqual(operational.question(cfg, self.store, self.store.read()[1], 7, self.task, own, title=named), key)
            rec = self.store.state["questions"][key]
            details = json.loads(read_plan(Path(scratch) / "head.alerts", rec["details"]))
            self.assertEqual((rec["state"], rec["action"], details["options"]), ("pending", "owner-verify/" + own["receipt"], [VERIFIED, NOT_MET]))
            self.assertFalse(operational.stale(self.state, rec, details))
            # The Alert leaves through the path every owner Alert takes, with its own title and complete text.
            self.assertEqual(alerts.advance_question(cfg, self.store, key, run=herdr)["state"], "reserved")
            launch = next(argv for argv in sent if argv[:2] == ["hc", "run"])
            title, text, options = launch[-4], launch[-3], launch[-2:]
            self.assertEqual((title, options), ("Verify Task #7 by hand: Protect the environments", [VERIFIED, NOT_MET]))
            self.assertNotIn("\n", text)
            for part in ('Task #7 "Protect the environments"', "(1) " + CRITERIA[0][:-1] + "; (2) " + CRITERIA[1],
                         "Run: `pnpm check:environments`; then `pnpm test:infra`", "Where: a checkout of main with gh signed in",
                         "Expect: exit 0 and the line check-github-environments: ok",
                         "closes #7 in the process with no PR; you set it Done on the board", "returns it to planning with your words"):
                self.assertIn(part, text)
            # Once the Task no longer waits on that approval, its unanswered Alert is withdrawn.
            self.store.state["tasks"]["7"]["ownerDecision"]["receipt"] = "0" * 64
            self.assertTrue(operational.stale(self.store.state, rec, details))
            self.assertEqual(alerts.advance_question(cfg, self.store, key, run=herdr)["state"], "superseded")


class AnswerTests(unittest.TestCase):
    def setUp(self):
        self.store, self.state, self.task = world()
        deliver(self.state, "p" * 64)
        self.review = approve(self.state, "p" * 64)
        self.details = operational.packet(self.state, 7, self.task, self.task["ownerDecision"], "Protect the environments")

    def test_verified_records_the_answer_as_evidence_and_closes_the_task_in_the_process(self):
        rec = answered(self.state, "k" * 64, self.details, VERIFIED)
        self.assertTrue(rec["applied"])
        self.assertEqual((self.task["stage"], self.task.get("ownerDecision")), ("done", None))
        self.assertEqual(self.task["verification"]["answer"], "w" * 64)
        self.assertEqual(self.state["landedTasks"]["7"], dict(status="verified-by-owner", record=dict(
            verifiedByOwner="k" * 64, plan="p" * 64, answer="w" * 64)))
        with self.assertRaisesRegex(Refused, "task already landed"):
            register(self.state)
        self.assertEqual(said(self.state)[:2], ("landed", "its owner verified it by hand; closed in the process with no pull "
                                                "request, and the owner sets Done"))
        post = Mock(side_effect=[Refused("the Task's comments could not be read"), None])
        binding = dict(slug="o/r", root=".")
        self.assertFalse(operational.tell_verified(self.store, binding, self.store.read()[1], lambda: True, post=post))
        self.assertTrue(operational.tell_verified(self.store, binding, self.store.read()[1], lambda: True, post=post))
        self.assertFalse(operational.tell_verified(self.store, binding, self.store.read()[1], lambda: True, post=post))
        self.assertEqual(post.call_count, 2)
        body = post.call_args.args[2]
        self.assertIn('you answered "Verified: criteria met"', body)
        self.assertIn("recorded as the Task's verification evidence", body)
        self.assertIn("#7 is closed in the process with no PR; you set it Done on the board.", body)

    def test_any_other_answer_returns_the_task_to_planning_with_the_owners_words(self):
        for answer in (NOT_MET, "staging has no required reviewer"):
            with self.subTest(answer):
                store, state, task = world()
                deliver(state, "p" * 64)
                review = approve(state, "p" * 64)
                details = operational.packet(state, 7, task, task["ownerDecision"], "Protect the environments")
                with tempfile.TemporaryDirectory() as scratch:
                    cfg = dict(witness=str(Path(scratch) / "head"))
                    digest = save_bytes(Path(scratch) / "head.alerts", answer.encode())
                    rec = answered(state, "k" * 64, details, answer, digest)
                    self.assertTrue(rec["applied"])
                    self.assertEqual((task["stage"], task.get("approvedPlan"), task.get("ownerDecision")), ("plan", None, None))
                    self.assertNotIn("7", state.get("landedTasks", {}))
                    self.assertEqual(state["actions"]["lead"]["disposition"], "interrupted")
                    draft = draft_turn(state)
                    self.assertEqual((draft["cause"], draft["plan"], "reviewReceipt" in draft), ("return/" + "k" * 64, "p" * 64, False))
                    text, correction = operational.draft_brief(cfg, draft)
                    self.assertIn("answered that its criteria are not met", text)
                    self.assertEqual(correction, dict(kind="owner-verification", answer=answer))
                settle(state, draft["id"], 1, "approved")
                task.update(active=None, candidatePlan="n" * 64)
                operational.record_draft(task, dict(plan="n" * 64, noChange=None))
                self.assertNotIn("planReturn", task)
                again = review_turn(state)
                self.assertEqual((again["status"], again["id"] != review["id"]), ("reserved", True))

    def test_the_plan_the_owner_checked_may_be_sent_again_unchanged_and_is_reviewed_and_parked_once_more(self):
        from kit.runtime.broker import admitted_stage
        answered(self.state, "k" * 64, self.details, "the staging reviewer is now set")
        draft = draft_turn(self.state)
        self.assertTrue(operational.resubmits(draft, "p" * 64, PLAN))
        for name, action, sha, text in (("another plan", draft, "q" * 64, PLAN), ("a plan with paths", draft, "p" * 64, PLAN.replace(
                "No repository change: " + WHY, "- `a.txt`")), ("no owner answer", dict(draft, planReturn=dict(kind="release")), "p" * 64, PLAN)):
            with self.subTest(name):
                self.assertFalse(operational.resubmits(action, sha, text))
        settle(self.state, draft["id"], 1, "approved")
        self.task.update(active=None)
        operational.record_draft(self.task, dict(plan="p" * 64, noChange=WHY, resubmitted="w" * 64))
        self.assertEqual((operational.resubmitted(self.task, "p" * 64), operational.resubmitted(self.task, "q" * 64)), ("w" * 64, None))
        # The same plan has a review receipt, and is reviewed once more: the owner's answer is the change.
        again = self.state["actions"][admitted_stage(self.state, 7, "plan", "again", 1, require_plan=True)["id"]]
        acknowledge(self.state, again["id"], 1, "t3")
        self.assertEqual((again["plan"], again["id"] != self.review["id"]), ("p" * 64, True))
        text = operational.review_brief(dict(witness="/w/head"), self.task, again, read=lambda root, digest: b"the staging reviewer\nis now set")
        self.assertIn('answered: "the staging reviewer is now set"', text)
        self.assertIn("sent the plan again unchanged", text)
        finish_stage(self.state, 7, again["id"], 1, "approved")
        self.task["approvedPlan"] = "p" * 64
        self.assertTrue(operational.park(self.state, again, 90))
        self.assertEqual((self.task["stage"], self.task["ownerDecision"]["receipt"]), ("owner-decision", again["id"]))
        second = operational.packet(self.state, 7, self.task, self.task["ownerDecision"], "Protect the environments")
        self.assertNotEqual(second["action"], self.details["action"])

    def test_an_answer_for_an_approval_that_is_gone_changes_nothing(self):
        stale = dict(self.details, action="owner-verify/" + "0" * 64)
        rec = answered(self.state, "k" * 64, stale, VERIFIED)
        self.assertNotIn("applied", rec)
        self.assertEqual(self.task["stage"], "owner-decision")
        self.assertNotIn("7", self.state.get("landedTasks", {}))


class ReleaseReturnTests(unittest.TestCase):
    """A hold on a referred draft gets one draft turn on each new kit release."""

    def setUp(self):
        self.store, self.state, self.task = world()
        first = deliver(self.state, "p" * 64, reason=None)
        review = review_turn(self.state)
        review.update(plan="p" * 64, finding="f" * 64)
        acknowledge(self.state, review["id"], 1, "t2")
        finish_stage(self.state, 7, review["id"], 1, "revision-required")
        self.referred = draft_turn(self.state)
        settle(self.state, self.referred["id"], 1, "referred-to-owner")
        self.task.update(active=None, stage="owner-decision", ownerDecision=dict(
            stage="refinement", resume="plan", receipt="s" * 64, asked="s" * 64, governor="stop", defect=True, ask=False,
            reason="the refinement worker referred it without delivering a change, and the Governor held it for process repair",
            stopped="the refinement worker referred it without delivering a change", examined=dict(kit="old", mark="m")))
        self.state["actions"]["lead"].update(status="settled", disposition="owner-decision")
        self.cfg = dict(machine="m")

    def test_only_a_defect_hold_on_a_referred_draft_judged_on_another_release_returns(self):
        self.assertTrue(operational.returnable(self.state, "7", self.task, "new"))
        for name, edit in (("same release", lambda: self.task["ownerDecision"]["examined"].update(kit="new")),
                           ("no release", None), ("already returned", lambda: self.task.update(releaseReturn="new")),
                           ("not a defect", lambda: self.task["ownerDecision"].pop("defect")),
                           ("approved plan", lambda: self.task.update(approvedPlan="p" * 64)),
                           ("another stop", lambda: self.referred.update(disposition="exhausted"))):
            with self.subTest(name):
                kept = json.dumps(self.state)
                if edit:
                    edit()
                self.assertFalse(operational.returnable(self.state, "7", self.task, "new" if edit else None))
                self.state.clear()
                self.state.update(json.loads(kept))
                self.task, self.referred = self.state["tasks"]["7"], self.state["actions"][self.referred["id"]]

    def test_the_hold_returns_once_for_a_release_with_a_new_draft_cause_and_a_brief_line(self):
        self.assertEqual(operational.return_holds(self.cfg, self.store, clock=lambda: 200, release=lambda: "new"), [7])
        self.assertEqual(operational.return_holds(self.cfg, self.store, clock=lambda: 200, release=lambda: "new"), [])
        state = self.store.state
        task = state["tasks"]["7"]
        self.assertEqual((task["stage"], task.get("ownerDecision"), task["releaseReturn"], task["slotWait"]), ("plan", None, "new", 200))
        self.assertEqual(state["actions"]["lead"]["disposition"], "interrupted")
        draft = draft_turn(state)
        self.assertNotEqual(draft["id"], self.referred["id"])
        self.assertTrue(draft["cause"].startswith("return/"))
        self.assertEqual((draft["status"], draft["plan"], draft["previousPlan"], "reviewReceipt" in draft),
                         ("acknowledged", "p" * 64, "p" * 64, True))
        text, correction = operational.draft_brief({}, draft)
        self.assertIn("a ## Scope that declares no repository change", text)
        self.assertIsNone(correction)
        # Referred again under the same release, it is the Governor's again: this rule does not fire twice.
        settle(state, draft["id"], 1, "referred-to-owner")
        task.update(active=None, stage="owner-decision", ownerDecision=dict(self.task["ownerDecision"], examined=dict(kit="older", mark="m")))
        task.pop("planReturn", None)
        self.assertFalse(operational.returnable(state, "7", task, "new"))
        self.assertTrue(operational.returnable(state, "7", task, "newer"))

    def test_another_machine_or_a_development_checkout_returns_nothing(self):
        self.assertEqual(operational.return_holds(dict(machine="other"), self.store, release=lambda: "new"), [])
        self.assertEqual(operational.return_holds(self.cfg, self.store, release=lambda: None), [])
        self.assertEqual(self.store.state["tasks"]["7"]["stage"], "owner-decision")


class WiringTests(unittest.TestCase):
    def test_the_broker_records_the_declaration_with_the_draft_and_parks_on_its_approval(self):
        from kit.runtime.broker import Broker, SettlementShape
        store, state, task = world()
        broker = Broker("r", store, Mock(), {}, lambda: 100, machine="m", review_deadline=60)
        def settled(action, verified, **extra):
            request = dict(schema=1, operation="settle", project="r", issue=7, stage=action["stage"], cause=action["id"], epoch=1,
                           expires=500, target="approved", **extra)
            broker.verify_assessment = Mock(return_value=verified)
            shape = SettlementShape(request, state, broker.verify_coaching)
            shape.bind(action)
            broker._settle_action(state, action, request, shape)
        draft = draft_turn(state)
        settled(draft, dict(plan="p" * 64, resources=None, noChange=WHY, probeContracts=[PROBE]), assessment="d" * 64)
        self.assertEqual((task["candidatePlan"], task["noRepositoryChange"]), ("p" * 64, dict(plan="p" * 64, reason=WHY)))
        review = review_turn(state)
        review["plan"] = "p" * 64
        acknowledge(state, review["id"], 1, "t2")
        settled(review, None)
        self.assertEqual((task["stage"], task["approvedPlan"], task["ownerDecision"]["verify"]),
                         ("owner-decision", "p" * 64, dict(issue=7, plan="p" * 64, why=WHY)))
        self.assertEqual(task["ownerDecision"]["at"], 100)
        self.assertNotIn("started", task)

    def test_the_drafter_and_the_reviewer_are_told_what_the_declaration_means(self):
        from kit.runtime.convergence import owner_asked
        from test_broker_cli_destination import Fixture
        with tempfile.TemporaryDirectory() as scratch:
            draft = Fixture("refinement", scratch, previousPlan="old")
            draft.send()
            self.assertIn("write `No repository change: <reason>` as the only line of ## Scope", draft.brief)
            plain = Fixture("plan", scratch, plan="digest1")
            plain.send()
            self.assertNotIn("declares `No repository change`", plain.brief)
            declared = Fixture("plan", scratch, plan="digest1", task=dict(noRepositoryChange=dict(plan="digest1", reason=WHY)))
            declared.send()
            for text in ("declares `No repository change`", "Reject it with a criterion-gap finding when any written criterion can be "
                         "met or checked by a change to a repository file or by a worker that has the repository and no network access"):
                self.assertIn(text, declared.brief)
        self.assertTrue(owner_asked(dict(ask=True)))
        self.assertFalse(owner_asked(dict(ask=True, verify=dict(plan="p"))))

    def test_the_owners_words_reach_the_next_drafter_as_its_correction(self):
        from test_broker_cli_destination import Fixture
        with tempfile.TemporaryDirectory() as scratch:
            back = Fixture("refinement", scratch, previousPlan="old")
            digest = save_bytes(Path(back.config["witness"]).with_suffix(".alerts"), b"staging has no required reviewer")
            back.action["planReturn"] = dict(kind="owner", receipt="k" * 64, answer=digest)
            back.send()
            self.assertIn("answered that its criteria are not met", back.brief)
            self.assertEqual(back.mocks["issue_grant"].call_args.kwargs["correction"],
                             dict(kind="owner-verification", answer="staging has no required reviewer"))
            release = Fixture("refinement", scratch, previousPlan="old", planReturn=dict(kind="release", receipt="k" * 64, kit="new"))
            release.send()
            self.assertIn("returned it for this turn after a kit release", release.brief)
            self.assertIsNone(release.mocks["issue_grant"].call_args.kwargs["correction"])


if __name__ == "__main__":
    unittest.main()
