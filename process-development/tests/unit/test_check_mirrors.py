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

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"


class CheckMirrorsTests(unittest.TestCase):
    def setUp(self):
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.cm = runpy.run_path(str(SCRIPTS / "check_mirrors.py"))
        self.Usage = self.cm["UsageError"]
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        (self.root / ".process").mkdir()

    def project(self, **mirrors):
        (self.root / ".process/project.json").write_text(json.dumps({"mirrors": mirrors} if mirrors is not None else {}))

    def write(self, path, text):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.cm["main"](list(argv) + [str(self.root)] if not any(a == "NOROOT" for a in argv)
                                   else [a for a in argv if a != "NOROOT"])
        return code, out.getvalue(), err.getvalue()

    def test_pairs_compare_normalized_bodies_and_report_diffs_and_missing_mirrors(self):
        self.project(pairs=[{"source": "agents/{name}.md", "mirror": "claude/{name}.md", "compare": "front-matter"},
                            {"source": "one.md", "mirror": "two.md", "compare": "title"}],
                     placeholders={"home": "/home/x"}, substitutions="subs.json")
        self.write("subs.json", json.dumps({"substitutions": [
            {"id": "agent", "forms": ["Codex", "Claude"]}, {"id": "home", "forms": ["${home}/f"]},
            {"id": "num", "forms": ["v[0-9]+"], "regex": True, "token": "<ver>"}]}))
        self.write("agents/a.md", "---\nname: a\n---\nCodex works at /home/x/f.  It is v12.\n\n- item   one\n")
        self.write("claude/a.md", "---\nname: other\n---\nClaude   works at <home>. It is v3.\n\n- item one\n")
        self.write("agents/b.md", "body one\n")
        self.write("claude/b.md", "body two\n")
        self.write("agents/c.md", "only source\n")
        self.write("claude/d.md", "only mirror\n")
        self.write("one.md", "Title one\nsame text\n")
        self.write("two.md", "Different title\nsame text\n")
        code, out, err = self.main()
        self.assertEqual((code, err), (1, ""))
        lines = out.splitlines()
        self.assertIn("DIFF agents/b.md <-> claude/b.md", lines)
        self.assertIn("-body one", lines)
        self.assertIn("+body two", lines)
        self.assertIn("MISSING claude/c.md (mirror of agents/c.md)", lines)
        self.assertIn("MISSING agents/d.md (mirror of claude/d.md)", lines)
        self.assertFalse([l for l in lines if "agents/a.md" in l or "one.md" in l])
        self.assertEqual(lines[-1], "check-mirrors: 5 pairs, 3 not equivalent")
        self.write("agents/b.md", "body two\n")
        self.write("agents/c.md", "x")
        self.write("claude/c.md", "x")
        self.write("agents/d.md", "y")
        self.write("claude/d.md", "y")
        self.assertEqual(self.main(), (0, "check-mirrors: 5 pairs, all equivalent\n", ""))

    def test_project_without_mirror_pairs_or_with_bad_settings_exits_zero_or_two_with_one_line(self):
        (self.root / ".process/project.json").write_text("{}")
        self.assertEqual(self.main(), (0, 'check-mirrors: skipped mirrors: .process/project.json has no "mirrors" key\n', ""))
        self.project()
        self.assertEqual(self.main()[1], 'check-mirrors: skipped mirrors.pairs: "mirrors" has no "pairs"\n')
        self.project(pairs=[])
        self.assertEqual(self.main()[1], 'check-mirrors: skipped mirrors.pairs: "mirrors.pairs" is empty\n')
        pair = {"source": "a.md", "mirror": "b.md", "compare": "title"}
        self.write("a.md", "t\nx")
        self.write("b.md", "t\nx")
        self.project(pairs=[pair])
        self.assertIn("skipped substitutions: no --substitutions option", self.main()[1])
        bad = [
            ({"pairs": 3}, '"mirrors.pairs" must be a list'),
            ({"pairs": [3]}, '"mirrors.pairs[0]" must be an object'),
            ({"pairs": [dict(pair, source="/abs")]}, "must be a non-empty relative path without .."),
            ({"pairs": [dict(pair, mirror="../up")]}, "mirrors.pairs[0].mirror"),
            ({"pairs": [dict(pair, source="x/{name}.md")]}, "must both have {name}, or neither"),
            ({"pairs": [dict(pair, source="x{name}.md", mirror="y/{name}.md")]}, "must have one {name} after a folder name"),
            ({"pairs": [dict(pair, source="x/{name}", mirror="y/{name}")]}, "must have one {name}"),
            ({"pairs": [dict(pair, source="x/{name}/{name}.md", mirror="y/{name}.md")]}, "must have one {name}"),
            ({"pairs": [dict(pair, compare="whole")]}, "compare\" must be one of front-matter, title"),
            ({"pairs": [pair], "placeholders": []}, '"mirrors.placeholders" must be an object'),
            ({"pairs": [pair], "placeholders": {"transcript-folder": "x"}}, "is derived from the repository path"),
            ({"pairs": [pair], "placeholders": {"1bad": "x"}}, "must be a letter then letters"),
            ({"pairs": [pair], "placeholders": {"ok": ""}}, "must be a non-empty string"),
            ({"pairs": [pair], "substitutions": "../x"}, '"mirrors.substitutions" must be'),
            ({"pairs": [pair], "substitutions": "missing.json"}, "can't use substitutions file"),
        ]
        for mirrors, text in bad:
            with self.subTest(text=text):
                self.project(**mirrors)
                code, out, err = self.main()
                self.assertEqual(code, 2)
                self.assertIn(text, err)
        (self.root / ".process/project.json").write_text('{"mirrors": 3}')
        self.assertIn('"mirrors" must be an object', self.main()[2])
        for content in ("{", "[]"):
            (self.root / ".process/project.json").write_text(content)
            self.assertEqual(self.main()[0], 2)

    def test_arguments_and_substitution_files_are_validated(self):
        self.project(pairs=[{"source": "a.md", "mirror": "b.md", "compare": "title"}])
        self.write("a.md", "t\nCodex")
        self.write("b.md", "t\n<agent>")
        for argv, text in ((["--bogus"], "unknown option --bogus"), (["--substitutions"], "unknown option --substitutions"),
                           ([str(self.root), str(self.root)], "give at most one repository root"),
                           ([str(self.root / "nowhere")], "isn't a directory")):
            with self.subTest(argv=argv):
                code, out, err = self.main("NOROOT", *argv)
                self.assertEqual(code, 2)
                self.assertIn(text, err)
                self.assertTrue(err.rstrip().endswith(self.cm["USAGE"]))
        subs = self.root / "s.json"
        for content, text in (
                ('{"substitutions": [{"id": "agent", "forms": []}]}', 'needs "forms"'),
                ('{"substitutions": [{"id": "agent", "forms": ["a"], "files": "x"}]}', 'needs "files"'),
                ('{"substitutions": [{"id": "agent", "forms": ["${nope}"]}]}', "does not define"),
                ('{"substitutions": [{"id": "a", "forms": ["("], "regex": true}]}', "can't use substitutions file"),
                ('{"substitutions": [{"id": "a", "forms": ["(x)"], "regex": true, "token": "\\\\2"}]}', "invalid group"),
                ('{"moved": 3}', '"moved" in'),
                ('{"moved": "t.json"}', "points to another moved file"),
                ('[]', "can't use substitutions file")):
            with self.subTest(content=content):
                subs.write_text(content)
                (self.root / "t.json").write_text('{"moved": "u.json"}')
                code, out, err = self.main("--substitutions", str(subs))
                self.assertEqual(code, 2)
                self.assertIn(text, err)
        subs.write_text('{"moved": "t.json"}')
        (self.root / "t.json").write_text(json.dumps({"substitutions": [{"id": "agent", "forms": ["Codex"],
                                                                         "files": ["a.md"]}]}))
        self.assertEqual(self.main("--substitutions", str(subs))[0], 0)
        subs.write_text('{"moved": "@process"}')
        code, out, err = self.main("--substitutions", str(subs))
        self.assertEqual(code, 2)
        self.assertIn('which "mirrors.placeholders" in .process/project.json does not define', err)

    def test_root_discovery_links_and_the_derived_transcript_folder(self):
        cm = self.cm
        base = os.path.realpath(self.root)
        self.assertEqual(cm["transcript_folder"](str(self.root)), base.replace("/", "-").replace(".", "-"))
        main = self.root / "main"
        (main / ".git/worktrees/w").mkdir(parents=True)
        linked = self.root / "linked"
        linked.mkdir()
        (linked / ".git").write_text("gitdir: %s\n" % (main / ".git/worktrees/w"))
        (main / ".git/worktrees/w/gitdir").write_text(str(linked / ".git") + "\n")
        self.assertEqual(cm["repository_path"](str(linked)), os.path.realpath(main))
        (main / ".git/worktrees/w/gitdir").write_text(str(main / "other") + "\n")
        self.assertEqual(cm["repository_path"](str(linked)), os.path.realpath(linked))
        (linked / ".git").write_text("gitdir: %s\n" % (main / "plain"))
        self.assertEqual(cm["repository_path"](str(linked)), os.path.realpath(linked))
        (linked / ".git").write_text("not a pointer\n")
        self.assertEqual(cm["repository_path"](str(linked)), os.path.realpath(linked))
        (linked / ".git").unlink()
        self.assertEqual(cm["repository_path"](str(linked)), os.path.realpath(linked))
        outside = self.root / "outside"
        outside.mkdir()
        (self.root / "link").symlink_to(outside)
        for path in ("../escape", "link/x"):
            with self.subTest(path=path), self.assertRaises(self.Usage):
                cm["checked_path"](str(self.root), path)
        self.assertEqual(cm["checked_path"](str(self.root), "ok/file"), os.path.join(base, "ok/file"))
        self.assertEqual(cm["body"]("---\nfm\n---\ntext", "front-matter"), "text")
        self.assertEqual(cm["body"]("---\nunclosed", "front-matter"), "---\nunclosed")
        self.assertEqual(cm["body"]("one line", "title"), "")
        self.assertEqual(cm["display_lines"]("One. Two!\n\nThree"), ["One.", "Two!", "Three"])
