import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

try:
    import markdown_it  # noqa: F401
except ImportError:  # the shared check needs the hash-pinned CommonMark parser (requirements-instructions.txt)
    markdown_it = None


@unittest.skipIf(markdown_it is None, "markdown-it-py is not installed")
class CheckInstructionsTests(unittest.TestCase):
    def setUp(self):
        scripts = Path(settings.__file__).resolve().parents[1] / "scripts"
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.check = runpy.run_path(str(scripts / "check_instructions.py"))
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / ".process").mkdir()
        (self.root / ".process/project.json").write_text("{}")

    def write(self, name, content="", binary=False):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if binary else content.encode())
        return path

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.check["main"](list(args))
        return code, out.getvalue(), err.getvalue()

    def test_kit_files_skip_binary_and_plan_records_and_report_links_that_leave_the_repository(self):
        self.write(".process/a.md", "text")
        self.write(".process/nul.md", "a\0b")  # valid UTF-8 with a NUL stays text
        self.write(".process/archive.bin", b"\xff\xfe\0\0", binary=True)
        self.write(".process/plans/1.md", "see [x](missing.md)")
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(outside.rmdir)
        (self.root / ".process/escape").symlink_to(outside)
        (self.root / ".process/loop").symlink_to(self.root / ".process")
        (self.root / ".process/sub").mkdir()
        (self.root / ".process/sub/back").symlink_to(self.root / ".process")
        found, errors = self.check["files"](self.root)
        self.assertEqual(sorted(p.name for p in found), ["a.md", "nul.md", "project.json"])
        self.assertEqual(errors, [
            ".process/escape:1: path escapes the repository",
            ".process/loop:1: folder escapes the repository or forms a link cycle",
            ".process/sub/back:1: folder escapes the repository or forms a link cycle"])
        self.assertTrue(self.check["binary"](self.root / ".process/archive.bin"))
        self.assertFalse(self.check["binary"](self.root / ".process/nul.md"))
        self.assertFalse(self.check["binary"](self.root / ".process/missing"))
        self.assertFalse(self.check["binary"](self.root / ".process"))
        self.assertTrue(self.check["plan_record"](self.root, self.root / ".process/plans/1.md"))

    def test_pointer_definitions_and_word_limits_name_the_file_and_line(self):
        check = self.check
        self.assertTrue(check["pointer"](self.root)[0].startswith(".github/copilot-instructions.md:1:"))
        self.write(".github/copilot-instructions.md", check["POINTER"] + "\r\n")
        self.assertEqual(check["pointer"](self.root), [])
        self.write(".github/copilot-instructions.md", "Follow something else.\n")
        self.assertEqual(check["pointer"](self.root),
                         [".github/copilot-instructions.md:1: expected exact Copilot adapter pointer"])
        self.assertEqual(len(check["definitions"](self.root)), len(check["DEFINITIONS"]))
        for name in check["DEFINITIONS"]:
            self.write(".process/definitions/" + name, "ok")
        self.assertEqual(check["definitions"](self.root), [])
        self.write("AGENTS.md", "word " * 650)
        self.write("CLAUDE.md", "short\n" + "word\n" * 650)
        errors = check["word_limits"](self.root)
        self.assertEqual(errors, ["CLAUDE.md:651: exceeds 650 words"])
        (self.root / "link.md").symlink_to(Path(tempfile.gettempdir()))
        self.assertIn("path escapes the repository", check["checked_text"](self.root, self.root / "link.md")[1][0])

    def test_markdown_links_cover_inline_reference_html_and_fragments(self):
        check = self.check
        self.write(".process/target.md", "# Title\n\n## Title\n\n<a id=\"named\"></a>\n<a name=\"old\"></a>\n")
        self.write(".process/code.py", "a\nb\nc\n")
        self.write(".process/dir/README.md", "# Dir\n")
        self.write(".process/plans/p.md", "# Plan\n")
        doc = self.write(".process/doc.md", "\n".join([
            "[ok](target.md#title) [dup](target.md#title-1) [named](target.md#named) [old](target.md#old)",
            "[bad](target.md#nope) [gone](missing.md) [self](#nowhere) [web](https://x.test/a) [abs](/etc/x)",
            "[line](code.py#L2-L3) [badline](code.py#L3-L2) [one](code.py#L9) [folder](dir#dir)",
            "[plan](plans/p.md#whatever) [esc](../../outside.md) ![img](target.md#missing-img)",
            "<a href=\"missing2.md\">html</a> text <img src=\"target.md\">",
            "",
            "<div><a href=\"missing3.md\">block</a></div>",
            "",
            "[ref]: missing4.md",
            "[use][ref] `[code](missing5.md)`",
            "[enc](target%20x.md) [angle](<target.md>)",
        ]))
        errors = check["relative_links"](self.root, [doc])
        text = "\n".join(errors)
        for needle in ("doc.md:2: relative link fragment does not resolve: target.md#nope",
                       "doc.md:2: relative link does not resolve: missing.md",
                       "doc.md:2: relative link fragment does not resolve: #nowhere",
                       "doc.md:3: relative link fragment does not resolve: code.py#L3-L2",
                       "doc.md:3: relative link fragment does not resolve: code.py#L9",
                       "doc.md:4: relative link does not resolve: ../../outside.md",
                       "doc.md:4: relative link fragment does not resolve: target.md#missing-img",
                       "doc.md:5: relative link does not resolve: missing2.md",
                       "doc.md:7: relative link does not resolve: missing3.md",
                       "doc.md:10: relative link does not resolve: missing4.md",
                       "doc.md:11: relative link does not resolve: target%20x.md"):
            self.assertIn(needle, text)
        for fine in ("target.md#title", "title-1", "#named", "#old", "L2-L3", "dir#dir", "p.md#whatever", "https://x", "/etc/x",
                     "missing5"):
            self.assertNotIn(fine, text)
        self.assertEqual(self.check["relative_links"](self.root, [self.write(".process/x.txt", "[a](nope)")]), [])
        found, _ = check["files"](self.root)
        self.assertIn("doc.md:2:", "\n".join(check["relative_links"](self.root)))
        self.assertIn(self.root / ".process/doc.md", found)

    def test_recurring_schedules_are_found_in_prose_structured_data_and_python_calls(self):
        check = self.check
        self.assertTrue(check["concrete_cron"]("*/5 * * * *"))
        self.assertTrue(check["concrete_cron"]("@daily"))
        self.assertFalse(check["concrete_cron"]("not a cron"))
        self.assertFalse(check["concrete_cron"](5))
        self.assertEqual(check["directive_rows"]("Run the job\nevery 5 minutes.\n\nAt most every day.\nsend a report daily"),
                         [1, 5])
        self.assertEqual(check["directive_rows"]("Check at most once a week\n"), [])
        self.write(".process/doc.md", "\n".join([
            "Run the gate every two hours.",
            "cron: '0 * * * *'",
            "x loops create --cron '*/5 * * * *' \\",
            "  --name y",
            "{\"cron\": \"@hourly\"}",
            "cron = not-a-cron",
            "ordinary text with a receipt at 10:00",
            "[a](/run/process-kit/every-day-file.md)",
        ]))
        self.write(".process/tool.py", "\n".join([
            '"""Reports daily to the owner."""',
            "import subprocess",
            "CMD = ['x', 'loops', 'create', '--cron', '0 0 * * *']",
            "def f():",
            '    """Run it every day."""',
            "    schedule_task(cron='*/5 * * * *')",
            "    schedule_task('@weekly')",
            "    cron_job('plain text')",
            "    subprocess.run(['x', 'loops', 'create', '--cron', '0 0 * * *'])",
            "    subprocess.run(CMD)",
            "    subprocess.run(['ls'])",
            "    subprocess.run(CMD2)",
        ]))
        self.write(".process/broken.py", "def (:")
        errors = self.check["schedules"](self.root)
        message = "recurring schedule belongs in the harness configuration"
        expected = {".process/doc.md:1:", ".process/doc.md:2:", ".process/doc.md:3:", ".process/doc.md:5:",
                    ".process/tool.py:1:", ".process/tool.py:5:", ".process/tool.py:6:", ".process/tool.py:7:",
                    ".process/tool.py:9:", ".process/tool.py:10:"}
        self.assertEqual({e.rsplit(":", 1)[0] + ":" for e in [x.replace(" " + message, "")
                                                               for x in errors]}, expected)
        self.assertEqual(check["python_schedules"]("def (:"), [])

    def test_portability_terms_checks_exclusions_and_project_identifiers(self):
        check = self.check
        project = self.root / ".process/project.json"
        self.assertEqual(check["portability"](self.root), [])  # no portability key: optional
        self.write(".process/guide.md", "Mentions Acme here\nand ACME again\n")
        self.write(".process/skip/x.md", "acme\n")
        self.write(".process/skipped.md", "acme\n")
        self.write(".process/project/y.md", "acme\n")
        self.write(".process/other.md", "%s and example/widget.git and example/widget-2\n" % self.root)
        project.write_text(json.dumps({"portability": {"terms": ["acme"], "exclude": [".process/skip/", ".process/skipped.md"]},
                                       "repository": {"slug": "example/widget"}}))
        errors = check["portability"](self.root)
        self.assertIn(".process/guide.md:1: project-specific term: acme", errors)
        self.assertIn(".process/guide.md:2: project-specific term: acme", errors)
        self.assertFalse([e for e in errors if "skip" in e or "project/" in e])
        kit = self.root / ".process"
        errors = check["portability"](self.root, kit)
        self.assertIn("other.md:1: project-specific identifier: %s" % self.root, errors)
        self.assertEqual([e for e in errors if "example/widget" in e],
                         ["other.md:1: project-specific identifier: example/widget"])
        bad = {"must be an object": [], "terms must be a list": {"portability": {"terms": "x"}},
               "must hold nonempty strings": {"portability": {"terms": [" "]}},
               "exclude must be a list": {"portability": {"terms": [], "exclude": "x"}},
               "paths under .process/": {"portability": {"terms": [], "exclude": ["docs/a"]}},
               "not a plain path": {"portability": {"terms": [], "exclude": [".process/a/../b"]}},
               "names no folder": {"portability": {"terms": [], "exclude": [".process/nothing/"]}},
               "names no file": {"portability": {"terms": [], "exclude": [".process/nothing.md"]}}}
        for reason, data in bad.items():
            with self.subTest(reason=reason):
                project.write_text(json.dumps(data))
                self.assertIn(reason, check["portability"](self.root, None)[0] if reason != "must be an object"
                              else check["portability"](self.root, kit)[0])
        project.write_text('{"a": 1, "a": 2}')
        self.assertIn("duplicate key: a", check["portability"](self.root)[0])
        project.unlink()
        self.assertEqual(len(check["portability"](self.root)), 1)

    def test_main_reports_every_check_and_installed_kit_checks(self):
        check = self.check
        code, _, err = self.run_main("a", "b")
        self.assertEqual((code, err), (2, check["USAGE"] + "\n"))
        code, _, err = self.run_main(str(self.root / "missing"))
        self.assertEqual(code, 2)
        self.assertIn("repository root is not a directory", err)
        with patch.object(Path, "resolve", side_effect=OSError("boom")):
            code, _, err = self.run_main(str(self.root))
        self.assertEqual((code, "cannot resolve repository root: boom" in err), (2, True))
        code, out, err = self.run_main(str(self.root))
        self.assertEqual(code, 1)
        self.assertIn("expected", err.replace("No such file", "expected"))
        self.write(".github/copilot-instructions.md", check["POINTER"] + "\n")
        for name in check["DEFINITIONS"]:
            self.write(".process/definitions/" + name, "ok")
        self.write("AGENTS.md", "a b\n")
        self.write("CLAUDE.md", "c d\n")
        code, out, err = self.run_main(str(self.root))
        self.assertEqual((code, err, out.splitlines()),
                         (0, "", ["skipped: optional portability terms are absent",
                                  "check-instructions: all checks passed"]))
        (self.root / ".process/project.json").write_text(json.dumps({"portability": {"terms": []}}))
        self.assertEqual(self.run_main(str(self.root))[1], "check-instructions: all checks passed\n")
        scripts = Path(settings.__file__).resolve().parents[1] / "scripts"
        with patch.dict(os.environ, PROCESS_PROJECT_ROOT=str(self.root)), patch.object(sys, "path", [str(scripts)] + sys.path), \
                patch.dict(check["main"].__globals__, __file__=str(self.root / "elsewhere/scripts/x.py")):
            self.assertEqual(self.run_main()[0], 0)

    def test_installed_kit_is_checked_by_its_own_pointer_links_and_portability(self):
        check = self.check
        kit = self.root / "kit"
        for name in check["DEFINITIONS"]:
            self.write("kit/definitions/" + name, "ok")
        self.write("kit/adapters/copilot/copilot-instructions.md", "[bad](nope.md)\n")
        self.write("kit/guide/g.md", "Run it every day.\n")
        self.write("kit/scripts/tool.sh", "x\n")
        self.write("kit/top.md", "fine\n")
        self.write(".github/copilot-instructions.md", check["INSTALLED_POINTER"] + "\n")
        self.write("AGENTS.md", "[also](missing.md)\n")
        self.write("CLAUDE.md", "ok\n")
        (self.root / ".process/journal.allowed-signers").write_text("")
        (self.root / ".process/project.json").write_text(json.dumps({"portability": {"terms": ["fine"]}}))
        errors = check["installed_instructions"](self.root, kit)
        text = "\n".join(errors)
        self.assertIn("adapters/copilot/copilot-instructions.md:1: relative link does not resolve: nope.md", text)
        self.assertIn("guide/g.md:1: recurring schedule belongs in the harness configuration", text)
        self.assertIn("top.md:1: project-specific term: fine", text)
        self.assertIn("AGENTS.md:1: relative link does not resolve: missing.md", text)
        code, _, err = self.run_main(str(self.root))
        self.assertEqual(code, 1)
