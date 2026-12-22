import unittest
from unittest.mock import Mock

from kit.runtime import director
from kit.runtime.dispatch import Refused
from kit.runtime.task_recovery import reconcile_task_actions
from kit.runtime.workflow import begin_task
from test_effects import MemoryStore


class RecoveryRoutingTests(unittest.TestCase):
    def test_observing_the_same_lead_does_not_reset_the_specialist_handoff_deadline(self):
        from kit.runtime.task_recovery import assignment,launch_pending
        state=self.store.state
        lead=dict(id="lead",issue=41,stage="issue-team",epoch=1,status="acknowledged",terminal="t2")
        state["actions"]["lead"]=lead
        state["issueTeams"]={"41":"lead"}
        self.channel.dispatch.return_value=lead
        pending=assignment(state,"41",state["tasks"]["41"])
        for status in ("acknowledged","launched"):
            lead["status"]=status
            self.assertFalse(launch_pending(self.channel,None,state["owner"],1,"41",pending),status)
        self.channel.dispatch.assert_not_called()

    def setUp(self):
        for memory in (director.HEADS_REFUSED, director.WORKING, director.BOARD, director.OFFERED, director.ASKED):
            memory.clear()      # a selection pass of another test leaves the board it read in memory for the process
            self.addCleanup(memory.clear)   # a refused launch is remembered in memory for the process too
        self.store = MemoryStore()
        state = self.store.state
        owner = dict(machine="host", terminal="director")
        state.update(owner=owner, directorBootstrap=dict(epoch=1),
                     directorLaunch=dict(owner, id="a" * 64, state="launched"))
        for issue in (41, 42):
            begin_task(state, issue, ["Verify the written criterion."])
            state["tasks"][str(issue)].update(stage="development", scope_evidence="accepted")
        self.channel = Mock(store=self.store, cfg=dict(project="r", machine="host",
                            worktree="/project", witness="/journal/head"))
        self.channel.enabled.return_value = True
        self.channel.broker.capacity.return_value = (3, set())

    def test_an_unavailable_issue_does_not_prevent_another_eligible_issue_from_starting(self):
        self.channel.dispatch.side_effect = [Refused("missing prerequisite"), {"terminal": "worker"}]
        reconcile_task_actions(self.channel, clock=lambda: 10, locate=lambda *_: "director")
        self.assertEqual([call.args[1]["issue"] for call in self.channel.dispatch.call_args_list], [41, 42])

    def test_a_task_that_owes_the_comments_of_a_train_is_launched_before_the_others(self):
        from unittest.mock import patch
        self.channel.dispatch.return_value = {"terminal": "worker"}
        with patch("kit.runtime.director.queue_rank", side_effect=lambda state, issue: 0 if issue == 42 else 1):
            reconcile_task_actions(self.channel, clock=lambda: 10, locate=lambda *_: "director")
        self.assertEqual([call.args[1]["issue"] for call in self.channel.dispatch.call_args_list], [42, 41])

    def test_replaced_director_terminal_cannot_dispatch_using_its_old_receipt(self):
        reconcile_task_actions(self.channel, clock=lambda: 10, locate=lambda *_: "replacement")
        self.channel.dispatch.assert_not_called()
        self.assertEqual(self.store.tip, 0)

    def test_assignments_are_tracked_again_when_another_writer_moves_the_journal_first(self):
        from kit.runtime.journal import Conflict
        append, lost = self.store.append, []
        def busy(tip, state):
            if len(lost) < 2:
                # another process writes between this pass's read and its write
                lost.append(tip)
                self.store.state["directorBootstrap"]["cycle"] = len(lost)
                self.store.tip += 1
                raise Conflict("project changed during machine admission")
            return append(tip, state)
        self.store.append = busy
        self.channel.dispatch.return_value = {"terminal": "worker"}
        reconcile_task_actions(self.channel, clock=lambda: 10, locate=lambda *_: "director")
        self.assertEqual((sorted(self.store.state["taskRecovery"]), self.store.state["directorBootstrap"]["cycle"]),
                         (["41", "42"], 2))
        self.assertEqual(len(self.channel.dispatch.call_args_list), 2)
        # a journal that never settles is reported, and one that changed owner is left alone
        lost.clear()
        self.store.state.pop("taskRecovery")
        self.store.append = Mock(side_effect=Conflict("project changed during machine admission"))
        self.channel.dispatch.reset_mock()
        reconcile_task_actions(self.channel, clock=lambda: 10, locate=lambda *_: "director")
        # the assignments could not be recorded, and the launches did not wait for that write
        self.assertEqual((self.store.append.call_count, len(self.channel.dispatch.call_args_list)), (4, 2))
        def replaced(tip, state):
            self.store.state["owner"] = dict(machine="other", terminal="director")
            raise Conflict("project changed during machine admission")
        self.store.append = replaced
        self.channel.dispatch.reset_mock()
        reconcile_task_actions(self.channel, clock=lambda: 10, locate=lambda *_: "director")
        self.channel.dispatch.assert_not_called()

    def test_one_pass_starts_every_ready_issue_up_to_the_project_cap(self):
        state = self.store.state
        for issue in (43, 44):
            begin_task(state, issue, ["Verify the written criterion."])
            state["tasks"][str(issue)].update(stage="development", scope_evidence="accepted")
        state["tasks"]["44"].update(stage="recover-development", interruptedWorker="prior-worker")
        live = set()
        self.channel.broker.capacity.side_effect = lambda: (3, set(live))
        def launch(area, packet, snapshot):
            issue = packet["issue"]
            terminal = f"t{issue}"
            live.add(terminal)
            receipt = dict(id=terminal, issue=issue, status="launched", stage="development",
                           terminal=terminal, epoch=snapshot["epoch"])
            self.store.state["actions"][terminal] = receipt
            self.store.state["tasks"][str(issue)]["active"] = terminal
            return receipt
        self.channel.dispatch.side_effect = launch
        reconcile_task_actions(self.channel, clock=lambda: 10, locate=lambda *_: "director")
        self.assertEqual(live, {"t41", "t42", "t43"})
        self.assertIsNone(self.store.state["tasks"]["44"]["active"])
        remind = Mock(return_value=Mock(returncode=0))
        reconcile_task_actions(self.channel, clock=lambda: 1810, locate=lambda *_: "director", send=remind)
        self.channel.recover_development.assert_not_called()
        self.assertEqual(self.store.state["taskRecovery"]["44"].get("escalation"), {"state": "claimed", "at": 1810})

    def test_the_queue_head_is_launched_whatever_board_memory_an_earlier_test_left(self):
        director.WORKING["r"] = "2026-12-01"    # what a selection pass in the same process leaves behind
        self.setUp()                            # a test starts from a process that remembers no board
        state = self.store.state
        state["tasks"]["41"]["slotWait"] = 200
        state["tasks"]["42"]["slotWait"] = 100
        self.channel.dispatch.return_value = {"terminal": "worker"}
        reconcile_task_actions(self.channel, clock=lambda: 10, locate=lambda *_: "director")
        self.assertEqual([call.args[1]["issue"] for call in self.channel.dispatch.call_args_list], [42, 41])

    def test_the_queue_head_is_launched_before_a_task_that_waits_behind_it(self):
        state = self.store.state
        state["tasks"]["41"]["slotWait"] = 200
        state["tasks"]["42"]["slotWait"] = 100          # waiting longer: the head of the slot queue
        self.channel.dispatch.return_value = {"terminal": "worker"}
        reconcile_task_actions(self.channel, clock=lambda: 10, locate=lambda *_: "director")
        self.assertEqual([call.args[1]["issue"] for call in self.channel.dispatch.call_args_list], [42, 41])
