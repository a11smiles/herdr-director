"""Synthetic instruction-check fixtures; no network calls or repository writes.

Run with python3 -I -B .process/scripts/tests/run_check_instructions.py.
Each checker test first rejects a broken fixture, then accepts its correction.
"""
import contextlib
import fcntl
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
import unittest.mock

sys.dont_write_bytecode = True
SCRIPT = Path(__file__).resolve().parents[1] / "check_instructions.py"
WRAPPER = SCRIPT.with_name("check-instructions.sh")
BOOTSTRAPPED = "CHECK_INSTRUCTIONS_PARSER_ENV"  # set on the rerun, so a still-missing parser fails, never loops


def ensure_parser():
    """Under an interpreter without the pinned parser (run-checks.sh's python3), rerun this file under the cached
    environment instruction_env prepares in $TMPDIR, with the same -X options and arguments. A failure to prepare
    it exits 1 naming the step: no test is skipped."""
    if importlib.util.find_spec("markdown_it") and importlib.util.find_spec("mdurl"):
        return
    if os.environ.get(BOOTSTRAPPED):
        sys.exit("run_check_instructions: the parser environment %s lacks the pinned parser" % sys.executable)
    found = importlib.util.spec_from_file_location("instruction_env", SCRIPT.with_name("instruction_env.py"))
    module = importlib.util.module_from_spec(found)
    found.loader.exec_module(module)
    try:
        python = module.parser_python(module.cache_root(os.environ))
    except module.Failure as error:
        sys.exit("run_check_instructions: can't prepare the pinned parser: %s" % error)
    options = [part for name, value in sys._xoptions.items()
               for part in ("-X", name if value is True else "%s=%s" % (name, value))]
    os.execve(python, [python, "-I", "-B", *options, os.path.abspath(__file__), *sys.argv[1:]],
              dict(os.environ, **{BOOTSTRAPPED: "1"}))


if __name__ == "__main__":
    ensure_parser()
spec = importlib.util.spec_from_file_location("check_instructions", SCRIPT)
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)
POINTER = "Follow [`copilot-instructions.md`](../.process/adapters/copilot/copilot-instructions.md).\n"
DEFINITIONS = ("definition-of-ready.md", "definition-of-complete.md", "definition-of-done.md",
               "risk-lanes.md", "qa-matrix.md")


class TreeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="check-instructions-tests-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.write(".github/copilot-instructions.md", POINTER)
        self.write("AGENTS.md", "# Agents\n")
        self.write("CLAUDE.md", "# Instructions\n")
        self.write(".process/project.json", json.dumps({"name": "fixture"}))
        self.write(".process/adapters/copilot/copilot-instructions.md", "# Copilot\n")
        for name in DEFINITIONS:
            self.write(".process/definitions/" + name, "# Definition\n")

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def rejected(self, check, path, line=1, term=None):
        errors = check(self.root)
        self.assertTrue(errors)
        self.assertTrue(any(error.startswith("%s:%d:" % (path, line)) for error in errors), errors)
        if term:
            self.assertTrue(any(term in error for error in errors), errors)


class PointerTests(TreeCase):
    def test_missing_or_changed_pointer_is_rejected(self):
        path = self.root / ".github/copilot-instructions.md"
        for content in (None, "", POINTER.replace("copilot-instructions.md", "AGENTS.md"), POINTER + "extra\n"):
            with self.subTest(content=content):
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_text(content)
                self.rejected(checker.pointer, ".github/copilot-instructions.md")
        path.write_text(POINTER)
        self.assertEqual([], checker.pointer(self.root))
        path.write_bytes(POINTER.replace("\n", "\r\n").encode())
        self.assertEqual([], checker.pointer(self.root))


class DefinitionTests(TreeCase):
    def test_each_required_definition_is_a_readable_file(self):
        for name in DEFINITIONS:
            path = self.root / ".process/definitions" / name
            path.unlink()
            self.rejected(checker.definitions, ".process/definitions/" + name)
            path.mkdir()
            self.rejected(checker.definitions, ".process/definitions/" + name)
            path.rmdir()
            path.write_text("# Definition\n")
        self.assertEqual([], checker.definitions(self.root))


class WordLimitTests(TreeCase):
    def test_the_651st_word_reports_its_line(self):
        for name in ("AGENTS.md", "CLAUDE.md"):
            self.write(name, "word " * 650 + "\nextra")
            self.rejected(checker.word_limits, name, 2)
            self.write(name, "word\t" * 650)
            self.assertEqual([], checker.word_limits(self.root))


