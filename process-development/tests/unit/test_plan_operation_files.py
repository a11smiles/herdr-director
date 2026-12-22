"""The files of a returned plan operation are compared as a set, and a return that holds no file list takes no correction."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from kit.runtime import worker_receipts
from kit.runtime.dispatch import Refused

CRITERION = "The page lists every sponsor."
PLAN = f"## Criterion 1\n> {CRITERION}\nRun the sponsor test with its full command.\n## Scope\n- `src/b.js`\n- `src/a.js`\n"


def draft(files):
    """Deliver PLAN as the architect's refinement of a returned operation whose held files are `files`."""
    with tempfile.TemporaryDirectory() as tmp:
        area = Path(tmp) / "area"
        (area / "outbox").mkdir(parents=True)
        raw = json.dumps(dict(issue=7, previous="p" * 64, text=PLAN)).encode()
        digest = hashlib.sha256(raw).hexdigest()
        (area / "outbox" / (digest + ".assessment")).write_bytes(raw)
        task = dict(criteria=[CRITERION], planOperation=dict(head="a" * 40, files=files))
        state = dict(tasks={"7": task}, actions={}, stages={})
        action = dict(issue=7, previousPlan="p" * 64, stage="refinement", planReturn=dict(kind="operation", answer="x"))
        env = SimpleNamespace(cfg=dict(witness=str(Path(tmp) / "head")), state=state, action=action, area=area, digest=digest)
        return worker_receipts.assess_refinement(env)


class FilesTests(unittest.TestCase):
    def test_the_same_files_in_another_order_are_the_same_files(self):
        self.assertIsNotNone(draft(["src/a.js", "src/b.js"]))

    def test_a_return_that_holds_no_file_list_refuses_the_correction(self):
        with self.assertRaises(Refused):
            draft(None)


if __name__ == "__main__":
    unittest.main()
