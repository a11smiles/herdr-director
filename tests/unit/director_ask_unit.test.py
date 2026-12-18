"""director-ask in process: project ruling lookup, argument handling, answer parsing and log output."""
import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ASK = Path(__file__).resolve().parents[2] / "director/bin/director-ask"


def git(folder, *args):
    subprocess.run(["git", "-C", str(folder), "-c", "user.name=T", "-c", "user.email=t@e", "-c", "core.hooksPath=/dev/null", *args],
                   check=True, capture_output=True)


class RulingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "7-work"
        self.root.mkdir()
        self.home = Path(temp.name).resolve() / "home"
        self.home.mkdir()
        self.check = runpy.run_path(str(ASK))["check_disposition"]

    def call(self, argv=(), cwd=None):
        with patch.object(Path, "home", return_value=self.home), contextlib.chdir(cwd or self.root):
            return self.check(list(argv))

    def commit_ruling(self, rulings, branch="main", where="tools/review-dispositions.json", project=None):
        git(self.root, "init", "-q")
        (self.root / ".process").mkdir(exist_ok=True)
        (self.root / ".process/project.json").write_text(json.dumps(project or {"repository": {"defaultBranch": branch}}))
        target = self.root / where
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rulings)
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "r")
        git(self.root, "update-ref", f"refs/remotes/origin/{branch}", "HEAD")

    def test_no_repository_no_project_or_no_ruling_file_means_no_ruling(self):
        self.assertIsNone(self.call(["#1"], cwd=self.home))
        git(self.root, "init", "-q")
        self.assertIsNone(self.call(["#1"]))
        self.commit_ruling('{"1":1}', where="other.json")
        self.assertIsNone(self.call(["#1"]))

    def test_a_ruling_matches_by_argument_folder_name_or_working_directory(self):
        self.commit_ruling('{"42":1,"7":2}', where=".process/project/review-dispositions.json")
        self.assertEqual(self.call(["see #42 now"]), "42")
        self.assertEqual(self.call(["no number"]), "7")  # the checkout folder is named 7-work
        other = self.root.parent / "9-other"
        other.mkdir()
        self.assertEqual(self.call(["x"], cwd=self.root / ".process"), "7")
        self.assertIsNone(self.run_elsewhere(["unrelated 420"], other))

    def run_elsewhere(self, argv, folder):
        # a checkout whose own name carries no ruled number, asked about a number that merely contains one
        clone = folder / "clone"
        subprocess.run(["git", "clone", "-q", str(self.root), str(clone)], check=True, capture_output=True)
        git(clone, "update-ref", "refs/remotes/origin/main", "HEAD")
        return self.call(argv, cwd=clone)

    def test_executable_ruling_files_are_refused(self):
        self.commit_ruling('{"5":1}')
        git(self.root, "update-index", "--chmod=+x", "tools/review-dispositions.json")
        git(self.root, "commit", "-qm", "x")
        git(self.root, "update-ref", "refs/remotes/origin/main", "HEAD")
        with self.assertRaisesRegex(ValueError, "invalid project review dispositions"):
            self.call(["#5"])

    def test_machine_default_branch_and_malformed_rulings_are_honoured(self):
        self.commit_ruling('{"5":1}', branch="trunk", project={"repository": {}})
        (self.home / ".process").mkdir()
        (self.home / ".process/config.json").write_text(json.dumps({"repository": {"defaultBranch": "trunk"}}))
        self.assertEqual(self.call(["#5"]), "5")
        for text in ('[1]', '{"x":1}', '{"5":0}', '{"5":true}'):
            with self.subTest(text=text):
                (self.root / "tools/review-dispositions.json").write_text(text)
                git(self.root, "add", "-A")
                git(self.root, "commit", "-qm", "bad")
                git(self.root, "update-ref", "refs/remotes/origin/trunk", "HEAD")
                with self.assertRaisesRegex(ValueError, "invalid project review dispositions"):
                    self.call(["#5"])
        (self.home / ".process/config.json").unlink()
        git(self.root, "update-ref", "-d", "refs/remotes/origin/trunk")
        with self.assertRaisesRegex(ValueError, "cannot verify the registered default branch"):
            self.call(["#5"])


