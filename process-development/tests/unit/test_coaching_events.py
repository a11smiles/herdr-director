import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone

from kit.runtime.broker import admitted_stage
from kit.runtime.coaching import prepare_window, verify_events
from kit.runtime.dispatch import Refused, record_launch
from kit.runtime.worker_receipts import action_area, issue_grant, receive
from test_effects import MemoryStore


class CoachingEventTests(unittest.TestCase):
    def test_settlement_keeps_earlier_evidence_when_logs_rotate_without_counting_replays(self):
        from kit.runtime.coaching import COUNTERS
        from kit.runtime.plans import save_bytes
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root/"head.coaching-evidence"
            end = 200000
            def session(name, counts):
                rows = [[stamp,dict(dict.fromkeys(COUNTERS,0),entries=count)] for stamp,count in counts]
                return dict(source=name*64,nested=False,unread=0,rows=rows)
            def snapshot(sessions):
                return save_bytes(archive,json.dumps(dict(harness="codex",unread=0,sessions=sessions)).encode())
            ack = snapshot([session("a",[(end-7,1)]),session("b",[(end-4,2),(end-2,3)])])
            settle = snapshot([session("b",[(end-4,2),(end-2,1),(end-1,1)]),session("c",[(end-2,2)])])
            store = MemoryStore()
            store.state.update(owner={"machine":"mine"},actions={"receipt":dict(stage="development",reservedAt=end-8,
                               acknowledgedAt=end-2,settledAt=end-1,coachingSnapshots=dict(ack=ack,settle=settle))})
            cfg = dict(project="r",machine="mine",witness=str(root/"head"))
            instant = datetime.fromtimestamp(end,timezone.utc).isoformat()
            job = prepare_window(cfg,store,1,"r/coaching/"+instant)
            source, = json.loads((archive/job["evidence"]).read_bytes())["actions"]
            self.assertEqual({s["source"][0]:s["entries"] for s in source["logs"]["sessions"]},{"a":1,"b":6,"c":2})
            self.assertEqual(source["unverifiedSpan"]["reason"],"log-changed-between-snapshots")
            self.assertTrue(source["logs"]["countsAreLowerBounds"])

    def test_three_harnesses_sign_only_timestamped_counts_from_the_assigned_home(self):
        end = int(datetime.now(timezone.utc).timestamp()) + 60
        def iso(seconds):
            return datetime.fromtimestamp(seconds, timezone.utc).isoformat()
        tool = {"type":"tool_use","name":"AskUserQuestion","id":"ask"}
        def claude(kind, content):
            return {"type":kind, "message":{"content":content}}
        fixtures = {
            "claude":(".claude/projects/p/s/subagents/agent-fixture.jsonl", [
                claude("user","PRIVATE"), claude("assistant",[tool]),
                claude("user",[{"type":"tool_result","tool_use_id":"ask","content":"PRIVATE"}]),
                {"type":"attachment","attachment":{"type":"queued_command","origin":{"kind":"human"}}},
                claude("user",[{"type":"tool_result","is_error":True,"content":"the user said: PRIVATE"}])]),
            "codex":(".codex/sessions/date/session.jsonl", [
                {"type":"session_meta","payload":{"source":{"subagent":{"thread_spawn":{"parent_thread_id":"PRIVATE"}}}}},
                {"type":"event_msg","payload":{"type":"user_message","message":"PRIVATE"}},
                {"type":"response_item","payload":{"type":"function_call","arguments":"PRIVATE"}}]),
            "copilot":(".copilot/session-state/session/events.jsonl", [
                {"type":"user.message","data":{"content":"PRIVATE"}}, {"type":"tool.execution_start"},
                {"type":"tool.execution_complete","data":{"success":False}}])}
        for harness,(name,events) in fixtures.items():
            with self.subTest(harness=harness), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                store = MemoryStore()
                state = store.state
                state.update(owner={"machine":"mine","terminal":"director"},
                             tasks={"7":dict(stage="plan",active=None,correction=None,criteria=["one"],candidatePlan="a"*64)})
                action = admitted_stage(state,7,"plan","review",1,require_plan=True)
                record_launch(state,action["id"],1,"worker")
                store.append(0,state)
                cfg = dict(project="r",machine="mine",checkoutRoot=tmp,workerImage="image",witness=str(root/"head"),
                           targets={"plan":{"role":"assigned-reviewer","harness":harness}})
                area = action_area(cfg, action["id"])
                area.mkdir()
                argv = issue_grant(cfg, action, ["docker","run","image",harness], criteria=["one"])
                self.assertIn("--env=PROCESS_COACHING_HOME=/tmp", argv)
                home = root/"isolated"
                file = home/name
                file.parent.mkdir(parents=True)
                raw = [dict(events[0], timestamp=iso(end-86401)), *(dict(e,timestamp=iso(end-2)) for e in events),
                       dict(events[0],timestamp=iso(end))]
                file.write_text("".join(json.dumps(e)+"\n" for e in raw) + "incomplete line\n")
                outside = root/"unassigned"
                outside.mkdir()
                (outside/"events.jsonl").write_text(json.dumps(dict(events[0],timestamp=iso(end-2))))
                (file.parent/"unassigned-session").symlink_to(outside, target_is_directory=True)
                env = dict(PATH=os.environ["PATH"],HOME=str(home),PROCESS_COACHING_HOME=str(home),
                           PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"),
                           HC_TERMINAL_ID="worker")
                for args in (["ack"],["settle","approved"]):
                    subprocess.run([area/"grant/process-worker", *args],env=env,capture_output=True,check=True)
                finished = receive(cfg,store,action["id"])
                self.assertEqual(set(finished["coachingSnapshots"]), {"ack","settle"})
                slot = "r/coaching/" + iso(end)
                window = prepare_window(cfg,store,1,slot)
                archive = (root/"head.coaching-evidence")
                packet = json.loads((archive/window["evidence"]).read_bytes())
                source, = packet["actions"]
                self.assertEqual(source["role"],"assigned-reviewer")
                self.assertEqual(source["logs"]["snapshot"],"settle")
                self.assertEqual((source["logs"]["unread"],source["logs"]["sourcesScanned"]), (1,1))
                self.assertEqual(source["unverifiedSpan"]["reason"],"missing-or-unread-log")
                self.assertLessEqual(source["unverifiedSpan"]["start"], source["unverifiedSpan"]["end"])
                log, = source["logs"]["sessions"]
                self.assertEqual(log["nested"],harness in ("claude","codex"))
                self.assertEqual((log["first"],log["last"]), (end-2,end-2))
                self.assertEqual((log["entries"], log["toolCalls"], log["messages"], log["unread"]),
                                 (len(events), 1, 1, 1))
                if harness=="claude":
                    self.assertEqual((log["nested"],log["queued"],log["answers"],log["denials"]),(True,1,1,1))
                self.assertEqual(log["failedTools"],int(harness!="codex"))
                for evidence in archive.iterdir():
                    self.assertNotIn(b"PRIVATE", evidence.read_bytes())
                    self.assertNotIn(str(file).encode(), evidence.read_bytes())

    def test_arbitrary_fields_cannot_be_imported_as_worker_coaching_evidence(self):
        for report in ({"harness":"claude","unread":0,"sessions":[],"raw":"private"},
                       {"harness":"claude","unread":0,"sessions":[{"source":"private filename"}]}):
            with self.assertRaises(Refused):
                verify_events(json.dumps(report).encode(),"claude")
