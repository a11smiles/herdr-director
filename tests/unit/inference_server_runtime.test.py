"""Exercise inference-server's specs, job files, launchd control, status, sampling and CLI against a temp HOME."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
import urllib.error
from datetime import datetime
from unittest.mock import MagicMock, Mock, patch

PROGRAM = Path(__file__).resolve().parents[2] / "director/bin/inference-server"


def load(home):
    with patch.dict(os.environ, {"HOME": str(home), "PATH": "/usr/bin:/bin"}):
        loader = importlib.machinery.SourceFileLoader("inference_server_under_test", str(PROGRAM))
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(module)
    return module


class Fake:
    """A stand-in for launchctl and the few other commands the helper runs."""
    def __init__(self, module):
        self.m = module
        self.jobs = {}
        self.calls = []
        self.fail_bootstrap = None
        self.stuck = False

    def __call__(self, argv, timeout=20):
        self.calls.append(argv)
        if argv[0] == "launchctl":
            verb, target = argv[1], argv[-1]
            if verb == "print":
                label = target.split("/", 2)[2]
                return (0, f"x = {{\n\tpid = {self.jobs[label]}\n}}", "") if label in self.jobs else (113, "", "")
            if verb == "bootstrap":
                if self.fail_bootstrap:
                    return 5, "", self.fail_bootstrap
                label = json_label(target)
                self.jobs[label] = 4242
            if verb == "bootout" and not self.stuck:
                self.jobs.pop(target.split("/", 2)[2], None)
            return 0, "", ""
        if argv[0] == "scutil":
            return 0, "Studio\n", ""
        if argv[0] == "sysctl":
            return 0, "12000\n34359738368\n", ""
        if argv[-1] == "--version":
            return 0, "", "version: 123 (abc)\nmore\n"
        if argv[-2:] == ["ip", "-4"]:
            return 0, "100.1.2.3\n", ""
        return 127, "", ""


def json_label(plist_path):
    import plistlib
    with open(plist_path, "rb") as f:
        return plistlib.load(f)["Label"]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.m = load(self.home)
        self.fake = Fake(self.m)
        for p in (patch.object(self.m, "sh", self.fake),
                  patch.object(self.m, "find", lambda name, extra=(): "/opt/bin/" + name),
                  patch.object(self.m.time, "sleep"),
                  patch.object(self.m, "launchd_available", lambda: True),
                  patch.object(self.m.urllib.request, "urlopen", side_effect=OSError("offline")),
                  patch.dict(os.environ, {"HOME": str(self.home)})):
            p.start()
            self.addCleanup(p.stop)

    def spec(self, **kw):
        s = {"id": "mini", "model": {"hf": "o/r:Q4"}, "alias": "q", "port": 8081, "extraArgs": ["--x", 1]}
        s.update(kw)
        return s

    def save(self, *specs):
        self.m.write_json(self.m.SPECS, {"servers": list(specs)})

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.m.main(list(argv))
        return code, out.getvalue(), err.getvalue()


class FileAndHoursTests(Base):
    def test_json_files_keys_and_tool_lookup(self):
        m = self.m
        m.write_json(m.SPECS, {"servers": [self.spec()]}, mode=0o600)
        self.assertEqual(os.stat(m.SPECS).st_mode & 0o777, 0o600)
        self.assertEqual(m.spec("mini")["port"], 8081)
        with self.assertRaisesRegex(SystemExit, "no server called 'zzz'"):
            m.spec("zzz")
        Path(m.SPECS).write_text("not json")
        self.assertEqual(m.specs(), [])
        key_file = m.ensure_key("mini")
        self.assertEqual(m.ensure_key("mini"), key_file)
        self.assertEqual(os.stat(key_file).st_mode & 0o777, 0o600)
        self.assertEqual(m.read_key("mini"), Path(key_file).read_text().strip())
        self.assertIsNone(m.read_key("other"))
        self.assertEqual(m.tailscale_ip(), "100.1.2.3")

    def test_find_and_tailscale_lookup_without_the_tools(self):
        m = self.m
        with patch.object(m, "find", return_value=None):
            self.assertIsNone(m.tailscale_ip())
        with patch.object(m, "sh", return_value=(1, "", "")):
            self.assertIsNone(m.tailscale_ip())
        real = load(self.home)
        tool = self.home / "bin/llama-server"
        tool.parent.mkdir()
        tool.write_text("")
        tool.chmod(0o700)
        with patch.dict(os.environ, {"PATH": str(tool.parent)}):
            self.assertEqual(real.find("llama-server"), str(tool))
        fallback = self.home / "Tailscale"
        fallback.write_text("")
        with patch.dict(os.environ, {"PATH": "/nonexistent"}):
            self.assertEqual(real.find("no-such-tool-here", [str(fallback)]), str(fallback))
            self.assertIsNone(real.find("no-such-tool-here"))
        self.assertEqual(self.m.llama(), "/opt/bin/llama-server")

    def test_hours_windows_validate_cross_midnight_and_name_the_next_boundary(self):
        m = self.m
        for bad in ("25:00", "9:7", "", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                m.parse_hm(bad)
        self.assertEqual(m.parse_hm("7:05"), (7, 5))
        h = {"start": "09:00", "end": "17:00", "timeZone": "America/New_York"}
        self.assertIsNotNone(m.zone(h))
        self.assertIsNone(m.zone({"timeZone": "Not/AZone"}))
        self.assertIsNone(m.zone({}))
        self.assertTrue(m.in_hours(None))
        day = datetime(2027, 1, 5, 12, 0)
        self.assertTrue(m.in_hours(h, day))
        self.assertFalse(m.in_hours(h, day.replace(hour=18)))
        boundary = datetime.fromtimestamp(m.next_boundary({"start": "09:00", "end": "17:00"}, day))
        self.assertEqual((boundary.hour, boundary.day), (17, 5))
        overnight = datetime.fromtimestamp(m.next_boundary({"start": "09:00", "end": "17:00"}, day.replace(hour=20)))
        self.assertEqual((overnight.hour, overnight.day), (9, 6))
        with patch.object(m, "ZoneInfo", None):
            self.assertIsNone(m.zone(h))


class JobTests(Base):
    def test_argv_covers_hosts_models_and_missing_prerequisites(self):
        m = self.m
        argv = m.argv_for(self.spec(host="tailscale"))
        self.assertEqual(argv[:5], ["/opt/bin/llama-server", "--host", "100.1.2.3", "--port", "8081"])
        self.assertEqual(argv[argv.index("-hf") + 1], "o/r:Q4")
        self.assertEqual(argv[-2:], ["--x", "1"])
        self.assertIn("--alias", argv)
        local = m.argv_for(self.spec(host="127.0.0.1", model={"path": "~/m.gguf"}, alias=None, extraArgs=None))
        self.assertEqual(local[local.index("-m") + 1], os.path.expanduser("~/m.gguf"))
        self.assertNotIn("--alias", local)
        with patch.object(m, "tailscale_ip", return_value=None):
            self.assertEqual(m.argv_for(self.spec())[2], "0.0.0.0")
        with self.assertRaisesRegex(SystemExit, "needs model"):
            m.argv_for(self.spec(model={}))
        with patch.object(m, "llama", return_value=None), self.assertRaisesRegex(SystemExit, "isn't installed"):
            m.argv_for(self.spec())

    def test_job_files_live_in_launch_agents_or_the_hours_folder_and_replace_the_other(self):
        import plistlib
        m = self.m
        plain = self.spec()
        timed = self.spec(hours={"start": "21:00", "end": "08:00"})
        first = m.write_job(plain)
        self.assertEqual(os.path.dirname(first), m.AGENTS)
        self.assertEqual(plistlib.loads(Path(first).read_bytes())["Label"], m.label("mini"))
        second = m.write_job(timed)
        self.assertEqual(os.path.dirname(second), m.JOBS)
        self.assertFalse(os.path.exists(first))

    def test_start_and_stop_drive_launchd_and_report_failures(self):
        m = self.m
        s = self.spec()
        m.write_job(s)
        m.start_job(s)
        self.assertEqual(m.loaded("mini"), (True, 4242))
        m.start_job(s)  # restart: stop then bootstrap again
        m.stop_job("mini")
        self.assertEqual(m.loaded("mini"), (False, None))
        self.fake.fail_bootstrap = "Bootstrap failed: nope"
        with self.assertRaisesRegex(SystemExit, "couldn't start mini: Bootstrap failed"):
            m.start_job(s)
        self.fake.fail_bootstrap = "Service already loaded"
        m.start_job(s)
        self.fake.stuck = True
        self.fake.jobs[m.label("mini")] = 1
        with patch.object(m.time, "time", side_effect=[0, 0, 100, 100, 100]), \
                self.assertRaisesRegex(SystemExit, "didn't stop within 15"):
            m.stop_job("mini")

    def test_reconcile_job_is_installed_only_while_servers_exist(self):
        m = self.m
        m.ensure_reconcile()
        self.assertFalse(os.path.exists(os.path.join(m.AGENTS, m.RECONCILE + ".plist")))
        self.save(self.spec())
        m.ensure_reconcile()
        plist = Path(m.AGENTS) / (m.RECONCILE + ".plist")
        self.assertTrue(plist.exists())
        self.assertIn(["launchctl", "bootstrap", m.DOM, str(plist)], self.fake.calls)
        self.save()
        m.ensure_reconcile()
        self.assertFalse(plist.exists())


class StatusTests(Base):
    def test_get_returns_status_body_and_swallows_connection_errors(self):
        m = self.m
        s = self.spec(host="127.0.0.1")
        m.ensure_key("mini")
        response = MagicMock(status=200)
        response.__enter__.return_value = response
        response.read.return_value = b"ok"
        with patch.object(m.urllib.request, "urlopen", return_value=response) as opened:
            self.assertEqual(m.get(s, "/health"), (200, "ok"))
            request = opened.call_args.args[0]
            self.assertEqual(request.full_url, "http://127.0.0.1:8081/health")
            self.assertTrue(request.get_header("Authorization").startswith("Bearer "))
        error = urllib.error.HTTPError("u", 503, "x", {}, io.BytesIO(b"loading"))
        with patch.object(m.urllib.request, "urlopen", side_effect=error):
            self.assertEqual(m.get(s, "/health"), (503, "loading"))
        with patch.object(m.urllib.request, "urlopen", side_effect=OSError("refused")):
            self.assertEqual(m.get(s, "/health"), (None, "refused"))
        self.assertEqual(m.metrics("llamacpp:a_b 1.5\nother 2\nllamacpp:c 3e2\n"), {"a_b": 1.5, "c": 300.0})

    def test_server_status_reads_health_slots_metrics_and_served_models(self):
        m = self.m
        s = self.spec(host="127.0.0.1")
        self.assertFalse(m.server_status(s)["loaded"])
        self.fake.jobs[m.label("mini")] = 7
        replies = {"/health": (200, ""), "/slots": (200, json.dumps([{"is_processing": True}, {}])),
                   "/metrics": (200, "llamacpp:prompt_tokens_total 10\nllamacpp:tokens_predicted_total 4\n"),
                   "/v1/models": (200, json.dumps({"data": [{"id": "q"}]}))}
        with patch.object(m, "get", side_effect=lambda s, path, timeout=3: replies[path]):
            st = m.server_status(s)
        self.assertEqual((st["health"], st["slots"], st["busy"], st["served"]), ("ok", 2, 1, ["q"]))
        self.assertEqual((st["speed"]["promptTokensTotal"], st["speed"]["tokensTotal"]), (10.0, 4.0))
        replies.update({"/slots": (200, "garbage"), "/v1/models": (200, "garbage")})
        with patch.object(m, "get", side_effect=lambda s, path, timeout=3: replies[path]):
            st = m.server_status(s)
        self.assertIsNone(st["slots"])
        self.assertNotIn("served", st)
        with patch.object(m, "get", return_value=(None, "refused  ")), patch.object(m, "download_progress", return_value=None):
            down = m.server_status(s)
        self.assertEqual((down["health"], down["error"]), ("down", "refused"))

    def test_partial_downloads_and_sizes_tolerate_missing_caches_and_bad_listings(self):
        m = self.m
        cache = self.home / "hub"
        blobs = cache / "models--o--r/blobs"
        blobs.mkdir(parents=True)
        (blobs / "abc.downloadInProgress").write_bytes(b"12345")
        (blobs / "done").write_bytes(b"x")
        with patch.dict(os.environ, {"HF_HUB_CACHE": str(cache)}):
            self.assertEqual(m.partial_downloads("o/r"), [("abc", 5)])
            self.assertEqual(m.partial_downloads("o/none"), [])
        with patch.dict(os.environ, {"HF_HOME": "/hf"}, clear=False):
            os.environ.pop("HF_HUB_CACHE", None)
            self.assertEqual(m.hf_cache_dirs("/h"), ["/hf/hub"])
        listing = MagicMock()
        listing.__enter__.return_value = listing
        listing.read.return_value = json.dumps([{"lfs": {"oid": "a", "size": 9}}, {"path": "x"}]).encode()
        with patch.object(m.urllib.request, "urlopen", return_value=listing):
            self.assertEqual(m.hf_file_sizes("o/r"), {"a": 9})
        with patch.object(m.urllib.request, "urlopen", side_effect=OSError):
            self.assertEqual(m.hf_file_sizes("o/r"), {})


class CommandTests(Base):
    def test_validate_refuses_bad_specs_and_port_clashes(self):
        m = self.m
        self.save(self.spec(id="other", port=9000))
        for spec, text in (("x", "needs an id"), ({"id": "Bad"}, "needs an id"), ({"id": "ok"}, "model.hf or model.path"),
                           (self.spec(port=80), "1024-65535"), (self.spec(port=9000), "already other's")):
            with self.subTest(text=text), self.assertRaisesRegex(SystemExit, text):
                m.validate(spec)
        with self.assertRaises(ValueError):
            m.validate(self.spec(hours={"start": "99:00", "end": "08:00"}))
        m.validate(self.spec(hours={"start": "21:00", "end": "08:00"}))

    def test_apply_writes_the_spec_job_and_status_and_remove_forgets_them(self):
        m = self.m
        code, out, _ = self.run_main("apply", json.dumps(self.spec(host="127.0.0.1")))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["id"], "mini")
        self.assertEqual([s["id"] for s in m.specs()], ["mini"])
        self.assertTrue(self.fake.jobs)
        self.assertTrue(os.path.exists(os.path.join(m.AGENTS, m.RECONCILE + ".plist")))
        code, out, _ = self.run_main("remove", "mini")
        self.assertEqual((code, json.loads(out)), (0, {"removed": "mini"}))
        self.assertEqual((m.specs(), self.fake.jobs), ([], {}))
        with self.assertRaisesRegex(SystemExit, "isn't JSON"):
            self.run_main("apply", "{")
        with patch.object(m, "llama", return_value=None):
            code, out, _ = self.run_main("apply", json.dumps(self.spec()))
        self.assertEqual((code, "isn't installed" in out), (3, True))

    def test_start_and_stop_overrides_last_until_the_next_hours_boundary(self):
        m = self.m
        timed = self.spec(hours={"start": "00:00", "end": "23:59"})
        self.save(timed)
        code, out, _ = self.run_main("start", "mini")
        self.assertEqual(code, 0)
        self.assertEqual(m.read_json(m.STATE, {})["mini"]["want"], True)
        self.assertTrue(self.fake.jobs)
        self.run_main("stop", "mini")
        self.assertFalse(self.fake.jobs)
        self.assertEqual(m.read_json(m.STATE, {})["mini"]["want"], False)
        self.save(self.spec(id="plain"))
        self.run_main("start", "plain")
        self.assertNotIn("plain", m.read_json(m.STATE, {}))

    def test_reconcile_one_starts_stops_and_spares_busy_servers_for_their_grace_period(self):
        m = self.m
        s = self.spec(hours={"start": "00:00", "end": "23:59"}, idleGraceMinutes=1)
        out_of_hours = dict(s, hours={"start": "00:00", "end": "00:00"})
        out_of_hours["hours"] = {"start": "03:00", "end": "03:01"}
        m.write_job(s)
        self.assertEqual(m.reconcile_one(s, {}), "running")
        self.assertTrue(self.fake.jobs)
        with patch.object(m, "in_hours", return_value=False):
            busy = {"busy": 1}
            with patch.object(m, "server_status", return_value=busy):
                state = {}
                self.assertEqual(m.reconcile_one(s, state), "kept (busy)")
                state["_busySince"]["mini"] = time.time() - 30
                self.assertEqual(m.reconcile_one(s, state), "kept (busy)")
                state["_busySince"]["mini"] = time.time() - 120
                self.assertEqual(m.reconcile_one(s, state), "stopped")
            self.assertEqual(m.reconcile_one(s, {}), "stopped")
        state = {"mini": {"want": True, "until": time.time() - 5}}
        with patch.object(m, "in_hours", return_value=False):
            self.assertEqual(m.reconcile_one(s, state), "stopped")
        self.assertNotIn("mini", state)

    def test_reconcile_command_records_errors_and_samples(self):
        m = self.m
        timed = self.spec(hours={"start": "00:00", "end": "23:59"})
        self.save(timed, self.spec(id="plain", port=8082))
        with patch.object(m, "reconcile_one", side_effect=SystemExit("busted")), \
                patch.object(m, "cmd_sample", side_effect=RuntimeError("no sample")):
            code, out, _ = self.run_main("reconcile")
        report = json.loads(out.split(" ", 1)[1])
        self.assertEqual((code, report["mini"], report["_sample"]), (0, "error: busted", "error: no sample"))
        self.assertNotIn("plain", report)

    def test_sample_counts_token_deltas_and_restarts_and_logs_them(self):
        m = self.m
        self.save(self.spec(tiers=["cloud"]), self.spec(id="down", port=8082))
        totals = iter([(100.0, 50.0), (10.0, 5.0)])

        def status(s):
            if s["id"] == "down":
                return {"health": "down"}
            p, o = next(totals)
            return {"health": "ok", "speed": {"promptTokensTotal": p, "tokensTotal": o}, "busy": 1}
        m.write_json(m.COUNTERS, {"mini": {"prompt": 40, "output": 20}, "down": {"prompt": 1, "output": 1}})
        with patch.object(m, "server_status", side_effect=status):
            code, out, _ = self.run_main("sample")
            self.assertEqual(json.loads(out)["sampled"], 2)
            self.run_main("sample")
        self.assertEqual(code, 0)
        counters = m.read_json(m.COUNTERS, {})
        self.assertEqual(counters["mini"]["prompt"], 10.0)
        self.assertNotIn("down", counters)
        files = list(Path(m.USAGE).glob("*.jsonl"))
        rows = [json.loads(l) for l in files[0].read_text().splitlines()]
        mini = [r for r in rows if r["server"] == "mini"]
        self.assertEqual([(r["promptTokens"], r["outputTokens"]) for r in mini], [(60, 30), (10, 5)])
        self.assertEqual((mini[0]["machine"], mini[0]["tiers"], mini[0]["busySamples"]), ("Studio", ["cloud"], 1))
        self.assertEqual([r["up"] for r in rows if r["server"] == "down"], [False, False])

    def test_machine_name_falls_back_to_the_hostname(self):
        m = self.m
        self.assertEqual(m.machine_name(), "Studio")
        with patch.object(m, "sh", return_value=(1, "", "")), patch("socket.gethostname", return_value="box.local"):
            self.assertEqual(m.machine_name(), "box")

    def test_doctor_reports_versions_and_memory_with_or_without_llama_server(self):
        m = self.m
        self.save(self.spec())
        code, out, _ = self.run_main("doctor")
        info = json.loads(out)
        self.assertEqual((code, info["version"], info["gpuWiredLimitMb"], info["memoryBytes"], info["servers"]),
                         (0, "version: 123 (abc)", 12000, 34359738368, ["mini"]))
        with patch.object(m, "llama", return_value=None), patch.object(m, "sh", return_value=(1, "", "")):
            info = json.loads(self.run_main("doctor")[1])
        self.assertEqual((info["llamaServer"], info["gpuWiredLimitMb"]), (None, None))

    def test_main_prints_usage_and_dispatches_key_status_and_bad_arguments(self):
        m = self.m
        self.assertEqual(self.run_main()[0], 1)
        code, out, _ = self.run_main("--help")
        self.assertEqual((code, out.startswith("inference-server:")), (0, True))
        for argv in (["bogus"], ["apply"], ["status", "x"]):
            with self.subTest(argv=argv):
                self.assertEqual(self.run_main(*argv)[0], 1)
        self.save(self.spec(host="127.0.0.1"))
        with self.assertRaisesRegex(SystemExit, "no key yet"):
            self.run_main("key", "mini")
        m.ensure_key("mini")
        self.assertEqual(self.run_main("key", "mini")[1].strip(), m.read_key("mini"))
        code, out, _ = self.run_main("status")
        self.assertEqual(json.loads(out)["servers"][0]["id"], "mini")

    def test_job_commands_refuse_without_launchd_while_read_only_commands_still_work(self):
        m = self.m
        self.save(self.spec(host="127.0.0.1"))
        with patch.object(m, "launchd_available", lambda: False), patch.object(m.sys, "platform", "linux"):
            before = len(self.fake.calls)
            for argv in (["apply", "{}"], ["remove", "mini"], ["start", "mini"], ["stop", "mini"], ["reconcile"]):
                with self.subTest(argv=argv):
                    code, _, err = self.run_main(*argv)
                    self.assertEqual(code, 2)
                    self.assertIn("needs macOS", err)
            self.assertEqual(len(self.fake.calls), before)
            self.assertEqual(self.run_main("doctor")[0], 0)


if __name__ == "__main__":
    unittest.main()
