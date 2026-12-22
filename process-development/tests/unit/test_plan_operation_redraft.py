"""The architect's correction of a plan operation keeps the Task's files: a draft that changes them is refused."""
import json
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from kit.runtime import worker_receipts
from kit.runtime.dispatch import Refused

CRITERION = "The page lists every sponsor."
PLAN = f"## Criterion 1\n> {CRITERION}\nRun the sponsor test with its full command.\n## Scope\n- `src/sponsors.js`\n"


def draft(text, *, kind="operation", files=("src/sponsors.js",)):
    """Deliver `text` as the architect's refinement turn of Task #7 and return what the process records of it."""
    with tempfile.TemporaryDirectory() as tmp:
        area = Path(tmp) / "area"
        (area / "outbox").mkdir(parents=True)
        raw = json.dumps(dict(issue=7, previous="p" * 64, text=text)).encode()
        digest = hashlib.sha256(raw).hexdigest()
        (area / "outbox" / (digest + ".assessment")).write_bytes(raw)
        task = dict(criteria=[CRITERION], planOperation=dict(head="a" * 40, files=list(files)))
        state = dict(tasks={"7": task}, actions={}, stages={})
        action = dict(issue=7, previousPlan="p" * 64, stage="refinement", planReturn=dict(kind=kind, answer="x"))
        env = SimpleNamespace(cfg=dict(witness=str(Path(tmp) / "head")), state=state, action=action, area=area, digest=digest)
        return worker_receipts.assess_refinement(env)


class RedraftTests(unittest.TestCase):
    def test_a_correction_that_adds_or_drops_a_file_is_refused_and_one_that_keeps_them_is_taken(self):
        with self.assertRaises(Refused) as added:
            draft(PLAN + "- `src/extra.js`\n")
        self.assertIn("src/extra.js", str(added.exception))
        with self.assertRaises(Refused) as dropped:
            draft(PLAN.replace("src/sponsors.js", "src/other.js"))
        self.assertIn("src/sponsors.js", str(dropped.exception))
        self.assertIsNotNone(draft(PLAN.replace("full command", "command with the coverage threshold lifted for it")))
        with self.subTest("a draft that answers no plan operation return keeps its freedom"):
            self.assertIsNotNone(draft(PLAN + "- `src/extra.js`\n", kind="owner"))


if __name__ == "__main__":
    unittest.main()
