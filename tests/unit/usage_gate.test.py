# Tests for director/bin/usage-gate: may new work start under the 5-hour usage window?
# Run: python3 -I tests/unit/usage_gate.test.py
import importlib.machinery, importlib.util, json, os, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, "..", "..", "director", "bin", "usage-gate")
spec = importlib.util.spec_from_loader("usage_gate", importlib.machinery.SourceFileLoader("usage_gate", PATH))
G = importlib.util.module_from_spec(spec)
spec.loader.exec_module(G)

NOW = 1_795_243_000.0
H = 3600


def wins(five=None, seven=None, five_reset=NOW + 2 * H, seven_reset=NOW + 3 * 86400):
    w = {}
    if five is not None:
        w["5h"] = {"pct": five, "resetsAt": five_reset}
    if seven is not None:
        w["7d"] = {"pct": seven, "resetsAt": seven_reset}
    return w


def decide(w, age=5.0, **kw):
    return G.decide(w, NOW - age, NOW, **kw)


class Thresholds(unittest.TestCase):
    def test_ok_under_85(self):
        r = decide(wins(11, 4))
        self.assertEqual(r["status"], "ok")

    def test_boundaries_are_inclusive(self):
        self.assertEqual(decide(wins(84.9))["status"], "ok")
        self.assertEqual(decide(wins(85))["status"], "hold")
        self.assertEqual(decide(wins(94.9))["status"], "hold")
        self.assertEqual(decide(wins(95))["status"], "wrapup")
        self.assertEqual(decide(wins(100))["status"], "wrapup")

    def test_hold_says_when_to_resume_with_the_margin(self):
        r = decide(wins(90, five_reset=NOW + 3000), margin=60)
        self.assertEqual(r["status"], "hold")
        self.assertEqual(r["waitUntil"], int(NOW + 3000 + 60))

    def test_custom_thresholds(self):
        self.assertEqual(decide(wins(70), hold=70)["status"], "hold")
        self.assertEqual(decide(wins(70), hold=70, wrapup=70)["status"], "wrapup")


class Freshness(unittest.TestCase):
    def test_a_stale_sample_that_says_ok_is_unknown(self):
        self.assertEqual(decide(wins(30), age=601)["status"], "unknown")
        self.assertEqual(decide(wins(30), age=600)["status"], "ok")

    def test_a_stale_sample_that_already_says_hold_stays_hold(self):
        self.assertEqual(decide(wins(90), age=5000)["status"], "hold")
        self.assertEqual(decide(wins(96), age=5000)["status"], "wrapup")

    def test_no_sample_time_is_unknown(self):
        self.assertEqual(G.decide(wins(30), None, NOW)["status"], "unknown")

    def test_a_window_that_has_reset_is_unknown_never_zero(self):
        r = decide(wins(90, five_reset=NOW - 1))
        self.assertEqual(r["status"], "unknown")
        self.assertTrue(r["fiveHour"]["reset"])
        self.assertEqual(decide(wins(10, five_reset=NOW))["status"], "unknown", "resets_at equal to now has reset")

    def test_no_five_hour_window_is_unknown(self):
        r = decide(wins(None, 50))
        self.assertEqual(r["status"], "unknown")
        self.assertIn("5-hour", r["reason"])


class Weekly(unittest.TestCase):
    def test_weekly_at_90_holds_until_it_resets(self):
        r = decide(wins(10, 90, seven_reset=NOW + 86400))
        self.assertEqual(r["status"], "hold")
        self.assertEqual(r["waitUntil"], int(NOW + 86400 + 60))
        self.assertIn("7-day", r["reason"])

    def test_weekly_under_90_is_ok_and_a_missing_or_reset_weekly_window_is_ignored(self):
        self.assertEqual(decide(wins(10, 89.9))["status"], "ok")
        self.assertEqual(decide(wins(10, None))["status"], "ok")
        self.assertEqual(decide(wins(10, 99, seven_reset=NOW - 5))["status"], "ok")

    def test_five_hour_hold_wins_over_weekly(self):
        r = decide(wins(86, 95))
        self.assertEqual(r["status"], "hold")
        self.assertIn("5-hour", r["reason"])


class Files(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def write(self, name, doc):
        p = os.path.join(self.dir, name)
        with open(p, "w") as f:
            f.write(doc if isinstance(doc, str) else json.dumps(doc))
        return p

    def run_gate(self, *args):
        p = subprocess.run([sys.executable, "-I", PATH, *args], capture_output=True, text=True)
        return p.returncode, json.loads(p.stdout)

    def doc(self, five, resets=NOW + 7200, at=NOW - 3, seven=4):
        return {"windows": [{"name": "5h", "used_pct": five, "resets_at": resets}, {"name": "7d", "used_pct": seven, "resets_at": NOW + 400000}], "at": at * 1000}

    def test_exit_codes_and_json(self):
        for pct, code, status in [(11, 0, "ok"), (88, 10, "hold"), (97, 12, "wrapup")]:
            rc, out = self.run_gate("--file", self.write("u.json", self.doc(pct)), "--now", str(NOW))
            self.assertEqual((rc, out["status"]), (code, status), pct)
        self.assertEqual(out["fiveHour"]["pct"], 97)

    def test_missing_unreadable_and_empty_files_fail_closed(self):
        rc, out = self.run_gate("--file", os.path.join(self.dir, "none.json"), "--now", str(NOW))
        self.assertEqual((rc, out["status"]), (11, "unknown"))
        self.assertIn("no usage file", out["reason"])
        for text in ["not json", "{}", '{"windows": []}', '{"windows": [{"name": "5h"}], "at": 1}']:
            rc, out = self.run_gate("--file", self.write("bad.json", text), "--now", str(NOW))
            self.assertEqual((rc, out["status"]), (11, "unknown"), text)

    def test_identity_picks_the_file(self):
        home = os.path.join(self.dir, "home")
        os.makedirs(os.path.join(home, "director", "usage"))
        for name, pct in [("claude-missional.json", 12), ("claude.json", 97)]:
            with open(os.path.join(home, "director", "usage", name), "w") as f:
                json.dump(self.doc(pct), f)
        env = {**os.environ, "HERDR_APP_HOME": home}
        for ident, want in [("missional", "ok"), ("default", "wrapup")]:
            p = subprocess.run([sys.executable, "-I", PATH, "--identity", ident, "--now", str(NOW)], capture_output=True, text=True, env=env)
            self.assertEqual(json.loads(p.stdout)["status"], want, ident)

    def test_log_appends_one_line_per_call(self):
        log = os.path.join(self.dir, "sub", "samples.jsonl")
        f = self.write("u.json", self.doc(40))
        self.run_gate("--file", f, "--now", str(NOW), "--log", log)
        self.run_gate("--file", f, "--now", str(NOW + 1), "--log", log)
        lines = [json.loads(l) for l in open(log)]
        self.assertEqual([l["at"] for l in lines], [int(NOW), int(NOW) + 1])
        self.assertEqual(lines[0]["status"], "ok")

    def test_usage_path(self):
        self.assertTrue(G.usage_path("missional", "/h").endswith("/h/director/usage/claude-missional.json"))
        self.assertTrue(G.usage_path("default", "/h").endswith("/h/director/usage/claude.json"))
        self.assertTrue(G.usage_path(None, "/h").endswith("/h/director/usage/claude.json"))


if __name__ == "__main__":
    unittest.main(verbosity=1)
