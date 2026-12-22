"""Start an isolated, commissioned Director through the installed kit entry point."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

from kit.runtime.authority import Authority
from kit.runtime.dispatch import new_state, reserve
from kit.runtime.journal import Journal, SignedJournal
from kit.runtime.receipts import ObservedHead


class DirectorStartTests(unittest.TestCase):
    def test_plain_start_claims_existing_terminal_without_launching_another_agent(self):
        source=Path(__file__).resolve().parents[2]/"kit"
        helper=source.resolve().parent/"director/bin/director-start"
        if not helper.exists():
            helper=Path(__file__).resolve().parents[3]/"director/bin/director-start"
        with tempfile.TemporaryDirectory(dir=os.environ.get("PROCESS_TEST_SHORT") or "/tmp") as temp:
            home=Path(temp).resolve()
            kit=home/".process"
            kit.mkdir()
            for name in ("bin","runtime","config.json"):
                (kit/name).symlink_to(source/name)
            project=home/"project"
            subprocess.run(["git","init","-q",project],check=True)
            slug="example/project"
            (project/".process").mkdir()
            (project/".process/project.json").write_text(json.dumps({"repository":{"slug":slug}}))
            remote=home/"journal"
            subprocess.run(["git","init","--bare","-q",remote],check=True)
            key=home/"key"
            subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",key],check=True)
            trust=home/"trust"
            trust.write_text("process-owner,process-journal,director-retirement "+key.with_suffix(".pub").read_text())
            cache,witness=home/"cache",home/"head"
            store=SignedJournal(Journal(cache,str(remote)),slug,Authority(trust),key,ObservedHead(witness))
            store.append(None,new_state(slug))
            (kit/"brokers").mkdir()
            config=kit/"brokers"/(hashlib.sha256(slug.encode()).hexdigest()+".json")
            (kit/"channels").mkdir(mode=0o700)
            sock=kit/"channels"/config.stem[:24]
            config.write_text(json.dumps(dict(project=slug,machine="host",worktree=str(project),remote=str(remote),
                cache=str(cache),witness=str(witness),allowedSigners=str(trust),signingKey=str(key),
                directorSigningKey=str(key),retirementSigningKey=str(key),agentSocket=str(sock),targets={},dispatchEnabled=None)))
            config.chmod(0o600)
            hc=home/"hc"
            hc.write_text("""#!/usr/bin/env python3
import json,os,sys
from pathlib import Path
root=Path.home()
terminal=(root/"terminal").read_text()
label=root/("receipt-"+terminal)
op=sys.argv[1]
with (root/"calls").open("a") as f: print(op,file=f)
if op=="run":
    with (root/"runs").open("a") as f: print(json.dumps(sys.argv[2:]),file=f)
if op=="label": label.write_text(sys.argv[-1].split("=",1)[1])
elif op=="ls":
    matches="--label" not in sys.argv or (label.exists() and sys.argv[-1]=="process.director="+label.read_text())
    print(json.dumps(dict(terminals=[dict(address=terminal)] if matches else [])))
elif op=="get":
    if terminal not in sys.argv:
        print(json.dumps({"error":{"kind":"not_found","message":'no terminal "'+sys.argv[-1]+'"'}}),file=sys.stderr)
        sys.exit(3)
    labels={"herdr.space":"s","herdr.tab":"t"}
    if label.exists(): labels["process.director"]=label.read_text()
    print(json.dumps(dict(address=terminal,cwd=(root/"terminal-cwd").read_text(),state="live",created_ms=10,
                          foreground=dict(pid=11),status=dict(app="claude-code"),keep=True,labels=labels)))
