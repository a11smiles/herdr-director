from pathlib import Path
import tempfile
import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.handoff_artifact import export_artifact, restore_artifact
from kit.runtime.train_source import git
from kit.runtime.worker_receipts import action_area


def _area_of(cfg, action):
    return action_area(cfg, action)


class PortableArtifactTests(unittest.TestCase):
    def test_shallow_developer_history_and_agent_notes_resume_on_a_fresh_host(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source=root/"source"
            source.mkdir()
            git(source,"init","--quiet","--template=","-b","main")
            for text in ("first","approved change"):
                (source/"work").write_text(text)
                git(source,"add","work")
                git(source,"-c","user.name=Test","-c","user.email=t@localhost","commit","-qm",text)
            head=git(source,"rev-parse","HEAD")
            action=dict(id="a"*64,head=head,attribution="d"*64)
            first=dict(project="o/r",checkoutRoot=str(root/"a/workers"))
            second=dict(project="o/r",checkoutRoot=str(root/"b/workers"))
            area=_area_of(first,action["id"])
            area.mkdir(parents=True)
            initial=area/("verified-"+head+".git")
            git(root,"clone","--bare","--quiet","--depth=1",source.as_uri(),initial)
            git(initial,"update-ref","refs/heads/result",head)
            git(initial,"-c","user.name=Test","-c","user.email=t@localhost","notes","--ref=agent","add","-m","verified note",head)
            (initial/"process-attribution").write_text(action["attribution"])
            (initial/"hooks/post-update").write_text("private hook must stay here")
            archive=root/"history.pack"
            meta=export_artifact(first,action,archive)
            self.assertEqual(meta["shallow"],[head])
            restore_artifact(second,action,meta,archive)
            restored=_area_of(second,action["id"])/initial.name
            self.assertEqual(git(restored,"show",head+":work"),"approved change")
            self.assertEqual(git(restored,"notes","--ref=agent","show",head),"verified note")
            self.assertEqual(git(restored,"remote"),"")
            self.assertFalse((restored/"hooks/post-update").exists())
            restore_artifact(second,action,meta,archive)
            with self.assertRaisesRegex(Refused,"signed developer"):
                restore_artifact(second,dict(action,head="c"*40),meta,archive)
