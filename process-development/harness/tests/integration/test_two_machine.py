"""Race two hosts at one journal revision, with the remote host explicitly selected for rehearsal."""

import io
import hashlib
import json
import os
import select
import shlex
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest

from kit.runtime.journal import Conflict, Journal,SignedJournal
from kit.runtime.authority import Authority
from kit.runtime.governor import decide_case
from kit.runtime.governor_check import TARGET,measure
from kit.runtime.receipts import ObservedHead
from kit.runtime.workflow import begin_task
from kit.runtime.dispatch import new_state, acknowledge, reserve, settle
from kit.runtime.director import claim
from kit.runtime.handoff import package
from kit.runtime.handoff_transport import project_key
from kit.runtime.plans import save_bytes


class TwoMachines(unittest.TestCase):
    @unittest.skipUnless(
        os.getenv("PROCESS_VETTING_SSH_HOST"),
        "requires selected second vetting machine",
    )
    def test_fifth_turn_competing_with_remote_machine(self):
        host = os.environ["PROCESS_VETTING_SSH_HOST"]
        ssh = [
            "ssh",
            "-oBatchMode=yes",
            "-oStrictHostKeyChecking=yes",
            "-oConnectTimeout=5",
            host,
        ]

        def remote(script, *, payload=None):
            return subprocess.run(
                ssh + [script],
                input=payload,
                capture_output=True,
                check=True,
                timeout=40,
            )

        scratch = (
            remote(
                'mkdir -p "$HOME/.process/vetting/scratch" && mktemp -d "$HOME/.process/vetting/scratch/cas_XXXXXXXX"'
            )
            .stdout.decode()
            .strip()
        )
        import re

        self.assertRegex(
            scratch,
            r"^/Users/[A-Za-z0-9_-]+/\.process/vetting/scratch/cas_[A-Za-z0-9]+$",
        )
        # Remove only the disposable directory named by mktemp.
        self.addCleanup(
            remote, "python3 -c \"import shutil; shutil.rmtree('" + scratch + "')\""
        )
        remote(f"git init -q --bare {scratch}/project.git")
        packed = io.BytesIO()
        src = Path(__file__).resolve().parents[2]
        with tarfile.open(fileobj=packed, mode="w") as tar:
            for name in json.loads((src/"packaging/bundle-files.json").read_bytes()):
                tar.add(src/"kit"/name,arcname="kit/"+name)
        remote("cd " + scratch + " && tar -xf -", payload=packed.getvalue())
        with tempfile.TemporaryDirectory() as tmp:
            local = Journal(
                Path(tmp) / "cache", "ssh://" + host + scratch + "/project.git"
            )

            def race(base, state, remote_change):
                code = f"""
from runtime.journal import Journal, Conflict
from runtime.director import claim
from runtime.dispatch import reserve
j = Journal('cache', '{scratch}/project.git')
tip, s = j.read()
assert tip == {base!r}
{remote_change}
print(tip, flush=True)
assert input() == "commit"
try:
    j.append(tip, s)
    print("won")
except Conflict:
    print("lost")
"""
                command = "cd " + scratch + "/kit && python3 -B -c " + shlex.quote(code)
                with subprocess.Popen(ssh + [command], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, text=True) as contender:
                    try:
                        self.assertTrue(select.select([contender.stdout], [], [], 20)[0], "remote did not prepare")
                        prepared=contender.stdout.readline().strip()
                        if not prepared:
                            _,errors=contender.communicate(timeout=5)
                            self.fail("remote contender exited before the race: "+errors[-1200:])
                        self.assertEqual(prepared,base)
                        contender.stdin.write("commit\n")
                        contender.stdin.flush()
                        try:
                            local.append(base, state)
                            won = True
                        except Conflict:
                            won = False
                        out, errors = contender.communicate(timeout=30)
                        self.assertEqual(contender.returncode, 0, errors)
                        self.assertIn(out.strip(), ("won", "lost"))
                        self.assertEqual(int(won) + int(out.strip() == "won"), 1)
                    finally:
                        if contender.poll() is None:
                            contender.kill()
                return local.read()

            state = new_state("vet")
            initial = local.append(None, state)
            claim(state, "local", "t1")
            owned, state = race(initial, state, 'claim(s, "remote", "t2")')
            self.assertIn(state["owner"]["machine"], {"local", "remote"})
            self.assertEqual(state["epoch"], 1)
            for n in range(4):
                a = reserve(state, 3016, "plan", str(n), 1)["id"]
                acknowledge(state, a, 1, "t")
                settle(state, a, 1, "revision-required")
            base = local.append(owned, state)
            self.assertEqual(local.read()[0], base)
            reserve(state, 3016, "plan", "local", 1)
            _, final = race(base, state, 'reserve(s, 3016, "plan", "remote", 1)')
            self.assertEqual(len(final["stages"]["3016/plan"]), 5)

            # Exercise the normal transfer entry on the second host in its private vetting home.
            sender=dict(project="sample/rehearsal",machine="local",witness=str(Path(tmp)/"head"),
                        governorEvidence=str(Path(tmp)/"governor"))
            content=b"Private two-machine plan evidence"
            digest=save_bytes(Path(tmp)/"head.plans",content)
            signer=Path(tmp)/"vetting-signer"
            subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",signer],check=True)
            allowed=Path(tmp)/"allowed"
            allowed.write_text("process-journal,verified-executor "+signer.with_suffix(".pub").read_text())
            signed_root=remote('mktemp -d "$HOME/.process/vetting/scratch/cas_signed_XXXXXXXX"').stdout.decode().strip()
            self.assertRegex(signed_root,r"^/Users/[A-Za-z0-9_-]+/\.process/vetting/scratch/cas_signed_[A-Za-z0-9]+$")
            self.addCleanup(remote,"python3 -c \"import shutil; shutil.rmtree('"+signed_root+"')\"")
            remote("git init -q --bare "+signed_root+"/project.git && cat > "+scratch+"/allowed",payload=allowed.read_bytes())
            trust=Authority(allowed)
            journal=SignedJournal(Journal(Path(tmp)/"signed-cache","ssh://"+host+signed_root+"/project.git"),sender["project"],
                                  trust,signer,ObservedHead(Path(tmp)/"head"))
            state=new_state(sender["project"])
            claim(state,"local","t1")
            begin_task(state,1962,["Preserve the first signal."])
            journal.append(None,state)
            spec=dict(check="nested-signal-exit",subject=hashlib.sha256(TARGET.read_bytes()).hexdigest(),
                      branches={"pass":"retain","fail":"correct"})
            case=dict(project=sender["project"],issue=1962,action="signal-dispute",risk="low",category="implementation",
                      evidence="Measure the registered target.",measurement=hashlib.sha256(b"Measure the registered target.").hexdigest(),
                      criteria=["Preserve the first signal."],options=["measure-nested-signal-exit","retain","correct"],
                      nextActors=["developer"],conditional=spec)
            def evaluate(packet):
                ruling=dict(packet,choice="measure-nested-signal-exit",actor="codex-governor",model="gpt-6.2-astra",
                            nextActor="developer",criterion=packet["criteria"][0],closure="Verify first-signal behavior.",
                            decidingEvidence=packet["evidence"],indeterminate=False,observation=measure(spec["subject"]))
                return dict(ruling=ruling,signature=trust.sign(ruling,signer))
            result=decide_case(journal,"local",1,case,trust,sender["governorEvidence"],evaluate)
            self.assertEqual(result["route"],"implement")
            signed_tip,state=journal.read()
            case_id,=state["governorCases"]
            record=package(sender,state,signed_tip,"remote")
            key=project_key(sender["project"])
            args=f' handoff-receive --project-id {key} --sha256 {record["sha256"]} --size {record["size"]}'
            with (Path(tmp)/"head.handoffs"/record["sha256"]).open("rb") as archive:
                remote("HOME="+scratch+" "+scratch+"/kit/bin/process"+args,payload=archive.read())
            check=f"""
from pathlib import Path
from runtime.handoff import restore
from runtime.plans import read_plan
from runtime.governor import read_case
from runtime.journal import Journal,SignedJournal
from runtime.authority import Authority
from runtime.dispatch import Refused
root=Path({scratch!r})
cfg=dict(project='sample/rehearsal',machine='remote',witness=str(root/'head'),governorEvidence=str(root/'governor'))
trust=Authority(root/'allowed')
journal=SignedJournal(Journal(root/'signed-cache',{(signed_root+'/project.git')!r}),cfg['project'],trust)
tip,state=journal.read()
assert tip=={signed_tip!r}
restore(cfg,state,{record!r},root/'.process/state/incoming'/{key!r}/{record["sha256"]!r})
assert read_plan(root/'head.plans',{digest!r})=={content!r}
assert read_case(state,{case_id!r},cfg['governorEvidence'],trust)=={dict(issue=1962,**result)!r}
entry=root/'governor'/{case_id!r}
entry.write_bytes(entry.read_bytes()+b' ')
try:
    read_case(state,{case_id!r},cfg['governorEvidence'],trust)
except Refused:
    pass
else:
    raise ValueError("edited remote observation accepted")
assert journal.read()[0]==tip
print('verified')
"""
            self.assertEqual(remote("cd "+scratch+"/kit && python3 -B -c "+shlex.quote(check)).stdout.strip(),b"verified")
