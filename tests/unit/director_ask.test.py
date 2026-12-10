# Tests for director/bin/director-ask: a question for the person in Herdr's Alerts view, answered by a digit or text.
# Run: python3 -I tests/unit/director_ask.test.py
import os, pty, select, subprocess, sys, tempfile, time, unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
ASK = os.path.join(HERE, "..", "..", "director", "bin", "director-ask")
OPTS = ["Apply the ruling", "Amend the criterion"]


def ask(typed, env_id="t1", extra=(), args=("q1", "Title", "The question", *OPTS)):
    """Runs director-ask on a pty, types `typed`, and returns (exit code, everything it printed)."""
    master, slave = pty.openpty()
    env = {k: v for k, v in os.environ.items() if k != "HC_TERMINAL_ID"}
    if env_id:
        env["HC_TERMINAL_ID"] = env_id
    p = subprocess.Popen([sys.executable, "-I", ASK, *extra, *args], stdin=slave, stdout=slave, stderr=slave,
                         env=env, start_new_session=True)
    os.close(slave)
    out = b""
    typed_at = None
    end = time.time() + 8
    while time.time() < end:
        r, _, _ = select.select([master], [], [], 0.1)
        if r:
            try:
                chunk = os.read(master, 4096)
            except OSError:
                break
            if not chunk:
                break
            out += chunk
        elif p.poll() is not None:
            break
        # Type only once the prompt is up and the script has had a moment to start reading single keys.
        if typed is not None and typed_at is None and b"press Enter." in out:
            time.sleep(0.5)
            os.write(master, typed.encode())
            typed_at = time.time()
    if p.poll() is None:
        p.kill()
    p.wait(timeout=5)
    os.close(master)
    return p.returncode, out.decode(errors="replace")


class Ask(unittest.TestCase):
    def test_relocated_project_ruling_takes_precedence_in_the_registered_tree(self):
        import json
        code = "import runpy,sys; print(runpy.run_path(sys.argv[1])['check_disposition'](['#42']))"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            git = ["git", "-C", folder, "-c", "user.name=Fixture", "-c", "user.email=fixture@localhost",
                   "-c", "core.hooksPath=/dev/null"]
            subprocess.run([*git, "init", "-q"], check=True)
            legacy = root / ".process/project/review-dispositions.json"
            legacy.parent.mkdir(parents=True)
            (root / ".process/project.json").write_text(json.dumps({"repository": {"defaultBranch": "trunk"}}))
            legacy.write_text('{"42":1}')
            moved = root / "tools/review-dispositions.json"
            moved.parent.mkdir()
            for update, expected in ((False, "42"), (True, "None")):
                if update:
                    moved.write_text('{"43":2}')
                subprocess.run([*git, "add", "."], check=True)
                subprocess.run([*git, "commit", "-qm", "Ruling"], check=True)
                subprocess.run([*git, "update-ref", "refs/remotes/origin/trunk", "HEAD"], check=True)
                result = subprocess.check_output([sys.executable, "-IB", "-c", code, ASK], cwd=root, text=True)
                self.assertEqual(result.strip(), expected)

    def test_refuses_outside_herdr(self):
        code, out = ask(None, env_id=None)
        self.assertEqual(code, 2)
        self.assertIn("director-ask", out)

    def test_refuses_without_a_question(self):
        code, _ = ask(None, args=("q1", "Title"))
        self.assertEqual(code, 2)

    def test_shows_the_question_and_numbered_options(self):
        _, out = ask("1")
        self.assertIn("The question", out)
        self.assertIn("1. Apply the ruling", out)
        self.assertIn("2. Amend the criterion", out)
        self.assertIn("Type a number or your own answer, then press Enter.", out)

    def test_one_digit_answers_with_that_option(self):
        code, out = ask("2")
        self.assertEqual(code, 0)
        self.assertRegex(out, r"ANSWER q1: Amend the criterion \(received by \d\d:\d\d:\d\d\)")

    def test_click_when_alert_becomes_visible_is_received(self):
        # Deliver the option key synchronously at publication on a real terminal.
        code = """import os, runpy, sys
main = runpy.run_path(sys.argv[1])['main']
def publish(state, extra=''):
    if state == 'blocked':
        os.write(int(sys.argv[2]), b'2')
main.__globals__['report'] = publish
sys.exit(main(['q1', 'Title', 'The question', *sys.argv[3:]]))
"""
        master, slave = pty.openpty()
        try:
            with tempfile.TemporaryDirectory() as folder:
                done = subprocess.run([sys.executable, "-I", "-c", code, ASK, str(master), *OPTS],
                                      stdin=slave, capture_output=True, pass_fds=(master,), cwd=folder,
                                      env=dict(os.environ, HC_TERMINAL_ID="fixture"), text=True, timeout=5)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("ANSWER q1: Amend the criterion", done.stdout)
        finally:
            os.close(slave)
            os.close(master)

    def test_digit_then_enter_answers_the_same(self):
        _, out = ask("1\n")
        self.assertIn("ANSWER q1: Apply the ruling", out)

    def test_typed_text_answers_when_enter_is_pressed(self):
        code, out = ask("Évaluer le plan v5\n")
        self.assertEqual(code, 0, out)
        self.assertIn("ANSWER q1: Évaluer le plan v5", out)

    def test_a_number_beyond_the_options_is_a_typed_answer(self):
        _, out = ask("7\n")
        self.assertIn("ANSWER q1: 7", out)

    def test_text_an_agent_sent_with_hc_send_is_unwrapped(self):
        _, out = ask("<hc from=t9>go ahead</hc>\n")
        self.assertIn("ANSWER q1: go ahead", out)

    def test_log_gets_the_answer(self):
        with tempfile.TemporaryDirectory() as d:
            log = os.path.join(d, "events.log")
            ask("1", extra=("--log", log))
            with open(log) as f:
                line = f.read().strip()
        self.assertRegex(line, r"^\d\d:\d\d:\d\d EVENT ANSWER q1: Apply the ruling$")


if __name__ == "__main__":
    unittest.main()