class LinkTests(TreeCase):
    def test_inline_reference_and_fragment_links_resolve(self):
        path = ".process/links.md"
        broken = ("[missing](missing.md)", "[fragment](target.md#absent)",
                  "[ref][missing]\n\n[missing]: missing.md", "[shortcut]\n\n[shortcut]: missing.md",
                  "[space](<missing file.md>)", "[escape](../../../outside.md)")
        self.write(".process/target.md", "# A heading\n# A heading\n# `module`\n")
        self.write(".process/a file.md", "# Space\n")
        for text in broken:
            self.write(path, "intro\n" + text)
            self.rejected(checker.relative_links, path, 2)
        self.write(path, "\n".join(("[inline](target.md#a-heading)", "[duplicate](target.md#a-heading-1)",
                                    "[space](<a file.md>)", "[encoded](a%20file.md#space)",
                                    "[code heading](target.md#module)", "<a href='target.md#a-heading'>HTML</a>",
                                    "[ref][target]", "[target]: target.md", "[target]", "[target][]",
                                    "[outside](../AGENTS.md)", "[web](https://example.invalid/a)",
                                    "`[example](missing.md)`", "```md", "[example](missing.md)", "```")))
        self.assertEqual([], checker.relative_links(self.root))

    def test_defined_references_and_unreadable_targets_are_checked(self):
        path = ".process/links.md"
        self.write(path, "[label][known]\n\n[known]: missing.md\n")
        self.rejected(checker.relative_links, path)
        target = self.write(".process/target.md", "# Target\n")
        self.write(path, "[label](target.md#target)\n")
        target.chmod(0)
        try:
            self.rejected(checker.relative_links, path)
        finally:
            target.chmod(0o600)
        self.assertEqual([], checker.relative_links(self.root))

    def test_commonmark_literals_and_nested_labels_follow_rendered_links(self):
        path = ".process/links.md"
        self.write(path, "intro\n[label [nested]](missing.md)\n")
        self.rejected(checker.relative_links, path, 2)
        self.write(path, "[label][unknown]\n\n<!-- [hidden](missing.md) -->\n\n    [code](missing.md)\n")
        self.assertEqual([], checker.relative_links(self.root))
        self.write(path, "intro\n<a href='missing.md'>broken</a>\n")
        self.rejected(checker.relative_links, path, 2)
        self.write(path, "<https://example.invalid>\n")
        self.assertEqual([], checker.relative_links(self.root))


class ScheduleTests(TreeCase):
    def test_operational_cadences_are_rejected_but_receipts_and_capabilities_are_allowed(self):
        path = ".process/roles.md"
        for text in ("Run the reviewer every 30 minutes.", "Report hourly.", "Report daily.",
                     "Received by 19:51:34 EST: run every three hours.", "RUN\tthe reviewer EVERY 30 MINUTES.\r\n",
                     "Schedule: every hour.", "Run the reviewer every thirty minutes.",
                     "Run the reviewer every fifteen minutes.", "Run the reviewer every nineteen minutes.",
                     "Run the reviewer every twenty-five minutes.", "Run the reviewer every ninety five minutes.",
                     "Run the reviewer every one hundred and five minutes.",
                     "Run the reviewer every two thousand minutes.",
                     "Run the reviewer every\n30 minutes.", "Run the reviewer every\r\n30 minutes.",
                     "Run the reviewer once an hour.",
                     "Run [the checker](/run/process-kit/hourly-train-build.md) every hour."):
            with self.subTest(text=text):
                self.write(path, "# Rules\n" + text)
                self.rejected(checker.schedules, path, 2)
        self.write(path, "\n".join(("Received by 19:51:34 EST.", "Herdr runs a loop at most once an hour.",
                                    "Follow [the procedure](/run/process-kit/adapters/codex/hourly-train-build.md).",
                                    "Run the loop at most once an hour.", "Run no more than once an hour.",
                                    "Use --cron <expression>.", "The schedule command accepts user input.",
                                    "The task has a 30 minute budget.", "Night window: 20:00 to 08:00.")))
        self.assertEqual([], checker.schedules(self.root))

    def test_structured_schedules_and_active_calls_are_rejected(self):
        examples = {"job.yml": "on:\n  schedule:\n    - cron: '0 * * * *'\n",
                    "plain.yml": "schedule:\n  cron: 0 * * * *\n",
                    "job.json": '{"schedule": {"cron": "0 * * * *"}}',
                    "job.py": 'CronCreate(cron="0 * * * *", prompt="check")\n',
                    "positional.py": 'schedule("0 * * * *")\n',
                    "docs.py": '"""Run the reviewer every 30 minutes."""\n',
                    "job.sh": "fixture-scheduler loops create --cron '0 * * * *' --name check\n",
                    "continued.sh": "fixture-scheduler loops create \\\n  --cron '0 * * * *' --name check\n",
                    "equals.sh": "fixture-scheduler loops create --cron='0 * * * *' --name check\n",
                    "alias.py": 'COMMAND = ["fixture-scheduler", "loops", "create", "--cron", "0 * * * *"]\nsubprocess.run(COMMAND)\n'}
        examples["direct.py"] = 'subprocess.run(["fixture-scheduler", "loops", "create", "--cron", "0 * * * *"])\n'
        for name, text in examples.items():
            with self.subTest(name=name):
                path = self.write(".process/" + name, text)
                try:
                    errors = checker.schedules(self.root)
                    expected = {"job.yml": 3, "plain.yml": 2, "alias.py": 2}.get(name, 1)
                    self.assertTrue(any(error.startswith(".process/%s:%d:" % (name, expected))
                                        for error in errors), errors)
                finally:
                    path.unlink()
        self.write(".process/tests/fixture.py", 'STEP_ARGS = ["schedule", "--cron", "0 * * * *"]\n')
        self.write(".process/tests/alias.py", 'COMMAND = ["fixture-scheduler", "loops", "create", "--cron", "0 * * * *"]\n')
        self.write(".process/tests/assertion.py", 'self.assertEqual(["fixture-scheduler", "loops", "create", "--cron", "0 * * * *"], recorded)\n')
        self.write(".process/adapter.py", 'def schedule(options):\n    call(["loops", "create", "--cron", options.cron])\n')
        self.assertEqual([], checker.schedules(self.root))


