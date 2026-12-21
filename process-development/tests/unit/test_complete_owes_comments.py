"""A finished Task whose delivered head collects a review comment is given its owner, whatever its artifact says."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kit.runtime import review_threads

PUBLISHED, ARTIFACT = "f7c24d07b59301b77710727430cb76180ed972e6", "af108ad61551551315ed786ccae70925b8147703"
THREAD = dict(author="copilot-pull-request-reviewer", finding=False, line=58, path=".github/scripts/verify-app-deploy.sh",
              thread="PRRT_kwDOWBses87HN4ec", train=dict(pr=930))


def state(**task):
    """As Task #361 stood at 21:13Z: complete on f7c24d07, its artifact (the last approved development turn) at af108ad6."""
    base = dict(stage="complete", active=None, artifact="art", publication=dict(pr=707, head=PUBLISHED, merged=False),
                completionCheck=dict(next="complete", pr=707, head=PUBLISHED, status="Ready"))
    return dict(actions=dict(art=dict(head=ARTIFACT)), reviewThreads={"707": dict(head=PUBLISHED, issue=361, threads=[THREAD])},
                tasks={"361": dict(base, **task)})


class OwedTests(unittest.TestCase):
    def test_a_finished_task_owes_the_comments_on_the_head_its_completion_delivered(self):
        live = state()
        self.assertEqual(review_threads.owed_registered(live, "361", live["tasks"]["361"]), [THREAD])
        self.assertEqual(review_threads.own_heads(live, live["tasks"]["361"]), {ARTIFACT, PUBLISHED})

    def test_nothing_is_owed_on_a_head_no_stage_of_the_task_made_or_delivered(self):
        for task in (dict(completionCheck=dict(next="complete", head="other")), dict(completionCheck=dict(next="resolve-task-gates", head=PUBLISHED)),
                     dict(stage="qa", completionCheck=None), dict(active="lead"), dict(correction="c")):
            live = state(**task)
            self.assertEqual(review_threads.owed_registered(live, "361", live["tasks"]["361"]), [])

    def test_the_task_is_returned_to_development_for_them_from_complete(self):
        live = state()
        with tempfile.TemporaryDirectory() as tmp, patch("kit.runtime.gate_findings.route", return_value=dict(stage="development")) as route:
            changes = review_threads.route_registered(dict(slug="o/r"), live, "361", live["tasks"]["361"], Path(tmp) / "evidence")
        self.assertEqual(changes, dict(stage="development"))
        self.assertEqual(route.call_args.args[4]["failed"], ["threads"])
        self.assertEqual(route.call_args.args[4]["head"], PUBLISHED)


if __name__ == "__main__":
    unittest.main()
