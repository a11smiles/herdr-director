import collections
import contextlib
import datetime
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
HEAD = "a" * 40
BASE = "b" * 40


class QaMatrixCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name).resolve()
        (self.tmp / "root").mkdir()
        with patch.dict(os.environ, PROCESS_PROJECT_ROOT=str(self.tmp / "root")), \
                patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.matrix = runpy.run_path(str(SCRIPTS / "qa-matrix.py"))
        self.globals = self.matrix["run_matrix"].__globals__
        self.Failure = self.matrix["Failure"]

    def patched(self, **values):
        context = patch.dict(self.globals, values)
        context.start()
        self.addCleanup(context.stop)

    def private_folder(self, name="run"):
        path = self.tmp / name
        path.mkdir(mode=0o700)
        path.chmod(0o700)
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, descriptor)
        return descriptor, str(path)


class QaMatrixRowRuleTests(QaMatrixCase):
    def test_matrix_entries_are_checked_field_by_field_and_expanded_into_playwright_rows(self):
        m = self.matrix
        good = {"id": "unit", "command": ["x", "<pr number>"]}
        for entry, expected in (
                (good, None), ("x", "must be an object"), (dict(good, extra=1), "unknown field extra"),
                (dict(good, id="Bad"), "id must match"), (dict(good, id=3), "id must match"),
                (dict(good, command=[]), "command must be a non-empty list"), (dict(good, command=["a\0"]), "no NUL"),
                (dict(good, command=["a", ""]), "non-empty strings"), (dict(good, cwd="/abs"), "cwd must be a relative"),
                (dict(good, cwd="a/../b"), "cwd must be a relative"), (dict(good, cwd="sub"), None),
                (dict(good, heavy="yes"), "heavy must be true or false"), (dict(good, heavy=True), None),
                (dict(good, note=""), "note must be a non-empty string"), (dict(good, note="n"), None),
                (dict(good, failures={"parser": "p"}), "failures must be an object"),
                (dict(good, failures={"parser": "p", "path": "x"}), None),
                (dict(good, stream=""), "stream must be a non-empty string"), (dict(good, stream="s"), None),
                (dict(good, note="bad\udc80"), "must be UTF-8 text")):
            with self.subTest(entry=entry):
                problem = m["entry_problem"](entry, [])
                if expected is None:
                    self.assertIsNone(problem)
                else:
                    self.assertIn(expected, problem)
        self.assertEqual(m["entry_problem"](good, ["unit"]), "id unit is a duplicate")
        self.assertFalse(m["failures_shape"]({"parser": "p", "path": 3}))
        self.assertTrue(m["relative_folder"]("a/b"))
        self.assertFalse(m["relative_folder"](""))
        rows = {"matrix": [{"id": "pw", "command": ["t"], "failures": {"parser": "playwright-json", "path": "pw.playwright.json"}},
                           {"id": "plain", "command": ["t"]}],
                "codex": {"splitRows": {"pw": {"manifest": "MANIFEST"}}}}
        checked = m["read_matrix"](rows, "at the head")
        self.assertEqual([entry.get("reportVariable") for entry in checked], ["MANIFEST", None])
        rows["codex"] = {}
        self.assertEqual(m["read_matrix"](rows, "at the head")[0]["reportVariable"], "PLAYWRIGHT_JSON_OUTPUT_FILE")
        rows["codex"] = {"splitRows": {"pw": {"manifest": "1 bad"}}}
        for project, message in ((rows, "invalid Playwright manifest environment variable for pw"),
                                 ({"matrix": []}, "matrix must be a non-empty list"),
                                 ({"matrix": [{"id": "a", "command": ["x"]}, {"id": "a", "command": ["x"]}]},
                                  "matrix entry 2: id a is a duplicate"),
                                 ({"matrix": [{"offlineScript": 3}], "streamTests": {"command": ["p"]}},
                                  "offlineScript must name a package script")):
            with self.subTest(message=message), self.assertRaises(self.Failure) as refusal:
                m["read_matrix"](project, "at the base " + BASE)
            self.assertIn(message, str(refusal.exception))
        expanded = m["read_matrix"]({"matrix": [{"id": "s", "stream": "one"}, {"id": "o", "offlineScript": "check"}],
                                     "streamTests": {"command": ["run"]}}, "at the head")
        self.assertEqual([entry["command"] for entry in expanded],
                         [["run", "one"], ["@process/scripts/pnpm-offline-check", "check"]])

    def test_project_files_and_exemption_tables_are_read_with_their_refusals(self):
        m = self.matrix
        clone = self.tmp / "clone"
        (clone / ".process").mkdir(parents=True)
        project = clone / ".process/project.json"
        project.write_text('{"matrix": []}')
        self.assertEqual(m["read_project"](str(clone)), {"matrix": []})
        for text, message in (("{", "is not JSON"), ("[]", "is not a JSON object"),
                              ('{"a": 1, "a": 2}', "repeats the key a")):
            project.write_text(text)
            with self.assertRaises(self.Failure) as refusal:
                m["read_project"](str(clone))
            self.assertIn(message, str(refusal.exception))
        project.unlink()
        with self.assertRaises(self.Failure) as refusal:
            m["read_project"](str(clone))
        self.assertIn("can't be read: No such file or directory", str(refusal.exception))
        project.mkdir()
        with self.assertRaises(self.Failure) as refusal:
            m["read_project"](str(clone))
        self.assertIn("Is a directory", str(refusal.exception))
        project.rmdir()
        os.mkfifo(project)
        with self.assertRaises(self.Failure) as refusal:
            m["read_project"](str(clone))
        self.assertIn("not a regular file", str(refusal.exception))
        self.assertEqual(m["read_exemptions"](str(clone), ["a"]), {})
        table = ("| Row | Ruling | Until | Why |\n| --- | --- | --- | --- |\n| `a` | waived | 2027 | slow |\n"
                 "text\n| b | ok | soon | fine |\n")
        exemptions = clone / ".process-records/notes/qa-matrix-exemptions.md"
        exemptions.parent.mkdir(parents=True)
        exemptions.write_text(table)
        self.assertEqual(m["read_exemptions"](str(clone), ["a", "b"]),
                         {"a": "waived, until 2027 (slow)", "b": "ok, until soon (fine)"})
        for text, message in ((table + "| c | x | y | z |\n", "c is not a matrix id"),
                              (table + "| a | x | y | z |\n", "a is exempted twice"),
                              (table + "| a | x |\n", "needs 4 non-empty cells")):
            exemptions.write_text(text)
            with self.assertRaises(self.Failure) as refusal:
                m["read_exemptions"](str(clone), ["a", "b"])
            self.assertIn(message, str(refusal.exception))
        exemptions.unlink()
        legacy = clone / ".process/project/qa-matrix-exemptions.md"
        legacy.parent.mkdir()
        legacy.write_text(table)
        self.assertEqual(sorted(m["read_exemptions"](str(clone), ["a", "b"])), ["a", "b"])
        legacy.unlink()
        legacy.mkdir()
        with self.assertRaises(self.Failure):
            m["read_exemptions"](str(clone), ["a"])

    def test_adapter_options_row_commands_and_fixture_contracts_are_validated_before_any_row_runs(self):
        m = self.matrix
        self.assertEqual(m["take_options"](["12"]), ([], ["12"]))
        self.assertEqual(m["take_options"](["--pool", "codex", "--worker-metadata", "/w", "7"]),
                         ([("--pool", "codex"), ("--worker-metadata", "/w")], ["7"]))
        self.assertEqual(m["take_options"](["--pool"]), (None, m["USAGE"]))
        self.assertEqual(m["take_options"](["--ref", "--pool", "a", "--pool", "b"]), (None, m["REF_USAGE"]))
        self.assertEqual(m["take_options"](["--pool", "Bad Pool"])[1], "qa-matrix: --pool must be codex or a session pool name")
        self.assertEqual(m["take_options"](["--repository-metadata", "rel"])[1],
                         "qa-matrix: --repository-metadata must be an absolute path")
        env = {m["OPTIONS_VARIABLE"]: json.dumps([["--pool", "codex"], ["--worker-metadata", "/w"]])}
        self.assertEqual(m["adapter_options"]("provision", env), ["--pool", "codex", "--worker-metadata", "/w"])
        self.assertEqual(m["adapter_options"]("drop", env), ["--pool", "codex"])
        self.assertEqual(m["adapter_options"]("drop", None), [])
        root = self.tmp / "root"
        (root / ".process").mkdir()
        (root / ".process/project.json").write_text(json.dumps(
            {"matrixFixture": {"optionVariables": {"--pool": "POOL", "--other": "X", "--worker-metadata": 3}}}))
        self.patched(ROOT=str(root))
        self.assertEqual(m["option_variables"](), {"--pool": "POOL"})
        self.assertEqual(m["pooled_environment"](dict(env, KEEP="1")), {**env, "KEEP": "1", "POOL": "codex"})
        self.assertIsNone(m["pooled_environment"]({}))
        (root / ".process/project.json").write_text("{}")
        self.assertEqual(m["option_variables"](), {})
        self.assertIsNone(m["pooled_environment"](env))
        entry = {"id": "r", "command": ["x", "<pr number>", "<pr number>"]}
        self.assertEqual(m["row_command"](entry, "9"), ["x", "9", "9"])
        self.assertEqual(m["row_command"](entry, None), entry["command"])
        self.assertEqual(m["unrun_result"](entry, True, "dirty", "9"), "BLOCKED: dirty")
        self.assertEqual(m["unrun_result"](entry, False, "dirty", None), "BLOCKED: needs a PR number")
        self.assertIsNone(m["unrun_result"](entry, False, "dirty", "9"))
        self.assertEqual(m["dirty_reason"](entry, "FAIL"), "fixture may be dirty after r (FAIL)")
        self.assertIsNone(m["dirty_reason"](entry, "PASS"))
        self.assertEqual(m["with_exemption"](entry, "FAIL", {"r": "waived"}), "FAIL; EXEMPT: waived")
        self.assertEqual(m["with_exemption"](entry, "FAIL", {}), "FAIL")
        self.assertEqual(m["fixture_span"](None, [entry]), (set(), -1))
        self.assertEqual(m["fixture_span"]({"rows": ["b"]}, [entry, {"id": "b"}, {"id": "c"}]), ({"b"}, 1))
        self.assertEqual(m["chosen_rows"]([entry, {"id": "b"}], None), [entry, {"id": "b"}])
        self.assertEqual(m["chosen_rows"]([entry, {"id": "b"}], (HEAD, ["b"])), [{"id": "b"}])
        with self.assertRaises(self.Failure):
            m["chosen_rows"]([entry], (HEAD, ["zz"]))
        self.assertEqual(m["ref_arguments"](["--ref", HEAD, "--rows", "a,b"]), (HEAD, ["a", "b"]))
        for args in (["--ref", "short", "--rows", "a"], ["--ref", HEAD, "--rows", "A"], ["--ref", HEAD], ["--ref", HEAD, "--rows", "a,"]):
            self.assertIsNone(m["ref_arguments"](args))
        with patch.object(sys, "stderr", io.StringIO()) as err:
            m["print_note"](dict(entry, note="careful"))
            m["print_note"](entry)
        self.assertEqual(err.getvalue(), "qa-matrix: r: careful\n")
        clone = self.tmp / "fixture-clone"
        (clone / "tools").mkdir(parents=True)
        (clone / "tools/fix.py").write_text("pass\n")
        entries = [{"id": "a"}, {"id": "b"}]
        self.assertIsNone(m["read_fixture"]({}, entries, str(clone)))
        contract = {"rows": ["a"], "projectScript": "tools/fix.py"}
        self.assertEqual(m["read_fixture"]({"matrixFixture": contract}, entries, str(clone)), contract)
        for bad, message in (({"rows": ["a"]}, "needs rows and projectScript"), ([], "needs rows and projectScript"),
                             (dict(contract, runDirectoryVariable="1x"), "must name an environment variable"),
                             (dict(contract, rows=["a", "a"]), "must be unique matrix IDs"),
                             (dict(contract, rows=["zz"]), "must be unique matrix IDs"),
                             (dict(contract, projectScript="tools/none.py"), "projectScript can't be read"),
                             (dict(contract, projectScript="other/fix.py"), "must name a Python file"),
                             (dict(contract, projectScript=3), "must name a Python file")):
            with self.subTest(message=message), self.assertRaises(self.Failure) as refusal:
                m["read_fixture"]({"matrixFixture": bad}, entries, str(clone))
            self.assertIn(message, str(refusal.exception))
        (clone / ".process/project").mkdir(parents=True)
        (clone / ".process/project/p.py").write_text("pass\n")
        self.assertEqual(m["fixture_path"](str(clone), "project/p.py"), os.path.join(os.path.realpath(clone), ".process/project/p.py"))
        (clone / "tools/link.py").symlink_to("/etc/hosts")
        with self.assertRaises(self.Failure) as refusal:
            m["fixture_path"](str(clone), "tools/link.py")
        self.assertIn("resolves outside tools/", str(refusal.exception))


