from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.workspace import checkout, mount_checkout, Refused


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root/"project"
        subprocess.run(["git","init","-q",self.repo],check=True)
        (self.repo/".gitattributes").write_text("content export-ignore\n")
        (self.repo/"content").write_bytes(b"reviewed\0data")
        self.git("add",".")
        self.git("-c","user.name=fixture","-c","user.email=fixture@localhost","commit","-qm","fixture")
        self.revision = self.git("rev-parse","HEAD").strip()

    def git(self,*args):
        return subprocess.check_output(["git","-C",self.repo,*args],text=True)

    def test_worker_gets_exact_tree_without_private_or_dirty_host_files(self):
        (self.repo/"content").write_text("dirty")
        (self.repo/"untracked").write_text("local")
        target = checkout(self.root/"actions",self.repo,"fixture","a"*64,self.revision,writable=True)
        self.assertEqual((target/"content").read_bytes(),b"reviewed\0data")
        def worker_git(*args):
            return subprocess.check_output(["git","-C",target,*args],text=True).strip()
        self.assertEqual(worker_git("rev-parse","HEAD"),self.revision)
        self.assertEqual(worker_git("rev-parse","--is-shallow-repository"),"true")
        self.assertEqual(worker_git("remote"),"")
        self.assertEqual(worker_git("status","--porcelain"),"")
        self.assertFalse((target/".git/objects/info/alternates").exists())
        self.assertFalse((target/"untracked").exists())
        (target/"content").write_text("worker update")
        self.assertEqual((self.repo/"content").read_text(),"dirty")
        with self.assertRaises(FileExistsError):
            checkout(self.root/"actions",self.repo,"fixture","a"*64,self.revision,writable=True)
        self.assertEqual((target/"content").read_text(),"worker update")
        named=checkout(self.root/"actions",self.repo,"fixture","b"*64,self.revision,writable=True,
                       branch="issue-413-show-team-ids")
        self.assertEqual(subprocess.check_output(["git","-C",named,"branch","--show-current"],text=True).strip(),
                         "issue-413-show-team-ids")
        self.assertEqual(subprocess.check_output(["git","-C",named,"rev-parse","HEAD"],text=True).strip(),self.revision)

    def test_external_link_is_refused(self):
        (self.repo/"outside").symlink_to("/etc")
        self.git("add","outside")
        self.git("-c","user.name=fixture","-c","user.email=fixture@localhost","commit","-qm","link")
        with self.assertRaises(Refused):
            checkout(self.root/"actions",self.repo,"fixture","a"*64,self.git("rev-parse","HEAD").strip(),writable=False)

    def test_review_mount_is_readonly(self):
        args = mount_checkout(["docker","run","image","worker"],"image",self.repo,writable=False)
        self.assertIn(f"type=bind,source={self.repo.resolve()},target=/workspace,readonly",args)
        self.assertEqual(args[-3:],["--workdir=/workspace","image","worker"])
