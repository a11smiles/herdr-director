import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import hosted_worker

IMAGE = "sha256:" + "b" * 64
IDENT = "c" * 64


class FakeHolder:
    def __init__(self, args, plan):
        self.stdin = Mock()
        self.plan = plan
        self.args = args
        if plan.get("cid", True):
            Path(args[args.index("--cidfile") + 1]).write_text(IDENT + "\n")

    def poll(self):
        return self.plan.get("exited")

    def wait(self, timeout=None):
        return 0

    def terminate(self):
        pass


class FakeProcess:
    def __init__(self, args, plan, **kw):
        self.args, self.kw, self.stdin, self.plan = args, kw, Mock(), plan
        plan["spawned"].append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def wait(self, timeout=None):
        return self.plan.get("metrics_status", 0)


class Harness(unittest.TestCase):
    def supervise(self, mode, harness, *, tty=False, plan=None, grant_files=("director.md",), run_status=0):
        plan = dict(plan or {}, spawned=[], runs=[])
        seen = {}
        with tempfile.TemporaryDirectory() as tmp:
            grant = Path(tmp) / "grant"
            grant.mkdir()
            for name in grant_files:
                (grant / name).write_text(json.dumps(plan["assignment"]) if name == "assignment.json" else "director instructions")

            def popen(args, **kw):
                if args[1:2] == ["run"]:
                    plan["holder"] = FakeHolder(args, plan)
                    return plan["holder"]
                return FakeProcess(args, plan, **kw)

            def run(args, **kw):
                snapshot = dict(args=args, **kw)
                cwd = Path(kw["cwd"])
                snapshot["files"] = {str(p.relative_to(cwd)): p.read_text() for p in cwd.rglob("*") if p.is_file()}
                home = kw["env"].get("COPILOT_HOME") or kw["env"].get("CLAUDE_CONFIG_DIR")
                if home and Path(home).is_dir():
                    snapshot["home"] = {str(p.relative_to(home)): p.read_text() for p in Path(home).rglob("*") if p.is_file()}
                plan["runs"].append(snapshot)
                return Mock(returncode=run_status)

            @contextmanager
            def endpoint(docker, ident, outage):
                self.assertEqual(outage, grant.parent / "tool-outage.json")
                seen["endpoint"] = (docker, ident)
                yield ("http://127.0.0.1:9/mcp", "token")
            patches = [patch.object(hosted_worker.shutil, "which", return_value="/usr/bin/docker"),
                       patch.object(hosted_worker.subprocess, "Popen", popen),
                       patch.object(hosted_worker.subprocess, "run", run),
                       patch.object(hosted_worker, "await_worker_tool"),
                       patch.object(hosted_worker, "claude_binary", lambda *a, **k: "/home/user/.local/bin/claude"),
                       patch.object(hosted_worker, "codex_endpoint", endpoint),
                       patch("sys.stdin", Mock(isatty=lambda: tty))]
            for p in patches:
                p.start()
            try:
                status = hosted_worker.supervise(mode, harness, "model-x", str(grant), IMAGE, ["--network=none"])
            finally:
                for p in reversed(patches):
                    p.stop()
            plan["grant_touched"] = (grant / "hosted-interactive").exists()
        return status, plan, seen