class QaMatrixFolderTests(QaMatrixCase):
    def test_evidence_folders_and_files_are_private_and_never_followed_through_links(self):
        m = self.matrix
        parent = self.tmp / "tmpdir"
        parent.mkdir()
        for environ, message in (({}, "TMPDIR is unset or empty"), ({"TMPDIR": str(self.tmp / "none")}, "is not a folder")):
            with self.assertRaises(self.Failure) as refusal:
                m["evidence_parent"](environ)
            self.assertIn(message, str(refusal.exception))
        folder = m["evidence_parent"]({"TMPDIR": str(parent)})
        self.assertEqual(folder, str(parent / "qa-matrix"))
        self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o700)
        os.chmod(folder, 0o755)
        with self.assertRaises(self.Failure) as refusal:
            m["open_folder"](folder)
        self.assertIn("is open to other users (mode 0755)", str(refusal.exception))
        os.chmod(folder, 0o700)
        (parent / "link").symlink_to(folder)
        (parent / "file").write_text("x")
        for path, message in ((parent / "link", "can't be opened as a folder"), (parent / "file", "can't be opened as a folder"),
                              (parent / "no/such/dir", "can't be made")):
            with self.assertRaises(self.Failure) as refusal:
                m["open_folder"](str(path))
            self.assertIn(message, str(refusal.exception))
        with patch.object(os, "getuid", return_value=os.getuid() + 1), self.assertRaises(self.Failure) as refusal:
            m["open_folder"](folder)
        self.assertIn("isn't this user's", str(refusal.exception))
        descriptor, path = self.private_folder()
        written = m["private_file"](descriptor, path, "out.log")
        os.write(written, b"data")
        os.close(written)
        again = m["private_file"](descriptor, path, "out.log")
        self.assertEqual(os.fstat(again).st_size, 0)
        os.close(again)
        self.assertEqual(stat.S_IMODE(os.stat(Path(path) / "out.log").st_mode), 0o600)
        (Path(path) / "bad").symlink_to("out.log")
        os.mkdir(Path(path) / "dir")
        os.mkfifo(Path(path) / "pipe")
        for name in ("bad", "dir", "pipe"):
            with self.assertRaises(self.Failure) as refusal:
                m["private_file"](descriptor, path, name)
            self.assertIn("can't be written", str(refusal.exception))
        m["check_in_place"](path, descriptor)
        os.rename(path, path + ".moved")
        with self.assertRaises(self.Failure) as refusal:
            m["check_in_place"](path, descriptor)
        self.assertIn("was moved or replaced during the run", str(refusal.exception))
        os.rename(path + ".moved", path)
        clone = Path(path) / "clone"
        (clone / "a/b").mkdir(parents=True)
        (clone / "a/b/f").write_text("x")
        (clone / "a/link").symlink_to("/etc")
        (clone / "top").write_text("x")
        m["remove_clone"](descriptor)
        self.assertFalse(clone.exists())
        self.assertTrue((Path(path) / "out.log").exists())
        clone.symlink_to("/etc")
        m["remove_clone"](descriptor)
        self.assertFalse(clone.is_symlink())
        m["remove_clone"](descriptor)

    def test_acl_entries_are_parsed_and_grants_to_other_users_are_refused_unless_denied(self):
        m = self.matrix
        owner, other, group = ("11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222",
                               "33333333-3333-3333-3333-333333333333")
        text = "!#acl 1\nuser:%s:bob:501:allow:read,write\ngroup:%s:staff:20:deny,only_inherit:read" % (other, group)
        entries = m["parse_acl"](text)
        self.assertEqual(entries[0].tag, "user")
        self.assertEqual((entries[0].id, entries[0].rights), (501, frozenset({"read", "write"})))
        self.assertEqual(entries[1].flags, frozenset({"only_inherit"}))
        self.assertIsNone(m["parse_acl"]("nothing"))
        self.assertIsNone(m["parse_acl"]("!#acl 1\nbroken line"))
        self.assertEqual(m["parse_acl"]("!#acl 1\nuser:%s::-1:deny:read" % other)[0].name, "")
        ACL = m["AclEntry"]

        def entry(kind, tag, uuid, rights=("read",), ident=70001, name="x", flags=()):
            return ACL(tag, uuid, name, ident, kind, frozenset(flags), frozenset(rights))

        everyone = m["EVERYONE_UUID"]
        members = lambda uuid: ((), False)  # noqa: E731
        in_group = lambda user, group_uuid: group_uuid == group  # noqa: E731
        unknown = lambda user, group_uuid: None  # noqa: E731
        mine = os.getuid()
        self.patched(owner_uuid=lambda uid: owner)
        cases = [
            ([], None), ([entry("allow", "user", owner, ident=mine)], None),
            ([entry("allow", "user", other)], m["ACL_OPEN"]),
            ([entry("allow", "user", other, flags=("only_inherit",))], None),
            ([entry("deny", "user", other), entry("allow", "user", other)], None),
            ([entry("deny", "group", everyone), entry("allow", "user", other)], None),
            ([entry("deny", "group", group), entry("allow", "user", other)], None),
            ([entry("allow", "user", other, name="", ident=None)], m["ACL_UNVERIFIED"]),
            ([entry("allow", "user", owner, ident=99)], None),
            ([entry("allow", "group", everyone)], m["ACL_OPEN"]),
            ([entry("deny", "user", other), entry("allow", "group", everyone)], m["ACL_UNVERIFIED"]),
            ([entry("allow", "group", group)], m["ACL_UNVERIFIED"]),
        ]
        for entries, expected in cases:
            with self.subTest(entries=entries), patch.object(sys, "platform", "darwin"):
                self.patched(read_acl=lambda descriptor, found=entries: found)
                self.assertEqual(m["acl_refusal"](0, mine, members, in_group), expected)
        with patch.object(sys, "platform", "darwin"):
            self.patched(read_acl=lambda descriptor: None)
            self.assertEqual(m["acl_refusal"](0, mine), m["ACL_UNVERIFIED"])
            self.patched(read_acl=lambda descriptor: [entry("allow", "user", other)])
            self.assertEqual(m["acl_refusal"](0, mine, members, unknown), m["ACL_OPEN"])
            self.patched(owner_uuid=lambda uid: None)
            self.assertEqual(m["acl_refusal"](0, 7, members, unknown), m["ACL_UNVERIFIED"])  # the owner can't be told apart
            self.patched(read_acl=lambda descriptor: [entry("allow", "user", other, name="", ident=None)])
            self.assertEqual(m["acl_refusal"](0, 7, members, unknown), m["ACL_UNVERIFIED"])
        with patch.object(sys, "platform", "linux"):
            self.assertIsNone(m["acl_refusal"](0, mine))
        self.assertEqual(m["group_members"](group), ((), False))
        # a group whose complete membership is known
        grant = m["allow_grant"]
        listed = lambda uuid: ([other.lower(), owner], True)  # noqa: E731
        self.patched(owner_uuid=lambda uid: owner)
        found = entry("allow", "group", group)
        self.assertEqual(grant(found, [], 7, lambda: owner, listed, in_group), m["ACL_OPEN"])
        self.assertEqual(grant(found, [entry("deny", "user", other, ("read",))], 7, lambda: owner, listed, in_group), None)
        self.assertEqual(grant(found, [], 7, lambda: owner, listed, unknown), m["ACL_OPEN"])
        self.assertEqual(grant(found, [entry("deny", "group", group)], 7, lambda: owner, listed, unknown), m["ACL_UNVERIFIED"])
        self.assertEqual(grant(found, [], 7, lambda: None, listed, in_group), m["ACL_UNVERIFIED"])
        self.assertEqual(m["user_grant"](other, True, [], in_group), m["ACL_UNVERIFIED"])
        self.assertEqual(m["user_grant"](other, False, [entry("deny", "group", group)], in_group), None)


