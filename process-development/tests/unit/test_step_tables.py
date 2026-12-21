"""Every step name a train path can record has a handler, or is declared as one the record itself answers.

The step names are read from the source: each lowercase hyphenated word in the modules of a path is either a step
with a handler, a step the slot's record answers, or listed here as not a step at all. A new step name therefore
fails this test until it is given a handler or is classified."""
import ast
from pathlib import Path
import re
import unittest

import kit
from kit.runtime.promotion import PromotionService

RUNTIME = Path(list(kit.__path__)[0]) / "runtime"


def words(*modules):
    found = set()
    for module in modules:
        for node in ast.walk(ast.parse((RUNTIME / module).read_text())):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.fullmatch(r"[a-z]+(-[a-z]+)+", node.value):
                found.add(node.value)
    return found


class PromotionSteps(unittest.TestCase):
    # What the slot's record carries besides a preparation step, and words that are not steps.
    RECORD = {"verify-promotion-gates", "reconcile-merged-train"}
    OTHER = {"assemble-train", "identify-build-failure",                       # the build's names, translated on reading
             "assembly-security-failed", "empty-train", "rejected-train",      # results of a completed slot
             "train-promotion", "train-reconciliation", "principal-review", "train-metadata", "trusted-train",
             "matrix-dependencies", "worker-kit", "not-ready", "verify-bugs", "ls-remote", "rev-parse"}

    def test_every_promotion_step_has_a_handler_or_is_answered_by_the_record(self):
        service = PromotionService.__new__(PromotionService)
        names = words(*(path.name for path in RUNTIME.glob("promotion*.py")))
        unowned = {name for name in names - self.OTHER - self.RECORD - PromotionService.SETTLED if not service.step_for(name)}
        self.assertEqual(unowned, set())
        # The promotion's build isolation hands back the build's own step names (promotion_rebuild._isolate_step).
        known = names | words("assembly_service.py")
        self.assertEqual({name for name in PromotionService.SETTLED | set(PromotionService.UNRESOLVED) if name not in known}, set())
        self.assertEqual({name for name in self.OTHER if service.step_for(name)}, set())


class BuildSteps(unittest.TestCase):
    OTHER = {"empty-train", "rejected-train", "verified-draft", "train-under-test", "superseded-build", "deferred-for-promotion",   # results
             "build-fails-before-members", "failure-predates-selection", "reject-train",                        # the last step of a rejected build
             "train-build", "train-promotion", "train-metadata", "train-publish", "train-record",
             "drop-failed-member-checks", "resolve-matrix-failures",               # promotion's names, passed to shared code
             "ls-remote", "rev-parse", "rev-list", "merge-base", "update-ref"}

    def test_every_build_step_is_in_the_one_table_of_handlers(self):
        from kit.runtime import assembly_service
        names = words("assembly_service.py", "assembly_publish.py")
        self.assertEqual(names - self.OTHER - set(assembly_service.STEP_METHODS), set())
        for step, method in assembly_service.STEP_METHODS.items():
            self.assertTrue(callable(getattr(assembly_service.AssemblyService, method)), step)


class ReviewSteps(unittest.TestCase):
    # reconcile-final-review is the Director's own step on a review limit, shown in its context (context.py).
    # owner-decision is the stage of a Task whose spent review is stopped for the Governor, not a step of the job.
    OTHER = {"completed-work-review", "delivery-review", "reconcile-final-review", "owner-decision"}

    def test_every_delivery_review_step_is_in_the_one_table_and_an_unknown_one_is_refused(self):
        from unittest.mock import Mock
        from kit.runtime import scheduled_review
        from kit.runtime.dispatch import Refused
        from kit.runtime.jobs import finish_review_inventory
        self.assertEqual(words("scheduled_review.py") - self.OTHER - set(scheduled_review.PREPARED), set())
        for step, method in scheduled_review.PREPARED.items():
            if method:
                self.assertTrue(callable(getattr(scheduled_review.ScheduledReview, method)), step)
            else:
                # a step nothing takes on ends the candidate's part of the slot
                job = dict(inventory="i", candidates=[dict(issue=1)], preparations={"1": dict(next=step)})
                finish_review_inventory(job)
                self.assertEqual(job.get("state"), "complete", step)
        slot = "o/r/completed-work-review/2026-12-19T06:00:00+00:00"
        state = dict(owner=dict(machine="m"), epoch=1, jobs={slot: dict(job="completed-work-review", state="reserved", inventory="i",
                     candidates=[dict(issue=1, pr=2, head="h")], preparations={"1": dict(next="invented-step")})})
        service = scheduled_review.ScheduledReview(dict(machine="m"), Mock(read=Mock(return_value=("tip", state))), lambda: True)
        self.addCleanup(service.close)
        # a step this kit has no handler for is prepared again, said once, and stops no other candidate (audit/reviews)
        service.advance()
        self.assertNotIn("1", state["jobs"][slot]["preparations"])


if __name__ == "__main__":
    unittest.main()
