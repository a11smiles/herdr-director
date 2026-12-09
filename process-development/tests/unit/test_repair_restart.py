import unittest
from unittest.mock import Mock

from kit.runtime.director import claim, pending_repair, retire
from kit.runtime.monitor import reconcile_ack
from kit.runtime.review_repair import admit_repair
from test_effects import MemoryStore


class RepairRestartTests(unittest.TestCase):
    def test_replacement_observes_original_pre_ack_launch_without_sending_again(self):
        for status in ("reserved", "launched"):
            with self.subTest(status=status):
                store = MemoryStore()
                state = store.state
                rejection = dict(record="f"*64, drop=dict(pr=440, head="a"*40, reason="conflict", files=["model.md"]))
                state.update(owner=dict(machine="m", terminal="t1"),
                             directorLaunch=dict(machine="m", terminal="t1", state="launched", id="a"*64),
                             migrationInventory={"413": dict(next="resume-existing-pr", pr=440, head="a"*40)},
                             repairQueue=dict(epoch=1, routes=[dict(issue=413, next="verify-existing-pr", trainRejection=rejection)]))
                action = admit_repair(state, 413, rejection, 1)
                action.update(status=status, transport="send-claimed", reservedAt=1)
                if status == "launched":
                    action["terminal"] = "t2"
                retire(state, "m", "t1", "m", replace_local=True)
                state["directorLaunch"] = dict(machine="m", terminal="t3", state="launched", id="b"*64)
                self.assertEqual(claim(state, "m", "t3"), 1)
                find = Mock(return_value="t2")
                send = Mock()
                cfg = dict(machine="m", project=state["project"], worktree="/project", acknowledgmentDeadlineSeconds=5)
                reconcile_ack(cfg, store, action["id"], lambda: True, {"development": send}, find=find, now=lambda: 10)
                find.assert_called_once_with(action["id"], "t1", "/project")
                send.assert_not_called()
                self.assertEqual(store.state["actions"][action["id"]]["terminal"], "t2")

    def test_prior_epoch_reservation_cannot_authorize_local_recovery(self):
        self.assertFalse(pending_repair(dict(epoch=2, actions={"old": dict(epoch=1, status="reserved", repairPr=440)})))
