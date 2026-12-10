import unittest

from kit.runtime.refill import dependency_waits


class DependencyWaitTests(unittest.TestCase):
    def test_director_polling_resumes_only_the_current_interrupted_assignment(self):
        state = dict(tasks={"413": dict(stage="recover-development", interruptedWorker="current")},
                     workerRefills={"old": dict(issue=413, missingWorker=True),
                                    "current": dict(issue=413, signal="waiting")})
        self.assertEqual(list(dependency_waits(state)), ["current"])
        state["tasks"]["413"].update(stage="development", active="replacement")
        self.assertEqual(list(dependency_waits(state)), [])
        state["workerRefills"]["replacement"] = dict(issue=413, missingWorker=True)
        self.assertEqual(list(dependency_waits(state)), ["replacement"])
        state["tasks"]["413"]["stage"] = "complete"
        self.assertEqual(list(dependency_waits(state)), [])
