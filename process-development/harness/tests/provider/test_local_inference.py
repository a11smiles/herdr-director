"""Run the installed harnesses against a disposable, credentialed loopback-only model server."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import time
import unittest

from kit.runtime.credentials import WorkerGrant
from kit.runtime.worker import inference_worker


class LoopbackInferenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        model = Path(os.environ.get("PROCESS_VETTING_TEXT_MODEL") or os.environ["PROCESS_VETTING_MODEL"]).resolve(strict=True)
        cls.secret = secrets.token_urlsafe(32)
        cls.image = subprocess.check_output(["docker", "image", "inspect",
            "process-vetting-harnesses:disposable", "--format", "{{.Id}}"], text=True).strip()
        server_image = "ghcr.io/ggml-org/llama.cpp@sha256:7749304db2a3d77d469eaebd7c7d094a54e132ad3e060955531bca4cdcba0373"
        cls.server_image = subprocess.check_output(["docker","image","inspect",server_image,"--format","{{.Id}}"],
                                                  text=True).strip()
        cls.action = secrets.token_hex(32)
        server = subprocess.run(["docker", "run", "-d", "--network=none", "--pull=never",
            "--label", "process.project=inference-fixture", "--label", "process.action="+cls.action,
            "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user=65534:65534",
            "--tmpfs=/tmp:rw,nosuid,nodev,size=64m", "--memory=4g", "--cpus=4",
            "--mount", f"type=bind,source={model},target=/model.gguf,readonly",
            server_image, "-m", "/model.gguf", "--host", "127.0.0.1", "--port", "8000",
            "--alias", "fixture", "--api-key", cls.secret, "-c", "24576", "-np", "1",
            "--threads", "4", "--ubatch-size", "128", "--cache-ram", "0",
            "--temp", "0", "--predict", "16", "--grammar", "root ::= [0-9]",
            "--chat-template", "chatml", "--reasoning", "off", "--skip-chat-parsing"], capture_output=True, text=True)
        if server.returncode:
            raise RuntimeError(server.stderr.replace(cls.secret, "[fixture credential]"))
        cls.container = server.stdout.strip()
        cls.addClassCleanup(subprocess.run, ["docker", "rm", "-f", cls.container], capture_output=True)
        for _ in range(60):
            health = subprocess.run(["docker", "exec", cls.container, "curl", "-fsS",
                "http://127.0.0.1:8000/health"], capture_output=True)
            if health.returncode == 0:
                break
            if subprocess.check_output(["docker", "inspect", "--format", "{{.State.Running}}",
                                        cls.container], text=True).strip() != "true":
                logs = subprocess.check_output(["docker", "logs", cls.container], stderr=subprocess.STDOUT)
                raise RuntimeError(logs.decode(errors="replace").replace(cls.secret, "[fixture credential]")[-2500:])
            time.sleep(1)
        else:
            raise RuntimeError("isolated inference service did not become ready")

    def run_harness(self, command, env):
        now = int(time.time())
        grant = WorkerGrant("inference-fixture", self.action, self.container,frozenset({"inference"}),now+600)
        argv = inference_worker(self.image,command,self.container,self.server_image,grant,
                                project=grant.project,action=self.action,now=now)
        pos = argv.index(self.image)
        name = "process-inference-fixture-" + secrets.token_hex(12)
        collector = Path(__file__).resolve().parents[2] / "kit/scripts/coaching-events.js"
        receipt = """set -e
