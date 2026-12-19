import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import contextlib
import copy
import time
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from kit.runtime.admission import LaunchHeld
from kit.runtime.broker import CapacityFull
from kit.runtime.director_channel import NO_REPLY, DirectorChannel, mailbox
from kit.runtime.dispatch import BudgetExhausted, Refused
from kit.runtime.journal import Conflict
from kit.runtime.reviews import ReviewStopped

MODULE = "kit.runtime.director_channel."
RECEIPT = "a" * 64
OWNER = dict(machine="m", terminal="t1")


class Mailbox:
    """A Director mailbox with a recording store; requests are processed synchronously."""

    def __init__(self, scratch, state=None, **cfg):
        self.cfg = dict(project="o/r", machine="m", worktree=scratch, witness=scratch + "/head", workerImage="image",
                        directorSigningKey="key", targets={}, governorEvidence=scratch + "/gov")
        self.cfg.update(cfg)
        self.area = mailbox(self.cfg, RECEIPT)
        for folder in (self.area, self.area / "requests", self.area / "replies"):
            folder.mkdir(exist_ok=True)
        self.state = dict(owner=dict(OWNER), epoch=3, actions={}, tasks={},
                          directorLaunch=dict(id=RECEIPT, machine="m", state="launched", terminal="t1"))
        self.state.update(state or {})
        self.store = Mock()
        self.store.read.side_effect = lambda: (9, copy.deepcopy(self.state))
        self.broker = Mock()
        self.authority = Mock()
        self.authority.sign.return_value = "sig"
        self.channel = DirectorChannel(self.cfg, self.store, self.broker, self.authority)

    def request(self, operation, **fields):
        packet = dict(nonce=str(uuid4()), operation=operation, **fields)
        (self.area / "requests/request").write_text(json.dumps(packet))
        return packet

    def reply(self, packet):
        path = self.area / "replies/response"
        return json.loads(path.read_text()) if path.exists() and json.loads(path.read_text())["nonce"] == packet["nonce"] else None

    def process(self, operation, *patches, terminal="t1", **fields):
        packet = self.request(operation, **fields)
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch("kit.runtime.director_channel.find_director", return_value=terminal))
            for item in patches:
                stack.enter_context(item)
            self.channel.process(self.area)
        return self.reply(packet)

    def attend(self, *patches, terminal="t1"):
        """Runs only the operation for the pending request, returning its result (or NO_REPLY) and raising its refusals."""
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch("kit.runtime.director_channel.find_director", return_value=terminal))
            for item in patches:
                stack.enter_context(item)
            call = self.channel.receive(self.area)
            if not self.channel.reconcile_before(call):
                return NO_REPLY
            return getattr(self.channel, DirectorChannel.OPERATIONS.get(call.operation, "operate_signed"))(self.area, call)

    def operate(self, operation, *patches, terminal="t1", **fields):
        self.request(operation, **fields)
        return self.attend(*patches, terminal=terminal)


