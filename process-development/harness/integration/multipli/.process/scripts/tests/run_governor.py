"""Check the project forwarder. With an installed or explicitly supplied kit, also run its signed governor cases."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class ProjectGovernorTests(unittest.TestCase):
    def test_forwards_governor_arguments_and_exit_status(self):
        wrapper = Path(__file__).resolve().parents[1] / "governor"
        with tempfile.TemporaryDirectory() as home:
            runtime = Path(home) / ".process/bin/process"
            runtime.parent.mkdir(parents=True)
            runtime.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\nexit 23\n')
            runtime.chmod(0o700)
            result = subprocess.run([wrapper, "decide", "1962", "signal case"], env=dict(os.environ, HOME=home),
                                    text=True, capture_output=True, timeout=10)
            self.assertEqual(result.stdout.splitlines(), ["native-governor", "decide", "1962", "signal case"])
            self.assertEqual(result.returncode, 23, result.stderr)


class NativeGovernorCliTests(unittest.TestCase):
    def setUp(self):
        source=Path(os.environ.get("PROCESS_TEST_KIT",Path.home()/".process")).resolve()
        kit=(source/"bin/process").resolve(strict=True).parents[1]
        sys.path.insert(0,str(kit))
        self.addCleanup(sys.path.remove,str(kit))
        from runtime.authority import Authority
        from runtime.dispatch import new_state
        from runtime.journal import Journal,SignedJournal
        from runtime.receipts import ObservedHead
        from runtime.workflow import begin_task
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
        self.command=project/"scripts/governor"
        shutil.copy2(Path(__file__).resolve().parents[1]/"governor",self.command)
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
        return subprocess.run([self.command,"decide","1962","signals",*args],cwd=self.repo,env=self.env,
                              text=True,capture_output=True,timeout=20)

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


if __name__=="__main__":
    installed = Path.home() / ".process/bin/process"
    suites = ["ProjectGovernorTests"]
    if "PROCESS_TEST_KIT" in os.environ or os.path.lexists(installed):
        suites.append("NativeGovernorCliTests")
    unittest.main(defaultTest=suites)