"$@"
printf '\\nPROCESS_COUNTS '
node -e 'require("/run/coaching-events.js").collect("/tmp",process.argv[1]).then(r=>console.log(JSON.stringify(r)))' "$1"
"""
        harness = command[0] in {"claude","codex","copilot"}
        mounts = []
        if harness:
            argv[pos+1:] = ["/bin/sh", "-c", receipt, "fixture", *command]
            mounts = ["--mount", f"type=bind,source={collector},target=/run/coaching-events.js,readonly"]
            if command[0] == "codex":
                instructions = Path(__file__).with_name("arithmetic.txt")
                mounts += ["--mount", f"type=bind,source={instructions},target=/run/arithmetic.txt,readonly"]
        argv[pos:pos] = ["--workdir=/tmp", "--name", name, *mounts, *["--env=" + k for k in env]]
        try:
            run = subprocess.run(argv, env=dict(os.environ, **env), text=True, capture_output=True, timeout=480)
        finally:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True)
        if run.returncode:
            logs = subprocess.run(["docker", "logs", "--tail", "16", self.container],
                                  text=True, capture_output=True)
            state = subprocess.check_output(["docker", "inspect", "--format", "{{json .State}}",
                                             self.container], text=True)
            self.fail((run.stderr[-500:] + state[:220] + logs.stderr[-2000:]).replace(self.secret, "[fixture credential]"))
        if not harness:
            return run.stdout
        output, marker, counts = run.stdout.rpartition("\nPROCESS_COUNTS ")
        self.assertTrue(marker, "worker failed to emit the session counters")
        from kit.runtime.coaching import verify_events
        observed = verify_events(counts, command[0])
        self.assertGreater(sum(row[1]["entries"] for s in observed["sessions"] for row in s["rows"]), 0,
                           command[0] + " wrote no timestamped session events")
        return output

    def test_claude(self):
        out = self.run_harness(["claude", "-p", "--model", "fixture", "--output-format", "json",
            "--tools=", "--system-prompt", "Answer briefly.",
            "--", "What is two plus two? Answer with the number."],
            {"ANTHROPIC_BASE_URL":"http://127.0.0.1:8000", "ANTHROPIC_API_KEY":self.secret,
             "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC":"1"})
        reply = json.loads(out)
        self.assertGreater(reply["usage"]["output_tokens"], 0)
        self.assertEqual(reply["result"].strip(), "4")

    def test_codex(self):
        for question, expected in (("two plus two", "4"), ("three plus four", "7")):
            with self.subTest(question=question):
                self.check_codex_answer(question, expected)

    def check_codex_answer(self, question, expected):
        out = self.run_harness(["codex", "exec", "--skip-git-repo-check", "--json",
            "--model", "fixture", "-c", 'model_provider="fixture"',
            "-c", 'model_instructions_file="/run/arithmetic.txt"',
            "-c", 'model_providers.fixture.name="Fixture"',
            "-c", 'model_providers.fixture.base_url="http://127.0.0.1:8000/v1"',
            "-c", 'model_providers.fixture.env_key="FIXTURE_KEY"',
            "-c", 'model_providers.fixture.wire_api="responses"',
            "--", f"What is {question}? Answer with the number. Do not use tools."],
            {"FIXTURE_KEY": self.secret})
        events = [json.loads(line) for line in out.splitlines() if line.startswith("{")]
        answers = [event["item"]["text"] for event in events if event.get("type") == "item.completed"
                   and event.get("item", {}).get("type") == "agent_message"]
        self.assertEqual([answer.strip() for answer in answers], [expected])
        self.assertTrue(any(e.get("type") == "turn.completed" and e.get("usage", {}).get("output_tokens", 0) > 0
                            for e in events))

    def test_copilot(self):
        out = self.run_harness(["copilot", "-p", "What is two plus two? Answer with the number. Do not use tools.",
            "--model", "fixture", "--available-tools", "--disable-builtin-mcps",
            "--no-custom-instructions", "--no-color"], {
                "COPILOT_PROVIDER_BASE_URL": "http://127.0.0.1:8000/v1",
                "COPILOT_PROVIDER_TYPE": "openai", "COPILOT_PROVIDER_WIRE_API":"responses",
                "COPILOT_PROVIDER_API_KEY": self.secret,
                "COPILOT_PROVIDER_MODEL_ID": "fixture", "COPILOT_PROVIDER_WIRE_MODEL": "fixture"})
        self.assertRegex(out.lower(), r"\b(4|four)\b")

    def test_unauthenticated_inference_is_refused(self):
        reply = subprocess.check_output(["docker", "exec", self.container, "curl", "-sS", "-o", "/dev/null",
            "-w", "%{http_code}", "-H", "Content-Type: application/json", "-d",
            '{"model":"fixture","messages":[{"role":"user","content":"hello"}]}',
            "http://127.0.0.1:8000/v1/chat/completions"], text=True)
        self.assertEqual(reply, "401")

    def test_worker_transport_checks_credential_and_returns_measured_inference(self):
        probe = """
const url = 'http://127.0.0.1:8000/v1/chat/completions';
const body = JSON.stringify({model:'fixture',messages:[{role:'user',content:'Return a digit.'}],max_tokens:8});
const send = token => fetch(url,{method:'POST',headers:{'Content-Type':'application/json',
    Authorization:'Bearer ' + token},body});
const denied = await send('invalid-test-token');
const accepted = await send(process.env.ACTION_TOKEN);
const result = await accepted.json();
console.log(JSON.stringify([denied.status,accepted.status,result.usage?.completion_tokens]));
"""
        raw = self.run_harness(["node","--input-type=module","-e",probe],{"ACTION_TOKEN":self.secret})
        denied, accepted, count = json.loads(raw)
        self.assertEqual((denied,accepted),(401,200))
        self.assertGreater(count,0)
