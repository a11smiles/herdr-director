from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime.dispatch import Refused
from kit.runtime.task_completion import write_status


class CompletionStatusWriterTests(unittest.TestCase):
    def setUp(self):
        scratch=tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root=Path(scratch.name)
        self.checkout=root/"project"
        remote=root/"fixture.git"
        subprocess.run(["git","init","-q","--bare",remote],check=True)
        subprocess.run(["git","init","-q",self.checkout],check=True)
        self.git("-c","user.name=Fixture","-c","user.email=fixture@example.org","commit","--allow-empty","-qm","Work")
        self.head=self.git("rev-parse","HEAD")
        self.git("remote","add","origin",str(remote))
        self.git("push","-q","origin","HEAD:refs/pull/440/head")
        self.binding={"root":str(self.checkout)}
        self.writer=root/"set-status"
        provider=patch("kit.runtime.config.registered_program",return_value=str(self.writer))
        provider.start()
        self.addCleanup(provider.stop)

    def git(self,*args):
        return subprocess.check_output(["git","-C",self.checkout,*args],text=True).strip()

    def test_moved_head_never_invokes_the_completion_writer(self):
        fence=Mock()
        with self.assertRaisesRegex(Refused,"task head changed"):
            write_status(self.binding,413,"Complete",440,"f"*40,fence)
        fence.assert_not_called()

    def test_writer_at_verified_revision_must_confirm_the_requested_issue_and_status(self):
        self.writer.write_text('#!/bin/sh\ngit rev-parse HEAD > "$PROCESS_PROJECT_ROOT/observed"\necho "#414 Status: Complete"\n')
        self.writer.chmod(0o755)
        fence=Mock()
        with self.assertRaisesRegex(Refused,"writer needs readback"):
            write_status(self.binding,413,"Complete",440,self.head,fence)
        self.assertEqual((self.checkout/"observed").read_text().strip(),self.head)
        self.writer.write_text("#!/bin/sh\necho \"Refused: #413 can't be Complete until delivery-check passes on its PR at the pushed head:\" >&2\necho '- PR #440: missing Head line' >&2\nexit 2\n")
        from kit.runtime.task_completion import DeliveryCheckFailed
        with self.assertRaises(DeliveryCheckFailed) as error:
            write_status(self.binding,413,"Complete",440,self.head,Mock())
        self.assertEqual(error.exception.gaps,["missing Head line"])
        fence.assert_called_once_with()
        self.assertEqual(self.git("worktree","list","--porcelain").count("worktree "),1)

    def test_registered_writer_confirms_completion_for_the_assigned_issue(self):
        self.writer.write_text('#!/bin/sh\nprintf "#%s Status: %s\\n" "$1" "$2"\n')
        self.writer.chmod(0o755)
        fence=Mock()
        write_status(self.binding,413,"Complete",440,self.head,fence)
        fence.assert_called_once_with()
