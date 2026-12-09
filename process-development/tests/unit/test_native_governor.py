import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime.authority import Authority
from kit.runtime.dispatch import Refused, new_state
from kit.runtime.journal import Journal, SignedJournal
from kit.runtime.native_governor import decide_native, ruling
from kit.runtime.receipts import ObservedHead
from kit.runtime.workflow import begin_task
from test_effects import MemoryStore


class RulingAuthorityTests(unittest.TestCase):
    def setUp(self):
        self.packet = dict(authority="delivery", impact="low", question="Which change satisfies AC1?",
                           criteria=["Publish the verified revision."], evidence=[dict(id="revision", content="Verified.")],
                           options={"keep":dict(kind="delivery", type="retain", actor="Developer", target="revision")})
        self.answer = dict(route="decide", criterion=1, evidence=[1], reason="Verification passed.",
                           next="keep", **{"pass":"", "fail":"", "excluded_checks":[]})

    def test_product_policy_becomes_a_backlog_question_without_dispatch(self):
        result = ruling(dict(self.packet, authority="product"), self.answer, "question")
        self.assertEqual((result["route"],result["actor"],result["question_id"]),
                         ("backlog_question","business analyst","question"))
        self.assertNotIn("action", result)

    def test_reserved_decisions_require_the_owner_even_when_the_model_selects_delivery(self):
        for authority, impact in (("security","low"), ("delivery","high"), ("delivery","critical")):
            with self.subTest(authority=authority, impact=impact):
                result = ruling(dict(self.packet, authority=authority, impact=impact), self.answer, "question")
                self.assertEqual((result["route"],result["actor"]),("owner","product owner"))
                self.assertNotIn("action", result)

    def test_a_reversible_evidence_backed_decision_dispatches_the_selected_implementation(self):
        result = ruling(self.packet, self.answer, "question")
        self.assertEqual((result["route"],result["action"]["type"]),("decide","retain"))
        self.assertEqual(result["criterion"], self.packet["criteria"][0])
        self.assertEqual(result["evidence"], self.packet["evidence"])


class NativeCheckTests(unittest.TestCase):
    def test_only_a_registered_measurement_can_release_a_conditional_branch(self):
        from kit.runtime.governor_check import TARGET
        with tempfile.TemporaryDirectory() as tmp:
            store=MemoryStore()
            store.state["owner"]=dict(machine="m",terminal="t1")
            begin_task(store.state,7,["Keep the first signal."])
            cfg=dict(project="r",machine="m",witness=tmp+"/head",governorSigningKey="fixture")
            trust=Mock()
            trust.sign.return_value="signed"
            packet=dict(source="plan",authority="delivery",impact="low",question="Which exit is observed?",
                        criteria=["Keep the first signal."],evidence=[dict(id="signal",content="Unmeasured.",summary="exit")],rulings=[],
                        options={"probe":dict(kind="check",type="measure",check="nested-signal-exit",actor="QA",target="signal"),
                                 "keep":dict(kind="delivery",type="retain",actor="Developer",target="signal"),
                                 "fix":dict(kind="delivery",type="implement",actor="Developer",target="signal")})
            proposal=dict(issue=7,case="nested",command="decide",revision=None,packet=packet,reopen=None,cache=None)
            model=Mock(return_value=dict(route="check",criterion=1,evidence=[1],reason="Observe both exits.",next="probe",
                                         **{"pass":"keep","fail":"fix","excluded_checks":[]}))
            def call(**changes):
                return decide_native(cfg,store,trust,dict(proposal,**changes),lambda:True,evaluate=model)
            self.assertEqual(call()["decision"]["route"],"check")
            with self.assertRaisesRegex(Refused,"no verified"):
                call(command="outcome",revision=1,packet=None)
            with self.assertRaisesRegex(Refused,"current signed"):
                call(command="measure",revision=2,packet=None)
            digest=hashlib.sha256(TARGET.read_bytes()).hexdigest()
            observed=dict(subject=digest,runs=[dict(completed=True,status=s) for s in (0,1)])
            with patch("kit.runtime.native_governor.measure",return_value=observed) as measure:
                settled=call(command="measure",revision=1,packet=None)
                self.assertEqual(settled["decision"]["action"]["type"],"implement")
                self.assertEqual(call(command="outcome",revision=1,packet=None)["decision"],settled["decision"])
                self.assertEqual(call(command="measure",revision=1,packet=None)["decision"],settled["decision"])
                measure.assert_called_once_with(digest)
            model.assert_called_once()



