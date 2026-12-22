"""A Requirement whose correction ended with nothing the analyst can write is reviewed afresh, once, though its text is unchanged."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
from contextlib import nullcontext
from copy import deepcopy
import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import analyst
from kit.runtime.authority import canonical
from kit.runtime.plans import save_bytes
from test_effects import MemoryStore


class AfreshTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        subprocess.run(["git", "init", "-q", self.root], check=True)
        subprocess.run(["git", "-C", self.root, "-c", "user.name=F", "-c", "user.email=f@example.invalid",
                        "commit", "--allow-empty", "-qm", "fixture"], check=True)
        self.store = MemoryStore()
        self.store.state.update(project="r", owner=dict(machine="m", terminal="t1"))
        self.cfg = dict(witness=str(self.root / "head"), project="r", machine="m",
                        targets={"requirement-review": dict(harness="codex", role="business-analyst", model="fixture-model")})
        self.binding = dict(slug="r", root=str(self.root))
        self.context = dict(repository="r", requirement=dict(number=2, criteria=["Return the result."]), feature=dict(number=1),
                            tasks=[dict(number=3, state="open", criteria=["Implement."], dependencies=[])], questions=[],
                            size=dict(ready=True, proposedCount=1, otherIteration=[]))
        archive = self.root / "head.requirement-evidence"
        digest = hashlib.sha256(canonical(self.context)).hexdigest()
        packet = save_bytes(archive, canonical(dict(context=dict(self.context, digest=digest), head="h")))
        report = save_bytes(archive, canonical(dict(outcomes=[], criteria=[])))
        self.store.state["actions"]["a1"] = dict(id="a1", status="settled", epoch=1, ordinal=1, cause="c", evidence=packet,
                                                 contextDigest=digest, assessment=report, disposition="approved")
        self.store.state["stages"]["2/requirement-review"] = ["a1"]

    def assess(self):
        observe = lambda *_: dict(deepcopy(self.context), digest=hashlib.sha256(canonical(self.context)).hexdigest())
        return analyst.assess(self.cfg, self.store, self.binding, 2, lambda: True, lambda: (3, []), observe=observe,
                              checkout=lambda _: nullcontext(dict(root=str(self.root))), send=Mock())

    def test_a_review_the_correction_marked_afresh_is_sent_again_once_for_the_same_text(self):
        done = dict(ready=True, gaps=[], questionRoutes=[])
        with patch.object(analyst, "evaluate", return_value=done), patch.object(analyst, "deliver", return_value=dict(id="a2")) as deliver:
            self.assess()
            deliver.assert_not_called()
            self.store.state["requirementCorrections"] = {"2": dict(reviewAfresh="a1")}
            result = self.assess()
        self.assertEqual((result["next"], result["receipt"]), ("await-requirement-review", "a2"))
        deliver.assert_called_once()


if __name__ == "__main__":
    unittest.main()
