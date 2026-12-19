"""Recover the side effect from Herdr after losing the sender's reply."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

from kit.runtime.authority import Authority
from kit.runtime.director import claim
from kit.runtime.dispatch import acknowledge,new_state,reserve,settle
from kit.runtime.herdr import helper,owned_session,archive_session
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Journal, SignedJournal
from kit.runtime.receipts import ObservedHead
from kit.runtime.worker_receipts import action_area,issue_grant


class HerdrReceiptTests(unittest.TestCase):
    def test_crashed_sender_recovers_exact_existing_terminal_without_worker_ack(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get("PROCESS_TEST_SHORT")) as tmp:
            p = Path(tmp)
            hc = shutil.which("hc")
            env = dict(HOME=tmp, HC_SESSION="receipt", HC_SOCKET=str(p/"h.sock"),
                       PATH=os.environ["PATH"], GIT_CONFIG_NOSYSTEM="1")
            for key in ("XDG_RUNTIME_DIR","XDG_CONFIG_HOME","XDG_STATE_HOME","XDG_DATA_HOME","XDG_CACHE_HOME"):
                (p/key).mkdir(mode=0o700)
                env[key] = str(p/key)
            def run(*cmd):
                return subprocess.run(cmd, env=env, text=True, capture_output=True, check=True, timeout=15)

            try:
                session_helper = Path(__file__).resolve().parents[2]/"director/bin/director-session"
                owner = json.loads(run(str(session_helper),"--cwd",tmp,"--name","receipt-director","--",
                                       "/bin/sleep","45").stdout)["address"]
                key = p/"signer"
                run("ssh-keygen","-q","-t","ed25519","-N","","-f",str(key))
                trust = p/"allowed"
                trust.write_text("process-owner,process-journal "+key.with_suffix(".pub").read_text())
                remote = p/"remote.git"
                run("git","init","-q","--bare",str(remote))
                store = SignedJournal(Journal(p/"cache",str(remote)), "sample", Authority(trust), key,
                                      ObservedHead(p/"checkpoint"))
                state = new_state("sample")
                claim(state,"machine",owner)
                previous=reserve(state,2868,"development","previous turn",1)
                acknowledge(state,previous["id"],1,"t-prior")
                settle(state,previous["id"],1,"revision-required")
                action = reserve(state,2868,"development","start",1)["id"]
                state["actions"][action].update(reservedAt=int(time.time())-10,transport="send-claimed")
                store.append(None,state)
                config = p/"broker.json"
                config.write_text(json.dumps(dict(project="sample", machine="machine", remote=str(remote),
                    allowedSigners=str(trust), signingKey=str(key), cache=str(p/"cache"), worktree=tmp,
                    witness=str(p/"checkpoint"), targets={}, directorSigningKey=str(key),
                    checkoutRoot=str(p/"workers"),workerImage="fixture",agentSocket=str(p/"broker.sock"),
                    acknowledgmentDeadlineSeconds=1)))
                config.chmod(0o600)
                broker = Path(__file__).resolve().parents[2]/"kit/bin/process-broker"
                grant = json.loads(run(str(broker),"prepare-start","--terminal",owner,"--config",str(config)).stdout)
                self.assertEqual(grant["terminal"], owner)
                saved = next(config.with_suffix(".starts").glob("*.json"))
                packet = json.loads(saved.read_text())
                Authority(trust).verify(packet["request"],packet["signature"],"process-owner")
                def reconcile():
                    return json.loads(run(str(broker),"reconcile","--action",action,"--config",str(config)).stdout)

                self.assertEqual(reconcile()["status"],"reserved")
                cfg=json.loads(config.read_bytes())
                area=action_area(cfg,action)
                area.mkdir(parents=True)
                issue_grant(cfg,state["actions"][action],["docker","run","fixture"],base="a"*40)
                gate=p/"worker-ready"
                worker=p/"worker.sh"
                worker.write_text('while [ ! -f "$1" ]; do sleep 0.05; done\nprintf "%s" "$HC_TERMINAL_ID" > "$1.started"\nexec "$PROCESS_WORKER_GRANT/process-worker" ack\n')
                send = helper(owner,"receipt-worker",tmp,action,["/usr/bin/env","PROCESS_WORKER_GRANT="+str(area/"grant"),
                    "PROCESS_WORKER_OUTBOX="+str(area/"outbox"),"/bin/sh",str(worker),str(gate)],
                    project="sample", issue=2868, role="developer")
                target = json.loads(run(*send).stdout)["address"]
                with self.assertRaises(subprocess.CalledProcessError):
                    run(str(broker),"prepare-start","--terminal",target,"--config",str(config))
                observed = reconcile()
                self.assertEqual((observed["status"],observed["terminal"]),("launched",target))
                from kit.runtime.stall_watch import terminal_signal
                _, active = store.read()
                signal = terminal_signal(cfg,active,active["owner"],action,
                                         lambda argv,**kwargs:subprocess.run(argv,env=env,**kwargs))
                self.assertEqual((signal["herdr"],signal["terminal"]),("live",target))
                self.assertRegex(signal["screenSha256"],r"^[a-f0-9]{64}$")
                revision = store.read()[0]
                self.assertEqual(reconcile(),observed)
                self.assertEqual(store.read()[0],revision)
                def collect():
                    return json.loads(run(str(broker),"receive-worker","--action",action,"--config",str(config)).stdout)
                run(hc,"send",target,"started work on this issue")
                self.assertEqual(collect()["status"],"launched")
                prior_area=action_area(cfg,previous["id"])
                prior_area.mkdir(parents=True)
                issue_grant(cfg,previous,["docker","run","fixture"],base="a"*40)
                subprocess.run([prior_area/"grant/process-worker","ack"],check=True,env=dict(env,HC_TERMINAL_ID="t-prior",
                    PROCESS_WORKER_GRANT=str(prior_area/"grant"),PROCESS_WORKER_OUTBOX=str(prior_area/"outbox")))
                stale=area/"outbox/ack.json"
                shutil.copyfile(prior_area/"outbox/ack.json",stale)
                with self.assertRaises(subprocess.CalledProcessError):
                    collect()
                self.assertEqual(store.read()[1]["actions"][action]["status"],"launched")
                stale.unlink()
                with subprocess.Popen([broker,"serve","--config",config],env=env,stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE,text=True) as service:
                    try:
                        for _ in range(60):
                            _,live=store.read()
                            if "unconfirmed" in live["actions"][action] or service.poll() is not None:
                                break
                            time.sleep(.05)
                        self.assertIsNone(service.poll())
                        self.assertEqual(live["actions"][action].get("unconfirmed",{}).get("terminal"),target,
                                         "an overdue queued command must have a correlated unconfirmed-delivery record")
                        self.assertEqual(live["actions"][action]["status"],"launched")
                    finally:
                        service.terminate()
                        service.communicate(timeout=8)
                gate.touch()
                for _ in range(100):
                    if (area/"outbox/ack.json").exists():
                        break
                    time.sleep(.05)
                self.assertEqual((p/"worker-ready.started").read_text(),target)
                ack=area/"outbox/ack.json"
                delayed=p/"delayed-ack"
                ack.rename(delayed)
                self.assertEqual(collect()["status"],"launched")
                self.assertEqual(reconcile()["id"],action)
                delayed.rename(ack)
                self.assertEqual(collect()["status"],"acknowledged")
                self.assertEqual(collect()["id"],action)
                rows = json.loads(run(hc,"ls","--all","--json","--label","process.action="+action).stdout)
                self.assertEqual([item["address"] for item in rows["terminals"]],[target])
                def isolated(argv,**options):
                    return subprocess.run(argv,env=env,**options)
                actor=dict(machine="machine",terminal=owner)
                tip,live=store.read()
                with self.assertRaises(Refused):
                    archive_session(cfg,store,actor,action,isolated)
                settle(live,action,live["epoch"],"approved")
                store.append(tip,live)
                for _ in range(80):
                    if owned_session(cfg,live,actor,action,isolated)["herdr"]=="finished":
                        break
                    time.sleep(.05)
                archived=archive_session(cfg,store,actor,action,isolated)
                self.assertEqual((archived["state"],archived["terminal"]),("archived",target))
                self.assertEqual(archive_session(cfg,store,actor,action,isolated),archived)
                self.assertEqual(json.loads(run(hc,"get","--json",owner).stdout)["state"],"live")
            finally:
                if (p/"h.sock").exists():
                    run(hc,"server","stop")