class PlanRecordTests(TreeCase):
    """Plan records under .process/plans/ store reviewed plans verbatim: generated data, not instructions, so
    checks skip that directory. The same words in an instruction file outside it are still a schedule."""
    RECORD = ".process/plans/issue-1-example.json"
    TEXT = "Job 2, hourly report. Report hourly."

    def test_a_plan_record_quoting_a_cadence_is_not_a_schedule(self):
        self.write(self.RECORD, json.dumps({"versions": [{"plan": self.TEXT}]}, indent=2) + "\n")
        self.assertEqual([], checker.schedules(self.root))

    def test_the_same_words_elsewhere_are_still_a_schedule(self):
        for path in (".process/notes.md", ".process/other/issue-1-example.json", ".process/plans-other/notes.md"):
            with self.subTest(path=path):
                self.write(path, json.dumps({"plan": self.TEXT}, indent=2) + "\n" if path.endswith(".json")
                           else "# Notes\n" + self.TEXT + "\n")
                errors = checker.schedules(self.root)
                self.assertTrue(any(error.startswith(path + ":") for error in errors), errors)
                (self.root / path).unlink()


class PortabilityTests(TreeCase):
    def test_terms_are_case_insensitive_with_only_the_two_exclusions(self):
        self.write(".process/project.json", json.dumps({"portability": {"terms": ["FixtureProduct"]}}))
        for path in (".process/README.md", ".process/tests/example.py", ".process/project-other/example.md"):
            self.write(path, "intro\nfIxTuRePrOdUcT\n")
            self.rejected(checker.portability, path, 2, "FixtureProduct")
            (self.root / path).unlink()
        self.write(".process/project/notes.md", "FixtureProduct\n")
        self.assertEqual([], checker.portability(self.root))

    def opened(self):
        """Wrap the checker's two file openers and return the list of paths they open."""
        seen = []
        real_text, real_binary = checker.text, checker.binary

        def text(path):
            seen.append(Path(path).resolve())
            return real_text(path)

        def binary(path):
            seen.append(Path(path).resolve())
            return real_binary(path)

        for name, wrapper in (("text", text), ("binary", binary)):
            patcher = unittest.mock.patch.object(checker, name, wrapper)
            patcher.start()
            self.addCleanup(patcher.stop)
        return seen

    def test_plan_records_are_never_opened_or_checked(self):
        self.write(".process/project.json", json.dumps({"portability": {"terms": ["FixtureProduct"]}}))
        line = "Run the FixtureProduct report every day."
        self.write(".process/plans/issue-1-fixture.json", json.dumps({"text": line}) + "\n")
        roles = self.write(".process/roles/fixture.md", line + "\n")
        seen = self.opened()
        for check, term in ((checker.portability, "FixtureProduct"), (checker.schedules, "recurring")):
            errors = check(self.root)
            self.assertTrue(errors and all(error.startswith(".process/roles/fixture.md:") for error in errors), errors)
            self.assertTrue(any(term in error for error in errors), errors)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(1, checker.main([str(self.root)]))
            roles.unlink()
            self.assertEqual(0, checker.main([str(self.root)]))
        plans = (self.root / ".process/plans").resolve()
        self.assertEqual([], [path for path in seen if path.is_relative_to(plans)])

    def test_a_link_into_plan_records_resolves_without_reading_the_record(self):
        self.write(".process/plans/issue-1-fixture.json", "{}\n")
        self.write(".process/roles/fixture.md", "one line\n")
        self.write(".process/roles/links.md", "[a](../plans/issue-1-fixture.json#L999) " +
                   "[b](../plans/issue-1-fixture.json) [c](../roles/fixture.md#L999) [d](../plans/missing.json)\n")
        seen = self.opened()
        errors = checker.relative_links(self.root)
        self.assertEqual(2, len(errors), errors)
        self.assertTrue(any("relative link fragment does not resolve: ../roles/fixture.md#L999" in e for e in errors), errors)
        self.assertTrue(any("relative link does not resolve: ../plans/missing.json" in e for e in errors), errors)
        plans = (self.root / ".process/plans").resolve()
        self.assertEqual([], [path for path in seen if path.is_relative_to(plans)])

    def test_malformed_present_data_is_rejected_and_missing_optional_key_skips(self):
        for data in (None, [], "", {"portability": None}, {"portability": []}, {"portability": {}},
                     {"portability": {"terms": None}}, {"portability": {"terms": "word"}},
                     {"portability": {"terms": [""]}}, {"portability": {"terms": [3]}}):
            self.write(".process/project.json", json.dumps(data))
            self.rejected(checker.portability, ".process/project.json")
        self.write(".process/project.json", "{broken")
        self.rejected(checker.portability, ".process/project.json")
        self.write(".process/project.json", '{"portability":{},"portability":{"terms":[]}}')
        self.rejected(checker.portability, ".process/project.json")
        self.write(".process/project.json", "{}")
        self.assertEqual([], checker.portability(self.root))
        self.write(".process/project.json", '{"portability":{"terms":[]}}')
        self.assertEqual([], checker.portability(self.root))

    def test_configured_exclusions_skip_only_the_named_file_or_folder(self):
        self.write(".process/project.json", json.dumps({"portability": {
            "terms": ["FixtureProduct"], "exclude": [".process/tests/verbatim.json", ".process/records/"]}}))
        self.write(".process/tests/verbatim.json", "FixtureProduct\n")
        self.write(".process/records/2197/DELIVERY.md", "FixtureProduct\n")
        for path in (".process/tests/verbatim.json.bak", ".process/tests/other.json", ".process/records-other/a.md"):
            self.write(path, "intro\nFixtureProduct\n")
            self.rejected(checker.portability, path, 2, "FixtureProduct")
            (self.root / path).unlink()
        self.assertEqual([], checker.portability(self.root))
