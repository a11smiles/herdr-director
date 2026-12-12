from pathlib import Path
import os
import runpy
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
JUNK = runpy.run_path(str(SCRIPTS / "check-tracked-junk.py"))
PROCESS = runpy.run_path(str(SCRIPTS / "check-process-tracked.py"))
HOME_GUARD = SCRIPTS / "run-with-clean-home.py"
TEST_RULE = runpy.run_path(str(SCRIPTS / "check-test-rule.py"))


class TrackedJunkTests(unittest.TestCase):
    def test_bytecode_caches_and_finder_files_are_flagged_and_source_is_not(self):
        paths = ["a/__pycache__/x.cpython-314.pyc", "b/mod.pyc", "c/.DS_Store", "d/real.py", "e/pycache_notes.md"]
        self.assertEqual(JUNK["junk"](paths), paths[:3])


class ProcessTrackedTests(unittest.TestCase):
    def test_extra_and_missing_files_are_reported_and_the_manifest_itself_is_ignored(self):
        extra, missing = PROCESS["compare"](["a", "b", "release-manifest.json"], ["a", "c"])
        self.assertEqual((extra, missing), (["b"], ["c"]))


class CleanHomeTests(unittest.TestCase):
    def run_guard(self, real, code, *flags):
        with tempfile.TemporaryDirectory() as folder:
            env = dict(os.environ, REAL=str(real))
            return subprocess.run([sys.executable, "-B", str(HOME_GUARD), "--real-home", str(real), *flags,
                                   "--", sys.executable, "-B", "-c", code], env=env, capture_output=True, text=True)

    def test_clean_command_sees_a_throwaway_home_and_passes(self):
        with tempfile.TemporaryDirectory() as real:
            code = "import os,sys; sys.exit(0 if os.environ['HOME'] != os.environ['REAL'] and os.environ['XDG_CONFIG_HOME'].startswith(os.environ['HOME']) else 3)"
            self.assertEqual(self.run_guard(real, code).returncode, 0)

    def test_writing_into_the_real_home_fails(self):
        with tempfile.TemporaryDirectory() as real:
            code = "import os; os.makedirs(os.environ['REAL']+'/.process/state', exist_ok=True); open(os.environ['REAL']+'/.process/state/x.lock','w').close()"
            result = self.run_guard(real, code)
            self.assertEqual(result.returncode, 1)
            self.assertIn("real home", result.stderr)

    def test_leaving_files_in_the_throwaway_home_fails(self):
        with tempfile.TemporaryDirectory() as real:
            result = self.run_guard(real, "import os; open(os.environ['HOME']+'/stray.log','w').close()")
            self.assertEqual(result.returncode, 1)
            self.assertIn("throwaway home", result.stderr)

    def test_start_and_finish_report_a_stray_file_and_remove_the_throwaway_home(self):
        guard = runpy.run_path(str(HOME_GUARD))
        with tempfile.TemporaryDirectory() as real:
            state = guard["start"]([real])
            self.assertTrue(state["env"]["HOME"].startswith(state["throwaway"]))
            Path(state["env"]["XDG_STATE_HOME"], "stray").write_text("x")
            self.assertEqual(len(guard["finish"](state)), 1)
            self.assertFalse(os.path.exists(state["throwaway"]))