class SuperviseTests(Harness):
    def test_headless_workers_stream_provider_events_to_the_metrics_collector(self):
        for harness in ("claude", "codex", "copilot"):
            with self.subTest(harness):
                status, plan, seen = self.supervise("worker", harness, run_status=0)
                self.assertEqual(status, 0)
                run = plan["runs"][0]
                self.assertEqual(Path(run["args"][0]).name, harness)
                self.assertIn("--model", run["args"])
                metrics = plan["spawned"][0]
                self.assertEqual(metrics.args[0], "node")
                self.assertEqual(metrics.args[-1], harness)
                self.assertIs(run["stdout"], metrics.stdin)
                metrics.stdin.close.assert_called_once()
                plan["holder"].stdin.close.assert_called_once()
                self.assertEqual(plan["holder"].args[:3], ["/usr/bin/docker", "run", "--cidfile"])
                self.assertEqual(plan["holder"].args[-2:], [IMAGE, "/bin/cat"])
                if harness == "codex":
                    self.assertEqual(run["env"]["PROCESS_WORKER_MCP_TOKEN"], "token")
                    self.assertEqual(run["env"]["CODEX_EXEC_SERVER_URL"], "none")
                    self.assertEqual(seen["endpoint"], ("/usr/bin/docker", IDENT))
                    self.assertTrue(any("worker.url" in a for a in run["args"]))
                if harness == "claude":
                    self.assertEqual(run["env"]["DISABLE_AUTOUPDATER"], "1")
                    self.assertEqual(json.loads((run["home"][".claude.json"]))["hasCompletedOnboarding"], True)
        status, plan, _ = self.supervise("worker", "claude", run_status=3, plan=dict(metrics_status=9))
        self.assertEqual(status, 3)
        status, plan, _ = self.supervise("worker", "claude", run_status=0, plan=dict(metrics_status=9))
        self.assertEqual(status, 9)

    def test_an_installed_worker_turn_records_its_start_and_end_for_the_ledger_and_a_director_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve() / "state" / "hosted-turns"
            folder.parent.mkdir(mode=0o700)
            with patch.object(hosted_worker, "turn_records", return_value=folder):
                self.supervise("worker", "claude", grant_files=("assignment.json",), plan=dict(assignment=dict(project="o/one", issue=456, stage="qa", cause="act-1")))
                self.supervise("director", "claude")
            lines = [json.loads(line) for file in folder.glob("*.jsonl") for line in file.read_text().splitlines()]
        self.assertEqual([(line["event"], line.get("project"), line.get("issue"), line.get("stage")) for line in lines],
                         [("start", "o/one", 456, "qa"), ("end", None, None, None)])
        self.assertEqual(lines[0]["turn"], lines[1]["turn"])

    def test_director_and_terminal_controllers_get_private_trusted_homes_instructions_and_a_stopping_observer(self):
        for harness, instruction in (("claude", "CLAUDE.md"), ("copilot", ".github/copilot-instructions.md"),
                                     ("codex", "AGENTS.md")):
            with self.subTest(harness):
                restricted = Mock(side_effect=lambda cmd, cwd, env, director=False: cmd)
                with patch.object(hosted_worker, "restrict_interactive_codex", restricted):
                    status, plan, _ = self.supervise("director", harness, run_status=7)
                self.assertEqual(status, 7)
                run = plan["runs"][0]
                self.assertEqual(run["files"][instruction], "director instructions")
                self.assertEqual(plan["spawned"], [])
                self.assertEqual(run["args"][-1], "start")
                if harness == "copilot":
                    self.assertIn("trusted_folders", run["home"]["config.json"])
                if harness == "codex":
                    self.assertEqual(run["args"][2:4], ["-c", run["args"][3]])
                    self.assertTrue(run["args"][3].startswith("sqlite_home="))
                    self.assertTrue(restricted.call_args.kwargs["director"])
                if harness == "claude":
                    self.assertTrue(json.loads(run["home"][".claude.json"])["projects"])

        wait = Mock(return_value=4)
        observer = Mock()
        with patch.object(hosted_worker, "wait_for_assignment", wait), patch.object(hosted_worker, "interactive_metrics",
                                                                                   observer):
            status, plan, _ = self.supervise("worker", "copilot", tty=True)
        self.assertEqual(status, 4)
        self.assertTrue(plan["grant_touched"])
        self.assertEqual(plan["runs"], [])
        self.assertIn("--interactive", plan["spawned"][0].args)
        self.assertEqual(wait.call_args.args[0], plan["spawned"][0])
        self.assertEqual(observer.call_args.args[2], "copilot")
        self.assertTrue(observer.call_args.args[5].is_set())

    def test_an_unusable_docker_image_or_a_worker_that_never_started_is_refused_before_any_provider(self):
        with patch.object(hosted_worker.shutil, "which", return_value=None), self.assertRaisesRegex(ValueError, "Docker"):
            hosted_worker.supervise("worker", "claude", "", "/g", IMAGE, [])
        with patch.object(hosted_worker.shutil, "which", return_value="/usr/bin/docker"), \
                self.assertRaisesRegex(ValueError, "worker image"):
            hosted_worker.supervise("worker", "claude", "", "/g", "latest", [])
        with self.assertRaisesRegex(RuntimeError, "exited during startup"):
            self.supervise("worker", "claude", plan=dict(cid=False, exited=1))