# G5: L326 -> L329-L337 ../check_instructions.py:L391-L402,L406-L439
    def test_the_kit_excludes_exactly_its_ten_reviewed_paths(self):
        """The nine reviewed files (including the preserved #2319 inventory and #2976's project review guard and its
        runner) and one evidence folder are named in
        project.json's sources.portability; further changes need review of this test (#1770). Their exact paths
        are pinned by digest, since one holds a portability term this file may not name."""
        with open(SCRIPT.parents[1] / "project.json", encoding="utf-8") as f:
            exclude = json.load(f)["portability"]["exclude"]
        self.assertEqual(len(exclude), 10)
        self.assertEqual([item for item in exclude if item.endswith("/")], [".process/evidence/issue-2186/"])
        self.assertTrue(all((SCRIPT.parents[2] / item).is_dir() if item.endswith("/") else
                            (SCRIPT.parents[2] / item).is_file() for item in exclude), exclude)
        self.assertEqual(hashlib.sha256("\n".join(sorted(exclude)).encode()).hexdigest(),
                         "f276b30ca2687b3d2a2c560fa9083408a86a7c95ce7b6b2924a404b7bea97e66")

    def test_malformed_or_stale_exclusions_are_rejected(self):
        self.write(".process/tests/verbatim.json", "x\n")
        self.write(".process/tests\\x.json", "x\n")  # a legal POSIX name; a backslash path is still refused
        for exclude in (None, ".process/tests/verbatim.json", [""], [3], ["/abs/.process/x"], ["AGENTS.md"],
                        [".process/"], [".process/../AGENTS.md"], [".process\\tests\\verbatim.json"],
                        [".process/tests/missing.json"], [".process/tests/verbatim.json/"], [".process/tests"],
                        [".process//tests/verbatim.json"], [".process/./tests/verbatim.json"],
                        [".process/tests\\x.json"], [".process/tests//"]):
            with self.subTest(exclude=exclude):
                self.write(".process/project.json", json.dumps({"portability": {"terms": ["x"], "exclude": exclude}}))
                self.rejected(checker.portability, ".process/project.json")


