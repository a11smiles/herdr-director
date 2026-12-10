"""Authenticated incidental observations and product questions are retained once per issue and digest."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import incidental
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from test_effects import MemoryStore

ACTION = "a" * 64
GOOD = dict(title="Flaky fixture", observed="It fails once in ten runs.", outcome="Filed for the backlog.")


class SignedReportTests(unittest.TestCase):
    def test_only_regular_named_bounded_receipts_with_a_valid_worker_signature_are_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            area = Path(tmp)
            (area / "outbox").mkdir()
            report = json.dumps(GOOD).encode()
            digest = hashlib.sha256(report).hexdigest()
            (area / "outbox" / (digest + ".assessment")).write_bytes(report)
            request = dict(schema=1)
            path = area / f"incidental-{digest}.json"
            path.write_text(json.dumps(dict(request=request, signature="sig")))
            verify = Mock()
            with patch.object(incidental, "Authority", return_value=Mock(verify=verify)) as authority:
                self.assertEqual(incidental.signed_report(area, ACTION, path, "incidental"), (request, digest, report))
            authority.assert_called_once_with(area / "allowed")
            verify.assert_called_once_with(request, "sig", "worker-" + ACTION)
            with self.assertRaisesRegex(Refused, "invalid worker report filename"):
                incidental.signed_report(area, ACTION, area / "other.json", "incidental")
            with self.assertRaisesRegex(Refused, "invalid worker report filename"):
                incidental.signed_report(area, ACTION, path, "product-question")
            big = area / f"incidental-{'b' * 64}.json"
            big.write_text(" " * 32769)
            with self.assertRaisesRegex(Refused, "exceeds size limit"):
                incidental.signed_report(area, ACTION, big, "incidental")
            fifo = area / f"incidental-{'c' * 64}.json"
            os.mkfifo(fifo)
            with self.assertRaisesRegex(Refused, "regular file"):
                incidental.signed_report(area, ACTION, fifo, "incidental")
            link = area / f"incidental-{'d' * 64}.json"
            link.symlink_to(path)
            with self.assertRaises(OSError):
                incidental.signed_report(area, ACTION, link, "incidental")


class RetainWorkerReportTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.cfg = dict(machine="m", witness=str(self.dir / "head"))
        self.store = MemoryStore()
        self.store.state.update(project="o/r", owner=dict(machine="m"),
                                actions={ACTION: dict(epoch=1, issue=7, stage="development"),
                                         "b" * 64: dict(epoch=1, issue=7, stage="qa")})

    def retain(self, observation, *, name="incidental-x.json", action=ACTION, request=None, raw=None):
        raw = raw if raw is not None else json.dumps(observation).encode()
        digest = hashlib.sha256(raw).hexdigest()
        operation = "product-question" if name.startswith("product-question-") else "incidental"
        state = self.store.state
        sent = request or dict(schema=1, operation=operation, project="o/r", epoch=1, issue=7,
                               stage=state["actions"][action]["stage"] if action in state["actions"] else "x",
                               cause=action, target=digest, expires=5)
        with patch.object(incidental, "signed_report", return_value=(sent, digest, raw)):
            return incidental.retain_worker_report(self.cfg, self.store, self.dir, action, self.dir / name)

    def test_invalid_observations_are_refused_before_anything_is_retained(self):
        question = dict(parent=3, title="Which label?", body="Which label is public?")
        bad = (
            (GOOD | dict(extra="x"), "incidental.json", "invalid incidental observation"),
            (dict(title="t", observed="same", outcome=" same "), "incidental.json", "invalid incidental observation"),
            (dict(title="t", observed="", outcome="o"), "incidental.json", "invalid incidental observation"),
            ([1], "incidental.json", "invalid worker report"),
            (question | dict(parent=0), "product-question-x.json", "invalid product Question"),
            (question | dict(parent=True), "product-question-x.json", "invalid product Question"),
            (question | dict(body=" "), "product-question-x.json", "invalid product Question"),
            ({"parent": 3, "title": "t"}, "product-question-x.json", "invalid product Question"),
        )
        for observation, name, message in bad:
            with self.subTest(observation=observation), self.assertRaisesRegex(Refused, message):
                self.retain(observation, name=name)
        with self.assertRaisesRegex(Refused, "invalid worker report"):
            self.retain(None, raw=json.dumps(dict(GOOD, title="x" * 17000)).encode())
        self.assertEqual(self.store.tip, 0)

    def test_the_grant_must_match_and_a_repeated_report_adds_each_source_once(self):
        with self.assertRaisesRegex(Refused, "inactive incidental report owner"):
            self.retain(GOOD, action="c" * 64, request=dict(x=1))
        self.store.state["owner"] = dict(machine="other")
        with self.assertRaisesRegex(Refused, "inactive incidental report owner"):
            self.retain(GOOD)
        self.store.state["owner"] = dict(machine="m")
        for request in (dict(schema=1), dict(schema=1, operation="incidental", project="o/r", epoch=1, issue=7, stage="development",
                                              cause=ACTION, target="0" * 64, expires="5")):
            with self.subTest(request=request), self.assertRaisesRegex(Refused, "differs from its worker grant"):
                self.retain(GOOD, request=request)
        self.retain(GOOD)
        (identity, row), = self.store.state["incidentalFindings"].items()
        self.assertEqual((row["status"], row["source"], row["issue"]), ("awaiting-architect", ACTION, 7))
        tip = self.store.tip
        self.retain(GOOD)
        self.assertEqual(self.store.tip, tip)
        self.retain(GOOD, action="b" * 64)
        self.assertEqual(self.store.state["incidentalFindings"][identity]["sources"], [ACTION, "b" * 64])
        self.retain(GOOD, action="b" * 64)
        self.assertEqual(self.store.tip, tip + 1)
        question = dict(parent=3, title="Which label?", body="Which label is public?")
        self.retain(question, name="product-question-x.json")
        self.assertEqual([r["status"] for r in self.store.state["productQuestions"].values()], ["pending"])

    def test_journal_conflicts_are_retried_then_reported(self):
        real = self.store.append
        outcomes = [Conflict(), None]
        def flaky(base, state):
            error = outcomes.pop(0)
            if error:
                raise error
            return real(base, state)
        self.store.append = flaky
        self.retain(GOOD)
        self.assertEqual(len(self.store.state["incidentalFindings"]), 1)
        self.store.append = Mock(side_effect=Conflict())
        with self.assertRaises(Conflict):
            self.retain(dict(GOOD, title="Another"))
        self.assertEqual(self.store.append.call_count, 8)


if __name__ == "__main__":
    unittest.main()
