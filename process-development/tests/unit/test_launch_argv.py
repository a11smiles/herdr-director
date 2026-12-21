"""A kit script is started by naming its interpreter, never by exec'ing its `#!` line (a macOS kernel leak)."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

from kit.runtime.launch_argv import argv_for


class LaunchArgvTests(unittest.TestCase):
    def script(self, folder, name, first, mode=0o755):
        path = Path(folder) / name
        path.write_text(first + "\nprint(1)\n")
        path.chmod(mode)
        return str(path)

    def test_a_python_shebang_runs_under_the_running_python_without_bytecode(self):
        with tempfile.TemporaryDirectory() as folder:
            for first in ("#!/usr/bin/env python3", "#!/usr/bin/python3 -u", "#!/usr/bin/env -S python3"):
                path = self.script(folder, "tool", first)
                found = argv_for(path, "serve", "--config", "c")
                self.assertEqual(found[:2], [sys.executable, "-B"], first)
                self.assertEqual(found[-4:], [path, "serve", "--config", "c"])

    def test_shell_node_and_bash_shebangs_name_an_absolute_interpreter(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(argv_for(self.script(folder, "a", "#!/bin/sh"), "x")[:1], ["/bin/sh"])
            bash = argv_for(self.script(folder, "b", "#!/usr/bin/env bash"))
            self.assertTrue(os.path.isabs(bash[0]) and os.path.basename(bash[0]) == "bash", bash)
            node = argv_for(self.script(folder, "c", "#!/usr/bin/env node"))
            self.assertEqual(os.path.basename(node[0]), "node")
            self.assertEqual(node[-1], str(Path(folder) / "c"))

    def test_a_binary_a_bare_name_and_a_missing_file_are_left_as_they_are(self):
        with tempfile.TemporaryDirectory() as folder:
            plain = self.script(folder, "plain", "print('no shebang')")
            self.assertEqual(argv_for(plain, "x"), [plain, "x"])
            self.assertEqual(argv_for("/usr/bin/true", "x"), ["/usr/bin/true", "x"])
            self.assertEqual(argv_for("gh", "pr"), ["gh", "pr"])
            self.assertEqual(argv_for(str(Path(folder) / "missing")), [str(Path(folder) / "missing")])


if __name__ == "__main__":
    unittest.main()
