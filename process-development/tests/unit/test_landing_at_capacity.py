import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from kit.runtime import director_channel
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict


class LandingAtCapacity(unittest.TestCase):
    def channel(self, state):
        store = Mock(read=Mock(return_value=("tip", state)))
        return SimpleNamespace(cfg=dict(machine="m", worktree="/w"), store=store, enabled=lambda: True)

    def test_a_merged_existing_pull_request_is_landed_while_every_seat_is_taken(self):
        state = dict(epoch=3, owner=dict(machine="m"), tasks={"7": {}}, landedTasks={"5": {}},
                     migrationInventory={"5": {}, "7": {}, "8": {}, "9": {}, "10": {}})
        channel = self.channel(state)
        asked, said, landed = [], [], []
        def queue(binding, tracked):
            asked.append(sorted(tracked))
            return dict(finished=[8, 9, 10])
        def inspect(binding, issue):
            if issue == 9:
                return dict(next="resume-existing-pr", pulls=[dict(pr=90, state="OPEN", head="o")])
            return dict(next="verify-landed-task", pulls=[dict(pr=issue * 10, state="MERGED", head="h%d" % issue)])
        moved = [2]
        def land(store, machine, binding, issue, pr, head):
            if issue == 8 and moved[0]:
                # the journal took another revision while the merge was being read: the import is made again at once
                moved[0] -= 1
                raise Conflict("project changed during machine admission")
            if issue == 10:
                raise Refused("Task needs confirmed Merged or Done tracker status")
            landed.append((issue, pr, head))
            return dict(status="Merged")
        done = director_channel.land_finished(channel, 3, binding=dict(slug="o/r"), queue=queue, inspect=inspect, land=land,
                                              out=said.append)
        # only existing pull requests that are neither registered Tasks nor landed are asked about
        self.assertEqual(asked, [[8, 9, 10]])
        self.assertEqual((done, landed, moved), ([8], [(8, 80, "h8")], [0]))
        self.assertEqual(said, ["Task #8 landed: PR #80 merged and its tracker status is Merged; recorded while every team seat is taken",
                                "Task #10 not landed yet: Task needs confirmed Merged or Done tracker status"])

    def test_nothing_is_read_when_no_existing_pull_request_is_open_work_or_the_owner_changed(self):
        queue = Mock()
        state = dict(epoch=3, owner=dict(machine="m"), tasks={"7": {}}, landedTasks={"5": {}}, migrationInventory={"5": {}, "7": {}})
        self.assertEqual(director_channel.land_finished(self.channel(state), 3, binding={}, queue=queue), [])
        state = dict(epoch=4, owner=dict(machine="m"), tasks={}, landedTasks={}, migrationInventory={"8": {}})
        self.assertEqual(director_channel.land_finished(self.channel(state), 3, binding={}, queue=queue), [])
        queue.assert_not_called()


if __name__ == "__main__":
    unittest.main()
