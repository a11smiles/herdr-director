"""Vetting fixture: run real harness version probes behind a private Herdr core and Docker worker."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from kit.runtime.worker import worker_argv
from kit.runtime.authority import Authority
from kit.runtime.dispatch import new_state, reserve
from kit.runtime.registration import worker_targets
from kit.runtime.worker_receipts import action_area, issue_grant


class IsolatedHarnesses(unittest.TestCase):
    def test_three_harnesses_through_own_core(self):
        hc = shutil.which("hc")
        docker = shutil.which("docker")
        image = subprocess.check_output(
            [
                docker,
                "image",
                "inspect",
                "process-vetting-harnesses:disposable",
                "--format",
                "{{.Id}}",
            ],
            text=True,
        ).strip()
        socket = subprocess.check_output(
            [docker, "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
            text=True,
        ).strip()
        with tempfile.TemporaryDirectory(
            dir=Path.home() / ".process/vetting/scratch"
        ) as tmp:
            p = Path(tmp)
            env = {
                "HOME": tmp,
                "HC_SESSION": "processvet",
                "HC_SOCKET": str(p / "h.sock"),
                "PATH": "/usr/bin:/bin:/usr/local/bin",
            }
            for var in [
                "XDG_RUNTIME_DIR",
                "XDG_CONFIG_HOME",
                "XDG_STATE_HOME",
                "XDG_DATA_HOME",
                "XDG_CACHE_HOME",
            ]:
                folder = p / var
                folder.mkdir(mode=0o700)
                env[var] = str(folder)

            def cli(*args):
                return subprocess.run(
                    [hc, *args], text=True, capture_output=True, env=env, timeout=45
                )

            try:
                observed = {}
                selection = {"plan":{"harness":"copilot"},"security":{"harness":"claude"},
                             "promotion-provenance":{"harness":"codex"}}
                profile = {"harnesses":{name:{} for name in ("claude","codex","copilot")}}
                targets = worker_targets(profile,{"stageTargets":selection})
                cfg = dict(project="fixture/three",checkoutRoot=str(p/"workers"),workerImage=image,targets=targets)
                state = new_state(cfg["project"])
                state["epoch"] = 1
                for stage in selection:
                    name = targets[stage]["harness"]
                    with self.subTest(name=name):
                        action = reserve(state,7,stage,"version-and-identity",1)
                        area = action_area(cfg,action["id"])
                        area.mkdir(parents=True)
                        args = worker_argv(image, [name, "--version"])
                        args = issue_grant(cfg,action,args)
                        pos = args.index(image)
                        check = ('test -s /run/process-grant/guidance/herdr.md && '
                                 'test -s /run/process-grant/guidance/worker.md && '
                                 'test "$PROCESS_ROLE" = "$1" && /run/process-grant/process-worker ack && '
                                 'exec "$2" --version')
                        args = [*args[:pos],"--entrypoint=/bin/sh",image,"-ec",check,"check",
                                targets[stage]["role"],name]
                        result = cli(
                            "run",
                            "--bg",
                            "--no-notify",
                            "--cwd",
                            tmp,
                            "--",
                            docker,
                            "--host",
                            socket,
                            *args[1:],
                        )
                        self.assertEqual(result.returncode, 0, result.stderr)
                        info = json.loads(result.stdout)
                        terminal = info["address"]
                        self.assertIsInstance(terminal, str, info)
                        # hc wait observes state changes; the terminal must actually exit before reading final proof.
                        for _ in range(20):
                            status = cli("get", terminal)
                            msg = json.loads(status.stdout)
                            if msg.get("exit_code") is not None or msg.get("state") in (
                                "exited",
                                "finished",
                                "ended",
                            ):
                                break
                            cli("wait", terminal, "--timeout", "1")
                        screen = cli("read", terminal)
                        self.assertIn(
                            {
                                "claude": "Claude Code",
                                "codex": "codex-cli",
                                "copilot": "GitHub Copilot CLI",
                            }[name],
                            screen.stdout,
                        )
                        receipt = json.loads((area/"outbox/ack.json").read_bytes())
                        request = receipt["request"]
                        Authority(area/"allowed").verify(request,receipt["signature"],"worker-"+action["id"])
                        self.assertEqual(request["target"],terminal)
                        self.assertEqual((request["cause"],request["stage"]),(action["id"],stage))
                        observed[name] = dict(screen=screen.stdout.strip(),terminal=terminal,receipt=action["id"],stage=stage)
                (
                    Path.home()
                    / ".process/vetting/reports/isolated-harness-startup.json"
                ).write_text(json.dumps(observed, indent=2))
            finally:
                if (p / "h.sock").exists():
                    cli("server", "stop")
