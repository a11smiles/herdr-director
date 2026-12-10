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
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
REAL_RUN = subprocess.run


def load():
    with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
        return runpy.run_path(str(SCRIPTS / "manual_ops_audit.py"))


class ManualOpsDetectionTests(unittest.TestCase):
    def setUp(self):
        self.audit = load()

    def found(self, text, file):
        return [tuple(o)[1:] for o in self.audit["occurrences"](text, file)]

    def test_commands_are_found_through_prose_wrapping_fences_continuations_and_quotes(self):
        text = "\n".join([
            "Run `gh issue edit 1 --title x` and",          # 1
            "then gh issue comment 2 in prose that wraps",   # 2
            "across lines; docker ps and docker-compose up.",  # 3
            "",                                              # 4
            "- item gh label create foo",                    # 5
            "```sh",                                         # 6
            "docker run \\",                                 # 7
            "  alpine",                                      # 8
            "gh api -X POST repos/x/y; gh api repos/x/y",    # 9
            "gh api repos/x/y -f a=b",                       # 10
            "gh api repos/x/y -f a=b -X GET",                # 11
            "gh api graphql -f query='mutation { x }'",      # 12
            "gh api repos/x/y --method=delete # comment",    # 13
            "echo 'it\\' ; docker - ",                       # 14
            "echo \"a",                                      # 15
            "gh issue close 3\" && gh issue close 4 &",      # 16
            "gh issue close 5 2>&1",                         # 17
            "x='open",                                       # 18
            "docker ps'",                                    # 19
            "```",                                           # 20
            "~~~",                                           # 21
            "gh pr view 1 --json x",                         # 22
            "~~~",                                           # 23
            "gh project item-add 1",                         # 24
        ])
        expected = [(1, "gh issue edit", 1), (2, "gh issue comment", 1), (3, "docker ps", 1), (3, "docker-compose", 1),
                    (5, "gh label create", 1), (7, "docker run", 1), (9, "gh api", 1), (10, "gh api", 1),
                    (12, "gh api", 1), (13, "gh api", 1), (14, "docker", 1), (16, "gh issue close", 1),
                    (16, "gh issue close", 2), (17, "gh issue close", 1), (19, "docker ps", 1),
                    (24, "gh project item-add", 1)]
        seen = self.found(text, "guide.md")
        self.assertEqual([item for item in seen if item[0] != 15], [item for item in expected if item[0] != 15])
        self.assertNotIn((11, "gh api", 1), seen)
        # a script is not prose: a command broken across lines without a backslash is two lines, neither a command
        self.assertEqual(self.found("gh issue\nedit 4\n", "x.md"), [(1, "gh issue edit", 1)])
        self.assertEqual(self.found("gh issue\nedit 4\n", "x.sh"), [])
        self.assertEqual(self.found("a \\\\\ndocker ps\n", "x.sh"), [(2, "docker ps", 1)])
        self.assertEqual(self.found("echo '\\\ndocker ps'\n", "x.sh"), [(2, "docker ps", 1)])
        self.assertEqual(self.found("```\ngh issue edit 1\n````\ngh issue edit 2\n```\n", "x.md"),
                         [(2, "gh issue edit", 1), (4, "gh issue edit", 1)])

    def test_gh_api_writes_only_through_its_option_tokens(self):
        mutates = self.audit["api_mutates"]
        for arguments, expected in (
                (" repos/x", False), (" -X POST repos/x", True), (" -XPUT repos/x", True), (" -X GET repos/x", False),
                (" --method get repos/x", False), (" -f a=b repos/x", True), (" -F a=b -X GET", False),
                (" --input - repos/x", True), (" --field=a=b", True), (" -H 'X: POST' repos/x", False),
                (" -f query='mutation { a }'", True), (" repos/x?q=-X", False), (" -X 'unterminated", False),
                (" -f", True), (" --method", False), (" --jq .a repos/x", False)):
            with self.subTest(arguments=arguments):
                self.assertIs(mutates(arguments), expected)
        self.assertEqual(self.audit["unquote"]('a\\"b\\n', '"'), 'a"b\\n')
        self.assertEqual(self.audit["unquote"]("a\\nb\\q\\", "$'"), "a\nb\\q\\")
        self.assertEqual(self.audit["unquote"]("a\\n", "'"), "a\\n")
        self.assertEqual(self.audit["shell_tokens"]("a 'b c' d\\ e \"f\\\"g\" ''"), ["a", "b c", "d e", 'f"g', ""])
        self.assertEqual(self.audit["arguments"]("gh api -X POST x | cat", 6), " -X POST x ")
        self.assertEqual(self.audit["arguments"]("gh api -X 'a;b' x # gh api", 6), " -X 'a;b' x ")
        self.assertEqual(self.audit["arguments"]("gh api -X GET gh issue edit", 6), " -X GET ")

    def test_shell_state_reports_open_quotes_comments_and_continuations(self):
        audit = self.audit
        state = audit["shell_state"]
        self.assertEqual(state("echo 'a"), ("'", False))
        self.assertEqual(state('echo "a\\"b"'), (None, False))
        self.assertEqual(state("echo $'a\\'b"), ("$'", False))
        self.assertEqual(state("echo a # it's"), (None, True))
        self.assertEqual(state("echo a#b 'c"), ("'", False))
        self.assertEqual(state("b'", "'"), (None, False))
        self.assertEqual(state("never closes", '"'), ('"', False))
        self.assertEqual(audit["open_quote"]("x 'y"), "'")
        continues = audit["continues"]
        self.assertTrue(continues("run \\", None))
        self.assertFalse(continues("run \\\\", None))
        self.assertFalse(continues("echo 'a \\", None))
        self.assertFalse(continues("echo $'a \\", None))
        self.assertFalse(continues("echo # note \\", None))
        self.assertTrue(continues("prose 'quote \\", None, shell=False))
        self.assertEqual(audit["quoted"]("a 'b' c"), [False, False, True, True, True, False, False])
        self.assertEqual(audit["quoted"]("it's \\x"), [False] * 5 + [True, True])
        self.assertEqual(audit["line_of"](audit["Unit"]("a b", [(0, 5), (2, 6)], 5, 6), 3), 6)
        self.assertEqual(audit["is_markdown"]("A.MARKDOWN"), True)
        self.assertEqual(audit["read_text"](__file__)[:6], "import")
        with tempfile.NamedTemporaryFile() as binary:
            binary.write(b"\xff\xfe")
            binary.flush()
            self.assertIsNone(audit["read_text"](binary.name))


