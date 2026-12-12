import csv
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[2]/"audit/inventory.py"


class InventoryTests(unittest.TestCase):
    def test_inventory_compares_checkout_to_origin_without_refreshing_the_git_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root/"repo"
            out = root/"output"
            out.mkdir()
            subprocess.run(["git","init","-q",project],check=True)
            def git(*args):
                return subprocess.check_output(["git","-C",project,"-c","user.name=Fixture",
                                                "-c","user.email=fixture@invalid",*args],text=True).strip()
            policy = project/".process/rules.md"
            policy.parent.mkdir()
            policy.write_text("# First revision\n")
            git("add",".")
            git("commit","-qm","first")
            git("update-ref","refs/remotes/origin/main","HEAD")
            policy.write_text("# Second revision\n")
            git("commit","-qam","second")
            policy.write_text("uncommitted observation\n")
            index = project/".git/index"
            before = index.stat().st_mtime_ns
            command = [sys.executable,"-IB",SCRIPT,"--repo",project,"--output"]
            subprocess.run([*command,out],capture_output=True,check=True)
            with (out/"source-inventory.tsv").open() as output:
                rows = list(csv.DictReader(output,delimiter="\t"))
            self.assertEqual({(r["revision"], r["sections or symbols"]) for r in rows},
                             {("origin/main","First revision"),("checkout HEAD","Second revision")})
            self.assertEqual(index.stat().st_mtime_ns,before)
            self.assertEqual(policy.read_text(),"uncommitted observation\n")
            self.assertNotEqual(subprocess.run([*command,project],capture_output=True).returncode,0)
            self.assertFalse((project/"worktrees.tsv").exists())
