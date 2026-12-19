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
    OTHER = {"empty-train", "rejected-train", "verified-draft", "train-under-test", "superseded-build",   # results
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


if __name__ == "__main__":
    unittest.main()