class ManualOpsAuditCommandTests(unittest.TestCase):
    def setUp(self):
        self.audit = load()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        for argv in (["init", "-q"], ["config", "user.email", "t@example.test"], ["config", "user.name", "T"]):
            subprocess.run(["git", *argv], cwd=self.root, check=True)
        self.write("docs/guide.md", "- Run scripts/tool.sh with demo\n- Run `gh issue edit 1` by hand.\n")
        self.write("docs/clean.md", "Nothing here\n")
        self.write("docs/bin.dat", b"\xff\x00")
        self.write("scripts/tool.sh", "#!/bin/sh\n")
        (self.root / ".claude/skills/demo").mkdir(parents=True)
        self.write(".process/project.json", json.dumps({"repository": {"slug": "example/project"}}))
        self.entry = {"file": "docs/guide.md", "line": 2, "command": "gh issue edit", "ordinal": 1, "task": 7,
                      "op": "edit-issue"}
        self.config({"folders": ["docs"], "covered": [self.entry]})
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)
        subprocess.run(["git", "commit", "-qm", "base"], cwd=self.root, check=True)
        self.head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.root, text=True, capture_output=True,
                                   check=True).stdout.strip()
        self.issues = {7: {"state": "OPEN", "issueType": {"name": "Task"}, "body": "docs/guide.md op:edit-issue"}}

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
        return path

    def config(self, data, relocated=False):
        name = ".process-records/notes/manual-ops.json" if relocated else ".process/project/manual-ops.json"
        self.write(name, json.dumps(data))

    def gh(self, args, **options):
        number = int(args[3])
        if number not in self.issues:
            return subprocess.CompletedProcess(args, 1, "", "not found")
        return subprocess.CompletedProcess(args, 0, json.dumps(self.issues[number]), "")

    def invoke(self, *argv):
        def run(args, *a, **k):
            return self.gh(args) if args[0] == "gh" else REAL_RUN(args, *a, **k)
        out, err = io.StringIO(), io.StringIO()
        with patch.object(subprocess, "run", run), contextlib.redirect_stderr(err):
            code = self.audit["main"](list(argv), out)
        return code, out.getvalue(), err.getvalue()

    def test_scan_lists_each_occurrence_with_its_cover_stale_entries_and_binary_files(self):
        code, out, _ = self.invoke("scan", "--root", str(self.root))
        self.assertEqual((code, out.splitlines()), (0, [
            "docs/bin.dat: binary, not scanned", "docs/guide.md:2: gh issue edit covered by #7",
            "2 files scanned, 1 binary not scanned, 1 occurrences, 1 covered, 0 not covered, 0 stale"]))
        self.write("docs/guide.md", "Run `gh issue edit 1 && gh issue edit 2` by hand.\n")
        self.config({"folders": ["docs"], "covered": [self.entry, dict(self.entry, line=1, ordinal=2, task=8)]},
                    relocated=True)
        code, out, _ = self.invoke("scan", "--root", str(self.root))
        self.assertEqual(code, 1)
        self.assertEqual(out.splitlines()[1:], [
            "docs/guide.md:1: gh issue edit NOT COVERED", "docs/guide.md:1: gh issue edit [2] covered by #8",
            "stale: docs/guide.md:2: gh issue edit [1] (task #7) matches no occurrence",
            "2 files scanned, 1 binary not scanned, 2 occurrences, 1 covered, 1 not covered, 1 stale"])
        self.config({"folders": ["docs"], "covered": [dict(self.entry, line=1)]}, relocated=True)
        self.write("docs/guide.md", "Run `gh issue edit 1` by hand.\n")
        self.issues[7]["state"] = "closed"
        code, out, _ = self.invoke("scan", "--root", str(self.root), "--gh")
        self.assertEqual((code, "docs/guide.md:1: gh issue edit task #7 does not cover op:edit-issue at docs/guide.md"
                          in out), (1, True))
        self.issues[7]["state"] = "OPEN"
        self.issues[7]["issueType"] = "Task"
        self.assertEqual(self.invoke("scan", "--root", str(self.root), "--gh")[0], 0)
        self.assertEqual(self.invoke("scan", "--root", str(self.root), "--gh")[1].count("covered by #7"), 1)
        del self.issues[7]
        self.assertIn("task #7 can't be read", self.invoke("scan", "--root", str(self.root), "--gh")[1])

    def test_configuration_and_root_problems_exit_two_with_a_refusal(self):
        usage = self.audit["USAGE"]
        for argv, message in (([], usage), (["other"], usage), (["scan", "extra"], usage), (["scan", "--bad"], usage),
                              (["scan", "--root"], usage), (["checklist"], usage), (["checklist", "a", "b"], usage),
                              (["scan", "--root", tempfile.gettempdir() + "/not-a-repository"], "is not a git work tree")):
            with self.subTest(argv=argv):
                code, _, err = self.invoke(*argv)
                self.assertEqual(code, 2)
                self.assertIn(message, err)
        bad = {"is not a dict": [], "folders": {"folders": [], "covered": []},
               "needs exactly file": {"folders": ["docs"], "covered": [{"file": "a"}]},
               "line must be a positive integer": {"folders": ["docs"], "covered": [dict(self.entry, line=0)]},
               "task must be a positive integer": {"folders": ["docs"], "covered": [dict(self.entry, task=True)]},
               "lowercase hyphenated slug": {"folders": ["docs"], "covered": [dict(self.entry, op="Bad_Op")]},
               "not an entry": {"folders": ["docs"], "covered": ["x"]}}
        for reason, data in bad.items():
            with self.subTest(reason=reason):
                self.config(data)
                code, _, err = self.invoke("scan", "--root", str(self.root))
                self.assertEqual(code, 2)
                self.assertIn("manual-ops-audit: ", err)
        (self.root / ".process/project/manual-ops.json").write_text("{")
        self.assertEqual(self.invoke("scan", "--root", str(self.root))[0], 2)
        (self.root / ".process/project/manual-ops.json").unlink()
        self.assertEqual(self.invoke("scan", "--root", str(self.root))[0], 2)
        self.config({"folders": ["/abs"], "covered": []})
        self.assertIn("unsupported inventory folder: /abs", self.invoke("scan", "--root", str(self.root))[2])
        self.config({"folders": ["a/../b"], "covered": []})
        self.assertEqual(self.invoke("scan", "--root", str(self.root))[0], 2)
        (self.root / ".process/project.json").unlink()
        self.config({"folders": ["docs"], "covered": [self.entry]})
        code, _, err = self.invoke("scan", "--root", str(self.root), "--gh")
        self.assertEqual((code, "has no repository.slug" in err), (2, True))

    def test_checklist_rows_are_validated_against_the_tree_the_scan_and_the_train(self):
        base = [
            "- [ ] `docs/guide.md` (2 lines)",
            "- [ ] `docs/guide.md:1` - Run tool - script: `scripts/tool.sh` (skill `demo`)",
            "- [ ] `docs/guide.md:2` - Edit issue - follow-up: #7 `op:edit-issue`",
            "- [ ] `docs/clean.md` (1 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`",
            "- [ ] `docs/bin.dat` (binary, not scanned) - no manual step - checked by `.process/scripts/manual-ops-audit`",
            "Not a row", "",
        ]
        path = self.root / "list.md"

        def check(replace=None, *extra, lines=None, config=None):
            rows = list(base if lines is None else lines)
            for index, text in (replace or {}).items():
                rows[index] = text
            path.write_text("\n".join(rows) + "\n")
            if config is not None:
                self.config(config)
            return self.invoke("checklist", str(path), "--root", str(self.root), *extra)

        code, out, _ = check()
        self.assertEqual((code, out), (0, "checklist: 5 rows, 0 failed\n"))
        sha = self.head
        self.assertEqual(check({0: "- [x] `docs/guide.md` (2 lines) merged: " + sha}, "--train", "HEAD")[0], 0)
        cases = [
            ({0: "- [ ] `docs/guide.md` (3 lines)"}, "checklist:1: docs/guide.md holds 2 lines, not 3 lines"),
            ({0: "- [ ] `docs/other.md` (2 lines)"}, "checklist:1: docs/other.md is not a tracked file of docs"),
            ({3: "- [ ] `docs/clean.md` (1 lines) - no manual step - checked by `bad`"},
             "checklist:4: a file with no manual step is checked by `.process/scripts/manual-ops-audit`"),
            ({0: "- [x] `docs/guide.md` (2 lines)"}, "checklist:1: checked without a merged change"),
            ({0: "- [x] `docs/guide.md` (2 lines) merged: " + "0" * 40}, "checklist:1: checked without a merged change on HEAD"),
            ({2: "- [ ] `docs/guide.md:2` is wrong"}, "checklist:3: malformed row: expected"),
            ({2: "- [ ] `docs/guide.md:9` - Edit - follow-up: #7 `op:edit-issue`"},
             "checklist:3: line 9 is past the end of docs/guide.md (2 lines)"),
            ({2: "- [ ] `docs/none.md:1` - Edit - follow-up: #7 `op:edit-issue`"},
             "checklist:3: docs/none.md is not a scanned text file"),
            ({2: "- [ ] `docs/guide.md:2` - Edit - follow-up: #7 `op:Bad`"},
             "checklist:3: operation identifier op:Bad is malformed"),
            ({2: "- [ ] `docs/guide.md:2` - Edit - follow-up: #0 `op:edit-issue`"},
             "checklist:3: task number must be a positive integer"),
            ({1: "- [ ] `docs/guide.md:1` - Run - script: `scripts/none.sh` (skill `demo`)"},
             "checklist:2: script scripts/none.sh does not exist"),
            ({1: "- [ ] `docs/guide.md:1` - Run - script: `../x` (skill `demo`)"},
             "checklist:2: script ../x does not exist"),
            ({1: "- [ ] `docs/guide.md:1` - Run - script: `scripts/tool.sh` (skill `nope`)"},
             "checklist:2: skill nope does not exist"),
            ({1: "- [ ] `docs/guide.md:2` - Run - script: `scripts/tool.sh` (skill `demo`)"},
             "checklist:2: line 2 of docs/guide.md does not name scripts/tool.sh"),
            ({1: "- [x] `docs/guide.md:1` - Run - script: `scripts/tool.sh` (skill `demo`) merged: " + "0" * 40},
             "checklist:2: checked without a merged change on HEAD"),
        ]
        for replace, message in cases:
            with self.subTest(message=message):
                extra = ("--train", "HEAD") if "on HEAD" in message else ()
                code, out, _ = check(replace, *extra)
                self.assertEqual(code, 1)
                self.assertIn(message, out)
        self.write("docs/guide.md", "- Run scripts/tool.sh\n- Run `gh issue edit 1` by hand.\n")
        self.assertIn("line 1 of docs/guide.md does not name the skill demo", check()[1])
        self.write("docs/guide.md", "- Run scripts/tool.sh with demo\n- Run `gh issue edit 1` by hand.\n")
        structure = {
            "has 0 file boxes, expected exactly one": ({0: "Not a row"}, None),
            "docs/clean.md says no manual step but has rows": ({6: "- [ ] `docs/clean.md:1` - x - follow-up: #7 `op:foo`"},
                                                                None),
            "docs/guide.md has no instruction row and isn't marked no manual step": ({1: "x", 2: "y"}, None),
            "is not covered by a configuration entry": ({}, {"folders": ["docs"], "covered": []}),
            "has no follow-up row with #7 op:edit-issue": ({2: "- [ ] `docs/guide.md:2` - Edit - follow-up: #7 `op:other`"}, None),
        }
        for message, (replace, config) in structure.items():
            with self.subTest(message=message):
                code, out, _ = check(replace, config=config or {"folders": ["docs"], "covered": [self.entry]})
                self.assertEqual(code, 1)
                self.assertIn(message, out)
        self.config({"folders": ["docs"], "covered": [self.entry]})
        quiet = base[:3] + ["- [ ] `docs/clean.md` (1 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`"]
        self.write("docs/clean.md", "Run `docker ps` here\n")
        self.assertIn("docs/clean.md says no manual step but has a scan match", check(lines=quiet)[1])
        self.write("docs/clean.md", "Nothing here\n")
        code, out, _ = check(None, "--gh")
        self.assertEqual(code, 0)
        self.issues[7]["body"] = "other"
        self.assertIn("task #7 does not cover op:edit-issue at docs/guide.md", check(None, "--gh")[1])
        code, _, err = self.invoke("checklist", str(self.root / "missing.md"), "--root", str(self.root))
        self.assertEqual((code, "manual-ops-audit:" in err), (2, True))
        self.assertEqual(self.audit["merged_problem"](str(self.root), False, "", None), None)

    def test_installed_kit_paths_resolve_only_to_files_the_release_manifest_lists(self):
        audit = self.audit
        for path, expected in (("/run/process-kit/roles/a.md", "roles/a.md"), ("$HOME/.process/scripts/x", "scripts/x"),
                               ("/run/process-kit/", None), ("/run/process-kit/a/../b", None), ("docs/a", None)):
            self.assertEqual(audit["installed_name"](path), expected)
        kit = self.root / "kit"
        for name in ("roles/a.md", "scripts/tool", "scripts/data.txt"):
            self.write("kit/" + name, "x")
        (kit / "scripts/tool").chmod(0o755)
        manifest = {"files": {"roles/a.md": {"mode": 0o644}, "scripts/tool": {"mode": 0o755},
                              "scripts/data.txt": {"mode": 0o644}, "roles/ghost.md": {"mode": 0o644}}}
        self.write("kit/release-manifest.json", json.dumps(manifest))
        with patch.dict(audit["installed_file"].__globals__, KIT=kit):
            audit["installed_files"].cache_clear()
            self.addCleanup(audit["installed_files"].cache_clear)
            self.assertEqual(audit["installed_file"]("scripts/tool", True), kit / "scripts/tool")
            self.assertIsNone(audit["installed_file"]("scripts/data.txt", True))
            self.assertIsNone(audit["installed_file"]("scripts/unlisted"))
            self.assertEqual(audit["script_names"](str(self.root), "/run/process-kit/scripts/tool"),
                             ["/run/process-kit/scripts/tool", "$HOME/.process/scripts/tool"])
            self.assertEqual(audit["script_names"](str(self.root), "/run/process-kit/scripts/data.txt"), [])
            self.assertEqual(audit["script_names"](str(self.root), "scripts/tool.sh"), ["scripts/tool.sh"])
            self.assertEqual(audit["script_names"](str(self.root), "~/x"), [])
            with self.assertRaises(audit["Refused"]) as refusal:
                audit["inventory"](str(self.root), ["/run/process-kit/roles"])
            self.assertIn("missing or invalid installed inventory file: /run/process-kit/roles/ghost.md",
                          str(refusal.exception))
            (kit / "release-manifest.json").write_text("[")
            audit["installed_files"].cache_clear()
            with self.assertRaises(audit["Refused"]):
                audit["installed_files"]()
            (kit / "release-manifest.json").write_text(json.dumps({"files": []}))
            audit["installed_files"].cache_clear()
            with self.assertRaises(audit["Refused"]):
                audit["installed_files"]()
