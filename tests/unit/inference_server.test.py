# Tests for director/bin/inference-server's model-download progress. Run: python3 -I tests/unit/inference_server.test.py
import importlib.machinery, importlib.util, os, tempfile, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, "..", "..", "director", "bin", "inference-server")
spec = importlib.util.spec_from_loader("inference_server", importlib.machinery.SourceFileLoader("inference_server", PATH))
M = importlib.util.module_from_spec(spec)
spec.loader.exec_module(M)

OID = "3605803b982cb64aead44f6c1b2ae36e3acdb41d8e46c8a94c6533bc4c67e597"
SPEC = {"id": "mini-fast", "model": {"hf": "unsloth/Qwen3-4B-Instruct-2507-GGUF:Q4_K_M"}}


class OperatingHours(unittest.TestCase):
    def test_an_expired_override_returns_control_to_the_schedule(self):
        server = {"id": "local", "hours": {"start": "09:00", "end": "17:00"}}
        state = {"local": {"want": False, "until": 100}}
        with patch.object(M.time, "time", return_value=100), patch.object(M, "in_hours", return_value=True), \
                patch.object(M, "loaded", return_value=(False, None)), patch.object(M, "start_job") as start:
            self.assertEqual(M.reconcile_one(server, state), "running")
        start.assert_called_once_with(server)
        self.assertNotIn("local", state)

    def test_busy_server_stops_at_the_end_of_its_configured_grace_period(self):
        server = {"id": "local", "idleGraceMinutes": 5}
        state = {}
        with patch.object(M, "in_hours", return_value=False), patch.object(M, "loaded", return_value=(True, None)), \
                patch.object(M, "server_status", return_value={"busy": True}), patch.object(M, "stop_job") as stop:
            with patch.object(M.time, "time", return_value=100):
                self.assertEqual(M.reconcile_one(server, state), "kept (busy)")
                stop.assert_not_called()
            with patch.object(M.time, "time", return_value=400):
                self.assertEqual(M.reconcile_one(server, state), "stopped")
            stop.assert_called_once_with("local")

    def test_overnight_service_opens_at_start_and_closes_at_end(self):
        hours = {"start": "22:00", "end": "06:00", "timeZone": "UTC"}
        for hour, minute, expected in ((21, 59, False), (22, 0, True), (5, 59, True), (6, 0, False)):
            with self.subTest(hour=hour, minute=minute):
                instant = M.datetime(2026, 12, 9, hour, minute, tzinfo=M.zone(hours))
                self.assertEqual(M.in_hours(hours, instant), expected)

    def test_next_change_after_overnight_start_is_tomorrows_close(self):
        hours = {"start": "22:00", "end": "06:00", "timeZone": "UTC"}
        instant = M.datetime(2026, 12, 9, 22, tzinfo=M.zone(hours))
        close = M.datetime(2026, 12, 10, 6, tzinfo=M.zone(hours))
        self.assertEqual(M.next_boundary(hours, instant), close.timestamp())


