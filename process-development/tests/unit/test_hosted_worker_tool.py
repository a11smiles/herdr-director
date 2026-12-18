import json
from pathlib import Path
import subprocess
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from kit.runtime.hosted_worker import codex_endpoint, governed_command, interactive_metrics, provider_command, restrict_interactive_codex
from kit.runtime.worker import worker_argv


SERVER = Path(__file__).resolve().parents[2]/"kit/runtime/worker-tool.cjs"


class WorkerToolTests(unittest.TestCase):
    def test_controller_waits_for_the_assigned_containers_tool_before_launch(self):
        from kit.runtime.hosted_worker import await_worker_tool
        ident = "a"*64
        ready = json.dumps({"jsonrpc":"2.0","id":1,"result":{"tools":[{"name":"workspace"}]}})
        starting = subprocess.CompletedProcess([],1,"","container is not running")
        success = subprocess.CompletedProcess([],0,ready,"")
        holder = Mock()
        holder.poll.return_value = None
        with patch("subprocess.run",side_effect=[starting,success]) as run:
            await_worker_tool("/usr/bin/docker",ident,holder,time.monotonic()+3)
            self.assertEqual(run.call_count,2)
            for call in run.call_args_list:
                self.assertEqual(call.args[0][1:4],["exec","-i",ident])
                self.assertEqual(json.loads(call.kwargs["input"])["method"],"tools/list")
        malformed = subprocess.CompletedProcess([],0,'{"result":{"tools":[]}}',"")
        with patch("subprocess.run",return_value=malformed), self.assertRaisesRegex(RuntimeError,"workspace tool"):
            await_worker_tool("/usr/bin/docker",ident,holder,time.monotonic()+3)

    def test_interactive_snapshots_count_only_the_assigned_codex_thread(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            grant, outbox, home = root/"grant", root/"outbox", root/"controller"
            sessions, state, cwd = root/"native/sessions", home/"state", home/"workspace"
            for directory in (grant, outbox, sessions, state, cwd):
                directory.mkdir(parents=True)
            event = json.dumps({"type":"event_msg","timestamp":"2026-01-01T00:00:00Z",
                                "payload":{"type":"user_message","message":"private prompt"}})+"\n"
            with sqlite3.connect(state/"state_1.sqlite") as db:
                db.execute("create table threads (cwd text, rollout_path text)")
                for folder, name, count in ((cwd,"assigned",1),(root,"unrelated",3)):
                    transcript = sessions/(name+".jsonl")
                    transcript.write_text(event*count)
                    db.execute("insert into threads values (?,?)",(str(folder),str(transcript)))
            for operation in ("ack","settle"):
                (outbox/("coaching-request-"+operation)).touch()
            interactive_metrics(grant,home,"codex",cwd,{"HOME":tmp,"CODEX_HOME":str(sessions.parent)},threading.Event())
            for operation in ("ack","settle"):
                raw = (grant/("hosted-coaching-"+operation+".json")).read_text()
                sample = json.loads(raw)
                self.assertEqual(sample["unread"],0)
                self.assertEqual(len(sample["sessions"]),1)
                self.assertEqual(sample["sessions"][0]["rows"][0][1]["messages"],1)
                self.assertNotIn("private prompt",raw)

    def test_interactive_controller_checks_the_effective_tools_before_starting(self):
        cmd=provider_command("codex","model","brief","/usr/bin/docker","b"*64,
                             endpoint="http://127.0.0.1:31000/mcp",interactive=True)
        def listing(argv,**options):
            disabled="mcp_servers.extra.enabled=false" in argv
            return subprocess.CompletedProcess(argv,0,json.dumps([{"name":"worker","enabled":True},
                                                                  {"name":"extra","enabled":not disabled}]))
        flags=restrict_interactive_codex(cmd,"/tmp/isolated",{},listing)
        self.assertIn("mcp_servers.extra.enabled=false",flags)
        def unhealthy(argv,**options):
            return subprocess.CompletedProcess(argv,0,json.dumps([{"name":"extra","enabled":True}]))
        with self.assertRaisesRegex(RuntimeError,"only the assigned worker"):
            restrict_interactive_codex(cmd,"/tmp/isolated",{},unhealthy)
    def test_hosted_event_stream_preserves_tool_counts_without_publishing_prompt_text(self):
        events = [dict(type="item.started",item=dict(type="mcp_tool_call",arguments={"command":"private-input"})),
                  dict(type="item.completed",item=dict(type="mcp_tool_call",status="failed"))]
        with tempfile.TemporaryDirectory() as tmp:
            monitor=SERVER.parents[1]/"scripts/coaching-events.js"
            subprocess.run(["node",monitor,tmp,"codex"],input="".join(json.dumps(e)+"\n" for e in events),
                           capture_output=True,text=True,timeout=5,check=True)
            raw=(Path(tmp)/"hosted-metrics.json").read_text()
            from kit.runtime.coaching import verify_events
            data=verify_events(raw,"codex")
            rows=data["sessions"][0]["rows"]
            self.assertEqual(sum(row[1]["toolCalls"] for row in rows),1)
            self.assertEqual(sum(row[1]["failedTools"] for row in rows),1)
            self.assertNotIn("private-input",raw)
    def test_governed_launch_keeps_dynamic_instructions_in_the_readonly_grant(self):
        image = "sha256:"+"a"*64
        worker = worker_argv(image,["claude","--","Dynamic project instructions"],terminal=True)
        with tempfile.TemporaryDirectory() as tmp:
            action = Path(tmp)
            grant = action/"grant"
            grant.mkdir()
            from kit.runtime.update import export_worker_payload
            kit = export_worker_payload(SERVER.parents[1],action/"worker-kit")
            pos = worker.index(image)
            worker[pos:pos] = ["--mount",f"type=bind,source={kit},target=/run/process-kit,readonly"]
            command = governed_command({"harness":"claude","hostedWorker":True},worker,image,grant)
            self.assertTrue(Path(command[2]).samefile(kit/"runtime/hosted_worker.py"))
            self.assertTrue((Path(command[2]).parents[1]/"scripts/coaching-events.js").is_file())
            self.assertEqual((grant/"hosted-brief.txt").read_text(),worker[-1])
            self.assertNotIn(worker[-1],command)
            self.assertNotIn("--tty",command)
            self.assertIn("--network=none",command)
            self.assertEqual(governed_command({"localInference":{}},worker,image,grant),worker)

    def test_provider_receives_only_its_assigned_remote_tool(self):
        ident = "b"*64
        for harness in ("claude","codex","copilot"):
            director=provider_command(harness,"model","untrusted handoff","/usr/bin/docker",ident,
                                      endpoint="http://127.0.0.1:31000/mcp",director=True,interactive=True)
            self.assertEqual(director[-1],"start")
            self.assertNotIn("untrusted handoff"," ".join(director))
            command = provider_command(harness,"model","fixture","/usr/bin/docker",ident,
                                       endpoint="http://127.0.0.1:31000/mcp")
            self.assertIn("model",command)
            self.assertIn("workspace"," ".join(command))
            self.assertNotIn("--allow-all",command)
        with self.assertRaises(ValueError):
            provider_command("codex","model","brief","/usr/bin/docker",ident)
        with self.assertRaises(ValueError):
            provider_command("claude","model","brief","/usr/bin/docker","floating-name")

    def test_http_endpoint_rejects_unowned_access_and_refuses_a_missing_worker(self):
        with tempfile.TemporaryDirectory() as scratch, patch("kit.runtime.hosted_worker.TOOL_RETRY_SECONDS",0), \
                codex_endpoint("/usr/bin/false","a"*64,Path(scratch)/"tool-outage.json") as (url,token):
            ask = lambda capability:urlopen(Request(url,data=b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}',
                                                    headers={"Authorization":"Bearer "+capability}),timeout=5)
            with self.assertRaises(HTTPError) as failure:
                ask("incorrect")
            self.assertEqual(failure.exception.code,403)
            # A worker that cannot start the tool answers the controller with a reason, never a transport error.
            with ask(token) as reply:
                self.assertEqual((reply.status,json.loads(reply.read())["error"]["code"]),(200,-32000))
            self.assertIn("process limit",json.loads((Path(scratch)/"tool-outage.json").read_text())["reason"])
            failure.exception.close()

    def test_stdio_server_exposes_only_the_assigned_shell_and_returns_its_real_output(self):
        requests = [
            {"id":1, "method":"initialize", "params":{"protocolVersion":"2025-06-18"}},
            {"method":"notifications/initialized"},
            {"id":2, "method":"tools/list"},
            {"id":3, "method":"tools/call", "params":{"name":"workspace","arguments":{"command":"cat sample"}}},
            {"id":4, "method":"tools/call", "params":{"name":"workspace","arguments":{"command":"exit 3"}}},
            {"id":5, "method":"tools/call", "params":{"name":"other","arguments":{}}},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp)/"sample").write_text("expected-tool-output")
            reply = subprocess.run(["node",SERVER],cwd=tmp,
                                   input="".join(json.dumps(dict(jsonrpc="2.0",**row))+"\n" for row in requests),
                                   capture_output=True,text=True,timeout=10,check=True)
        results = {row["id"]:row for row in map(json.loads,reply.stdout.splitlines())}
        self.assertEqual(set(results),{1,2,3,4,5})
        self.assertEqual([t["name"] for t in results[2]["result"]["tools"]],["workspace"])
        self.assertIn("expected-tool-output",results[3]["result"]["content"][0]["text"])
        self.assertTrue(results[4]["result"]["isError"])
        self.assertIn("error",results[5])
