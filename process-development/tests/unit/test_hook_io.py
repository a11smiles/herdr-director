"""The shared hook helpers (lib/hookio.py): project configuration, payload, deadline, file and transcript reading."""
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import time
import types
import unittest
from unittest.mock import patch

HOOKS = Path(__file__).resolve().parents[2] / "kit/adapters/claude/hooks"


def load_hookio():
    spec = importlib.util.spec_from_file_location("hook_library", HOOKS / "lib/library.py")
    library = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(library)
    return library.load("hookio")


class HookIoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hookio = load_hookio()

    def project(self, content, environment=None):
        """(core file path) of a project whose .process/project.json holds content (bytes, text or None)."""
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(directory, ignore_errors=True))
        if content is not None:
            (directory / ".process").mkdir()
            (directory / ".process/project.json").write_bytes(content if isinstance(content, bytes)
                                                              else content.encode())
        return directory, str(directory / ".process/adapters/claude/hooks/core.py")

    def test_read_project_returns_the_configuration_or_names_the_file_it_cannot_read(self):
        hookio = self.hookio
        with patch.dict(os.environ):
            os.environ.pop("CLAUDE_PROJECT_DIR", None)
            directory, core = self.project(None)
            self.assertEqual(hookio.read_project(core, os), {})
            directory, core = self.project(json.dumps({"state": {"file": ".plans/STATE.md"},
                                                       "scripts": {"state": "@process", "other": "tools/x"}}))
            root = hookio.read_project(core, os)
            self.assertEqual(root["state"]["file"], ".plans/STATE.md")
            self.assertNotEqual(root["scripts"]["state"], "@process")
            self.assertEqual(root["scripts"]["other"], "tools/x")
            environment, elsewhere = self.project(json.dumps({"state": {"file": "x"}}))
            os.environ["CLAUDE_PROJECT_DIR"] = str(environment)
            self.assertEqual(hookio.read_project(core, os)["state"]["file"], "x")
            os.environ.pop("CLAUDE_PROJECT_DIR")
            for label, content in (("array", "[]"), ("malformed", "{"), ("binary", b"\xff\xfe"),
                                   ("too large", '{"a": "' + "x" * hookio.PROJECT_LIMIT + '"}')):
                with self.subTest(label):
                    directory, core = self.project(content)
                    with self.assertRaises(hookio.ProjectError) as caught:
                        hookio.read_project(core, os)
                    self.assertIn("project.json", str(caught.exception))
            directory, core = self.project(None)
            (directory / ".process").mkdir()
            (directory / ".process/project.json").mkdir()
            with self.assertRaises(hookio.ProjectError):
                hookio.read_project(core, os)

    def test_project_dir_value_payload_deadline_and_fault_helpers(self):
        hookio = self.hookio
        fake = types.SimpleNamespace(path=os.path, environ={})
        self.assertEqual(hookio.project_dir("/a/b/c/d/e/f.py", fake, 2), "/a/b/c/d")
        self.assertEqual(hookio.project_dir("/a/b/c/d/e/f.py", fake), "/a/b/c")
        fake.environ["CLAUDE_PROJECT_DIR"] = "/chosen"
        self.assertEqual(hookio.project_dir("/a/b/c/d/e/f.py", fake), "/chosen")
        root = {"a": {"b": ["x", "y"], "n": 1, "empty": []}}
        self.assertEqual(hookio.project_value(root, "a.b", list), ["x", "y"])
        self.assertEqual(hookio.project_value(root, "a.empty", list), [])
        self.assertIsNone(hookio.project_value(root, "a.missing", str))
        self.assertIsNone(hookio.project_value(root, "nope.deeper", str))
        for key, kind in (("a.n", str), ("a.b.c", str), ("a", list)):
            with self.subTest(key), self.assertRaises(hookio.ProjectError):
                hookio.project_value(root, key, kind)
        with self.assertRaises(hookio.ProjectError):
            hookio.project_value({"a": {"b": [1]}}, "a.b", list)
        for text, expected in ((b'{"a": 1}', {"a": 1}), (b"[1]", None), (b"\xff", None), (b"nope", None),
                               (b"[" * 100000, None)):
            with self.subTest(text=text[:8]):
                stdin = types.SimpleNamespace(buffer=io.BytesIO(text))
                self.assertEqual(hookio.read_payload(types.SimpleNamespace(stdin=stdin)), expected)
        table = (("", 2.0), ("abc", 2.0), ("0.5", 0.5), ("0", 0.0), ("3", 2.0), ("-1", 2.0), ("nan", 2.0),
                 ("inf", 2.0))
        for value, expected in table:
            with self.subTest(value=value):
                self.assertEqual(hookio.deadline_seconds("X", 2.0, types.SimpleNamespace(environ={"X": value})),
                                 expected)
        self.assertEqual(hookio.deadline_seconds("X", 2.0, types.SimpleNamespace(environ={})), 2.0)
        hookio.raise_fault("F", types.SimpleNamespace(environ={}))
        hookio.raise_fault("F", types.SimpleNamespace(environ={"F": "Other"}))
        for name, exception in hookio.FAULTS.items():
            with self.subTest(name), self.assertRaises(exception) as caught:
                hookio.raise_fault("F", types.SimpleNamespace(environ={"F": name}))
            self.assertIn("simulated by F", str(caught.exception))

    def test_open_regular_opens_only_regular_files_and_closes_what_it_refuses(self):
        hookio = self.hookio
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            regular = root / "file"
            regular.write_bytes(b"data")
            (root / "link").symlink_to(regular)
            os.mkfifo(root / "fifo")
            opened = hookio.open_regular(str(regular), os)
            with opened[0] as file:
                self.assertEqual(file.read(), b"data")
            self.assertEqual(opened[1].st_size, 4)
            for name in ("link", "fifo", "."):
                with self.subTest(name):
                    self.assertIsNone(hookio.open_regular(str(root / name), os))
            with self.assertRaises(FileNotFoundError):
                hookio.open_regular(str(root / "missing"), os)
            real_os = types.SimpleNamespace(**{k: getattr(os, k) for k in
                                               ("lstat", "open", "O_RDONLY", "O_NONBLOCK", "O_NOFOLLOW", "close")})
            closed = []
            real_os.close = lambda descriptor: (closed.append(descriptor), os.close(descriptor))
            real_os.fdopen = lambda *a: (_ for _ in ()).throw(OSError("no"))
            real_os.fstat = os.fstat
            with self.assertRaises(OSError):
                hookio.open_regular(str(regular), real_os)
            self.assertEqual(len(closed), 1)
            real_os.fdopen = os.fdopen
            real_os.fstat = lambda descriptor: (_ for _ in ()).throw(OSError("gone"))
            with self.assertRaises(OSError):
                hookio.open_regular(str(regular), real_os)
            swapped = os.fstat(os.open(str(root), os.O_RDONLY))
            real_os.fstat = lambda descriptor: swapped
            self.assertIsNone(hookio.open_regular(str(regular), real_os))

    def test_transcript_tail_and_line_parsing_keep_only_json_objects_in_time(self):
        hookio = self.hookio
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.jsonl"
            path.write_bytes(b'{"a": 1}\n\nnot json\n[1]\n\xff\n{"b": 2}')
            with path.open("rb") as file:
                whole, lines = hookio.tail_lines(file, os)
            self.assertTrue(whole)
            self.assertEqual(len(lines), 6)
            deadline = time.monotonic() + 30
            self.assertEqual(hookio.parse_lines(lines, deadline, time), [{"a": 1}, {"b": 2}])
            self.assertIsNone(hookio.parse_lines(lines, time.monotonic() - 1, time))
            with patch.object(hookio, "TAIL", 12):
                with path.open("rb") as file:
                    whole, lines = hookio.tail_lines(file, os)
            self.assertFalse(whole)
            self.assertEqual(lines[-1], b'{"b": 2}')
            self.assertNotIn(b'{"a": 1}', lines)

            class Broken:
                def fileno(self):
                    raise OSError("bad")

            self.assertIsNone(hookio.tail_lines(Broken(), os))

    def test_text_rules_find_the_checked_line_and_the_single_task_line(self):
        hookio = self.hookio
        for text, expected in (("Checked: ok", True), ("a\nChecked:", True), (" Checked: x", False),
                               ("checked: x", False), ("a\r\nb", False), ("", False)):
            with self.subTest(text=text):
                self.assertIs(hookio.has_checked_line(text), expected)
        for text, expected in (("Task: #12", 12), ("x\nTask: #7\ny", 7), ("Task: #12\nTask: #13", None),
                               ("Task: #012", None), ("Task: #0", None), ("task: #1", None), (" Task: #1", None),
                               ("Task: #1 x", None), ("none", None)):
            with self.subTest(text=text):
                self.assertEqual(hookio.task_number(text), expected)


if __name__ == "__main__":
    unittest.main()
