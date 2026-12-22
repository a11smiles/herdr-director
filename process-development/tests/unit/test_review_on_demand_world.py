"""The on-demand delivery review, end to end through the real preparation, admission and publication: a Task reaches Complete
at :07 and its review is requested, prepared, admitted, launched (a stub agent), answered and published, the slot closed,
without the :30 slot. GitHub is the recorded shapes of the review queue, the pull request and the verdict write."""
import contextlib
import copy
import json
import runpy
import subprocess
import tempfile
import types
import unittest
from concurrent.futures import Future
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import broker_cli, job_cli, reviewer_launch
from kit.runtime.authority import canonical
from kit.runtime.config import project_binding
from kit.runtime.delivery_publish import publish
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.scheduled_review import ScheduledReview
from test_effects import MemoryStore
from test_review_on_demand import JOB, Inline
from test_review_slot_progress import row as queue_row, stale_journal

AT = datetime(2026, 12, 22, 6, 7, 20, tzinfo=timezone.utc)
FIXTURE = Path(__file__).resolve().parents[1] / "carried/adapters/codex/scripts/tests/run_set_verdict.py"


class WorldTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        fx = runpy.run_path(str(FIXTURE))
        project = fx["fixture"]()
        project.update(train=dict(readyStatus="Ready"), review=dict(queue=dict(notReadyStatus="Not Ready")))
        (root / ".process").mkdir()
        (root / ".process/project.json").write_text(json.dumps(project))
        for args in (("init", "--template=", "-qb", "main"), ("add", ".process"),
                     ("-c", "user.email=t@localhost", "-c", "user.name=t", "commit", "-qm", "Fixture")):
            subprocess.run(["git", "-C", root, *args], check=True, capture_output=True)
        self.binding = project_binding(root)
        self.cfg = dict(worktree=str(root), machine="host", project=self.binding["slug"], witness=str(root / "witness"),
                        trainEnabled=True, checkoutRoot=str(root / "checkouts"),
                        targets={"delivery-review": dict(harness="codex", role="reviewer", model="m1")})
        self.archive = root / "witness.review-evidence"
        self.issue, self.head, self.pr = fx["ISSUE"], fx["HEAD"], 50
        self.db = MemoryStore()
        self.db.state.update(project=self.cfg["project"], owner=dict(machine="host", terminal="t1"))
        self.db.state["tasks"] = {}
        self.answers, self.listed, self.written, self.agents, self.said = [], [], [], [], []
        self.clock = Mock(return_value=1000.0)
        for patcher in (patch("builtins.print", lambda *words, **_: self.said.append(" ".join(map(str, words)))),
                        patch("kit.runtime.scheduled_review.time.monotonic", self.clock)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.pull = dict(repository=self.cfg["project"], head=self.head, updatedAt="1", body="body", unresolved=[],
                         draft=False, state="OPEN", mergeable="MERGEABLE")
        self.task = dict(issue=self.issue, criteria=[dict(number=1)], criterionProblems=[])
        self.packet = dict(previousHead=None, task=self.task, pull=self.pull, metadata=dict(current=True, valid=True),
                           trunk=dict(required=False), provenance=dict(required=False), qaGate=dict(required=True, passed=True),
                           exemptions=dict(required=False), patch=dict(sha256=save_bytes(self.archive, b"diff"), bytes=4),
                           ownerReviewDependencies=[])
        self.reviews = self.read_queue
        with patch("kit.runtime.scheduled_review.ThreadPoolExecutor", return_value=Inline()):
            self.job = ScheduledReview(self.cfg, self.db, lambda: True, launch=self.launch, publish=self.publish)
        self.job.config = "/nowhere/broker.json"
        self.job.collect = self.collect
        self.job.now = lambda: AT

    # --- the host and the tracker, as they answer -------------------------------------------------------------------
    def read_queue(self, binding, archive=None):
        """The review queue's own answer for a Task that is Complete."""
        found = [t for t in self.db.state["tasks"].values() if t["stage"] == "complete"]
        history = dict(issue=self.issue, pr=self.pr, head=self.head, last=None, lastVerdict=None, findings=[], legacy=False, merges=[])
        items = [dict(queue_row(self.issue, self.pr, self.head), historyEvidence=save_bytes(self.archive, canonical(history)))
                 for _ in found]
        self.listed.append(len(items))
        return dict(scanned=len(items), items=items, left=0)

    def observe(self, binding, issue, pr, head, last, save):
        return copy.deepcopy(self.packet)

    def collect(self):
        """The worker of `inventory-due --now --on-demand`, run where this test can see it."""
        rt = types.SimpleNamespace(cfg=self.cfg, store=self.db)
        args = types.SimpleNamespace(now=True, on_demand=True, job=JOB, slot=None, since_ms=None)
        with patch.object(job_cli, "schedules", return_value=dict(jobs={JOB: dict(group="train", minutes=[0, 30])})), \
                patch.object(job_cli, "review_inventory", self.reviews), \
                patch.dict(job_cli.collect_now.__kwdefaults__, director_window=lambda cfg, state: dict(sinceMs=0)):
            return broker_cli._collect_inline(rt, args, AT)

    def launch(self, slot, row, prepared, cause):
        @contextlib.contextmanager
        def checkout(_binding):
            yield dict(root="/src")
        def agent(cfg, store, enabled, source, head, spec, command, files, action, *, writable):
            self.agents.append(action["id"])        # the stub agent: launched in a terminal, it answers below
            return "terminal-" + action["id"][:8]
        queue = dict(items=[dict(issue=self.issue)])
        with patch.object(reviewer_launch, "status_queue", return_value=queue), \
                patch.object(reviewer_launch, "task_evidence", return_value=self.task), \
                patch.object(reviewer_launch, "inspect_pull", return_value=self.pull), \
                patch.object(reviewer_launch, "review_checkout", checkout), \
                patch.object(reviewer_launch, "stale_domains", return_value=False), \
                patch.object(reviewer_launch, "refresh_attribution"), \
                patch.object(reviewer_launch, "fetch_review_head"), \
                patch.object(reviewer_launch, "send_reviewer", agent):
            return reviewer_launch.launch_reviewer(self.cfg, self.db, None, lambda: True, slot, row, prepared, cause)

    def publish(self, slot, row, action_id):
        def write(binding, action, answer, verdict, approved):
            self.written.append((action["issue"], verdict))
            return dict(status=verdict, head=action["head"], pr=action["pr"], issue=action["issue"])
        return publish(self.cfg, self.db, lambda: True, slot, row, action_id,
                       measure=lambda *a: copy.deepcopy(self.packet), write=write)

    def reviewer_answers(self):
        """The reviewer's signed answer reaches the journal: the review it was admitted for is settled as approved."""
        _, state = self.db.read()
        (action,) = [a for a in state["actions"].values() if a["stage"] == "delivery-review" and a["status"] != "settled"]
        answer = dict(issue=self.issue, pr=self.pr, head=self.head, evidence=action["evidence"],
                      criteria=[dict(number=1, result="passed", evidence="the test output")], checks=["unit"], findings=[])
        self.db.state["actions"][action["id"]].update(status="settled", disposition="approved",
                                                      assessment=save_bytes(self.archive, json.dumps(answer).encode()))

    def complete(self):
        self.db.state["tasks"][str(self.issue)] = dict(stage="complete", active=None, publication=dict(pr=self.pr, head=self.head),
                                                       historyBaseline=dict(remaining={"delivery-review": 5}))

    def step(self):
        return self.job.advance(self.observe, Mock())

    def run_to_the_end(self):
        for _ in range(12):
            if not self.step():
                break

    def slots(self):
        return sorted(k for k, v in self.db.state.get("jobs", {}).items() if v["job"] == JOB)

    # --- the scenes -------------------------------------------------------------------------------------------------
    def check_reviewed_and_published(self):
        (slot,) = self.slots_started()
        record = self.db.state["jobs"][slot]
        self.assertEqual(record["onDemand"], True)
        self.assertEqual(record["state"], "complete")
        self.assertEqual(record["verdicts"][str(self.issue)]["status"], "Ready")
        self.assertEqual((len(self.agents), self.written), (1, [(self.issue, "Ready")]))
        self.assertFalse(any(":30" in s or ":00+" in s for s in self.slots_started()))

    def slots_started(self):
        return [s for s in self.slots() if self.db.state["jobs"][s].get("onDemand")]

    def test_a_task_that_reaches_complete_at_seven_past_is_reviewed_and_published_without_the_half_hour_slot(self):
        self.step()                       # idle: nothing is Complete
        self.assertEqual(self.slots(), [])
        self.complete()                   # :07
        self.run_to_the_end()
        self.reviewer_answers()
        self.run_to_the_end()
        self.check_reviewed_and_published()

    def test_the_review_is_requested_and_run_beside_the_stale_slots_of_the_live_journal(self):
        stale_journal(self.db)            # three reserved slots, one candidate stopped for the Governor for ever
        self.db.state["project"] = self.cfg["project"]
        stale = [s for s in self.slots()]
        self.complete()
        self.run_to_the_end()
        self.reviewer_answers()
        self.run_to_the_end()
        self.check_reviewed_and_published()
        self.assertTrue(all(self.db.state["jobs"][s]["state"] == "complete" and "345" in self.db.state["jobs"][s]["stuck"]
                            for s in stale))

    def test_a_refused_first_start_leaves_no_slot_and_the_review_follows_after_the_installed_wait(self):
        attempts = []
        def unavailable(binding, archive=None):
            attempts.append(1)
            if len(attempts) == 1:
                raise Refused("review queue unavailable (exit 1)")
            return self.read_queue(binding, archive)
        self.reviews = unavailable
        self.complete()
        self.run_to_the_end()
        self.assertEqual((len(attempts), self.slots()), (1, []))
        self.clock.return_value += 59
        self.run_to_the_end()
        self.assertEqual(len(attempts), 1)
        self.clock.return_value += 2
        self.run_to_the_end()
        self.reviewer_answers()
        self.run_to_the_end()
        self.assertEqual(len(attempts), 2)
        self.check_reviewed_and_published()


if __name__ == "__main__":
    unittest.main()
