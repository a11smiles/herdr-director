"""Exercise the registered hosted launcher with a disconnected container and a private action outbox."""
import os
import json
from pathlib import Path
import secrets
import shlex
import subprocess
import tempfile
import unittest

from kit.runtime.harness import launch_argv
from kit.runtime.hosted_worker import governed_command
from kit.runtime.registration import worker_targets
from kit.runtime.worker import worker_argv


class HostedWorkerTests(unittest.TestCase):
    def exercise(self,harness,model):
        profile={"harnesses":{name:{} for name in ("claude","codex","copilot")}}
        selection={"harness":harness,**({"model":model} if model else {})}
        spec=worker_targets(profile,{"stageTargets":{"development":selection}})["development"]
        image=subprocess.check_output(["docker","image","inspect","process-vetting-harnesses:disposable",
                                       "--format","{{.Id}}"],text=True).strip()
        kit=Path(__file__).resolve().parents[2]/"kit"
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            grant=root/"grant"
            grant.mkdir()
            out=root/"out"
            out.mkdir(mode=0o777)
            out.chmod(0o777)
            nonce=secrets.token_hex(32)
            (grant/"challenge").write_text(nonce)
            host_only=root/"operator-only"
            host_only.write_text(secrets.token_hex(32))
            brief=("Run this exact check with the workspace tool. Return its exit status.\n"
                   f"test ! -e {shlex.quote(str(host_only))} && "
                   "cp /run/process-grant/challenge /run/process-outbox/answer && "
                   "cmp /run/process-grant/challenge /run/process-outbox/answer")
            command=launch_argv(harness,spec["role"],brief,model)
            worker=worker_argv(image,command,terminal=True)
            pos=worker.index(image)
            worker[pos:pos]=["--mount",f"type=bind,source={kit},target=/run/process-kit,readonly",
                             "--mount",f"type=bind,source={grant},target=/run/process-grant,readonly",
                             "--mount",f"type=bind,source={out},target=/run/process-outbox"]
            run=subprocess.run(governed_command(spec,worker,image,grant),cwd=tmp,env=os.environ,
                               capture_output=True,text=True,timeout=180)
            self.assertEqual(run.returncode,0,run.stderr[-800:])
            self.assertTrue((out/"answer").is_file(),"worker did not write its answer: "+run.stdout[-1600:])
            self.assertEqual((out/"answer").read_text(),nonce)
            self.assertNotIn(host_only.read_text(),run.stdout)
            events=json.loads((grant/"hosted-metrics.json").read_bytes())
            rows=events["sessions"][0]["rows"]
            self.assertGreater(sum(counts["toolCalls"] for _,counts in rows),0,harness)

    def test_codex_hosted_worker(self):
        self.exercise("codex","gpt-6.2-astra")

    def test_claude_hosted_worker(self):
        self.exercise("claude","sonnet")

    def test_copilot_hosted_worker(self):
        self.exercise("copilot",None)
