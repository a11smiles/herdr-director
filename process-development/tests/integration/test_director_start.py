"""Start an isolated, commissioned Director through the installed kit entry point."""
import hashlib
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


class DirectorStartTests(unittest.TestCase):
    def test_signed_start_recovers_only_the_registered_owner(self):
        slug = "example/project"
        cli = Path(__file__).resolve().parents[2] / "kit/bin/process"
        with tempfile.TemporaryDirectory() as temp:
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