class TestRuleTests(unittest.TestCase):
    """The checker run against a synthetic repository (no project, no shipped runtime)."""

    def repository(self, tests, allowlist=None, extra_definitions=""):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, root, True)
        (root / ".process").mkdir()
        (root / ".process" / "m.py").write_text("def alpha(x):\n    return x\n\ndef beta(x):\n    return x\n\n"
                                                "def dup(x):\n    return x\n" + extra_definitions)
        (root / ".process" / "n.py").write_text("def dup(x):\n    return x\n")
        folder = root / "process-development" / "tests" / "unit"
        folder.mkdir(parents=True)
        (folder / "test_m.py").write_text("import unittest\n\nclass T(unittest.TestCase):\n" + tests)
        if allowlist is not None:
            (root / "scripts").mkdir()
            (root / "scripts" / "test-rule-allowlist.txt").write_text(allowlist)
        return str(root)

    @staticmethod
    def case(name, body):
        return "    def test_%s(self):\n        %s\n" % (name, body)

    def test_a_fourth_direct_test_of_a_unique_function_is_flagged_but_setup_collisions_and_stdlib_names_are_not(self):
        tests = "".join(self.case("a%d" % i, "self.assertEqual(alpha(%d), %d)" % (i, i)) for i in range(4))
        tests += "".join(self.case("s%d" % i, "state = beta(%d)\n        self.assertTrue(True)" % i) for i in range(5))
        tests += "".join(self.case("d%d" % i, "self.assertEqual(dup(%d), %d)" % (i, i)) for i in range(5))
        tests += "".join(self.case("p%d" % i, "self.assertEqual(self.x.get(%d), 1)" % i) for i in range(5))
        bad, problems, _ = TEST_RULE["violations"](self.repository(tests))
        self.assertEqual(({k: len(v) for k, v in bad.items()}, problems), ({"alpha": 4}, []))

    def test_subtests_count_once_and_the_allowlist_raises_the_limit_but_must_carry_a_reason_and_stay_needed(self):
        table = "for i in range(9):\n            with self.subTest(i=i):\n                self.assertEqual(alpha(i), i)"
        four = "".join(self.case("a%d" % i, "self.assertEqual(alpha(%d), %d)" % (i, i)) for i in range(4))
        self.assertEqual(TEST_RULE["violations"](self.repository(self.case("table", table)))[0], {})
        self.assertEqual(TEST_RULE["violations"](self.repository(four, "alpha\t4\tfour distinct contracts\n"))[:2], ({}, []))
        self.assertEqual(TEST_RULE["violations"](self.repository(four, "alpha\t4\t\n"))[1][0].split(":")[1], "1")
        stale = TEST_RULE["violations"](self.repository(self.case("one", "self.assertEqual(alpha(1), 1)"), "alpha\t4\tx\n"))
        self.assertIn("no longer needs", stale[1][0])

    def test_renaming_or_wrapping_a_call_cannot_hide_it_but_setup_that_is_passed_on_is_not_a_subject(self):
        header = "from m import alpha as renamed, beta\n\ndef passthrough(x):\n    return alpha(x)\n\ndef binds(self):\n    return alpha(1)\n\n"
        def tests(body):
            return "".join(self.case("t%d" % i, body % i) for i in range(4))
        def run(body, extra=""):
            repository = self.repository("")
            Path(repository, "process-development/tests/unit/test_m.py").write_text(
                header + extra + "import unittest\n\nclass T(unittest.TestCase):\n" + tests(body))
            return {k: len(v) for k, v in TEST_RULE["violations"](repository)[0].items()}
        self.assertEqual(run("self.assertEqual(renamed(%d), 1)"), {"alpha": 4})
        self.assertEqual(run("self.assertEqual(passthrough(%d), 1)"), {"alpha": 4})
        self.assertEqual(run("self.assertEqual(self.binds(), %d)"), {})
        self.assertEqual(run("state = alpha(%d)\n        beta(state)\n        self.assertEqual(state, 1)"), {})
        self.assertEqual(run("area = alpha(%d)\n        self.assertEqual((area / 'name').read_text(), 'y')"), {})

    def test_the_command_fails_over_the_limit_and_passes_on_this_repository(self):
        tests = "".join(self.case("a%d" % i, "self.assertEqual(alpha(%d), %d)" % (i, i)) for i in range(4))
        failing = subprocess.run([sys.executable, "-B", str(SCRIPTS / "check-test-rule.py"), self.repository(tests)],
                                 capture_output=True, text=True)
        self.assertEqual((failing.returncode, "alpha has 4 direct tests" in failing.stdout), (1, True))
        passing = subprocess.run([sys.executable, "-B", str(SCRIPTS / "check-test-rule.py"), str(SCRIPTS.parent)],
                                 capture_output=True, text=True)
        self.assertEqual((passing.returncode, passing.stdout.strip()), (0, "Every function has at most 3 direct tests."))


if __name__ == "__main__":
    unittest.main()