else: sys.exit(42)
""")
            hc.chmod(0o755)
            env=dict(os.environ,HOME=str(home),HC_TERMINAL_ID="t7",HERDR_APP_HOME=str(helper.parents[2]),PATH=temp+os.pathsep+os.environ["PATH"])
            with subprocess.Popen([kit/"bin/process-broker","serve","--config",config],env=env,
                                  stderr=subprocess.PIPE,text=True) as server:
                try:
                    for _ in range(100):
                        if server.poll() is not None: self.fail(server.stderr.read())
                        if sock.exists(): break
                        time.sleep(.05)
                    nested = project / "source"
                    nested.mkdir()
                    (home/"terminal").write_text("t7")
                    def completed_start(response,terminal,cwd):
                        self.assertEqual(response.returncode,0,response.stderr)
                        key=hashlib.sha256(json.dumps([str(cwd.resolve()),terminal]).encode()).hexdigest()
                        log=kit/"state/start-requests"/(key+".log")
                        # This fake hc cannot open the status session, so the hook names the log instead.
                        self.assertEqual(json.loads(response.stdout),{"continue":False,
                            "stopReason":f"Director start submitted for {cwd.name} in {terminal}, but no Herdr session "
                                         f"could be opened. The result will be in {log}."})
                        deadline=time.monotonic()+35
                        while time.monotonic()<deadline:
                            if log.exists() and log.stat().st_size:
                                break
                            time.sleep(.1)
                        self.assertEqual(log.read_text().strip(),f"Director {slug} in {terminal}. Queue status: awaiting first dispatch.")
                        # The detached start holds this request's lock for as long as it lives, and writes into the home
                        # until it ends: nothing may remove the home before the lock is free.
                        with log.with_suffix(".lock").open("a+b") as lock:
                            deadline=time.monotonic()+35
                            while True:
                                try:
                                    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                                    break
                                except BlockingIOError:
                                    self.assertLess(time.monotonic(),deadline,"the detached start did not end")
                                    time.sleep(.1)
                    for cwd in (nested, project):
                        (home/"terminal-cwd").write_text(str(cwd))
                        result=subprocess.run([helper,"--claude-prompt"],env=env,cwd=cwd,timeout=35,
                            input=json.dumps(dict(prompt="start",cwd=str(cwd))),capture_output=True,text=True)
                        completed_start(result,"t7",cwd)
                    self.assertEqual(store.read()[1]["owner"],dict(machine="host",terminal="t7"))
                    self.assertTrue(json.loads(config.read_text())["dispatchEnabled"])
                    previous_epoch = store.read()[1]["epoch"]
                    (home/"terminal").write_text("t8")
                    env["HC_TERMINAL_ID"] = "t8"
                    restarted = subprocess.run([helper,"--claude-prompt"],env=env,cwd=project,timeout=35,
                        input=json.dumps(dict(prompt="start",cwd=str(project))),capture_output=True,text=True)
                    completed_start(restarted,"t8",project)
                    state = store.read()[1]
                    self.assertEqual(state["owner"],dict(machine="host",terminal="t8"))
                    self.assertGreater(state["epoch"],previous_epoch)
                    tip, state = store.read()
                    epoch = state["epoch"]
                    state["incidentalFindings"] = {"source": dict(issue=413, status="awaiting-architect")}
                    filing = reserve(state, 413, "backlog-filing", "source", epoch)
                    filing.update(status="launched", terminal="worker")
                    store.append(tip, state)
                    (home/"terminal").write_text("t9")
                    env["HC_TERMINAL_ID"] = "t9"
                    resumed = subprocess.run([helper,"--claude-prompt"],env=env,cwd=project,timeout=35,
                        input=json.dumps(dict(prompt="start",cwd=str(project))),capture_output=True,text=True)
                    completed_start(resumed,"t9",project)
                    state = store.read()[1]
                    self.assertEqual(state["epoch"], epoch)
                    self.assertEqual(state["owner"]["terminal"], "t9")
                    self.assertEqual(state["actions"][filing["id"]], filing)
                    status=subprocess.run([kit/"bin/process-director","intake-status"],env=env,cwd=project,
                                          capture_output=True,text=True,timeout=35)
                    self.assertEqual(status.returncode,0,status.stderr)
                    # The only hc run allowed is the start's status session, which follows the log; never an agent.
                    runs=[json.loads(line) for line in (home/"runs").read_text().splitlines()] if (home/"runs").exists() else []
                    for argv in runs:
                        self.assertTrue(argv==["--help"] or "--follow" in argv,argv)
                finally:
                    server.terminate()

    def test_signed_start_recovers_only_the_registered_owner(self):
        slug = "example/project"
        cli = Path(__file__).resolve().parents[2] / "kit/bin/process"
        with tempfile.TemporaryDirectory(dir=os.environ.get("PROCESS_TEST_SHORT")) as temp:
            root = Path(temp)
            project = root / "project"
            remote = root / "remote"
            subprocess.run(["git", "init", "-q", project], check=True)
            subprocess.run(["git", "init", "--bare", "-q", remote], check=True)
            project_cfg = project / ".process/project.json"
            project_cfg.parent.mkdir()
            project_cfg.write_text(json.dumps({"repository": {"slug": slug, "defaultBranch": "main"}}))
            key = root / "key"
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
            trust = root / "trust"
            trust.write_text("process-owner,process-journal " + key.with_suffix(".pub").read_text())
            authority = Authority(trust)
            cache, witness = root / "cache", root / "witness"
            store = SignedJournal(Journal(cache, str(remote)), slug, authority, key, ObservedHead(witness))
            tip = store.append(None, new_state(slug))
            registry = root / ".process/brokers"
            registry.mkdir(parents=True)
            config = registry / (hashlib.sha256(slug.encode()).hexdigest() + ".json")
            endpoint = root / ".process/channels" / config.stem[:24]
            endpoint.parent.mkdir(mode=0o700)
            config.write_text(json.dumps(dict(project=slug, machine="mac", remote=str(remote), targets={},
                allowedSigners=str(trust), signingKey=str(key), cache=str(cache), witness=str(witness),
                agentSocket=str(endpoint))))
            config.chmod(0o600)
            request = dict(schema=1, operation="start", project=slug, machine="mac", terminal="t1",
                           revision=tip, expires=int(time.time()) + 300)

            def start(**changes):
                event = dict(request, **changes)
                packet = dict(request=event, signature=authority.sign(event, key))
                return subprocess.run([cli, "start", "--project", project], input=json.dumps(packet),
                    capture_output=True, text=True, env=dict(os.environ, HOME=str(root)))

            self.assertNotEqual(start(machine="other").returncode, 0)
            self.assertEqual(store.read()[0], tip)
            started = start()
            self.assertEqual(started.returncode, 0, started.stderr)
            current = json.loads(started.stdout)["revision"]
            self.assertEqual(json.loads(started.stdout)["brief"]["epoch"], 1)
            status = subprocess.run([cli, "status", "--project", project], capture_output=True,
                                    text=True, env=dict(os.environ, HOME=str(root)))
            self.assertEqual(status.returncode, 0, status.stderr)
            self.assertEqual(json.loads(status.stdout), json.loads(started.stdout)["brief"])
            self.assertEqual(start(revision=current).returncode, 0)
            grants = config.with_suffix(".starts")
            grants.mkdir(mode=0o700)
            grant = grants / (hashlib.sha256(b"t1").hexdigest() + ".json")
            event = dict(request, revision=current)
            grant.write_text(json.dumps(dict(request=event, signature=authority.sign(event, key))))
            grant.chmod(0o600)

            def herdr_start(operation="start"):
                return subprocess.run([cli, operation, "--project", project], stdin=subprocess.DEVNULL,
                    capture_output=True, text=True, env=dict(os.environ, HOME=str(root), HC_TERMINAL_ID="t1"))

            with subprocess.Popen([cli.with_name("process-broker"), "serve", "--config", config],
                                  stderr=subprocess.PIPE, text=True, env=dict(os.environ, HOME=str(root))) as server:
                try:
                    for _ in range(100):
                        if endpoint.is_socket() or server.poll() is not None:
                            break
                        time.sleep(0.05)
                    if server.poll() is not None:
                        self.fail(server.stderr.read())
                    recovered = herdr_start()
                    self.assertEqual(recovered.returncode, 0, recovered.stderr)
                    response = subprocess.run([cli, "request", "--project", project, "--input", grant],
                        env=dict(os.environ, HOME=str(root)), text=True, capture_output=True)
                    self.assertEqual(response.returncode, 0, response.stderr)
                    self.assertEqual(json.loads(response.stdout)["revision"], current)
                    resume = config.with_suffix(".resumes") / grant.name
                    resume.parent.mkdir(mode=0o700)
                    permit = dict(schema=1,operation="resume",project=slug,epoch=1,machine="mac",terminal="t1")
                    def save_permit(value):
                        resume.write_text(json.dumps(dict(request=value,signature=authority.sign(value,key))))
                        resume.chmod(0o600)
                    save_permit(permit)
                    for _ in range(2):
                        fresh = herdr_start("resume")
                        self.assertEqual(fresh.returncode,0,fresh.stderr)
                        self.assertEqual(json.loads(fresh.stdout),json.loads(recovered.stdout))
                    save_permit(dict(permit,epoch=2))
                    self.assertNotEqual(herdr_start("resume").returncode,0)
                    self.assertEqual(store.read()[0],current)
                    grant.chmod(0o644)
                    self.assertNotEqual(herdr_start().returncode, 0)
                finally:
                    server.terminate()
            self.assertNotEqual(start().returncode, 0)
            self.assertNotEqual(start(revision=current, terminal="t2").returncode, 0)
            self.assertNotEqual(start(revision=current, project="other/project").returncode, 0)
            self.assertEqual(store.read()[0], current)