class MainTests(unittest.TestCase):
    def setUp(self):
        self.ns = runpy.run_path(str(ASK))

    def main(self, argv, answer=None, ruled=None, env=None):
        out, err = io.StringIO(), io.StringIO()
        ns = self.ns
        patches = [patch.dict(os.environ, env if env is not None else {"HC_TERMINAL_ID": "t1"}, clear=True),
                   patch.dict(ns["main"].__globals__, check_disposition=Mock(side_effect=ruled) if isinstance(ruled, Exception)
                              else Mock(return_value=ruled),
                              read_answer=lambda n, show: (show(), answer)[1], report=Mock()),
                   contextlib.redirect_stdout(out), contextlib.redirect_stderr(err)]
        with contextlib.ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            return ns["main"](argv), out.getvalue(), err.getvalue()

    def test_answers_map_numbers_to_options_unwrap_agent_text_and_append_to_the_log(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "events.log"
            code, out, _ = self.main(["--log", str(log), "q9", "T", "M", "Yes", "No"], answer="2")
            self.assertEqual(code, 0)
            self.assertIn("ANSWER q9: No (received by ", out)
            self.assertRegex(log.read_text(), r"^\d\d:\d\d:\d\d EVENT ANSWER q9: No\n$")
            cases = [("<hc from=a>  two   words </hc>", "two words"), ("7", "7"), ("free  text", "free text")]
            for typed, expected in cases:
                with self.subTest(typed=typed):
                    self.assertIn(f"ANSWER q9: {expected} (received", self.main(["q9", "T", "M", "Yes", "No"], answer=typed)[1])
            self.assertEqual(self.ns["b64"]("hi"), "aGk=")
            self.assertEqual(self.ns["one_line"]("Stopped.\n\nEvidence\n  two  lines"), "Stopped. Evidence two lines")

    def test_refusals_cover_missing_terminal_arguments_rulings_and_check_only_mode(self):
        code, _, err = self.main(["q", "T"], env={})
        self.assertEqual((code, "director-ask:" in err), (2, True))
        self.assertEqual(self.main(["q", "T", "M"], env={})[0], 2)
        code, _, err = self.main(["q", "T", "M"], ruled="12")
        self.assertEqual((code, "#12 has a recorded disposition" in err), (2, True))
        code, _, err = self.main(["--check-disposition", "q", "T", "M"], ruled="12", env={})
        self.assertEqual(code, 5)
        self.assertEqual(self.main(["--check-disposition", "q", "T", "M"], env={})[0], 0)
        for error in (ValueError("bad rulings"), OSError("io"), KeyError("k")):
            code, _, err = self.main(["q", "T", "M"], ruled=error)
            self.assertEqual((code, "director-ask:" in err), (2, True))

    def test_the_reader_takes_one_digit_at_once_or_a_typed_line_and_the_prompt_is_reported_blocked(self):
        read = self.ns["read_answer"]
        shown = []
        stdin = Mock(fileno=lambda: 0)
        for chars, line, expected in (("2", "", "2"), ("9", "", "9x"), ("x", "yz\n", "xyz")):
            with self.subTest(chars=chars):
                stdin.read = Mock(return_value=chars)
                stdin.readline = Mock(return_value=line if chars != "9" else "x\n")
                with patch("termios.tcgetattr", return_value=[]), patch("termios.tcsetattr"), patch("tty.setcbreak"), \
                        patch.object(sys, "stdin", stdin), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(read(2, lambda: shown.append(1)), expected)
        import termios
        stdin.readline = Mock(return_value=" typed \n")
        with patch("termios.tcgetattr", side_effect=termios.error), patch.object(sys, "stdin", stdin):
            self.assertEqual(read(2, lambda: shown.append(2)), "typed")
        self.assertEqual(shown, [1, 1, 1, 2])
        tty = unittest.mock.mock_open()
        with patch("builtins.open", tty):
            self.ns["report"]("blocked", ":kind=question")
        self.assertIn("state=blocked:app=director-ask:kind=question", tty.return_value.write.call_args.args[0])
        with patch("builtins.open", side_effect=OSError):
            self.ns["report"]("idle")


if __name__ == "__main__":
    unittest.main()
