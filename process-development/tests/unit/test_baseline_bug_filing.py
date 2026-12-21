"""promotion_baseline.file_baseline_bugs: the durable Bug/child writer is bound to the train base."""
from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import promotion_baseline as pb
from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes

BASE, TRAIN = "b" * 40, "t" * 40


from launched import past_interpreter  # noqa: E402


class BaselineFilingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.storage, self.journal = self.dir / "storage", self.dir / "journal"
        default = dict(head=BASE, pr=4, base=BASE)
        self.report = dict(defaultEvidence=save_bytes(self.storage, canonical(default)),
                           rows=[dict(id="r1", verdict="BASELINE", tests=["t1"]), dict(id="r2", verdict="NEW", tests=["t2"])])
        self.train = dict(base=BASE, head=TRAIN, pr=4)
        self.matches = dict(bugs={"t1": None})
        self.head = BASE
        self.filed = dict(main_sha=BASE, exit=0, errors=[], tasks={"r1 t1": 12}, bugs={"r1 t1": 11})
        self.rc = 0

    def file(self, train=None):
        @contextmanager
        def checkout(binding):
            yield dict(root=str(self.dir), project={})

        def run(cmd, **kw):
            if self.rc == 0 and self.filed is not None:
                Path(cmd[cmd.index("--json") + 1]).write_text(json.dumps(self.filed))
            self.sent = json.loads(Path(past_interpreter(cmd)[2]).read_bytes())
            return subprocess.CompletedProcess(cmd, self.rc, b"out", b"err")
        configure = {"configure": lambda project: dict(parsers={})}
        with patch.object(pb, "review_checkout", checkout), patch.object(pb.subprocess, "check_output", lambda *a, **k: self.head + "\n"), \
                patch.object(pb.runpy, "run_path", return_value=configure), patch.object(pb, "restore_reports"), \
                patch.object(pb.subprocess, "run", run):
            return pb.file_baseline_bugs(dict(slug="o/r"), train or self.train, self.report, self.matches, self.storage,
                                         self.journal, 0)

    def test_confirmed_bug_and_task_children_are_returned_with_their_receipt_and_log(self):
        result = self.file()
        self.assertEqual(set(result), {"receipt", "log"})
        self.assertEqual(self.sent["train_head"], TRAIN)
        self.assertEqual([r["bugs"] for r in self.sent["rows"]], [dict(t1=None), None])
        from kit.runtime.plans import read_plan
        self.assertEqual(json.loads(read_plan(self.storage, result["receipt"])), self.filed)

    def test_filing_is_refused_for_stale_evidence_a_moved_default_branch_or_a_failed_writer(self):
        with self.assertRaisesRegex(Refused, "default-branch evidence"):
            self.file(train=dict(self.train, pr=5))
        self.head = "0" * 40
        with self.assertRaises(pb.ReviewTargetChanged):
            self.file()
        self.head = BASE
        for name, (rc, filed, text) in {
                "writer failed": (1, None, "needs reconciliation"),
                "no receipt": (0, None, "needs reconciliation"),
                "other main": (0, dict(self.filed, main_sha="0" * 40), "did not confirm"),
                "errors": (0, dict(self.filed, errors=["x"]), "did not confirm"),
                "missing child": (0, dict(self.filed, tasks={"r1 t1": 0}), "did not confirm")}.items():
            with self.subTest(name):
                self.rc, self.filed = rc, filed
                with self.assertRaisesRegex(Refused, text):
                    self.file()