class BinaryTests(TreeCase):
    def test_a_gzip_archive_is_skipped_by_every_text_check(self):
        self.write(".process/project.json", json.dumps({"portability": {"terms": ["FixtureProduct"]}}))
        inner = self.write("archive/notes.md", "FixtureProduct runs every hour\n")
        (self.root / ".process/evidence").mkdir()
        with tarfile.open(self.root / ".process/evidence/receipts.tar.gz", "w:gz") as archive:
            archive.add(inner, arcname="notes.md")
        shutil.rmtree(self.root / "archive")
        self.assertIn(b"\0", (self.root / ".process/evidence/receipts.tar.gz").read_bytes()[:8000])
        self.assertEqual([], checker.schedules(self.root) + checker.portability(self.root))

    def test_invalid_utf8_with_a_nul_in_its_first_8000_bytes_is_binary_and_one_past_it_is_text(self):
        self.write(".process/project.json", json.dumps({"portability": {"terms": ["FixtureProduct"]}}))
        image = self.root / ".process/logo.png"
        image.write_bytes(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR\nFixtureProduct runs every hour\n")
        edge = self.root / ".process/edge.txt"
        edge.write_bytes(b"\xff" + b"a" * 7998 + b"\0\nFixtureProduct\n")
        self.assertEqual([], checker.schedules(self.root) + checker.portability(self.root))
        image.unlink()
        edge.write_bytes(b"\xff" + b"a" * 7999 + b"\0\nFixtureProduct\n")
        self.rejected(checker.portability, ".process/edge.txt", 1, "codec")

    def test_valid_utf8_text_with_a_nul_is_still_checked(self):
        """QA round 2's hidden guide: a NUL cannot hide a broken link, a term or a schedule."""
        self.write(".process/project.json", json.dumps({"portability": {"terms": ["FixtureProduct"]}}))
        path = self.root / ".process/guide.md"
        path.write_bytes(b"\0\n[guide](missing.md)\nFixtureProduct\nRun the checks every hour.\n")
        self.rejected(checker.relative_links, ".process/guide.md", 2)
        self.rejected(checker.portability, ".process/guide.md", 3, "FixtureProduct")
        self.rejected(checker.schedules, ".process/guide.md", 4)

    def test_undecodable_text_without_a_nul_byte_is_still_reported(self):
        self.write(".process/project.json", json.dumps({"portability": {"terms": ["FixtureProduct"]}}))
        path = self.root / ".process/notes.md"
        path.write_bytes("café\n".encode("latin-1"))
        self.rejected(checker.portability, ".process/notes.md")
        self.rejected(checker.schedules, ".process/notes.md")


class EnvironmentCase(unittest.TestCase):
    """instruction_env.parser_python: the cached virtual environment run-checks uses for this runner (#1770)."""
    def setUp(self):
        spec = importlib.util.spec_from_file_location("instruction_env", SCRIPT.with_name("instruction_env.py"))
        self.env = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.env)
        self.tmp = tempfile.TemporaryDirectory(prefix="instruction-env-tests-")
        self.addCleanup(self.tmp.cleanup)
        self.cache = Path(self.tmp.name)
        self.requirements = self.cache / "requirements.txt"
        self.requirements.write_text("pinned==1 --hash=sha256:" + "0" * 64 + "\n")
        self.calls = []

    def fake(self, failing=None):
        def run(command, **options):
            self.calls.append([str(part) for part in command])
            if "venv" in command:  # as the real step does, so a later failure leaves a folder behind
                Path(command[-1]).mkdir(parents=True, exist_ok=True)
            code = 1 if failing and failing in command else 0
            return subprocess.CompletedProcess(command, code, stdout=b"pip said no\n" if code else b"")
        return run

    def prepare(self, run, root=None):
        return self.env.parser_python(root or self.cache, "/py/python3", run, self.requirements)

    def planted(self, root, parent_mode=0o700, folder_mode=0o700):
        """root's cache folder holding a ready-marked environment folder for this key, with these modes."""
        parent = root / self.env.FOLDER
        folder = parent / self.env.key(self.requirements, "/py/python3")
        (folder / "bin").mkdir(parents=True)
        (folder / self.env.READY).write_text("ok\n")
        os.chmod(folder, folder_mode)
        os.chmod(parent, parent_mode)
        return parent, folder


class EnvironmentTests(EnvironmentCase):
    def test_a_new_cache_makes_a_venv_and_installs_only_the_hash_pinned_file(self):
        python = self.prepare(self.fake())
        folder = Path(python).parents[1]
        self.assertEqual(self.calls, [["/py/python3", "-I", "-m", "venv", str(folder)],
                                      [python, "-I", "-m", "pip", "install", "--no-cache-dir", "--require-hashes",
                                       "-r", str(self.requirements)]])
        self.assertTrue((folder / self.env.READY).is_file())
        self.requirements.write_text("other==2 --hash=sha256:" + "1" * 64 + "\n")
        self.assertNotEqual(python, self.prepare(self.fake()))

    def test_a_ready_cache_is_reused_without_running_anything(self):
        python = self.prepare(self.fake())
        self.calls.clear()
        self.assertEqual(python, self.prepare(self.fake()))
        self.assertEqual(self.calls, [])

    def test_the_cache_root_is_only_an_absolute_tmpdir_never_a_fallback(self):
        (self.cache / "file").write_text("")
        for environ in ({}, {"TMPDIR": ""}, {"TMPDIR": "relative"}, {"TMPDIR": "."},
                        {"TMPDIR": str(self.cache / "file")}, {"TMPDIR": str(self.cache / "missing")}):
            with self.subTest(environ=environ), self.assertRaises(self.env.Failure):
                self.env.cache_root(environ)
        self.assertEqual(str(self.cache), self.env.cache_root({"TMPDIR": str(self.cache)}))

    def test_a_failed_install_fails_clearly_and_is_retried_next_time(self):
        with self.assertRaises(self.env.Failure) as caught:
            self.prepare(self.fake(failing="pip"))
        self.assertIn("pip said no", str(caught.exception))
        self.assertIn("requirements.txt", str(caught.exception))
        self.calls.clear()
        self.prepare(self.fake())
        self.assertEqual(len(self.calls), 2)


