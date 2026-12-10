"""A resumed Director reads premises, creation receipts and recovery decisions from registered sources."""
import subprocess
import unittest
from unittest.mock import patch

from kit.runtime import resume_sources
from kit.runtime.dispatch import Refused

BINDING = dict(root="/r", slug="o/r", branch="main", project={})


class RegisteredReadbackTests(unittest.TestCase):
    def test_unmet_premises_hold_the_task_for_verification_and_measured_ones_resume_it(self):
        state = dict(tasks={"1": dict(stage="development"), "2": dict(stage="development"), "3": dict(stage="done"),
                            "4": dict(stage="development"), "5": dict(stage="plan")},
                     landedTasks={"4": {}}, pendingTaskCreates={})
        known = {"a": dict(status="known")}
        unknown = {"a": dict(status="known"), "b": dict(status="unknown", owner="director", verification="Check b")}
        seen = []

        def cases(cfg, st, number, decision):
            seen.append((number, decision))
            return {1: unknown, 2: known}.get(number, {})
        with patch.object(resume_sources, "project_binding", return_value=BINDING), \
                patch("kit.runtime.case_evidence.decision_cases", cases):
            evidence, creations = resume_sources.registered_readback(dict(worktree="/w", project="o/r"), None, state, lambda: True)
        self.assertEqual(creations, {})
        self.assertEqual(seen, [(1, "resume"), (2, "resume"), (5, "resume")])
        self.assertEqual((evidence["1"]["next"], evidence["1"]["status"], evidence["1"]["verification"]),
                         ("verify-premise", "unknown", "Check b"))
        self.assertEqual(evidence["2"], dict(premises=known, next="resume-verified-task"))
        self.assertNotIn("5", evidence)


class ObserveCreationsTests(unittest.TestCase):
    class Store:
        def __init__(self, current):
            self.current = current

        def read(self):
            return 1, self.current

    def test_owned_creations_complete_and_foreign_or_failing_ones_need_verification(self):
        state = dict(epoch=3, owner="me", pendingTaskCreates={"10": dict(token="t"), "11": dict(token="u"), "12": dict(token="v")})
        calls = []

        def complete(cfg, store, binding, parent, owned):
            calls.append((parent, owned()))
            if parent == 11:
                raise OSError("down")
            return dict(number=70) if parent == 10 else None
        with patch("kit.runtime.task_create.complete_create", complete):
            decisions = resume_sources.observe_creations({}, self.Store(dict(state)), BINDING, state, lambda: True)
        self.assertEqual(decisions, {"10": dict(next="creation-observed", issue=70), "11": dict(next="verify-creation")})
        self.assertEqual(calls, [(10, True), (11, True), (12, True)])
        observed = []
        def observe(binding, parent, intent):
            observed.append(parent)
            return [parent]
        with patch("kit.runtime.task_create.observed", observe):
            decisions = resume_sources.observe_creations({}, self.Store(dict(state, epoch=4)), BINDING, state, lambda: True)
        self.assertEqual(decisions["10"], dict(next="verify-creation", observed=[10]))
        self.assertEqual(observed, [10, 11, 12])
        with patch("kit.runtime.task_create.observed", side_effect=subprocess.SubprocessError()):
            self.assertEqual(resume_sources.observe_creations({}, self.Store(state), BINDING, state, lambda: False)["12"],
                             dict(next="verify-creation"))


class ObserveTaskBranchTests(unittest.TestCase):
    def task_state(self, **task):
        task = dict(dict(stage="development", active="r1"), **task)
        return dict(tasks={"7": task}, actions={"r1": dict(stage="development", status="live", terminal="t1")})

    def observe(self, state, *, state_name="OPEN", head="a" * 40, live=None, binding=BINDING, only=None, ref=None):
        remote = (head + "\t" + (ref or "refs/heads/main")) if head else ""
        with patch.object(resume_sources, "git", return_value=remote), patch.object(resume_sources, "worker_launch_parent", return_value="t"):
            return resume_sources.observe_tasks(
                dict(worktree="/w", project="o/r"), binding, state, only=only,
                status=lambda b, n: "In Progress", pulls=lambda b, n: dict(state=state_name, pulls=[dict(pr=3, state="OPEN", head="c" * 40)]),
                worker=lambda *a: live)

    def test_a_different_project_is_refused_and_unselected_tasks_are_skipped(self):
        with self.assertRaisesRegex(Refused, "different project"):
            resume_sources.observe_tasks(dict(project="x/y", worktree="/w"), BINDING, {})
        self.assertEqual(self.observe(self.task_state(), only=8), {})

    def test_each_divergence_between_tracker_pull_branch_and_worker_names_its_reconciliation(self):
        gated = dict(BINDING, project=dict(tracker=dict(openStatuses=["Ready"])))
        pub = dict(publication=dict(pr=3, head="d" * 40))
        pr_source = dict(source=dict(ref="refs/pull/3/head", revision="e" * 40))
        live = dict(address="t1", state="live")
        cases = (
            ("reconcile-closed-task", self.task_state(), dict(state_name="CLOSED")),
            ("reconcile-tracker-status", self.task_state(), dict(binding=gated)),
            ("reconcile-pull-request", self.task_state(**pub), {}),
            ("reconcile-branch", self.task_state(), dict(head=None)),
            ("reconcile-branch", self.task_state(**pr_source), dict(head="f" * 40, ref="refs/pull/3/head")),
            ("reconcile-worker", self.task_state(), dict(live=dict(address="t1", state="gone"))),
            ("reconcile-worker", self.task_state(), dict(live=dict(address="t9", state="live"))),
            ("reconcile-worker", self.task_state(), {}),
            ("observe-worker", self.task_state(), dict(live=live)),
        )
        for expected, state, options in cases:
            with self.subTest(expected=expected, options=sorted(options)):
                row = self.observe(state, **options)["7"]
                self.assertEqual(row["next"], expected)
                self.assertEqual(row.get("status"), None if expected == "observe-worker" else "unknown")
        reserved = self.task_state()
        reserved["actions"]["r1"]["status"] = "reserved"
        self.assertEqual(self.observe(reserved)["7"]["next"], "recover-dispatch")
        self.assertEqual(self.observe(self.task_state(), live=live)["7"]["worker"], dict(address="t1", state="live"))


if __name__ == "__main__":
    unittest.main()