class Download(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        os.environ.pop("HF_HUB_CACHE", None); os.environ.pop("HF_HOME", None)
        self.blobs = os.path.join(self.home, ".cache", "huggingface", "hub", "models--unsloth--Qwen3-4B-Instruct-2507-GGUF", "blobs")
        os.makedirs(self.blobs)
        self.book = os.path.join(self.home, "downloads.json")
        self.sizes_calls = 0

    def partial(self, n):
        with open(os.path.join(self.blobs, OID + ".downloadInProgress"), "wb") as f:
            f.truncate(n)

    def sizes(self, repo):
        self.sizes_calls += 1
        return {OID: 2_497_281_120}

    def progress(self, now, sizes=None):
        return M.download_progress(SPEC, now=now, home=self.home, sizes=sizes or self.sizes, path=self.book)

    def test_none_when_nothing_is_downloading(self):
        self.assertIsNone(self.progress(0))

    def test_none_for_a_local_file_model(self):
        self.partial(1000)
        self.assertIsNone(M.download_progress({"id": "x", "model": {"path": "/m.gguf"}}, now=0, home=self.home, sizes=self.sizes, path=self.book))

    def test_bytes_and_total_from_the_tree_listing(self):
        self.partial(289 * 1024 * 1024)
        d = self.progress(100)
        self.assertEqual(d["bytes"], 289 * 1024 * 1024)
        self.assertEqual(d["total"], 2_497_281_120)
        self.assertIsNone(d["bytesPerSecond"], "no speed from a single sample")

    def test_speed_and_time_left_from_two_samples_and_the_total_is_fetched_once(self):
        self.partial(100 * 1024 * 1024); self.progress(100)
        self.partial(130 * 1024 * 1024)
        d = self.progress(110)
        self.assertAlmostEqual(d["bytesPerSecond"], 3 * 1024 * 1024)
        self.assertAlmostEqual(d["secondsLeft"], (2_497_281_120 - 130 * 1024 * 1024) / (3 * 1024 * 1024))
        self.assertEqual(self.sizes_calls, 1)

    def test_samples_closer_than_5_seconds_keep_the_last_speed(self):
        self.partial(100 * 1024 * 1024); self.progress(100)
        self.partial(130 * 1024 * 1024); self.progress(110)
        self.partial(131 * 1024 * 1024)
        d = self.progress(112)
        self.assertAlmostEqual(d["bytesPerSecond"], 3 * 1024 * 1024)

    def test_total_unknown_when_huggingface_cant_be_reached(self):
        self.partial(5000)
        d = self.progress(0, sizes=lambda repo: {})
        self.assertEqual(d["bytes"], 5000)
        self.assertIsNone(d["total"]); self.assertIsNone(d["secondsLeft"])

    def test_status_of_a_server_that_is_still_downloading_carries_it(self):
        self.partial(5000)
        s = dict(SPEC, port=8080, host="127.0.0.1")
        M.loaded = lambda _id: (True, 123)
        M.get = lambda spec, path, timeout=3: (None, "<urlopen error [Errno 61] Connection refused>")
        M.download_progress.__defaults__ = (None, self.home, self.sizes, self.book)
        st = M.server_status(s)
        self.assertEqual(st["health"], "down")
        self.assertEqual(st["download"]["bytes"], 5000)


class Address(unittest.TestCase):
    def setUp(self):
        M._TS_IP.clear()
        self.saved = M.tailscale_ip

    def tearDown(self):
        M.tailscale_ip = self.saved
        M._TS_IP.clear()

    def test_a_tailscale_server_is_asked_at_the_tailscale_address_not_loopback(self):
        # llama-server --host <tailscale ip> doesn't listen on 127.0.0.1: asking there is always refused.
        M.tailscale_ip = lambda: "100.67.241.0"
        self.assertEqual(M.url_of({"host": "tailscale", "port": 8080}), "http://100.67.241.0:8080")
        self.assertEqual(M.url_of({"port": 8081}), "http://100.67.241.0:8081", "the default host is tailscale")

    def test_without_tailscale_it_falls_back_to_loopback(self):
        M.tailscale_ip = lambda: None
        self.assertEqual(M.url_of({"host": "tailscale", "port": 8080}), "http://127.0.0.1:8080")

    def test_0000_and_explicit_hosts(self):
        M.tailscale_ip = lambda: "100.67.241.0"
        self.assertEqual(M.url_of({"host": "0.0.0.0", "port": 8080}), "http://127.0.0.1:8080")
        self.assertEqual(M.url_of({"host": "127.0.0.1", "port": 9}), "http://127.0.0.1:9")
        self.assertEqual(M.url_of({"host": "192.168.1.5", "port": 9}), "http://192.168.1.5:9")

    def test_the_address_is_looked_up_once_per_run(self):
        n = []
        M.tailscale_ip = lambda: n.append(1) or "100.67.241.0"
        for _ in range(5):
            M.url_of({"host": "tailscale"})
        self.assertEqual(len(n), 1)


if __name__ == "__main__":
    unittest.main(verbosity=1)
