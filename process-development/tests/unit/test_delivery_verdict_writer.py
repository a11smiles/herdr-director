"""Verdict names come from the reviewer's tracker status ownership and the writer receipt is checked."""
from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import delivery_publish
from kit.runtime.dispatch import Refused

HEAD = "a" * 40
ACTION = dict(issue=7, pr=50, head=HEAD)


from launched import past_interpreter  # noqa: E402


def binding(statuses=None, ready="Ready", negative="Not Ready"):
    statuses = statuses if statuses is not None else [dict(name="Ready", setBy=["rev"]), dict(name="Not Ready", setBy=["rev"]),
                                                      dict(name="Todo", setBy=["human"])]
    return dict(project=dict(codex=dict(reviewer="rev"), tracker=dict(statuses=statuses), train=dict(readyStatus=ready),
                             review=dict(queue=dict(notReadyStatus=negative))))


class VerdictNameTests(unittest.TestCase):
    def test_the_reviewer_must_own_the_ready_status_first_and_the_not_ready_status_after_it(self):
        self.assertEqual(delivery_publish.verdict_name(binding(), True), "Ready")
        self.assertEqual(delivery_publish.verdict_name(binding(), False), "Not Ready")
        broken = (binding([]), binding(ready="Other"), binding(negative="Missing"),
                  binding([dict(name="Not Ready", setBy=["rev"]), dict(name="Ready", setBy=["rev"])], negative="Ready"),
                  binding([dict(name="Ready", setBy=["human"])]))
        for case in broken:
            with self.subTest(case=case["project"]["tracker"]["statuses"]), self.assertRaisesRegex(Refused, "does not identify both"):
                delivery_publish.verdict_name(case, True)


class WriteVerdictTests(unittest.TestCase):
    def write(self, *, approved, reply, source=None):
        calls = []
        with tempfile.TemporaryDirectory() as root:
            @contextmanager
            def checkout(_):
                yield dict(source or binding(), root=root)

            def run(args, **kw):
                comment = args[args.index("--comment-file") + 1] if "--comment-file" in args else None
                calls.append((args, kw, Path(comment).read_text() if comment else None))
                return reply
            with patch.object(delivery_publish, "review_checkout", checkout), patch.object(delivery_publish.subprocess, "run", run):
                verdict = "Ready" if approved else "Not Ready"
                try:
                    return delivery_publish.write_verdict({}, ACTION, dict(findings=["F1"], checks=["C1"]), verdict, approved), calls
                except Refused as error:
                    return error, calls

    def test_not_ready_verdicts_carry_the_findings_and_checks_to_the_status_writer(self):
        done = SimpleNamespace(returncode=0, stdout=json.dumps(dict(issue=7, verdict="Not Ready", head=HEAD, pr=[dict(number=50, head=HEAD)],
                                                                    result="done", read_back="Not Ready")))
        receipt, calls = self.write(approved=False, reply=done)
        self.assertEqual(receipt, dict(status="Not Ready", head=HEAD, pr=50, issue=7))
        args, kw, comment = calls[0]
        self.assertEqual(comment, "Findings:\n- F1\n\nChecks:\nC1\n")
        self.assertEqual(past_interpreter(args)[1:6], ["7", "Not Ready", "--head", HEAD, "--expected-pr"])
        self.assertEqual((kw["stdin"], kw["timeout"]), (subprocess.DEVNULL, 300))
        ready = SimpleNamespace(returncode=0, stdout=json.dumps(dict(issue=7, verdict="Ready", head=HEAD, pr=[dict(number=50, head=HEAD)],
                                                                     result="already set", status_before="Ready")))
        receipt, calls = self.write(approved=True, reply=ready)
        self.assertEqual(receipt["status"], "Ready")
        self.assertNotIn("--comment-file", calls[0][0])

    def test_a_changed_status_owner_a_failed_writer_or_a_mismatched_readback_is_refused(self):
        good = dict(issue=7, verdict="Ready", head=HEAD, pr=[dict(number=50, head=HEAD)], result="done", read_back="Ready")
        changed, calls = self.write(approved=True, reply=None, source=binding(negative="Missing"))
        self.assertRegex(str(changed), "does not identify")
        self.assertEqual(calls, [])
        error, _ = self.write(approved=True, reply=SimpleNamespace(returncode=3, stdout=""))
        self.assertRegex(str(error), r"not confirmed \(exit 3\)")
        for change in (dict(issue=8), dict(verdict="Not Ready"), dict(head="b" * 40), dict(pr=[]), dict(read_back="Todo"),
                       dict(result="already set", read_back=None), dict(result="other")):
            with self.subTest(change=change):
                error, _ = self.write(approved=True, reply=SimpleNamespace(returncode=0, stdout=json.dumps(dict(good, **change))))
                self.assertRegex(str(error), "readback does not match")


if __name__ == "__main__":
    unittest.main()
