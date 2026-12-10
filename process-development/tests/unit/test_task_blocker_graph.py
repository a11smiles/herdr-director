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
                 "rule": "same-parent-peer"}] * 2}

        result = dependency_graph(self.binding, 14, observe=observe)
        self.assertEqual(result["cycles"], [[9, 14]])
        self.assertEqual(result["leaves"], [])
        self.assertEqual(visited, [14, 9])

        # a Task reachable by two routes is inspected once
        edges = {14: [9, 7], 9: [], 7: [9]}
        inspected = []
        def diamond(binding, number):
            inspected.append(number)
            return {"repository": binding["slug"], "issue": number, "relationships": [
                {"repository": binding["slug"], "number": peer, "state": "open", "rule": "same-parent-peer"}
                for peer in edges[number]]}
        result = dependency_graph(self.binding, 14, observe=diamond)
        self.assertEqual((inspected, result["leaves"], result["cycles"]), ([14, 9, 7], [9], []))

    def test_a_graph_for_another_repository_cannot_be_used_to_park_this_task(self):
        def wrong_repository(binding, number):
            return {"repository": "owner/elsewhere", "issue": number, "relationships": []}

        with self.assertRaisesRegex(Refused, "another issue"):
            dependency_graph(self.binding, 2359, observe=wrong_repository)

    def test_malformed_tracker_answers_are_refused_before_a_dependency_report(self):
        base = "https://api.github.com/repos/owner/project/issues/"
        issue = {"url": base + "5", "number": 5}
        edge = lambda n, **extra: dict({"url": base + str(n), "number": n, "state": "open"}, **extra)
        cases = (
            ("issue number", lambda c: None, 0, "positive issue number"),
            ("not an issue", lambda c: "text" if c == ["api", "repos/owner/project/issues/5"] else [[]], 5, "did not return an issue"),
            ("bad url", lambda c: dict(issue, url="https://example.com/x"), 5, "invalid issue URL"),
            ("other issue", lambda c: dict(issue, number=6), 5, "different source issue"),
            ("no pages", lambda c: issue if len(c) == 2 else [], 5, "incomplete"),
            ("page not a list", lambda c: issue if len(c) == 2 else [{}], 5, "incomplete"),
            ("repeated edge", lambda c: issue if len(c) == 2 else [[edge(7), edge(7)]], 5, "invalid or repeated"),
            ("bad state", lambda c: issue if len(c) == 2 else [[edge(7, state="merged")]], 5, "invalid or repeated"),
            ("edge number", lambda c: issue if len(c) == 2 else [[edge(7, number=8)]], 5, "invalid or repeated"),
        )
        for name, read, number, message in cases:
            with self.subTest(name), self.assertRaisesRegex(Refused, message):
                blocker_report(self.binding, number, read=read)