class PublicGovernorTests(unittest.TestCase):
    def setUp(self):
        kit=Path(__file__).resolve().parents[2]/"kit"
        temporary=tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root=Path(temporary.name)
        self.repo=root/"repo"
        subprocess.run(["git","init","--template=","-qb","main",self.repo],check=True)
        remote=root/"journal.git"
        subprocess.run(["git","init","--template=","--bare","-q",remote],check=True)
        slug="fixture/governor"
        project=self.repo/".process"
        (project/"scripts").mkdir(parents=True)
        (project/"project.json").write_text(json.dumps(dict(repository=dict(slug=slug,defaultBranch="main"))))
        self.command=kit/"bin/process"
        install=root/"home/.process"
        (install/"bin").mkdir(parents=True)
        (install/"bin/process").symlink_to(kit/"bin/process")
        (install/"brokers").mkdir()
        key=root/"key"
        subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",key],check=True)
        signers=root/"signers"
        signers.write_text("process-journal,verified-executor "+key.with_suffix(".pub").read_text())
        cfg=dict(project=slug,machine="fixture",allowedSigners=str(signers),cache=str(root/"cache"),remote=str(remote),
                 witness=str(root/"head"),signingKey=str(key),governorSigningKey=str(key),dispatchEnabled=True,
                 worktree=str(self.repo),governorTimeoutSeconds=1)
        name=hashlib.sha256(slug.encode()).hexdigest()
        config=install/"brokers"/(name+".json")
        config.write_text(json.dumps(cfg))
        config.chmod(0o600)
        self.store=SignedJournal(Journal(root/"cache",str(remote)),slug,Authority(signers),key,ObservedHead(root/"head"))
        state=new_state(slug)
        state.update(epoch=1,owner=dict(machine="fixture",terminal="t1"))
        begin_task(state,1962,["Keep the first signal."])
        self.store.append(None,state)
        fake=root/"tools"
        fake.mkdir()
        (fake/"hc").write_text('#!/bin/sh\necho \'{"terminals":[]}\'\n')
        (fake/"hc").chmod(0o755)
        self.provider=fake/"codex"
        self.ledger=root/"state"
        self.env=dict(os.environ,HOME=str(install.parent),PATH=str(fake)+os.pathsep+os.environ["PATH"],
                      PROCESS_STATE_DIR=str(self.ledger))
        self.packet=dict(source="implementation",authority="delivery",impact="low",question="Which correction is supported?",
                         criteria=["Keep the first signal."],rulings=[],evidence=[dict(id="signals",content="First exit was 130.",summary="Exit trace")],
                         options={"fix":dict(kind="delivery",type="implement",actor="Developer",target="signals")})
        self.file=root/"packet.json"
        self.file.write_text(json.dumps(self.packet))
        self.journal=self.repo/".git/governor/1962/signals.json"

    def decide(self,*args):
        return subprocess.run([self.command,"native-governor","decide","1962","signals",*args],
                              cwd=self.repo,env=self.env,text=True,capture_output=True,timeout=20)

    def test_timeout_keeps_session_attribution_without_a_case_ruling(self):
        self.provider.write_text('#!/usr/bin/env python3\nimport time\n'
                                 'print(\'{"type":"thread.started","thread_id":"timeout-governor"}\',flush=True)\ntime.sleep(15)\n')
        self.provider.chmod(0o755)
        response=self.decide(self.file)
        self.assertNotEqual(response.returncode,0)
        self.assertIn("unavailable",response.stderr,response.stderr)
        self.assertEqual(response.stdout,"")
        hint=self.ledger/"session-hints/codex/timeout-governor.json"
        self.assertEqual(json.loads(hint.read_bytes())["role"],"codex-governor")
        self.assertFalse(self.journal.exists())

    def test_signed_case_resumes_and_consistently_rewritten_cache_returns_no_action(self):
        answer=dict(route="decide",criterion=1,evidence=[1],reason="Use the observed exit.",next="fix",
                    **{"pass":"","fail":"","excluded_checks":[]})
        events=[dict(type="thread.started",thread_id="fixture-governor"),dict(type="turn.started"),
                dict(type="item.completed",item=dict(type="agent_message",text=json.dumps(answer))),
                dict(type="turn.completed",usage=dict(output_tokens=15))]
        self.provider.write_text("#!/usr/bin/env python3\nprint("+repr("\n".join(map(json.dumps,events)))+")\n")
        self.provider.chmod(0o755)
        response=self.decide(self.file)
        self.assertEqual(response.returncode,0,response.stderr)
        original=json.loads(response.stdout)
        self.assertEqual(original["action"]["type"],"implement")
        self.provider.unlink()
        signed=self.journal.read_bytes()
        resumed=self.decide()
        self.assertEqual(resumed.returncode,0,resumed.stderr)
        self.assertTrue(json.loads(resumed.stdout)["reused"])
        self.assertEqual(self.journal.read_bytes(),signed)
        altered=json.loads(signed)
        entry=altered[0]["entry"]
        entry["packet"]["options"]["fix"]["type"]="revert"
        entry["answer"]["reason"]="Revert the selected target."
        entry["ruling"]["action"].update(type="revert",action="Revert signals; every required gate still applies.",
                                         close="The revert of signals is verified and every required gate passes.")
        entry["ruling"]["reason"]=entry["answer"]["reason"]
        changed=json.dumps(altered).encode()
        self.journal.write_bytes(changed)
        tip=self.store.read()[0]
        rejected=self.decide()
        self.assertNotEqual(rejected.returncode,0)
        self.assertIn("unauthenticated",rejected.stderr)
        self.assertEqual(rejected.stdout,"")
        self.assertEqual(self.journal.read_bytes(),changed)
        self.assertEqual(self.store.read()[0],tip)