class QaMatrixRowRunTests(QaMatrixCase):
    def run_row(self, command, entry=None, **options):
        descriptor, path = self.private_folder("evidence-%d" % len(list(self.tmp.iterdir())))
        entry = dict({"id": "row"}, **(entry or {}))
        clone = self.tmp / "clone"
        clone.mkdir(exist_ok=True)
        self.patched(LOCAL_KIT=True)
        result = self.matrix["run_row"](entry, command, str(clone), descriptor, path, **options)
        return result, Path(path)

    def test_a_row_runs_in_its_folder_with_its_output_logged_and_decided_by_its_exit(self):
        script = "import os,sys; print('line1'); print(os.getcwd()); print(os.environ.get('PROCESS_MATRIX_EXPECTED_HEAD','none')); sys.exit(%d)"
        with patch.dict(os.environ, PROCESS_MATRIX_EXPECTED_HEAD="x", PROCESS_MATRIX_PROMOTION="y"):
            (code, summary, result, waited), folder = self.run_row([sys.executable, "-c", script % 0], {"cwd": "sub"})
        self.assertEqual((code, summary, result, waited), (None, None, "BLOCKED: folder sub isn't at the head", 0))
        (self.tmp / "clone").mkdir(exist_ok=True)
        (self.tmp / "clone/sub").mkdir()
        with patch.dict(os.environ, PROCESS_MATRIX_EXPECTED_HEAD="x", PROCESS_MATRIX_PROMOTION="y"):
            (code, summary, result, waited), folder = self.run_row([sys.executable, "-c", script % 0], {"cwd": "sub"})
        self.assertEqual((code, summary, result, waited), (0, "none", "PASS", 0))
        self.assertEqual((folder / "row.log").read_text().splitlines(), ["line1", str(self.tmp / "clone/sub"), "none"])
        (code, summary, result, _), _ = self.run_row([sys.executable, "-c", script % 1])
        self.assertEqual((code, summary, result), (1, "none", "FAIL"))
        (code, summary, result, _), _ = self.run_row(["/nonexistent/program"])
        self.assertEqual((code, summary, result), (None, None, "BLOCKED: can't start /nonexistent/program: No such file or directory"))
        (code, summary, result, _), _ = self.run_row([sys.executable, "-c", "pass"])
        self.assertEqual((code, summary, result), (0, None, "PASS"))

    def test_a_heavy_row_goes_through_the_head_admission_and_reports_only_a_refusal_it_wrote(self):
        clone = self.tmp / "clone"
        lock = clone / ".process/scripts/heavy-lock"
        lock.parent.mkdir(parents=True)
        lock.write_text('#!/bin/sh\nif [ "$1" = refuse ]; then echo "no slot free" > "$HEAVY_LOCK_REFUSAL_FILE"; exit 3; fi\n'
                        'if [ "$1" = quiet ]; then exit 2; fi\nexec "$@"\n')
        lock.chmod(0o755)
        heavy = {"heavy": True}
        (code, summary, result, _), folder = self.run_row(["refuse"], heavy)
        self.assertEqual((code, summary, result), (3, None, "BLOCKED: no slot free"))
        self.assertEqual((folder / "row.refusal").read_text(), "no slot free\n")
        (code, _, result, _), folder = self.run_row(["quiet"], heavy)
        self.assertEqual((code, result), (2, "FAIL"))
        (code, summary, result, _), _ = self.run_row([sys.executable, "-c", "print('ran')"], heavy)
        self.assertEqual((code, summary, result), (0, "ran", "PASS"))
        descriptor, path = self.private_folder("refused")
        Path(path, "row.refusal").write_text("stale\n")
        os.chmod(path, 0o500)
        self.addCleanup(os.chmod, path, 0o700)
        if os.access(path, os.W_OK):
            self.skipTest("a read-only folder is writable here")
        (code, summary, result, _) = self.matrix["run_row"]({"id": "row", "heavy": True}, ["x"], str(clone), descriptor, path)
        self.assertEqual(result, "BLOCKED: can't clear row.refusal: Permission denied")
        argv = self.matrix["row_argv"]({"heavy": True}, ["@process/scripts/tool.sh", "a"], str(clone))
        self.assertEqual(argv, [str(lock), os.path.join(self.matrix["HERE"], "tool.sh"), "a"])
        self.patched(LOCAL_KIT=False)
        self.assertEqual(self.matrix["row_argv"]({"heavy": True}, ["x"], str(clone))[0], os.path.join(self.matrix["HERE"], "heavy-lock"))
        with self.assertRaises(self.Failure):
            self.matrix["row_argv"]({}, ["@process/scripts/../x"], str(clone))

    def test_results_summaries_waits_and_the_hosted_checks_rule_are_decided_from_the_output(self):
        m = self.matrix
        waited = "heavy-lock: waited 12.5 s for a slot (waiting time, not working time)"
        announced = "heavy-lock: waiting up to 30 s: busy"
        self.assertEqual(m["wait_seconds"]([waited]), 12.5)
        self.assertEqual(m["wait_seconds"](["plain"]), 0)
        for lines in ([waited, waited], [announced], ["heavy-lock: refused after waiting 5 s: x"], [waited, announced]):
            self.assertIsNone(m["wait_seconds"](lines))
        self.assertEqual(m["wait_seconds"]([announced, waited]), 12.5)
        self.assertEqual(m["row_result"](["x"], 0, "a\n\nlast \n", None), (0, "last", "PASS", 0))
        self.assertEqual(m["row_result"](["x"], 4, "", None), (4, None, "FAIL", 0))
        self.assertEqual(m["row_result"](["x"], 3, "", "no slot"), (3, None, "BLOCKED: no slot", 0))
        checks = m["PR_CHECKS"]
        for lines, expected in (
                (["CodeQL\tpass", "build\tfail"], ("passed: CodeQL", "PASS")),
                (["CodeQL\tpending", "Analyze (python)\tfail"], ("pending: CodeQL", "PENDING: CodeQL")),
                (["Analyze (python)\tfail", "CodeQL\tpass"], ("failed: Analyze (python)", "FAIL")),
                (["build\tpass"], ("no CodeQL or Analyze check", "FAIL")), ([], ("no CodeQL or Analyze check", "FAIL"))):
            with self.subTest(lines=lines):
                self.assertEqual(m["scanning_result"](lines), expected)
                self.assertEqual(m["row_result"](checks + ["7"], 1, "\n".join(lines), None)[1:3], expected)
        self.assertEqual(m["cell"](None), "-")
        self.assertEqual(m["cell"]("a|b\r\nc /Users/x/y file:///tmp/z ~/q"), "a\\|b\\r\\nc (local path) (local path) (local path)")
        self.assertEqual(m["shown"]({"heavy": True, "cwd": "sub"}, ["a b", "c"]), "in `sub`: `.process/scripts/heavy-lock 'a b' c`")
        self.assertEqual(m["row_folder"]({"cwd": "d"}, "/c"), "/c/d")
        self.assertEqual(m["row_folder"]({"cwd": "d"}, "/c", "/x"), "/x")
        self.assertEqual(m["read_output"](io.BytesIO(b"ok \xff")), "ok �")
        descriptor, path = self.private_folder()
        for content, expected in ((b"first\nsecond", "first"), (b"\n \n", None), (b"  one  ", "one")):
            Path(path, "r.refusal").write_bytes(content)
            self.assertEqual(m["refusal_line"](descriptor, "r.refusal"), expected)
        os.mkfifo(Path(path, "p"))
        self.assertIsNone(m["refusal_line"](descriptor, "p"))
        self.assertIsNone(m["refusal_line"](descriptor, "none"))

    def test_timing_tables_mark_unmeasurable_rows_unknown_and_sum_the_rest(self):
        m = self.matrix
        t0 = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
        at = lambda seconds: t0 + datetime.timedelta(seconds=seconds)  # noqa: E731
        timings = [("ok", at(0), at(120), 30.0, "PASS"), ("skipped", None, None, None, "BLOCKED: x|y"),
                   ("open", at(0), at(10), None, "FAIL"), ("over", at(0), at(10), 60.0, "PASS")]
        table = "\n".join(m["timing_table"](timings, at(0), at(180)))
        self.assertIn("| ok | 2026-01-01T00:00:00+00:00 | 2026-01-01T00:02:00+00:00 | 0.500 | 1.500 | PASS |", table)
        self.assertIn("| skipped | unknown | unknown | unknown | unknown | BLOCKED: x\\|y |", table)
        self.assertIn("Timing unavailable for skipped: row was not attempted.", table)
        self.assertIn("Timing unavailable for open: wrapper wait is incomplete or ambiguous.", table)
        self.assertIn("Timing unavailable for over: wrapper wait exceeds measured row wall.", table)
        self.assertIn("| Total | 2026-01-01T00:00:00+00:00 | 2026-01-01T00:03:00+00:00 | unknown | unknown | Wall: 3.000 minutes |", table)
        clean = "\n".join(m["timing_table"](timings[:1], at(0), at(180)))
        self.assertIn("| Total | 2026-01-01T00:00:00+00:00 | 2026-01-01T00:03:00+00:00 | 0.500 | 1.500 | Wall: 3.000 minutes |", clean)
        self.assertIn("## External waits", clean)
        self.assertIsInstance(m["current_time"](), datetime.datetime)

    def test_an_interrupted_row_group_is_stopped_then_killed_and_always_reaped(self):
        m = self.matrix
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        self.addCleanup(sleeper.kill)
        original = signal.pthread_sigmask(signal.SIG_BLOCK, [])
        self.addCleanup(signal.pthread_sigmask, signal.SIG_SETMASK, original)
        with self.assertRaises(KeyboardInterrupt):
            with patch.object(sleeper, "wait", side_effect=[KeyboardInterrupt, None, None]) as wait:
                m["wait_row"](sleeper, True)
        self.assertEqual(wait.call_count, 3)
        sleeper.wait()
        self.assertIn(sleeper.returncode, (-signal.SIGINT, -signal.SIGKILL))
        m["signal_group"](sleeper, signal.SIGINT)  # a group that is gone is passed over
        stubborn = subprocess.Popen([sys.executable, "-c", "import signal,time; signal.signal(signal.SIGINT, signal.SIG_IGN); print('ready', flush=True); time.sleep(60)"],
                                    start_new_session=True, stdout=subprocess.PIPE, text=True)
        self.addCleanup(stubborn.stdout.close)
        self.addCleanup(stubborn.kill)
        stubborn.stdout.readline()
        with patch.dict(self.globals, STOP=0.2):
            m["stop"](stubborn)
        self.assertEqual(stubborn.returncode, -signal.SIGKILL)
        quick = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
        self.assertEqual(m["wait_row"](quick, False), 0)
        self.assertEqual(m["terminated"].__name__, "terminated")
        with self.assertRaises(KeyboardInterrupt):
            m["terminated"](signal.SIGINT, None)
        with self.assertRaises(SystemExit) as exit_:
            m["terminated"](signal.SIGTERM, None)
        self.assertEqual(exit_.exception.code, 128 + signal.SIGTERM)
        self.assertTrue(set(m["CAUGHT"]) <= signal.pthread_sigmask(signal.SIG_BLOCK, []))


