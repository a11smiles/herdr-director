import unittest
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
from unittest.mock import patch
from unittest.mock import Mock
from kit.runtime.governor import disposition, Refused


class GovernorTests(unittest.TestCase):
    def setUp(self):
        self.p = dict(
            project="r",
            issue=1,
            action="act",
            measurement=hashlib.sha256(b"fixture").hexdigest(),
            evidence="fixture",
            options=["a", "b"],
            risk="low",
            category="implementation",
            criteria=["AC1"],
            nextActors=["developer"],
        )
        self.r = dict(
            self.p,
            actor="codex-governor",
            model="gpt-6.2-astra",
            choice="a",
            indeterminate=False,
            criterion="AC1",
            nextActor="developer",
            closure="its acceptance check passes",
        )
        self.trust = Mock()

    def rule(self):
        return disposition(self.p, self.r, "sig", self.trust, "verified-executor")

    def test_accepts_scoped_ruling(self):
        self.assertEqual(self.rule()["choice"], "a")
        self.trust.verify.assert_called_once_with(self.r, "sig", "verified-executor")

    def test_configured_providers_sign_only_one_measured_tool_free_answer_from_the_assigned_model(self):
        from kit.runtime.governor import invoke
        answer=json.dumps(dict(choice="a",criterion="AC1",nextActor="developer",closure="done",
                               decidingEvidence="fixture",indeterminate=False))
        engine="review-engine"
        claude=[dict(type="assistant",message=dict(model=engine,content=[dict(type="text",text=answer)])),
                dict(type="rate_limit_event"),
                dict(type="result",subtype="success",is_error=False,num_turns=1,usage=dict(output_tokens=4))]
        copilot=[dict(type="assistant.turn_start"),dict(type="assistant.message",data=dict(
                     model=engine,content=answer,phase="final_answer",toolRequests=[])),
                 dict(type="assistant.turn_end"),dict(type="result",exitCode=0,usage=dict(totalApiDurationMs=4))]
        for harness,events in [("claude",claude),("copilot",copilot)]:
            with self.subTest(harness=harness),tempfile.TemporaryDirectory() as scratch:
                def run(cmd,**kwargs):
                    self.assertEqual(os.path.basename(cmd[0]),harness)
                    self.assertEqual(cmd[cmd.index("--model")+1],engine)
                    self.assertIn(self.p["measurement"],kwargs["input"])
                    return Mock(stdout="\n".join(map(json.dumps,events)))
                target=dict(harness=harness,model=engine)
                self.assertEqual(invoke(self.p,scratch,self.trust,"key",target=target,run=run)["result"]["choice"],"a")
                if harness=="claude":
                    events[0]["message"]["content"].append(dict(type="tool_use"))
                else:
                    events[1]["data"]["toolRequests"].append(dict(name="shell"))
                with self.assertRaises(Refused):
                    invoke(self.p,scratch,self.trust,"key",target=target,run=run)

    def test_deciding_evidence_is_returned_to_the_director_and_must_come_from_the_packet(self):
        self.r["decidingEvidence"] = "fixture"
        self.assertEqual(self.rule()["evidence"], "fixture")
        self.r["decidingEvidence"] = "absent"
        with self.assertRaisesRegex(Refused,"deciding evidence"):
            self.rule()

    def test_conditional_provider_schema_can_select_only_the_registered_check_or_abstain(self):
        from kit.runtime.governor import invoke
        self.p.update(options=["measure-nested-signal-exit","keep","fix"],conditional=dict(
            check="nested-signal-exit",subject="a"*64,branches={"pass":"keep","fail":"fix"}))
        with tempfile.TemporaryDirectory() as workspace:
            paths=[]
            def inspect(command,**kwargs):
                path=Path(command[command.index("--output-schema")+1])
                paths.append(path)
                fields=json.loads(path.read_bytes())["properties"]
                self.assertEqual(fields["criterion"]["enum"],["AC1",None])
                self.assertEqual(fields["nextActor"]["enum"],["developer",None])
                self.assertEqual(fields["choice"]["enum"],["measure-nested-signal-exit",None])
                raise subprocess.TimeoutExpired(command[0],1)
            with self.assertRaises(subprocess.TimeoutExpired):
                invoke(self.p,workspace,self.trust,"unused",run=inspect)
            self.assertFalse(paths[0].exists())

    def test_conditional_ruling_uses_only_the_signed_observation_and_original_branches(self):
        self.p["options"]=["measure-nested-signal-exit","keep","correct"]
        self.p["conditional"]=dict(check="nested-signal-exit",subject="a"*64,branches={"pass":"keep","fail":"correct"})
        self.r.update(self.p,choice="measure-nested-signal-exit")
        runs=[dict(completed=True,status=0),dict(completed=True,status=1)]
        self.r["observation"]=dict(check="nested-signal-exit",subject="a"*64,probe="b"*64,runs=runs,result="fail")
        self.assertEqual(self.rule()["choice"],"correct")
        self.r["observation"]["result"]="pass"
        with self.assertRaises(Refused):
            self.rule()
        runs[1].update(completed=False)
        self.r["observation"]["result"]="indeterminate"
        self.assertEqual(self.rule()["route"],"owner")
        self.r["conditional"]=dict(self.p["conditional"],branches={"pass":"correct","fail":"keep"})
        with self.assertRaises(Refused):
            self.rule()

    def test_real_timeout_keeps_only_the_governor_attribution_for_the_started_session(self):
        from kit.runtime.governor import invoke
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            executable=root/"codex"
            executable.write_text("#!/usr/bin/env python3\nimport time\n"
                "print('{\"type\":\"thread.started\",\"thread_id\":\"timeout-governor\"}',flush=True)\n"
                "time.sleep(10)\n")
            executable.chmod(0o755)
            with patch.dict(os.environ,PATH=tmp+os.pathsep+os.environ["PATH"],PROCESS_STATE_DIR=str(root/"state")):
                with self.assertRaises(subprocess.TimeoutExpired):
                    invoke(self.p,root,self.trust,root/"unused",timeout=0.5)
            self.assertEqual(json.loads((root/"state/session-hints/codex/timeout-governor.json").read_text())["role"],"codex-governor")
            self.trust.sign.assert_not_called()

    def test_alternate_governor_timeouts_attribute_the_reported_session(self):
        from kit.runtime.governor import invoke
        starts={"claude":dict(type="system",subtype="init",session_id="claude-session"),
                "copilot":dict(type="session.start",data=dict(sessionId="copilot-session"))}
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,PROCESS_STATE_DIR=tmp):
            for harness,start in starts.items():
                run=Mock(side_effect=subprocess.TimeoutExpired(harness,1,output=json.dumps(start).encode()))
                with self.assertRaises(subprocess.TimeoutExpired):
                    invoke(self.p,tmp,self.trust,"key",target=dict(harness=harness,model="fixture"),run=run)
                hint=Path(tmp)/"session-hints"/harness/(harness+"-session.json")
                self.assertEqual(json.loads(hint.read_bytes())["role"],harness+"-governor")
            self.trust.sign.assert_not_called()

    def test_escalation_and_product_questions(self):
        self.p["risk"] = "critical"
        self.r["risk"] = "critical"
        self.assertEqual(self.rule()["route"], "owner")
        self.p["category"] = "product"
        self.r["category"] = "product"
        self.assertEqual(self.rule()["route"], "backlog-question")

    def test_refuses_substitution_and_untrusted_source(self):
        self.r["measurement"] = "other"
        with self.assertRaises(Refused):
            self.rule()

    def test_refuses_risk_downgrade_and_out_of_scope_instruction(self):
        self.r["risk"] = "critical"
        with self.assertRaises(Refused):
            self.rule()
        self.r["risk"] = "low"
        self.r["criterion"] = "not in the task"
        with self.assertRaises(Refused):
            self.rule()
        self.trust.verify.side_effect = ValueError("untrusted")
        with self.assertRaises(ValueError):
            self.rule()
