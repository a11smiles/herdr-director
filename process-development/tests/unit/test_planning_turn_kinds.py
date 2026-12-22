"""Only a Requirement's own review and correction turns are given to a fresh worker when no worker delivered. Every other planning
review (a Task's prior work, an iteration's conflicts, a Feature's coverage, a Task's description or text) is settled by its
first ended turn exactly as the installed kit settles it: it is resolved, never sent again, and its stage never closes."""
import runtime_loaded  # noqa: F401
from contextlib import contextmanager
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import idle_worker, lingering_sessions
from kit.runtime.prior_work import planning_review
from test_effects import MemoryStore

HEAD = "a" * 40
KINDS = (("task", "prior-work-review", "prior-work"), ("anchor", "iteration-conflict-review", "iteration-conflicts"),
         ("feature", "requirement-review", "feature-coverage"), ("description", "requirement-review", "task-description"),
         ("text", "requirement-review", "task-text"))


class OtherKindsTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.store = MemoryStore()
        self.store.state.update(owner=dict(machine="m", terminal="t1"), epoch=1, project="o/r")
        self.cfg = dict(project="o/r", machine="m", witness=scratch.name + "/head", checkoutRoot="/x", workerImage="f",
                        targets={stage: dict(harness="codex", role="business-analyst", model="m") for _, stage, _ in KINDS})
        self.sent, self.now = [], 1000
        patcher = patch("kit.runtime.prior_work.clock", lambda: self.now, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def review(self, subject, stage):
        packet = {subject: 7, "digest": "d" * 64, "revision": HEAD, "iterationKey": "ab" * 32, "openPulls": [], "linkedPulls": []}
        @contextmanager
        def checkout(binding):
            yield dict(root="/src")
        def send(cfg, store, enabled, source, head, spec, argv, files, action, *, writable):
            self.sent.append(action["id"])
            return "t2"
        with patch("kit.runtime.prior_work.git", return_value=HEAD), patch("kit.runtime.prior_work.prime_sources", return_value={}), \
                patch("kit.runtime.harness.launch_argv", side_effect=lambda harness, role, brief, model: [harness, role, brief]):
            return planning_review(self.cfg, self.store, dict(slug="o/r", root="/x"), packet, lambda: True, lambda: (3, ["t1"]),
                                   subject=subject, stage=stage, archive_name="evidence", brief="b", report_fields=("x",),
                                   checkout=checkout, send=send)

    def end(self, how):
        row = self.store.state["actions"][self.sent[-1]]
        row.update(status="acknowledged", terminal="t2")
        if how == "idle":
            idle_worker.end_turn(self.store.state, row, self.now, False)
        else:
            lingering_sessions.end_turn(self.store.state, row, self.now, "its receipt was refused 3 times")
        return row

    def test_a_turn_ended_for_its_worker_stopping_is_resolved_and_not_sent_again_for_every_other_kind(self):
        for subject, stage, kind in KINDS:
            for how in ("idle", "refused") if stage in idle_worker.ENDED else ("refused",):
                with self.subTest(subject=subject, how=how):
                    self.setUp()
                    self.assertEqual(self.review(subject, stage)["next"], f"await-{kind}-review")
                    row = self.end(how)
                    self.assertEqual(row["disposition"], "interrupted")
                    self.now += 1000
                    for _ in range(3):
                        self.assertEqual(self.review(subject, stage)["next"], f"resolve-{kind}-review")
                    self.assertEqual(len(self.sent), 1)

    def test_the_fifth_ended_turn_of_every_other_kind_closes_its_stage_as_it_did(self):
        for subject, stage, kind in KINDS:
            with self.subTest(subject=subject):
                self.setUp()
                self.assertEqual(self.review(subject, stage)["next"], f"await-{kind}-review")
                row = self.end("refused")
                row["ordinal"] = 5
                self.assertEqual(self.end_disposition(row), "exhausted")

    def test_a_text_correction_turn_superseded_by_another_route_is_not_asked_again(self):
        self.assertEqual(self.review("text", "requirement-review")["next"], "await-task-text-review")
        row = self.store.state["actions"][self.sent[-1]]
        row.update(status="acknowledged", terminal="t2")
        self.store.state["tasks"] = {"7": dict(textCorrection=dict(action=row["id"], status="settled"))}
        ended = lingering_sessions.settle_ended(self.cfg, self.store, row["id"], lingering_sessions.superseded, lambda: self.now)
        self.assertEqual(ended[0], "its correction was settled by another route")
        self.assertEqual(self.store.state["actions"][row["id"]]["disposition"], "interrupted")
        self.now += 1000
        self.assertEqual(self.review("text", "requirement-review")["next"], "resolve-task-text-review")
        self.assertEqual(len(self.sent), 1)

    def end_disposition(self, row):
        row.update(status="acknowledged", terminal="t2", disposition=None)
        lingering_sessions.end_turn(self.store.state, row, self.now, "its receipt was refused 3 times")
        return row["disposition"]


if __name__ == "__main__":
    unittest.main()
