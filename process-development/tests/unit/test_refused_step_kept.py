"""A stop the Governor held for repair still names the step the process was refused at, so a re-examination runs it again."""
import unittest

from kit.runtime import stop_rulings


def stopped(**own):
    state = dict(project="p", actions={}, stages={}, epoch=1, tasks={"123": {}})
    return stop_rulings.task_stop(state, 123, state["tasks"]["123"], dict(receipt="r1", reason="publish-task-pr has been refused for 30 minutes", **own), 50)


def step(own):
    return stop_rulings.refused_step(own)


class RefusedStepTests(unittest.TestCase):
    def test_a_stop_made_again_keeps_the_refused_step_and_an_old_one_is_known_by_its_words(self):
        self.assertEqual(step(stopped(stage="publish-task-pr", resume="publish-task-pr", refused="publish-task-pr")), "publish-task-pr")
        self.assertEqual(step(dict(stopped="verify-task-completion has been refused for 30 minutes for the same reason (x)")),
                         "verify-task-completion")
        self.assertIsNone(step(dict(stopped="the plan stage has no turn left")))


if __name__ == "__main__":
    unittest.main()
