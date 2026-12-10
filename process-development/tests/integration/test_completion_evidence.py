from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch

from kit.runtime.director_channel import DirectorChannel,mailbox,mount_mailbox
from kit.runtime.dispatch import new_state
from kit.runtime.pull_review import ReviewTargetChanged
from kit.runtime.task_completion import completion_evidence
from test_director_split import director_command


class CompletionEvidenceTests(unittest.TestCase):
    def test_live_director_reports_pending_passed_and_changed_heads_without_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            owner=dict(machine="m",terminal="t1")
            cfg=dict(project="org/project",worktree=tmp,witness=str(Path(tmp)/"head"),machine="m",workerImage="image")
            launch="d"*64
            head="a"*40
            state=new_state(cfg["project"])
            state.update(owner=owner,directorLaunch=dict(owner,id=launch,state="launched"),
                         migrationInventory={"17":dict(pr=9,head=head,completionCheck=dict(next="complete",head=head))})
            store=Mock()
            store.read.return_value=("tip",state)
            channel=DirectorChannel(cfg,store,Mock(),Mock())
            self.addCleanup(channel.close)
            mount_mailbox(cfg,launch,["docker","run","image"])
            box=mailbox(cfg,launch)
            binding=dict(slug=cfg["project"])
            snapshots=Mock(side_effect=[dict(checkRollup="PENDING",pendingChecks=["QA"],unresolved=[]),
                                       dict(checkRollup="SUCCESS",pendingChecks=[],unresolved=[]),
                                       ReviewTargetChanged("changed")])
            def report(b,s,issue,**kwargs):
                return completion_evidence(b,s,issue,inspect=snapshots,status=lambda *_:"Complete",**kwargs)
            with patch("kit.runtime.director_channel.find_director",return_value="t1"), \
                    patch("kit.runtime.director_channel.project_binding",return_value=binding), \
                    patch("kit.runtime.task_completion.completion_evidence",side_effect=report):
                seen=[director_command(channel,box,"completion-evidence","17") for _ in range(3)]
            self.assertEqual([(r["trackerStatus"],r["validation"],r["checksVerified"]) for r in seen],
                             [("Complete","pending",False),("Complete","passed",True),("Complete","unknown",False)])
            self.assertEqual([call.args for call in snapshots.call_args_list],[(binding,9,head)]*3)
            self.assertEqual((seen[-1]["owner"],seen[-1]["verification"]),
                             ("director","Reconcile the current head of PR #9 with Task #17."))
            self.assertEqual(state["actions"],{})