class StartupHelperTests(unittest.TestCase):
    def test_the_worker_start_waits_for_its_container_id_then_its_tool_and_gives_up_on_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            cid = Path(tmp) / "cid"
            holder = Mock(poll=Mock(return_value=None))
            cid.write_text("not an id\n")
            clock = iter([0, 0, 100])
            with patch.object(hosted_worker, "time", Mock(monotonic=lambda: next(clock), sleep=Mock())), \
                    self.assertRaisesRegex(RuntimeError, "did not start"):
                hosted_worker.start_worker("docker", cid, holder)
            cid.write_text(IDENT + "\n")
            with patch.object(hosted_worker, "await_worker_tool") as ready:
                self.assertEqual(hosted_worker.start_worker("docker", cid, holder), IDENT)
            self.assertEqual(ready.call_args.args[:3], ("docker", IDENT, holder))

    def test_the_holder_is_closed_and_terminated_when_it_will_not_exit(self):
        holder = Mock()
        holder.wait.side_effect = [hosted_worker.subprocess.TimeoutExpired("d", 10), 0]
        hosted_worker.release_holder(holder)
        holder.stdin.close.assert_called_once()
        holder.terminate.assert_called_once()
        self.assertEqual(holder.wait.call_count, 2)


class EndpointRequestTests(unittest.TestCase):
    def post(self, url, token, body, path="/mcp", length=None):
        from urllib.error import HTTPError
        from urllib.request import Request, urlopen
        request = Request(url.replace("/mcp", path), data=body, headers={"Authorization": "Bearer " + token})
        if length is not None:
            request.add_unredirected_header("Content-Length", str(length))
        try:
            with urlopen(request, timeout=5) as reply:
                return reply.status, reply.read()
        except HTTPError as error:
            error.close()
            return error.code, b""

    def test_only_authorised_bounded_json_rpc_reaches_the_worker_and_empty_replies_are_accepted(self):
        from urllib.error import HTTPError
        from urllib.request import Request, urlopen
        good = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode()
        replies = [Mock(stdout=b'{"result":1}', returncode=0), Mock(stdout=b"", returncode=0),
                   hosted_worker.subprocess.TimeoutExpired("d", 1)]
        with patch.object(hosted_worker.subprocess, "run", side_effect=replies) as docker, \
                hosted_worker.codex_endpoint("/usr/bin/docker", IDENT) as (url, token):
            self.assertEqual(self.post(url, token, good), (200, b'{"result":1}'))
            self.assertEqual(self.post(url, token, good), (202, b""))
            status, slow = self.post(url, token, good)
            self.assertEqual((status, json.loads(slow)["error"]["message"]), (200, hosted_worker.SLOW))
            self.assertEqual(docker.call_args.args[0][:4], ["/usr/bin/docker", "exec", "-i", IDENT])
            self.assertEqual(self.post(url, token, good, path="/other")[0], 403)
            self.assertEqual(self.post(url, token, b"not json")[0], 400)
            self.assertEqual(self.post(url, token, b"[1]")[0], 400)
            self.assertEqual(self.post(url, token, json.dumps({"jsonrpc": "1.0"}).encode())[0], 400)
            self.assertEqual(self.post(url, token, b"")[0], 400)
            self.assertEqual(docker.call_count, 3)
            with self.assertRaises(HTTPError) as refused:
                urlopen(Request(url), timeout=5)
            self.assertEqual(refused.exception.code, 405)
            refused.exception.close()
        for docker_path, container in (("docker", IDENT), ("/usr/bin/docker", "short")):
            with self.assertRaises(ValueError), hosted_worker.codex_endpoint(docker_path, container):
                pass


if __name__ == "__main__":
    unittest.main()
