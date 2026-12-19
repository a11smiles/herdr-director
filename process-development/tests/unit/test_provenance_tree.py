"""A report may state the tree it compared: the provenance checker verifies a tree id as a tree, not as a commit."""
import importlib.util
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import unittest

import kit


def load():
    path = Path(list(kit.__path__)[0]) / "scripts/provenance-check.py"
    spec = importlib.util.spec_from_file_location("provenance_check_under_test", path)
    module = importlib.util.module_from_spec(spec)
    # The script takes over the interrupt signals and process creation when it loads: this process keeps its own.
    kept = signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM), subprocess.Popen
    try:
        spec.loader.exec_module(module)
    finally:
        signal.signal(signal.SIGINT, kept[0])
        signal.signal(signal.SIGTERM, kept[1])
        subprocess.Popen = kept[2]
    return module


class TreeClaimTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = temp.name
        git = lambda *args: subprocess.run(["git", "-C", self.root, "-c", "user.name=F", "-c", "user.email=f@example.invalid", *args],
                                           check=True, capture_output=True, text=True).stdout.strip()
        git("init", "-q")
        Path(self.root, "a.txt").write_text("one\n")
        git("add", "a.txt")
        git("commit", "-qm", "one")
        self.old_tree = git("rev-parse", "HEAD^{tree}")
        Path(self.root, "a.txt").write_text("two\n")
        git("commit", "-qam", "two")
        self.head, self.tree = git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")
        self.script = load()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)
        self.checker = self.script.Checker.__new__(self.script.Checker)
        self.checker.repo = self.script.Repository(self.script.PortableDelivery(None), "main")
        self.checker.head = self.head

    def verdict(self, text, sentence, role="other"):
        return self.checker.check_sha(dict(text=text, role=role, sentence=sentence))

    def test_a_tree_id_in_a_sentence_that_says_tree_is_verified_and_everything_else_fails_as_before(self):
        said = self.verdict(self.tree, "Both trees are %s." % self.tree)
        self.assertEqual((said.verdict, said.location), ("VERIFIED", "tree %s (the tree of the head)" % self.tree))
        older = self.verdict(self.old_tree, "The tree before was %s." % self.old_tree)
        self.assertEqual((older.verdict, older.location), ("VERIFIED", "tree " + self.old_tree))
        for text, sentence, role in ((self.tree, "The commit is %s." % self.tree, "other"),
                                     ("e" * 40, "Both trees are %s." % ("e" * 40), "other"),
                                     (self.tree, "The tree of the base is %s." % self.tree, "base")):
            with self.subTest(sentence=sentence, role=role):
                failed = self.verdict(text, sentence, role)
                self.assertEqual((failed.verdict, failed.reason), ("FAILED", "no such commit"))


if __name__ == "__main__":
    unittest.main()
