"""Exercise two private broker registrations against one disposable Git journal."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

from kit.runtime.authority import Authority
from kit.runtime.dispatch import new_state
from kit.runtime.journal import Journal, SignedJournal
from kit.runtime.receipts import ObservedHead
from kit.runtime.plans import save_bytes, read_plan
from kit.runtime.handoff_transport import project_key


class DirectorHandoffTests(unittest.TestCase):
    def test_retired_owner_cannot_resume_after_new_broker_enrollment(self):
        binary = Path(__file__).resolve().parents[2] / "kit/bin/process-broker"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            remote = root / "remote"
            subprocess.run(["git", "init", "--bare", "-q", remote], check=True)
            trust = root / "trust"
            keys = {}
            for principal in ("process-journal", "process-owner", "process-handoff", "director-retirement"):
                key = root / principal
                subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
                with trust.open("a") as out:
                    out.write(principal + " " + key.with_suffix(".pub").read_text())
                keys[principal] = key
            authority = Authority(trust)
            configs = {}
            for machine in ("first", "second"):
                folder = root / machine
                folder.mkdir()
                config = folder / "config"
                config.write_text(json.dumps(dict(project="p", machine=machine, remote=str(remote),
                    cache=str(folder/"cache"), witness=str(folder/"head"), allowedSigners=str(trust),
                    signingKey=str(keys["process-journal"]), targets={})))
                config.chmod(0o600)
                configs[machine] = config

            def call(machine, operation, packet=None, *, ok=True):
                result = subprocess.run([binary, operation, "--config", configs[machine]],
                    input=json.dumps(packet), text=True, capture_output=True,env=dict(os.environ,HOME=str(root/machine)))
                if ok:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    return json.loads(result.stdout)
                self.assertNotEqual(result.returncode, 0)

            def apply(machine, operation, revision, principal, *, ok=True, **fields):
                event = dict(schema=1, project="p", operation=operation, revision=revision,
                    expires=int(time.time()) + 180, machine=machine, terminal="t1", **fields)
                return call(machine, "apply", dict(request=event, signature=authority.sign(event, keys[principal])), ok=ok)

            first = root / "first"
            seed = SignedJournal(Journal(first/"cache", str(remote)), "p", authority,
                keys["process-journal"], ObservedHead(first/"head"))
            revision = seed.append(None, new_state("p"))
            owned = apply("first", "start", revision, "process-owner")["revision"]
            plan = save_bytes(first/"head.plans",b"Existing plan and concrete criteria")
            request = call("second", "commission-challenge")

            def enroll_at(revision, *, ok=True):
                proof = {"challenge": request, "head": revision, "previousOwnerFenced": True}
                return call("second", "commission-enroll", dict(challenge=request, attestation=proof,
                    signature=authority.sign(proof, keys["process-handoff"])), ok=ok)

            enroll_at(owned, ok=False)
            apply("first", "retire", owned, "process-owner", ok=False, successor="second")
            retired = apply("first", "retire", owned, "director-retirement", successor="second")["revision"]
            transfer = call("first","state")["state"]["retirement"]["evidenceArchive"]
            self.assertEqual(transfer["sourceRevision"],owned)
            registry=first/".process"/"brokers"
            registry.mkdir(parents=True,mode=0o700)
            registration=registry/(project_key("p")+".json")
            registration.write_bytes(configs["first"].read_bytes())
            registration.chmod(0o600)
            command=binary.with_name("process")
            flags=["--project-id",project_key("p"),"--sha256",transfer["sha256"]]
            exported=subprocess.check_output([command,"handoff-send",*flags],env=dict(os.environ,HOME=str(first)))
            self.assertNotIn(b"PRIVATE KEY",exported)
            targetenv=dict(os.environ,HOME=str(root/"second"))
            receive=[command,"handoff-receive",*flags,"--size",str(transfer["size"])]
            bad=subprocess.run(receive,input=exported[:-1],env=targetenv,capture_output=True)
            self.assertNotEqual(bad.returncode,0)
            subprocess.run(receive,input=exported,env=targetenv,check=True)
            apply("first", "start", retired, "process-owner", ok=False)
            self.assertEqual(enroll_at(retired)["revision"], retired)
            enroll_at(retired, ok=False)
            taken = apply("second", "start", retired, "process-owner")
            self.assertEqual(read_plan(root/"second/head.plans",plan),b"Existing plan and concrete criteria")
            self.assertEqual(taken["brief"]["epoch"], 3)
            self.assertEqual(taken["brief"]["owner"]["machine"], "second")
            apply("first", "start", taken["revision"], "process-owner", ok=False)
            dispatch = dict(schema=1, operation="dispatch", project="p", issue=1, epoch=3, stage="plan",
                            target="plan", cause="initial", expires=int(time.time())+60)
            denied = subprocess.run([binary, "apply", "--config", configs["first"]], input=json.dumps(
                dict(request=dispatch, signature=authority.sign(dispatch, keys["process-owner"]))),
                capture_output=True, text=True,env=dict(os.environ,HOME=str(first)))
            self.assertNotEqual(denied.returncode, 0)
            self.assertIn("active project broker", denied.stderr)
            self.assertEqual(call("second", "state")["revision"], taken["revision"])
            retired_locally = apply("second", "retire", taken["revision"], "director-retirement", successor="second")
            (root / "second/head.plans" / plan).unlink()
            restarted = apply("second", "start", retired_locally["revision"], "process-owner")
            self.assertEqual(restarted["brief"]["owner"]["machine"], "second")
            self.assertEqual(read_plan(root / "second/head.plans", plan), b"Existing plan and concrete criteria")