class Fixture(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = scratch.name
        self.box = Mailbox(self.scratch)
        self.addCleanup(self.box.channel.close)

    def another(self, name, **cfg):
        folder = Path(self.scratch) / name
        folder.mkdir()
        box = Mailbox(str(folder), **cfg)
        self.addCleanup(box.channel.close)
        return box


class ProcessGateTests(Fixture):
    def test_a_request_is_ignored_unless_it_is_new_from_the_launched_registered_terminal(self):
        box = self.box
        self.assertIsNone(box.channel.process(box.area))  # no request file yet
        self.assertEqual(box.process("intake-status")["result"], dict(project="o/r", taskIntakePaused=False))
        # replaying the answered nonce never runs the operation twice
        packet = json.loads((box.area / "requests/request").read_text())
        box.store.read.reset_mock()
        with patch("kit.runtime.director_channel.find_director", return_value="t1"):
            box.channel.process(box.area)
        box.store.read.assert_not_called()
        # a published ticket for a new nonce is promoted to the current response without re-running
        nonce = str(uuid4())
        (box.area / "requests/request").write_text(json.dumps(dict(nonce=nonce, operation="intake-status")))
        ticket = box.area / "replies" / nonce
        ticket.write_text(json.dumps(dict(nonce=nonce, accepted=True, result="cached")))
        box.channel.process(box.area)
        self.assertEqual(json.loads((box.area / "replies/response").read_text())["result"], "cached")
        self.assertFalse((box.area / "replies" / packet["nonce"]).exists())
        for name, edit in (("other launch", lambda s: s["directorLaunch"].update(id="b" * 64)),
                           ("other machine", lambda s: s["directorLaunch"].update(machine="x")),
                           ("not launched", lambda s: s["directorLaunch"].update(state="attaching")),
                           ("no launch", lambda s: s.pop("directorLaunch"))):
            with self.subTest(name):
                fresh = self.another(name.replace(" ", "-"))
                edit(fresh.state)
                self.assertIsNone(fresh.process("intake-status"))
        with self.assertRaisesRegex(Refused, "registered live terminal"):
            box.process("intake-status", terminal="t2")
        with self.assertRaisesRegex(Refused, "registered live terminal"):
            box.process("intake-status", terminal=None)
        box.state["directorLaunch"]["caller"] = "agent-1"
        with patch("kit.runtime.director.caller_identity", return_value="agent-2"), \
                patch("kit.runtime.herdr.verify_director_session", return_value={}), \
                self.assertRaisesRegex(Refused, "previous caller session"):
            box.process("intake-status")
        with patch("kit.runtime.director.caller_identity", return_value="agent-1"), \
                patch("kit.runtime.herdr.verify_director_session", return_value={}):
            self.assertTrue(box.process("intake-status")["accepted"])
        # a store that shares its reads is observed afresh for each unanswered request
        class Sharing(Mock):
            def read_fresh(self):
                return 9, dict(box.state, taskIntakePaused=True)
        box.state["directorLaunch"].pop("caller")
        box.channel.store = Sharing()
        box.request("intake-status")
        with patch("kit.runtime.director_channel.find_director", return_value="t1"):
            self.assertTrue(box.channel.receive(box.area).state["taskIntakePaused"])

    def test_refusals_holds_and_stops_become_unaccepted_replies(self):
        box = self.box
        box.state["owner"] = dict(machine="m", terminal="other")
        self.assertEqual(box.process("answer", id="b" * 64)["accepted"], False)
        box.state["owner"] = dict(OWNER)
        held = box.process("sessions", patch.object(box.channel, "inventory_capacity", Mock(side_effect=LaunchHeld("busy"))))
        self.assertEqual(held["stop"], dict(issue=None, next="await-project-admission", reason="busy"))
        box.state["tasks"] = {"7": dict(stage="plan")}
        for error in (BudgetExhausted("budget"), ReviewStopped("stopped")):  # each reply says why it was refused
            with patch("kit.runtime.director_channel.stop_guidance", return_value=None):
                stopped = box.process("dispatch", patch.object(box.channel, "dispatch", Mock(side_effect=error)), issue=7)
            self.assertEqual(stopped, dict(nonce=stopped["nonce"], accepted=False,
                                           stop=dict(issue=7, stage="plan", next="route-owner-decision",
                                                     reason=f"The broker refused this dispatch: {error}.")))
        with patch("kit.runtime.director_channel.stop_guidance", return_value=dict(issue=7, next="x")):
            guided = box.process("dispatch", patch.object(box.channel, "dispatch", Mock(side_effect=ReviewStopped("s"))), issue=7)
        self.assertEqual(guided["stop"], dict(issue=7, next="x", reason="The broker refused this dispatch: s."))
        # a correction with no development turn left names the owner route, not the step that was refused
        with patch("kit.runtime.director_channel.stop_guidance", return_value=dict(issue=7, next="dispatch-verified-correction")), \
                patch("kit.runtime.owner_stop.spent_correction", return_value=dict(id="c1")):
            spent = box.process("dispatch", patch.object(box.channel, "dispatch", Mock(side_effect=BudgetExhausted("b"))), issue=7)
        self.assertEqual(spent["stop"]["next"], "route-owner-decision")
        self.assertIn("no turn left", spent["stop"]["reason"])
        # split rejections carry a corrective stop only for the owning Director
        box.state["actions"]["c" * 64] = dict(issue=11)
        split = box.process("split-review", patch.object(box.channel.pool, "submit", Mock(side_effect=Refused("bad split"))),
                            id="c" * 64, targets=[1, 2])
        self.assertEqual(split["stop"], dict(issue=11, next="correct-split", sourceReview="c" * 64, reason="bad split"))
        box.state["owner"] = dict(machine="m", terminal="elsewhere")
        self.assertNotIn("stop", box.process("split-review", id="c" * 64, targets=[1, 2]))


class ProcessOperationTests(Fixture):
    def test_intake_pause_is_retried_on_conflict_and_inventory_session_and_coaching_read_the_owned_state(self):
        box = self.box
        box.store.append.side_effect = [Conflict("race"), None]
        self.assertEqual(box.operate("pause-intake")["taskIntakePaused"], True)
        self.assertEqual(box.store.append.call_count, 2)
        self.assertEqual(box.store.append.call_args.args[1]["taskIntakePaused"], True)
        box.state["taskIntakePaused"] = True
        box.store.append.reset_mock(side_effect=True)
        self.assertEqual(box.operate("pause-intake")["taskIntakePaused"], True)
        box.store.append.assert_not_called()
        self.assertEqual(box.operate("resume-intake")["taskIntakePaused"], False)
        box.store.append.side_effect = Conflict("always")
        box.state["taskIntakePaused"] = False
        with self.assertRaises(Conflict):
            box.operate("pause-intake")
        self.assertEqual(box.store.append.call_count, 9)
        box.state["owner"] = dict(machine="m", terminal="other")
        with self.assertRaises(Refused):
            box.operate("intake-status")
        box.state["owner"] = dict(OWNER)
        with patch("kit.runtime.herdr.owned_session", return_value={"s": 1}) as session:
            self.assertEqual(box.operate("session", id="d" * 64), {"s": 1})
        self.assertEqual(session.call_args.args[2:], (OWNER, "d" * 64))
        with patch("kit.runtime.coaching.director_report", return_value={"c": 1}) as report:
            self.assertEqual(box.operate("ack-coaching", id="d" * 64), {"c": 1})
            self.assertEqual(report.call_args.kwargs, dict(acknowledge=True))
            box.operate("coaching-report", id="d" * 64)
            self.assertEqual(report.call_args.kwargs, dict(acknowledge=False))
        box.broker.capacity.return_value = (4, ["t1", "t2"])
        with patch("kit.runtime.director.occupied_issues", return_value={5}):
            self.assertEqual(box.operate("sessions"), dict(live=1, cap=4, workers=2))
        box.state["retirement"] = {"successor": "x"}
        with self.assertRaises(Refused):
            box.operate("sessions")
        del box.state["retirement"]
        paused = Mock(return_value=(2, ["a"]))
        box.channel.inventory_capacity = paused
        with patch("kit.runtime.director.occupied_issues", return_value=set()):
            self.assertEqual(box.operate("sessions")["cap"], 2)
        # session mutation requires project dispatch to be enabled
        with patch("kit.runtime.guard_sessions.reap_worker", return_value={"r": 1}) as reap, \
                patch("kit.runtime.herdr.archive_session", return_value={"a": 1}) as archive, \
                patch("kit.runtime.guard_sessions.cleanup_candidates", return_value=["c"]) as cleanup:
            self.assertEqual(box.operate("cleanup-candidates"), ["c"])
            for operation in ("reap-session", "archive-session"):
                with self.assertRaises(Refused):
                    box.operate(operation, id="d" * 64)
            box.cfg["dispatchEnabled"] = True
            self.assertEqual(box.operate("reap-session", id="d" * 64), {"r": 1})
            self.assertEqual(box.operate("archive-session", id="d" * 64), {"a": 1})
            reap.assert_called_once()
            archive.assert_called_once()
            cleanup.assert_called_once_with(box.cfg, box.state, OWNER)

    def test_review_permits_directions_rulings_and_answers_are_read_only_for_the_owning_director(self):
        box = self.box
        box.cfg["dispatchEnabled"] = True
        raw = json.dumps(dict(subject="s", source="src", reason="r", expires=5)).encode()
        digest = hashlib.sha256(raw).hexdigest()
        (box.area / "requests" / ("review-" + digest)).write_bytes(raw)
        box.broker.apply.return_value = {"permit": 1}
        self.assertEqual(box.operate("permit-review", id=digest), {"permit": 1})
        event = box.broker.apply.call_args.args[0]
        self.assertEqual((event["operation"], event["epoch"], event["subject"]), ("issue-review-permit", 3, "s"))
        self.assertEqual(box.broker.apply.call_args.args[1], "sig")
        bad = json.dumps(dict(subject="s")).encode()
        (box.area / "requests" / ("review-" + hashlib.sha256(bad).hexdigest())).write_bytes(bad)
        with self.assertRaises(Refused):
            box.operate("permit-review", id=hashlib.sha256(bad).hexdigest())
        with self.assertRaises(FileNotFoundError):
            box.operate("permit-review", id="e" * 64)
        (box.area / "requests" / ("review-" + "f" * 64)).write_bytes(b"{}")
        with self.assertRaises(Refused):
            box.operate("permit-review", id="f" * 64)
        box.cfg["dispatchEnabled"] = False
        with self.assertRaises(Refused):
            box.operate("permit-review", id=digest)
        with patch("kit.runtime.reviews.accept_scope_review", return_value={"ok": 1}) as accept:
            self.assertEqual(box.operate("accept-review", id="d" * 64), {"ok": 1})
        self.assertEqual(accept.call_args.args[1:], (OWNER, 3, "d" * 64))
        with patch("kit.runtime.directions.direction_page", return_value={"page": 1}) as page:
            self.assertEqual(box.operate("directions", after=4), {"page": 1})
            page.assert_called_once_with(box.state, 4)
        with patch("kit.runtime.directions.direction_text", return_value={"text": 1}) as text:
            box.state["directions"] = {"d" * 64: {"row": 1}}
            self.assertEqual(box.operate("direction", id="d" * 64), {"text": 1})
            text.assert_called_once_with(box.cfg, {"row": 1})
        with self.assertRaises(Refused):
            box.operate("direction", id="e" * 64)
        box.state["instructionConflicts"] = {"e" * 64: 1}
        with patch("kit.runtime.director_channel.read_plan", return_value=b'{"conflict": 1}') as plan:
            self.assertEqual(box.operate("direction", id="e" * 64), {"conflict": 1})
            self.assertTrue(str(plan.call_args.args[0]).endswith("head.directions"))
        with patch("kit.runtime.director_channel.read_case", return_value={"ruling": 1}) as case:
            self.assertEqual(box.operate("ruling", id="d" * 64), {"ruling": 1})
            self.assertEqual(case.call_args.args[1:], ("d" * 64, box.cfg["governorEvidence"], box.authority))
        box.state["questions"] = {"d" * 64: dict(state="answered", issue=3, answer="digest", applied=True)}
        with patch("kit.runtime.director_channel.read_plan", return_value=b"yes") as plan:
            self.assertEqual(box.operate("answer", id="d" * 64), dict(id="d" * 64, issue=3, answer="yes", applied=True))
        box.state["questions"]["d" * 64]["state"] = "pending"
        with self.assertRaises(Refused):
            box.operate("answer", id="d" * 64)
        for operation, fields in (("permit-review", dict(id=digest)), ("direction", dict(id="d" * 64)),
                                  ("ruling", dict(id="d" * 64)), ("answer", dict(id="d" * 64)),
                                  ("review-evidence", dict(issue=3)), ("next", dict(streams=[])),
                                  ("dispatch", dict(issue=3)), ("completion-evidence", dict(issue=3))):
            with self.subTest(operation):
                box.state["owner"] = dict(machine="m", terminal="other")
                with self.assertRaises(Refused):
                    box.operate(operation, **fields)
                box.state["owner"] = dict(OWNER)

    def test_start_and_resume_are_signed_by_the_director_and_bootstrap_the_first_action(self):
        box = self.box
        box.broker.apply.return_value = dict(brief=dict(epoch=3, owner=dict(OWNER)))
        result = box.operate("start")
        event = box.broker.apply.call_args.args[0]
        self.assertEqual((event["operation"], event["revision"], event["terminal"]), ("start", 9, "t1"))
        self.assertEqual(box.broker.apply.call_args.args[1], "sig")
        self.assertEqual(result, dict(brief=dict(epoch=3, owner=OWNER)))
        # a start after the Director already began is a resume, bound to the epoch
        box.state["directorLaunch"]["startedAtMs"] = 5
        on_start = Mock()
        box.channel.on_start = on_start
        box.operate("start")
        event = box.broker.apply.call_args.args[0]
        self.assertEqual((event["operation"], event["epoch"]), ("resume", 3))
        on_start.assert_called_once_with(box.state)  # the client's start request still activates registration defaults
        box.state["directorLaunch"].pop("startedAtMs")
        box.operate("start")
        self.assertEqual(box.broker.apply.call_args.args[0]["operation"], "start")
        self.assertEqual(on_start.call_count, 2)
        box.operate("resume")
        self.assertEqual(on_start.call_count, 2)

    def test_automatic_sources_reconcile_before_resume_and_start_collects_the_bootstrap_action(self):
        box = self.another("auto", automaticSources=True)
        box.broker.apply.return_value = dict(brief=dict(epoch=3, owner=dict(OWNER)))
        sources = {"1": {"n": 1}, "2": {"n": 2}}
        with patch.object(box.channel, "reconcile_context", return_value=None):
            self.assertIs(box.operate("resume"), NO_REPLY)
        box.broker.apply.assert_not_called()
        with patch.object(box.channel, "reconcile_context", return_value=(sources, {"9": {"c": 1}})):
            result = box.operate("resume")
        brief = result["brief"]
        self.assertEqual((brief["sourceReadback"], brief["sourceReadbackCount"], brief["creationReadback"]),
                         (sources, 2, {"9": {"c": 1}}))
        box.state["owner"] = dict(machine="m", terminal="other")
        with self.assertRaises(Refused):
            box.operate("resume")
        box.state["owner"] = dict(OWNER)
        box.state["tasks"] = {"4": dict(stage="plan")}
        with patch.object(box.channel, "reconcile_context", return_value=({"4": dict(next="resume-existing-pr")}, {})):
            with self.assertRaisesRegex(LaunchHeld, "Task #4 requires resume-existing-pr before dispatch."):
                box.operate("dispatch", issue=4)
        # the first start schedules the bootstrap and replies only after it is collected
        saved = dict(epoch=3, action=dict(next="dispatched"))
        box.broker.apply.return_value = dict(brief=dict(epoch=3, owner=dict(OWNER), director_bootstrap=saved))
        with patch("kit.runtime.director_channel.released_hold", return_value=False):
            result = box.operate("start")
        self.assertEqual(result["bootstrap"], saved)
        box.broker.apply.return_value = dict(brief=dict(epoch=3, owner=dict(OWNER)))
        future = Mock()
        future.done.return_value = False
        with patch.object(box.channel.pool, "submit", return_value=future) as submit:
            self.assertIs(box.operate("start"), NO_REPLY)
            submit.assert_called_once()
            self.assertIs(box.channel.boot_future, future)
            self.assertIs(box.operate("start"), NO_REPLY)
        future.done.return_value = True
        future.result.return_value = dict(action=dict(next="dispatched"))
        box.channel.boot_check_at = 99
        self.assertIs(box.operate("start"), NO_REPLY)
        self.assertEqual((box.channel.boot_future, box.channel.boot_check_at), (None, 0))

class ProcessTrackerTests(Fixture):
    def drain(self, operation, **fields):
        """Re-presents the same request until the background tracker read completes."""
        box = self.box
        packet = box.request(operation, **fields)
        for _ in range(200):
            result = box.attend()
            if result is not NO_REPLY:
                return result
            time.sleep(.01)
        self.fail("tracker read never completed")

    def test_tracker_reports_run_off_the_mailbox_thread_and_only_the_requesting_nonce_receives_them(self):
        box = self.box
        binding = dict(slug="o/r", root="/r", branch="main", project={})
        with patch(MODULE + "project_binding", return_value=binding), \
                patch("kit.runtime.blockers.dependency_graph", return_value={"graph": 1}) as graph, \
                patch("kit.runtime.refill.acknowledge_dependencies") as acknowledged, \
                patch("kit.runtime.task_completion.completion_evidence", return_value={"done": 1}) as completion:
            self.assertEqual(self.drain("blockers", issue=5), {"graph": 1})
            graph.assert_called_once_with(binding, 5)
            self.assertEqual(acknowledged.call_args.args[1:], (OWNER, 3, {"graph": 1}))
            self.assertEqual(self.drain("completion-evidence", issue=5), {"done": 1})
            self.assertEqual(completion.call_args.args[2], 5)
            self.assertEqual(completion.call_args.kwargs, dict(cfg=box.cfg))
        with patch(MODULE + "project_binding", return_value=dict(binding, slug="other")):
            with self.assertRaises(Refused):
                box.operate("blockers", issue=5)
        box.channel.tracker_request = None
        split = Mock(return_value={"split": 1})
        with patch.object(box.channel, "split_task", split):
            self.assertEqual(self.drain("split-review", id="c" * 64, targets=[1, 2]), {"split": 1})
        self.assertEqual(split.call_args.args[1:], (OWNER, 3))
        # a pending read for one nonce is discarded when another request arrives, so a stale answer is never delivered
        pending = Mock()
        pending.done.return_value = True
        box.channel.tracker_request = ("old-nonce", pending)
        with patch(MODULE + "project_binding", return_value=binding):
            self.assertIs(box.operate("completion-evidence", issue=5), NO_REPLY)
        self.assertIsNone(box.channel.tracker_request)
        box.channel.tracker_request = ("old-nonce", Mock(done=Mock(return_value=False)))
        self.assertIs(box.operate("blockers", issue=5), NO_REPLY)
        self.assertEqual(box.channel.tracker_request[0], "old-nonce")


class ProcessReviewEvidenceTests(Fixture):
    def test_review_evidence_reads_the_stopped_review_adopted_pull_request_or_plan_history_without_dispatching(self):
        box = self.box
        for state, message in ((dict(), "unknown task"),):
            with self.subTest(message):
                with self.assertRaises(Refused):
                    box.operate("review-evidence", issue=8)
        box.state["tasks"] = {"8": dict(stage="plan")}
        history = dict(turnsUsed=0)
        with patch("kit.runtime.plan_history.progress", return_value=history), \
                patch("kit.runtime.reviews.stopped_review_case", return_value=None) as case:
            with self.assertRaises(Refused):
                box.operate("review-evidence", issue=8)  # no current stopped review
            self.assertTrue(case.call_args.kwargs["inspect"])
        history = dict(turnsUsed=2)
        with patch("kit.runtime.plan_history.progress", return_value=history), \
                patch("kit.runtime.reviews.stopped_review_case", return_value=dict(issue=8, stage="qa")):
            self.assertEqual(box.operate("review-evidence", issue=8), dict(issue=8, stage="qa"))
            box.state["tasks"]["8"]["reviewStop"] = dict(stage="plan")
            self.assertEqual(box.operate("review-evidence", issue=8), dict(issue=8, stage="qa", planReview=history))
        box.state["tasks"] = {}
        box.state["migrationInventory"] = {"9": dict(pr=44, head="h" * 40)}
        box.state["actions"] = {"q1": dict(issue=9, stage="qa", status="settled", disposition="approved", assessment="dg",
                                           inputHead="h" * 40, existingPr=44, id="q1"),
                                "x1": dict(issue=9, stage="plan", id="x1"),
                                "q2": dict(issue=9, stage="native-review", reviewStage="plan", status="settled", id="q2",
                                           existingPr=45)}
        with patch("kit.runtime.plan_history.progress", return_value=dict(turnsUsed=1)), \
                patch("kit.runtime.director_channel.read_plan", return_value=b'{"qa": "report"}'), \
                patch("kit.runtime.directions.effective", return_value=["d"]):
            result = box.operate("review-evidence", issue=9)
        self.assertEqual((result["pr"], result["observedHead"], result["directions"]), (44, "h" * 40, ["d"]))
        self.assertEqual([row["id"] for row in result["reviews"]], ["q1", "q2"])
        self.assertEqual(result["reviews"][0]["report"], {"qa": "report"})
        self.assertNotIn("report", result["reviews"][1])
        # a current review assignment is reported with the verdict that preceded it
        box.state.update(migrationInventory={}, tasks={"8": dict(stage="plan")}, reviewAssignments={
            "a1": dict(issue=8, finding=None), "a2": dict(issue=3, finding=None), "a3": dict(issue=8, finding="f")})
        box.state["actions"] = {"a1": dict(disposition="exhausted", missingVerdict="none", ordinal=2)}
        with patch("kit.runtime.plan_history.progress", return_value=dict(turnsUsed=1)), \
                patch("kit.runtime.reviews.stopped_review_case", return_value=None), \
                patch("kit.runtime.reviews.current_assignment", return_value=True), \
                patch("kit.runtime.reviews.last_authoritative_review", return_value="verdict"):
            result = box.operate("review-evidence", issue=8)
        self.assertEqual((result["assignment"], result["disposition"], result["previousVerdict"], result["ordinal"]),
                         (dict(issue=8, finding=None), "exhausted", "verdict", 2))


if __name__ == "__main__":
    unittest.main()
