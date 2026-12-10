import contextlib
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from kit.runtime.admission import LaunchHeld
from kit.runtime.broker import CapacityFull
from kit.runtime.director_channel import DirectorChannel, mailbox
from kit.runtime.dispatch import BudgetExhausted, Refused
from kit.runtime.journal import Conflict
from kit.runtime.reviews import ReviewStopped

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

    def test_refusals_holds_and_stops_become_unaccepted_replies(self):
        box = self.box
        box.state["owner"] = dict(machine="m", terminal="other")
        self.assertEqual(box.process("answer", id="b" * 64)["accepted"], False)
        box.state["owner"] = dict(OWNER)
        held = box.process("sessions", patch.object(box.channel, "inventory_capacity", Mock(side_effect=LaunchHeld("busy"))))
        self.assertEqual(held["stop"], dict(issue=None, next="await-project-admission", reason="busy"))
        box.state["tasks"] = {"7": dict(stage="plan")}
        for error in (BudgetExhausted("budget"), ReviewStopped("stopped")):
            with patch("kit.runtime.director_channel.stop_guidance", return_value=None):
                stopped = box.process("dispatch", patch.object(box.channel, "dispatch", Mock(side_effect=error)), issue=7)
            self.assertEqual(stopped, dict(nonce=stopped["nonce"], accepted=False,
                                           stop=dict(issue=7, stage="plan", next="route-owner-decision")))
        with patch("kit.runtime.director_channel.stop_guidance", return_value=dict(issue=7, next="x")):
            guided = box.process("dispatch", patch.object(box.channel, "dispatch", Mock(side_effect=ReviewStopped("s"))), issue=7)
        self.assertEqual(guided["stop"], dict(issue=7, next="x"))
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
        self.assertEqual(box.process("pause-intake")["result"]["taskIntakePaused"], True)
        self.assertEqual(box.store.append.call_count, 2)
        self.assertEqual(box.store.append.call_args.args[1]["taskIntakePaused"], True)
        box.state["taskIntakePaused"] = True
        box.store.append.reset_mock(side_effect=True)
        self.assertEqual(box.process("pause-intake")["result"]["taskIntakePaused"], True)
        box.store.append.assert_not_called()
        self.assertEqual(box.process("resume-intake")["result"]["taskIntakePaused"], False)
        box.store.append.side_effect = Conflict("always")
        box.state["taskIntakePaused"] = False
        with self.assertRaises(Conflict):
            box.process("pause-intake")
        self.assertEqual(box.store.append.call_count, 9)
        box.state["owner"] = dict(machine="m", terminal="other")
        self.assertEqual(box.process("intake-status")["accepted"], False)
        box.state["owner"] = dict(OWNER)
        with patch("kit.runtime.herdr.owned_session", return_value={"s": 1}) as session:
            self.assertEqual(box.process("session", id="d" * 64)["result"], {"s": 1})
        self.assertEqual(session.call_args.args[2:], (OWNER, "d" * 64))
        with patch("kit.runtime.coaching.director_report", return_value={"c": 1}) as report:
            self.assertEqual(box.process("ack-coaching", id="d" * 64)["result"], {"c": 1})
            self.assertEqual(report.call_args.kwargs, dict(acknowledge=True))
            box.process("coaching-report", id="d" * 64)
            self.assertEqual(report.call_args.kwargs, dict(acknowledge=False))
        box.broker.capacity.return_value = (4, ["t1", "t2"])
        with patch("kit.runtime.director.occupied_issues", return_value={5}):
            self.assertEqual(box.process("sessions")["result"], dict(live=1, cap=4, workers=2))
        box.state["retirement"] = {"successor": "x"}
        self.assertEqual(box.process("sessions")["accepted"], False)
        del box.state["retirement"]
        paused = Mock(return_value=(2, ["a"]))
        box.channel.inventory_capacity = paused
        with patch("kit.runtime.director.occupied_issues", return_value=set()):
            self.assertEqual(box.process("sessions")["result"]["cap"], 2)
        # session mutation requires project dispatch to be enabled
        with patch("kit.runtime.guard_sessions.reap_worker", return_value={"r": 1}) as reap, \
                patch("kit.runtime.herdr.archive_session", return_value={"a": 1}) as archive, \
                patch("kit.runtime.guard_sessions.cleanup_candidates", return_value=["c"]) as cleanup:
            self.assertEqual(box.process("cleanup-candidates")["result"], ["c"])
            for operation in ("reap-session", "archive-session"):
                self.assertEqual(box.process(operation, id="d" * 64)["accepted"], False)
            box.cfg["dispatchEnabled"] = True
            self.assertEqual(box.process("reap-session", id="d" * 64)["result"], {"r": 1})
            self.assertEqual(box.process("archive-session", id="d" * 64)["result"], {"a": 1})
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
        self.assertEqual(box.process("permit-review", id=digest)["result"], {"permit": 1})
        event = box.broker.apply.call_args.args[0]
        self.assertEqual((event["operation"], event["epoch"], event["subject"]), ("issue-review-permit", 3, "s"))
        self.assertEqual(box.broker.apply.call_args.args[1], "sig")
        bad = json.dumps(dict(subject="s")).encode()
        (box.area / "requests" / ("review-" + hashlib.sha256(bad).hexdigest())).write_bytes(bad)
        self.assertEqual(box.process("permit-review", id=hashlib.sha256(bad).hexdigest())["accepted"], False)
        with self.assertRaises(FileNotFoundError):
            box.process("permit-review", id="e" * 64)
        (box.area / "requests" / ("review-" + "f" * 64)).write_bytes(b"{}")
        self.assertEqual(box.process("permit-review", id="f" * 64)["accepted"], False)
        box.cfg["dispatchEnabled"] = False
        self.assertEqual(box.process("permit-review", id=digest)["accepted"], False)
        with patch("kit.runtime.reviews.accept_scope_review", return_value={"ok": 1}) as accept:
            self.assertEqual(box.process("accept-review", id="d" * 64)["result"], {"ok": 1})
        self.assertEqual(accept.call_args.args[1:], (OWNER, 3, "d" * 64))
        with patch("kit.runtime.directions.direction_page", return_value={"page": 1}) as page:
            self.assertEqual(box.process("directions", after=4)["result"], {"page": 1})
            page.assert_called_once_with(box.state, 4)
        with patch("kit.runtime.directions.direction_text", return_value={"text": 1}) as text:
            box.state["directions"] = {"d" * 64: {"row": 1}}
            self.assertEqual(box.process("direction", id="d" * 64)["result"], {"text": 1})
            text.assert_called_once_with(box.cfg, {"row": 1})
        self.assertEqual(box.process("direction", id="e" * 64)["accepted"], False)
        box.state["instructionConflicts"] = {"e" * 64: 1}
        with patch("kit.runtime.director_channel.read_plan", return_value=b'{"conflict": 1}') as plan:
            self.assertEqual(box.process("direction", id="e" * 64)["result"], {"conflict": 1})
            self.assertTrue(str(plan.call_args.args[0]).endswith("head.directions"))
        with patch("kit.runtime.director_channel.read_case", return_value={"ruling": 1}) as case:
            self.assertEqual(box.process("ruling", id="d" * 64)["result"], {"ruling": 1})
            self.assertEqual(case.call_args.args[1:], ("d" * 64, box.cfg["governorEvidence"], box.authority))
        box.state["questions"] = {"d" * 64: dict(state="answered", issue=3, answer="digest", applied=True)}
        with patch("kit.runtime.director_channel.read_plan", return_value=b"yes") as plan:
            self.assertEqual(box.process("answer", id="d" * 64)["result"], dict(id="d" * 64, issue=3, answer="yes", applied=True))
        box.state["questions"]["d" * 64]["state"] = "pending"
        self.assertEqual(box.process("answer", id="d" * 64)["accepted"], False)
        for operation, fields in (("permit-review", dict(id=digest)), ("direction", dict(id="d" * 64)),
                                  ("ruling", dict(id="d" * 64)), ("answer", dict(id="d" * 64)),
                                  ("review-evidence", dict(issue=3)), ("next", dict(streams=[])),
                                  ("dispatch", dict(issue=3)), ("completion-evidence", dict(issue=3))):
            with self.subTest(operation):
                box.state["owner"] = dict(machine="m", terminal="other")
                self.assertEqual(box.process(operation, **fields)["accepted"], False)
                box.state["owner"] = dict(OWNER)

    def test_start_and_resume_are_signed_by_the_director_and_bootstrap_the_first_action(self):
        box = self.box
        box.broker.apply.return_value = dict(brief=dict(epoch=3, owner=dict(OWNER)))
        reply = box.process("start")
        event = box.broker.apply.call_args.args[0]
        self.assertEqual((event["operation"], event["revision"], event["terminal"]), ("start", 9, "t1"))
        self.assertEqual(box.broker.apply.call_args.args[1], "sig")
        self.assertEqual(reply["result"], dict(brief=dict(epoch=3, owner=OWNER)))
        # a start after the Director already began is a resume, bound to the epoch
        box.state["directorLaunch"]["startedAtMs"] = 5
        on_start = Mock()
        box.channel.on_start = on_start
        box.process("start")
        event = box.broker.apply.call_args.args[0]
        self.assertEqual((event["operation"], event["epoch"]), ("resume", 3))
        on_start.assert_called_once_with(box.state)  # the client's start request still activates registration defaults
        box.state["directorLaunch"].pop("startedAtMs")
        box.process("start")
        self.assertEqual(box.broker.apply.call_args.args[0]["operation"], "start")
        self.assertEqual(on_start.call_count, 2)
        box.process("resume")
        self.assertEqual(on_start.call_count, 2)

    def test_automatic_sources_reconcile_before_resume_and_start_collects_the_bootstrap_action(self):
        box = self.another("auto", automaticSources=True)
        box.broker.apply.return_value = dict(brief=dict(epoch=3, owner=dict(OWNER)))
        sources = {"1": {"n": 1}, "2": {"n": 2}}
        with patch.object(box.channel, "reconcile_context", return_value=None):
            self.assertIsNone(box.process("resume"))
        box.broker.apply.assert_not_called()
        with patch.object(box.channel, "reconcile_context", return_value=(sources, {"9": {"c": 1}})):
            reply = box.process("resume")
        brief = reply["result"]["brief"]
        self.assertEqual((brief["sourceReadback"], brief["sourceReadbackCount"], brief["creationReadback"]),
                         (sources, 2, {"9": {"c": 1}}))
        box.state["owner"] = dict(machine="m", terminal="other")
        self.assertEqual(box.process("resume")["accepted"], False)
        box.state["owner"] = dict(OWNER)
        box.state["tasks"] = {"4": dict(stage="plan")}
        with patch.object(box.channel, "reconcile_context", return_value=({"4": dict(next="resume-existing-pr")}, {})):
            held = box.process("dispatch", issue=4)
        self.assertEqual(held["stop"]["reason"], "Task #4 requires resume-existing-pr before dispatch.")
        # the first start schedules the bootstrap and replies only after it is collected
        saved = dict(epoch=3, action=dict(next="dispatched"))
        box.broker.apply.return_value = dict(brief=dict(epoch=3, owner=dict(OWNER), director_bootstrap=saved))
        with patch("kit.runtime.director_channel.released_hold", return_value=False):
            reply = box.process("start")
        self.assertEqual(reply["result"]["bootstrap"], saved)
        box.broker.apply.return_value = dict(brief=dict(epoch=3, owner=dict(OWNER)))
        future = Mock()
        future.done.return_value = False
        with patch.object(box.channel.pool, "submit", return_value=future) as submit:
            self.assertIsNone(box.process("start"))
            submit.assert_called_once()
            self.assertIs(box.channel.boot_future, future)
            self.assertIsNone(box.process("start"))
        future.done.return_value = True
        future.result.return_value = dict(action=dict(next="dispatched"))
        box.channel.boot_check_at = 99
        self.assertIsNone(box.process("start"))
        self.assertEqual((box.channel.boot_future, box.channel.boot_check_at), (None, 0))


if __name__ == "__main__":
    unittest.main()
