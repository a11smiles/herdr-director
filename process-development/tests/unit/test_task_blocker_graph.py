"""Only recorded, actionable dependencies can hold an issue in its requirement."""
import unittest

from kit.runtime.blockers import blocker_report, dependency_graph
from kit.runtime.dispatch import Refused


class TaskBlockerGraphTests(unittest.TestCase):
    binding = {"slug": "owner/project", "project": {}}

    def test_a_bug_from_another_iteration_cannot_block_a_task(self):
        path = "repos/owner/project/issues/"
        def issue(number, kind):
            return {"url": "https://api.github.com/" + path + str(number),
                    "number": number, "state": "open", "type": {"name": kind}}

        def read(command):
            if command == ["api", path + "2359"]:
                return issue(2359, "Task")
            self.assertEqual(command, ["api", "--paginate", "--slurp",
                                       path + "2359/dependencies/blocked_by?per_page=100"])
            return [[issue(3030, "Bug")]]

        result = dependency_graph(self.binding, 2359, observe=lambda binding, number:
                                  blocker_report(binding, number, read=read))
        self.assertEqual(result["relationships"][0]["rule"], "different-type")
        self.assertEqual(result["edges"], {"2359": []})
        self.assertEqual(result["leaves"], [2359])

    def test_a_native_peer_cycle_is_reported_once_without_revisiting_either_task(self):
        visited = []
        def observe(binding, number):
            visited.append(number)
            peer = {14: 9, 9: 14}[number]
            return {"repository": binding["slug"], "issue": number, "relationships": [
                {"repository": binding["slug"], "number": peer, "state": "open",
                 "rule": "same-parent-peer"}]}

        result = dependency_graph(self.binding, 14, observe=observe)
        self.assertEqual(result["cycles"], [[9, 14]])
        self.assertEqual(result["leaves"], [])
        self.assertEqual(visited, [14, 9])

    def test_a_graph_for_another_repository_cannot_be_used_to_park_this_task(self):
        def wrong_repository(binding, number):
            return {"repository": "owner/elsewhere", "issue": number, "relationships": []}

        with self.assertRaisesRegex(Refused, "another issue"):
            dependency_graph(self.binding, 2359, observe=wrong_repository)