FIXTURE_SCRIPT = '''import json, os, sys
action = sys.argv[1]
out = sys.argv[sys.argv.index("--output") + 1]
if action == "provision":
    os.makedirs(out, mode=0o700)
    os.chmod(out, 0o700)
    fd = os.open(os.path.join(out, "environment.json"), os.O_WRONLY | os.O_CREAT, 0o600)
    os.write(fd, json.dumps({"FIX_VAR": "fixed"}).encode())
    os.close(fd)
    print("provisioned " + os.environ.get("POOL_NAME", "no-pool"))
else:
    print("dropped")
'''


class QaMatrixRepositoryCase(QaMatrixCase):
    """A real repository the matrix clones detached, with a stub gh on the path."""

    def setUp(self):
        super().setUp()
        self.origin = self.tmp / "origin"
        self.origin.mkdir()
        py = sys.executable
        rows = [
            {"id": "pass", "command": [py, "-c", "print('ok')"], "note": "first row"},
            {"id": "fail", "command": [py, "-c", "import sys; print('bad'); sys.exit(1)"]},
            {"id": "number", "command": [py, "-c", "import sys; print('pr', sys.argv[1])", "<pr number>"]},
            {"id": "heavy", "heavy": True, "command": [py, "-c", "print('heavy ran')"]},
            {"id": "consumer", "cwd": "sub", "command": [py, "-c", "import os; print(os.environ['FIX_VAR'], os.path.basename(os.getcwd()))"]},
        ]
        project = {"matrix": rows, "matrixFixture": {"rows": ["consumer"], "projectScript": "tools/fix.py",
                                                     "optionVariables": {"--pool": "POOL_NAME"}}}
        self.git("init", "-q", "-b", "main")
        (self.origin / ".process/scripts").mkdir(parents=True)
        (self.origin / ".process/scripts/heavy-lock").write_text('#!/bin/sh\nexec "$@"\n')
        (self.origin / ".process/scripts/heavy-lock").chmod(0o755)
        (self.origin / "tools").mkdir()
        (self.origin / "tools/fix.py").write_text(FIXTURE_SCRIPT)
        (self.origin / "sub").mkdir()
        (self.origin / "sub/keep").write_text("x")
        (self.origin / ".process/project.json").write_text(json.dumps(project))
        (self.origin / ".process-records/notes").mkdir(parents=True)
        (self.origin / ".process-records/notes/qa-matrix-exemptions.md").write_text(
            "| Row | Ruling | Until | Why |\n| --- | --- | --- | --- |\n| `fail` | waived | 2027-01 | known |\n")
        self.base = self.commit("base")
        (self.origin / "later.txt").write_text("x")
        self.head = self.commit("head")
        self.git("remote", "add", "origin", str(self.origin))
        self.tmpdir = self.tmp / "tmpdir"
        self.tmpdir.mkdir()
        self.environ = {"TMPDIR": str(self.tmpdir)}
        self.patched(ROOT=str(self.origin), LOCAL_KIT=True, matrix_memory=lambda: (64.0, 8))
        for number in self.matrix["CAUGHT"]:
            handler = signal.getsignal(number)
            self.addCleanup(signal.signal, number, handler)
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, [])
        self.addCleanup(signal.pthread_sigmask, signal.SIG_SETMASK, mask)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.heads = [self.head]
        self.write_gh()

    def git(self, *args):
        env = dict(os.environ, GIT_AUTHOR_NAME="T", GIT_AUTHOR_EMAIL="t@example.test",
                   GIT_COMMITTER_NAME="T", GIT_COMMITTER_EMAIL="t@example.test")
        done = subprocess.run(["git", *args], cwd=self.origin, env=env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def write_gh(self, answers=None):
        """A gh stub: the first `pr view` answers the base and head, a later one the next head in self.heads."""
        counter = self.tmp / "gh-count"
        counter.write_text("0")
        answers = answers or [{"headRefOid": self.head, "baseRefOid": self.base}] + [
            {"headRefOid": head} for head in self.heads]
        (self.bin / "gh").write_text(
            "#!%s\nimport json, sys\nanswers = %r\nf = %r\nn = int(open(f).read()); open(f, 'w').write(str(n + 1))\n"
            "print(json.dumps(answers[min(n, len(answers) - 1)]))\n" % (sys.executable, answers, str(counter)))
        (self.bin / "gh").chmod(0o755)

    def main(self, *args, environ=None):
        out, err = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, PATH=str(self.bin) + os.pathsep + os.environ["PATH"]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.matrix["main"](list(args), dict(self.environ, **(environ or {})))
        return code, out.getvalue(), err.getvalue()

    def evidence(self, name):
        folders = sorted((self.tmpdir / "qa-matrix").glob(name))
        self.assertEqual(len(folders), 1, folders)
        return folders[0]



class QaMatrixRunTests(QaMatrixRepositoryCase):
    """A whole run: rows run in the clone, evidence written, gh answered by a stub."""

    def test_a_pull_request_matrix_runs_every_base_row_at_the_head_and_writes_evidence(self):
        pool = json.dumps([["--pool", "codex"]])
        code, out, err = self.main("7", environ={self.matrix["OPTIONS_VARIABLE"]: pool})
        self.assertEqual(code, 1, err)
        self.assertIn("qa-matrix: pass: first row\n", err)
        lines = out.splitlines()
        self.assertEqual(lines[0], "## QA matrix")
        table = [line for line in lines if line.startswith("| ") and line.split(" | ")[0][2:] in
                 ("pass", "fail", "number", "heavy", "consumer")][:5]
        self.assertEqual([line.split(" | ")[0][2:] for line in table], ["pass", "fail", "number", "heavy", "consumer"])
        cells = {line.split(" | ")[0][2:]: line.split(" | ") for line in table}
        self.assertEqual((cells["pass"][3], cells["pass"][4], cells["pass"][5].rstrip(" |")), ("0", "ok", "PASS"))
        self.assertEqual((cells["fail"][3], cells["fail"][5].rstrip(" |")), ("1", "FAIL; EXEMPT: waived, until 2027-01 (known)"))
        self.assertEqual(cells["number"][4], "pr 7")
        self.assertEqual(cells["heavy"][4], "heavy ran")
        self.assertEqual(cells["consumer"][4], "fixed sub")
        self.assertIn("Matrix from base %s." % self.base, lines)
        folder = self.evidence("pr-7-*")
        self.assertEqual(lines[-1], str(folder / "evidence.md"))
        evidence = (folder / "evidence.md").read_text()
        self.assertIn("PR 7 at head %s.\nMatrix from base %s." % (self.head, self.base), evidence)
        self.assertIn("- Note: first row", evidence)
        self.assertEqual((folder / "consumer.log").read_text(), "fixed sub\n")
        self.assertEqual((folder / "fixture/environment.json").stat().st_mode & 0o777, 0o600)
        timing = (folder / "fixture-timing.log").read_text().splitlines()
        self.assertEqual([line.split(":")[0] for line in timing], ["provision", "drop"])
        self.assertFalse((folder / "clone").exists())
        self.assertEqual(self.main("7")[0], 2)  # the fixture output of the first run is still there

    def test_a_pr_run_is_refused_when_the_head_moves_or_a_source_is_unusable(self):
        self.heads = ["c" * 40]
        self.write_gh()
        code, out, err = self.main("7")
        self.assertEqual((code, out), (2, ""))
        self.assertTrue(err.endswith("qa-matrix: PR 7's head moved from %s to %s during the run\n" % (self.head, "c" * 40)), err)
        self.write_gh()
        code, _, err = self.main("7", environ={"PROCESS_MATRIX_EXPECTED_HEAD": "d" * 40})
        self.assertEqual((code, err), (2, "qa-matrix: PR 7 expected head %s, observed %s\n" % ("d" * 40, self.head)))
        self.write_gh([{"headRefOid": "short", "baseRefOid": self.base}])
        self.assertEqual(self.main("7")[2], "qa-matrix: gh pr view 7 gave no head commit\n")
        self.write_gh([{"headRefOid": self.head}])
        self.assertEqual(self.main("7")[2], "qa-matrix: gh pr view 7 gave no base commit\n")
        (self.bin / "gh").write_text("#!/bin/sh\nexit 4\n")
        self.assertEqual(self.main("7")[2], "qa-matrix: gh pr view 7 failed with exit 4\n")
        self.assertEqual(self.main("0")[1:], ("", self.matrix["USAGE"] + "\n"))
        self.assertEqual(self.main("1", "2")[0], 2)
        self.assertEqual(self.main("7", environ={"TMPDIR": ""})[2], "qa-matrix: TMPDIR is unset or empty\n")
        self.write_gh()
        self.write_matrix_at_base("{")
        self.assertIn("is not JSON", self.main("7")[2])

    def write_matrix_at_base(self, text):
        """Rewrite the base commit's project.json, so the PR form reads the new text from the base."""
        self.git("checkout", "-q", "-B", "rewrite", self.base)
        (self.origin / ".process/project.json").write_text(text)
        self.base = self.commit("broken base")
        self.git("checkout", "-q", "-B", "main", self.head)
        self.git("branch", "-q", "-f", "keep", self.base)
        self.write_gh([{"headRefOid": self.head, "baseRefOid": self.base}])

    def test_a_ref_run_picks_rows_at_one_commit_and_refuses_a_bad_selection(self):
        code, out, err = self.main("--ref", self.head, "--rows", "number,pass")
        self.assertEqual(code, 1, err)
        self.assertEqual(err, "qa-matrix: pass: first row\n")
        self.assertIn("| number | `(local path) -c 'import sys; print(", out)
        self.assertIn("BLOCKED: needs a PR number", out)
        self.assertNotIn("Matrix from base", out)
        folder = self.evidence("ref-%s-*" % self.head)
        self.assertIn("Commit %s." % self.head, (folder / "evidence.md").read_text())
        self.assertEqual(self.main("--ref", self.head, "--rows", "pass,pass")[2], "qa-matrix: --rows repeats pass\n")
        self.assertEqual(self.main("--ref", "x", "--rows", "pass")[2], self.matrix["REF_USAGE"] + "\n")
        self.assertEqual(self.main("--ref", self.head, "--rows", "pass")[0], 2)  # this run's folder is there already
        shutil.rmtree(folder)
        self.assertIn("--rows names nope, which is not a matrix id", self.main("--ref", self.head, "--rows", "nope")[2])
        self.assertEqual(list((self.tmpdir / "qa-matrix").iterdir()), [])  # a run refused before any row leaves nothing
        os.mkdir(self.tmpdir / "qa-matrix" / ("ref-%s-%d" % (self.base, os.getpid())), 0o700)
        code, _, err = self.main("--ref", self.base, "--rows", "pass")
        self.assertEqual(code, 2)
        self.assertIn("already exists", err)
        self.patched(matrix_memory=lambda: (1.0, 8))
        code, _, err = self.main("--ref", self.head, "--rows", "pass,fail,number,heavy,consumer")
        self.assertEqual((code, err), (2, "qa-matrix: 1.00 GiB free memory is below the 8 GiB full matrix floor\n"))

    def test_launch_hands_its_arguments_to_the_matrix_or_names_what_is_wrong_with_them(self):
        launch = self.matrix["launch"]
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            for args, expected in (
                    (["--pool"], self.matrix["USAGE"]), (["--pool", "Bad Pool", "7"], "--pool must be codex"),
                    (["--offline-train", "main", BASE, HEAD, "x"], "expected branch, base SHA, head SHA, PR and one row for a probe"),
                    (["--offline-probe", "main", BASE, HEAD, "7"], "expected branch, base SHA, head SHA, PR and one row"),
                    (["--offline-probe", "", BASE, HEAD, "7", "row"], "expected branch"),
                    (["--expected-head", "short", "7"], "--expected-head requires a full commit and PR number"),
                    (["--expected-head", HEAD], "--expected-head requires a full commit and PR number")):
                with self.subTest(args=args):
                    err.seek(0)
                    err.truncate()
                    self.assertEqual(launch(args, {"PROCESS_MATRIX_PROMOTION": "x"}), 2)
                    self.assertIn(expected, err.getvalue())
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                patch.dict(os.environ, PATH=str(self.bin) + os.pathsep + os.environ["PATH"]):
            code = launch(["--ref", self.head, "--rows", "pass"], dict(self.environ, PROCESS_MATRIX_PROMOTION="x"))
        self.assertEqual(code, 0, err.getvalue())
        self.assertIn("| pass |", out.getvalue())
        with contextlib.redirect_stderr(err):
            err.seek(0)
            err.truncate()
            self.assertEqual(launch(["--native-matrix", "7"], self.environ), 2)
        self.assertTrue(err.getvalue().startswith("qa-matrix: "), err.getvalue())


class QaMatrixBoundaryTests(QaMatrixRepositoryCase):
    """The same repository, with the promotion snapshot, retired launcher, fixture and memory boundaries."""

    def test_the_retired_offline_launcher_is_replaced_only_when_the_base_holds_exactly_that_launcher(self):
        m = self.matrix
        retired = {"matrix": [{"id": "off", "command": ["sh", m["RETIRED_OFFLINE_LAUNCHER"], "check"]},
                              {"id": "kept", "command": ["sh", "other.sh", "x"]}, "not a row"]}
        answers = {}

        def fake_call(args, what):
            if args[3:5] == ["cat-file", "blob"]:
                return json.dumps(retired)
            return answers.get(args[4], "")

        self.patched(call=fake_call)
        answers[BASE] = m["RETIRED_OFFLINE_TREE_ENTRY"] + "\n"
        found = m["read_base_project"]("clone", BASE)
        self.assertEqual(found["matrix"][0]["command"], ["@process/scripts/pnpm-offline-check", "check"])
        self.assertEqual(found["matrix"][1]["command"], ["sh", "other.sh", "x"])
        retired["matrix"][0]["command"] = ["sh", m["RETIRED_OFFLINE_LAUNCHER"], "check"]
        answers["HEAD"] = "still there"
        self.assertEqual(m["read_base_project"]("clone", BASE)["matrix"][0]["command"][0], "sh")
        answers.update({BASE: "100644 blob other\t" + m["RETIRED_OFFLINE_LAUNCHER"], "HEAD": ""})
        self.assertEqual(m["read_base_project"]("clone", BASE)["matrix"][0]["command"][0], "sh")
        retired["matrix"] = "none"
        self.assertEqual(m["read_base_project"]("clone", BASE), {"matrix": "none"})

    def test_gh_and_git_calls_name_what_failed_and_a_relative_origin_is_read_from_the_root(self):
        m = self.matrix
        with patch.object(subprocess, "run", side_effect=FileNotFoundError(2, "No such file", "gh")):
            with self.assertRaises(self.Failure) as refusal:
                m["call"](["gh"], "gh pr view 7")
        self.assertIn("gh pr view 7 can't start", str(refusal.exception))
        (self.bin / "gh").write_text("#!/bin/sh\necho not json\n")
        with patch.dict(os.environ, PATH=str(self.bin) + os.pathsep + os.environ["PATH"]):
            self.assertIsNone(m["pr_view"]("7", "headRefOid"))
            with self.assertRaises(self.Failure):
                m["moved_head"]("7")
        self.git("remote", "set-url", "origin", ".")
        clone = self.tmp / "relative-clone"
        m["check_out"](self.head, str(clone), self.base)
        self.assertEqual(subprocess.run(["git", "-C", str(clone), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip(),
                         self.head)
        self.assertEqual(subprocess.run(["git", "-C", str(clone), "remote", "get-url", "origin"], capture_output=True,
                                        text=True).stdout.strip(), str(self.origin) + "/.")

    def test_a_promotion_snapshot_is_run_from_its_captured_refs_with_the_hosted_scanning_receipt(self):
        m = self.matrix
        project = json.loads((self.origin / ".process/project.json").read_text())
        project["matrix"] = [{"id": "pass", "command": [sys.executable, "-c", "print('ok')"]},
                             {"id": "scan", "command": ["gh", "pr", "checks", "<pr number>"]}]
        del project["matrixFixture"]
        (self.origin / ".process-records/notes/qa-matrix-exemptions.md").unlink()
        (self.origin / ".process/project.json").write_text(json.dumps(project))
        base = self.commit("promotion base")
        (self.origin / "next.txt").write_text("x")
        head = self.commit("promotion head")
        self.git("update-ref", "refs/pull/7/head", head)
        self.git("update-ref", "refs/remotes/origin/main", base)
        kit = self.tmp / "kit"
        (kit / "scripts").mkdir(parents=True)
        self.patched(HERE=str(kit / "scripts"))
        snapshot = json.dumps(["main", base, head])
        env = {"PROCESS_MATRIX_PROMOTION": snapshot, "PROCESS_MATRIX_EXPECTED_HEAD": head}
        receipt = kit.parent / "process-scanning.json"
        receipt.write_text(json.dumps({"pr": 7, "base": base, "head": head, "exit": 1,
                                       "output": "CodeQL\tpass\nbuild\tfail\n"}))
        code, out, err = self.main("7", environ=env)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("| scan | `gh pr checks 7` | %s | 1 | passed: CodeQL | PASS |" % head, out)
        self.assertEqual((self.evidence("pr-7-*") / "scan.log").read_text(), "CodeQL\tpass\nbuild\tfail\n")
        shutil.rmtree(self.evidence("pr-7-*"))
        receipt.write_text(json.dumps({"pr": 8, "base": base, "head": head, "exit": 0, "output": ""}))
        self.assertEqual(self.main("7", environ=env)[2], "qa-matrix: hosted scanning receipt differs from the measured PR\n")
        receipt.unlink()
        self.git("update-ref", "refs/remotes/origin/main", self.base)
        self.assertEqual(self.main("7", environ=env)[2], "qa-matrix: promotion source differs from the observed base or head\n")
        self.git("update-ref", "refs/remotes/origin/main", base)
        code, out, _ = self.main("7", environ=dict(env, PROCESS_MATRIX_PROMOTION=json.dumps(["main", base, head, "pass"])))
        self.assertEqual(code, 0)
        self.assertNotIn("| scan |", out)

    def test_a_row_gets_its_report_file_and_never_the_callers_project_root(self):
        m = self.matrix
        script = "import os; print(os.environ.get('REPORT'), os.environ.get('PROCESS_PROJECT_ROOT'))"
        descriptor, path = self.private_folder()
        entry = {"id": "pw", "reportVariable": "REPORT", "failures": {"parser": "playwright-json", "path": "pw.playwright.json"}}
        self.patched(LOCAL_KIT=False)
        clone = self.tmp / "clone"
        clone.mkdir()
        with patch.dict(os.environ, PROCESS_PROJECT_ROOT="/caller"):
            code, summary, result, _ = m["run_row"](entry, [sys.executable, "-c", script], str(clone), descriptor, path)
        self.assertEqual((code, summary, result), (0, "%s/pw.playwright.json None" % path, "PASS"))
        self.assertEqual(stat.S_IMODE(os.stat(Path(path) / "pw.playwright.json").st_mode), 0o600)

    def test_memory_and_fixture_failures_block_the_consumers_and_report_what_was_left(self):
        m = self.matrix
        kit = self.tmp / "fake-kit"
        kit.mkdir()
        rules = kit / "launch-rules.py"
        self.patched(HERE=str(kit))
        rules.write_text("class Failure(Exception): pass\nclass STATE: Failure = Failure\n"
                         "def free_memory(): raise ValueError('no reading')\ndef settings(): return {'memoryFloorGiB': 8}\n")
        with self.assertRaises(self.Failure) as refusal:
            m["matrix_memory"]()
        self.assertEqual(str(refusal.exception), "qa-matrix: full matrix free memory could not be measured")
        rules.write_text("def free_memory(): return 12.5\ndef settings(): return {'memoryFloorGiB': 8}\n")
        self.assertEqual(m["matrix_memory"](), (12.5, 8))
        descriptor, path = self.private_folder()
        fixture = {"projectScript": "tools/fix.py", "rows": ["consumer"]}
        timings = []

        def stage(result, summary=None):
            return lambda *args, **options: (1, summary, result, 0)

        self.patched(fixture_stage=stage("FAIL", "boom"))
        self.assertEqual(m["provision_fixture"](fixture, "c", descriptor, path, timings, {}, None),
                         (None, "fixture provisioning failed: boom"))
        self.patched(fixture_stage=lambda *a, **k: (_ for _ in ()).throw(OSError("disk")))
        self.assertEqual(m["provision_fixture"](fixture, "c", descriptor, path, timings, {}, None),
                         (None, "fixture provisioning failed: disk"))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertFalse(m["drop_fixture"](fixture, "c", descriptor, path, timings))
            self.patched(fixture_stage=stage("FAIL"))
            self.assertFalse(m["drop_fixture"](fixture, "c", descriptor, path, timings))
            self.patched(fixture_stage=stage("PASS"))
            self.assertTrue(m["drop_fixture"](fixture, "c", descriptor, path, timings))
        self.assertEqual(err.getvalue().count("qa-matrix: fixture cleanup failed: "), 2)
        self.assertIn("disk; remaining resources unverified; recovery: %s/fixture" % path, err.getvalue())
        self.assertIn("FAIL; remaining resources unverified", err.getvalue())

    def test_the_fixture_snapshot_is_read_only_from_a_private_folder_holding_a_private_environment_file(self):
        m = self.matrix
        run = self.tmp / "round"
        folder = run / "fixture"
        folder.mkdir(parents=True)
        folder.chmod(0o700)
        environment = folder / "environment.json"
        environment.write_text(json.dumps({"A_B": "x"}))
        environment.chmod(0o600)
        self.assertEqual(m["fixture_environment"](str(run)), {"A_B": "x"})
        self.assertEqual(m["on_fixture"](str(run), {"K": "v"}, "sub"), (str(run / "clone/sub"), {"K": "v", "A_B": "x"}))
        self.assertEqual(m["on_fixture"](str(run), {"K": "v"}, None, provisioned=True), (None, {"K": "v"}))
        self.assertEqual(m["inherited_fixture"](str(run), {"K": "v"}, ""), (os.path.join(str(run), "clone", ""), {"K": "v"}))
        message = "qa-matrix: fixture/environment.json must be a private environment object"
        for text, mode in (('{"A": 1}', 0o600), ('{"1a": "x"}', 0o600), ('[]', 0o600), ('{"A": "x\\u0000"}', 0o600),
                           ('{"A": "1", "A": "2"}', 0o600), ('{', 0o600), ('{}', 0o644)):
            environment.write_text(text)
            environment.chmod(mode)
            with self.subTest(text=text, mode=mode), self.assertRaises(self.Failure) as refusal:
                m["fixture_environment"](str(run))
            self.assertEqual(str(refusal.exception), message)
        environment.chmod(0o600)
        folder.chmod(0o755)
        with self.assertRaises(self.Failure):
            m["inherited_fixture"](str(run), {}, "")
        folder.chmod(0o700)
        environment.unlink()
        with self.assertRaises(self.Failure):
            m["fixture_environment"](str(run))

    def test_an_interrupted_or_unwritable_run_ends_with_its_exit_code_and_message(self):
        m = self.matrix
        with patch.dict(self.globals, run=lambda *args: (_ for _ in ()).throw(KeyboardInterrupt)):
            self.assertEqual(m["main"](["7"], self.environ), 128 + signal.SIGINT)
        descriptor, path = self.private_folder()
        os.mkdir(Path(path) / "evidence.md")
        with self.assertRaises(self.Failure) as refusal:
            m["write_evidence"](descriptor, path, ["Commit x."], "h", [({"id": "r"}, "`c`", 0, "s", "PASS")], ["## t"])
        self.assertIn("evidence.md can't be written", str(refusal.exception))

    @unittest.skipUnless(sys.platform == "darwin", "libSystem ACL and membership calls exist only on macOS")
    def test_the_macos_acl_and_membership_calls_read_a_plain_folder_and_the_owner(self):
        m = self.matrix
        descriptor, _ = self.private_folder()
        self.assertEqual(m["read_acl"](descriptor), [])
        found = m["owner_uuid"](os.getuid())
        self.assertRegex(found, r"^[0-9A-F]{8}(-[0-9A-F]{4}){3}-[0-9A-F]{12}$")
        self.assertIs(m["check_membership"](found, m["EVERYONE_UUID"]), True)
        self.assertIsNone(m["acl_refusal"](descriptor, os.getuid()))