class CacheKeyTests(EnvironmentCase):
    def test_the_key_covers_the_interpreter_path_and_version(self):
        first = self.env.key(self.requirements, "/py/python3")
        self.assertNotEqual(first, self.env.key(self.requirements, "/other/python3"))
        with unittest.mock.patch.object(self.env.sys, "version", "0.0.0 (another build)"):
            self.assertNotEqual(first, self.env.key(self.requirements, "/py/python3"))

    def test_a_held_lock_makes_a_second_preparer_wait(self):
        parent = self.cache / self.env.FOLDER
        parent.mkdir(mode=0o700)
        with open(parent / (self.env.key(self.requirements, "/py/python3") + ".lock"), "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            done = []
            worker = threading.Thread(target=lambda: done.append(self.prepare(self.fake())))
            worker.start()
            worker.join(0.5)
            self.assertEqual(done, [])
            fcntl.flock(held, fcntl.LOCK_UN)
        worker.join(10)
        self.assertEqual(len(done), 1)

    def test_a_rebuild_after_a_failed_install_starts_from_an_empty_folder(self):
        with self.assertRaises(self.env.Failure):
            self.prepare(self.fake(failing="pip"))
        folder = self.cache / self.env.FOLDER / self.env.key(self.requirements, "/py/python3")
        (folder / "half-installed").write_text("x")
        self.prepare(self.fake())
        self.assertFalse((folder / "half-installed").exists())


class CacheSafetyTests(EnvironmentCase):
    """QA round 2, F1: only a private, unlinked cache this user owns is trusted, as run-checks refuses a linked
    $TMPDIR/run-checks."""
    def test_the_cache_and_environment_folders_are_made_private(self):
        python = self.prepare(self.fake())
        for folder in (self.cache / self.env.FOLDER, Path(python).parents[1]):
            self.assertEqual(stat.S_IMODE(os.lstat(folder).st_mode), 0o700, folder)

    def test_a_planted_ready_mark_in_a_shared_folder_is_refused(self):  # QA S2
        for parent_mode, folder_mode in ((0o777, 0o777), (0o777, 0o700), (0o700, 0o777), (0o720, 0o700),
                                         (0o700, 0o702)):
            with self.subTest(parent="%o" % parent_mode, folder="%o" % folder_mode):
                root = self.cache / ("%o-%o" % (parent_mode, folder_mode))
                root.mkdir()
                self.planted(root, parent_mode, folder_mode)
                with self.assertRaises(self.env.Failure):
                    self.prepare(self.fake(), root)
                self.assertEqual(self.calls, [])

    def test_a_linked_cache_or_environment_folder_is_refused(self):  # QA S3
        outside = self.cache / "outside"
        outside.mkdir(mode=0o700)
        linked = self.cache / "linked-parent"
        linked.mkdir()
        (linked / self.env.FOLDER).symlink_to(outside, target_is_directory=True)
        with self.assertRaises(self.env.Failure):
            self.prepare(self.fake(), linked)
        self.assertEqual(list(outside.iterdir()), [])
        _, real = self.planted(outside)
        root = self.cache / "linked-folder"
        (root / self.env.FOLDER).mkdir(parents=True, mode=0o700)
        (root / self.env.FOLDER / real.name).symlink_to(real, target_is_directory=True)
        with self.assertRaises(self.env.Failure):
            self.prepare(self.fake(), root)
        self.assertEqual(self.calls, [])

    def test_a_linked_lock_is_refused_and_its_target_untouched(self):  # QA S5
        victim = self.cache / "victim.txt"
        victim.write_text("precious\n")
        root = self.cache / "root"
        root.mkdir()
        parent, folder = self.planted(root)
        (parent / (folder.name + ".lock")).symlink_to(victim)
        with self.assertRaises(self.env.Failure):
            self.prepare(self.fake(), root)
        self.assertEqual(victim.read_text(), "precious\n")


class FolderGuardTests(EnvironmentCase):
    """Mutation-red tests of existing guards (QA round 3, F5, probes p1 and p4): each passes on the current code and
    was proven by a mutant removing its guard."""
    def test_a_folder_owned_by_another_user_is_refused(self):  # p1
        self.planted(self.cache)
        real = os.getuid()
        with unittest.mock.patch.object(self.env.os, "getuid", lambda: real + 1), \
                self.assertRaises(self.env.Failure) as caught:
            self.prepare(self.fake())
        self.assertIn("owned by another user", str(caught.exception))
        self.assertEqual(self.calls, [])

    def test_a_folder_opened_up_during_install_gets_no_ready_mark(self):  # p4
        def run(command, **options):
            if "venv" in command:
                os.chmod(command[-1], 0o777)
            return subprocess.CompletedProcess(command, 0, stdout=b"")
        with self.assertRaises(self.env.Failure):
            self.prepare(run)
        folder = self.cache / self.env.FOLDER / self.env.key(self.requirements, "/py/python3")
        self.assertFalse((folder / self.env.READY).exists())


class LockGuardTests(EnvironmentCase):
    """Mutation-red tests of existing guards (QA round 3, F5, probes p2 and p3)."""
    def test_a_lock_owned_by_another_user_is_refused(self):  # p2
        parent, folder = self.planted(self.cache)
        (parent / (folder.name + ".lock")).write_text("")
        real, real_lstat = os.getuid(), os.lstat

        def lstat_as_other(path, *args, **options):  # the folders look like ours; only the lock's fstat differs
            found = real_lstat(path, *args, **options)
            return os.stat_result((found.st_mode, found.st_ino, found.st_dev, found.st_nlink, real + 1,
                                   found.st_gid, found.st_size, found.st_atime, found.st_mtime, found.st_ctime))
        with unittest.mock.patch.object(self.env.os, "getuid", lambda: real + 1), \
                unittest.mock.patch.object(self.env.os, "lstat", lstat_as_other), \
                self.assertRaises(self.env.Failure) as caught:
            self.prepare(self.fake())
        self.assertIn("lock", str(caught.exception))

    def test_a_lock_that_is_not_an_ordinary_file_is_refused(self):  # p3
        """A FIFO lock (Linux opens and flocks one; macOS already fails at flock), seen through fstat, so the
        ordinary-file guard itself refuses it on either system."""
        self.planted(self.cache)
        real_fstat = os.fstat

        def fstat_as_fifo(descriptor):
            found = real_fstat(descriptor)
            return os.stat_result((stat.S_IFIFO | 0o600, found.st_ino, found.st_dev, found.st_nlink, found.st_uid,
                                   found.st_gid, found.st_size, found.st_atime, found.st_mtime, found.st_ctime))
        with unittest.mock.patch.object(self.env.os, "fstat", fstat_as_fifo), \
                self.assertRaises(self.env.Failure) as caught:
            self.prepare(self.fake())
        self.assertIn("ordinary file", str(caught.exception))


class Utf8ScanTests(TreeCase):
    """Mutation-red tests of binary()'s UTF-8 scan (QA round 3, F5, probes p5 and p6): the whole file is decoded, and
    the final decode catches a truncated sequence."""
    def test_invalid_utf8_after_the_first_64k_still_makes_a_nul_file_binary(self):  # p5
        path = self.root / "late.bin"
        path.write_bytes(b"\0" + b"a" * 70000 + b"\xff")
        self.assertTrue(checker.binary(path))

    def test_a_truncated_final_sequence_makes_a_nul_file_binary(self):  # p6
        path = self.root / "truncated.bin"
        path.write_bytes(b"\0abc\xe2\x82")
        self.assertTrue(checker.binary(path))


class BootstrapTests(unittest.TestCase):
    """ensure_parser, run as run-checks runs this file: an interpreter without the parser (-S here) reruns the file
    under the cached environment, keeping -I -B and its -X options, and the rerun fails fast when that environment
    still lacks the parser (QA round 2, F3)."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="instruction-bootstrap-tests-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        code = ("import importlib.util, sys\n"
                "spec = importlib.util.spec_from_file_location('instruction_env', sys.argv[1])\n"
                "env = importlib.util.module_from_spec(spec); spec.loader.exec_module(env)\n"
                "print(env.key(env.REQUIREMENTS, sys.executable))\n")
        key = subprocess.run([sys.executable, "-I", "-B", "-S", "-c", code, str(SCRIPT.with_name("instruction_env.py"))],
                             capture_output=True, text=True, timeout=20, check=True).stdout.strip()
        parent = self.root / "check-instructions-venv"
        parent.mkdir(mode=0o700)
        self.folder = parent / key
        self.folder.mkdir(mode=0o700)

    def run_runner(self, *options):
        environ = {name: value for name, value in os.environ.items() if name != BOOTSTRAPPED}
        environ["TMPDIR"] = str(self.root)
        return subprocess.run([sys.executable, "-I", "-B", "-S", *options, str(Path(__file__).resolve())],
                              capture_output=True, text=True, timeout=30, env=environ)

    def test_the_rerun_keeps_isolation_no_bytecode_and_x_options(self):
        (self.folder / "bin").mkdir()
        record = self.folder / "argv.txt"
        fake = self.folder / "bin" / "python"
        fake.write_text('#!/bin/sh\nprintf "%%s\\n" "$@" "$%s" > "%s"\nexit 3\n' % (BOOTSTRAPPED, record))
        fake.chmod(0o700)
        (self.folder / "ready").write_text("ok\n")
        prefix = str(self.root / "pycache")
        done = self.run_runner("-X", "pycache_prefix=" + prefix)
        self.assertEqual(done.returncode, 3, done.stderr)
        self.assertEqual(record.read_text().splitlines(),
                         ["-I", "-B", "-X", "pycache_prefix=" + prefix, str(Path(__file__).resolve()), "1"])

    def test_a_ready_environment_without_the_parser_fails_fast_without_a_loop(self):
        subprocess.run([sys.executable, "-I", "-m", "venv", "--without-pip", str(self.folder)], check=True,
                       timeout=120)
        (self.folder / "ready").write_text("ok\n")
        done = self.run_runner()
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn("lacks the pinned parser", done.stderr)


class CommandTests(TreeCase):
    def run_checker(self, *args):
        return subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), *map(str, args)],
                              capture_output=True, text=True, timeout=20)

    def test_bad_inputs_and_fixture_failure_are_nonzero_without_tracebacks(self):
        installed = self.root / "kit" / "scripts"
        installed.mkdir(parents=True)
        for name in (SCRIPT.name, "train_project.py", "check_test_switches.py"):
            shutil.copy2(SCRIPT.with_name(name), installed / name)
        invalid = subprocess.run([sys.executable, "-IB", str(installed / SCRIPT.name)],
                                 env=dict(os.environ, PROCESS_PROJECT_ROOT="relative-checkout"),
                                 capture_output=True, text=True, timeout=20)
        self.assertEqual(invalid.returncode, 2, invalid.stderr)
        self.assertIn("relative-checkout", invalid.stderr)
        self.assertIn("must name an absolute checkout", invalid.stderr)
        self.assertNotIn("Traceback", invalid.stderr)
        for args in ((self.root / "missing",), (self.root, "extra")):
            done = self.run_checker(*args)
            self.assertNotEqual(0, done.returncode)
            self.assertNotIn("Traceback", done.stderr)
        self.write("AGENTS.md", "word " * 651)
        done = self.run_checker(self.root)
        self.assertEqual(1, done.returncode)
        self.assertIn("AGENTS.md:1:", done.stderr)
        self.write("AGENTS.md", "# Agents\n")
        done = self.run_checker(self.root)
        self.assertEqual((0, ""), (done.returncode, done.stderr))
        self.assertIn("skipped", done.stdout)

    def test_root_paths_have_clear_diagnostics_and_valid_links_work(self):
        with tempfile.TemporaryDirectory(prefix="instructions-roots-") as directory:
            parent = Path(directory)
            (parent / "file").write_text("text")
            (parent / "broken").symlink_to("missing")
            (parent / "cycle").symlink_to("cycle")
            for name in ("file", "missing", "broken", "cycle"):
                with self.subTest(name=name):
                    done = self.run_checker(parent / name)
                    self.assertNotEqual(0, done.returncode)
                    self.assertIn(name, done.stderr)
                    self.assertNotIn("Traceback", done.stderr)
            (parent / "valid").symlink_to(self.root, target_is_directory=True)
            for path in (self.root, parent / "valid"):
                done = self.run_checker(path)
                self.assertEqual((0, ""), (done.returncode, done.stderr))

    def test_missing_parser_has_a_setup_diagnostic(self):
        done = subprocess.run([sys.executable, "-I", "-B", "-S", str(SCRIPT), str(self.root)],
                              capture_output=True, text=True, timeout=20)
        self.assertEqual(2, done.returncode)
        self.assertIn("requirements-instructions.txt", done.stderr)
        self.assertNotIn("Traceback", done.stderr)

    def test_wrapper_uses_its_repository_from_another_working_directory(self):
        scripts = self.root / ".process/scripts"
        scripts.mkdir()
        for name in ("check-instructions.sh", "check_instructions.py", "check_test_switches.py"):
            shutil.copy2(SCRIPT.with_name(name), scripts / name)
        environment = dict(os.environ, PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])
        done = subprocess.run(["bash", str(scripts / WRAPPER.name)], cwd=SCRIPT.parent,
                              env=environment, capture_output=True, text=True, timeout=20)
        self.assertEqual((0, ""), (done.returncode, done.stderr))
        self.assertIn("all checks passed", done.stdout)

    def test_links_outside_the_repository_are_not_read(self):
        with tempfile.TemporaryDirectory(prefix="instructions-outside-") as outside:
            for name, content, check in ((".github/copilot-instructions.md", POINTER, checker.pointer),
                                          (".process/project.json", "{}", checker.portability),
                                          ("AGENTS.md", "# Agents\n", checker.word_limits)):
                with self.subTest(name=name):
                    target = Path(outside) / "external"
                    target.write_text(content)
                    path = self.root / name
                    path.unlink()
                    path.symlink_to(target)
                    try:
                        self.rejected(check, name)
                    finally:
                        path.unlink()
                        path.write_text(content)

    def test_a_link_cycle_reports_the_path_without_a_traceback(self):
        (self.root / ".process/cycle").symlink_to("cycle")
        done = self.run_checker(self.root)
        self.assertNotEqual(0, done.returncode)
        self.assertNotIn("Traceback", done.stderr)
        self.assertIn(".process/cycle", done.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
