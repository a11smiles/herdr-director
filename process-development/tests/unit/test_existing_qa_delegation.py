import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import copy
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kit.runtime import reviewer_launch
from kit.runtime.authority import canonical
from kit.runtime.dispatch import BudgetExhausted, Refused
from kit.runtime.pull_review import ReviewTargetChanged
from test_effects import MemoryStore

HEAD = "a" * 40
CRITERIA = ["The signal is kept."]


def pull(**changes):
    return dict(dict(pr=4, head=HEAD, base="main", state="OPEN", draft=False, headRepository="Org/Repo"), **changes)


class DelegateExistingQaTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.state["owner"] = dict(machine="m", terminal="t")
        self.store.state["migrationInventory"] = {"7": dict(next="resume-existing-pr", pr=4)}
        self.cfg = dict(project="org/repo", machine="m", worktree="/wt", targets=dict(qa=dict(harness="codex", role="qa")))
        self.channel = SimpleNamespace(cfg=self.cfg, store=self.store, enabled=lambda: True,
                                       broker=SimpleNamespace(capacity=None))
        self.binding = dict(slug="org/repo", branch="main", root="/r", project={})
        self.task = dict(criteria=[dict(text=CRITERIA[0], number=1, ticked=True)], qaRecords={}, criterionProblems=[])
        self.checks = dict(checkRollup="SUCCESS", pendingChecks=[])
        self.delivered = []

    def delegate(self, *, pulls=None, task=None, checks=None, expected=None, deliver=None, rev=HEAD, channel=None):
        @contextmanager
        def checkout(_binding):
            yield dict(root="/src")

        def fake_deliver(store, issue, stage, cause, epoch, send, *, admit):
            state = copy.deepcopy(store.state)
            row = admit(state, issue, stage, cause, epoch)
            self.delivered.append((stage, cause, row))
            return dict(id="receipt", status="reserved", terminal=None, disposition=None)
        patches = [patch.object(reviewer_launch, "project_binding", return_value=self.binding),
                   patch("kit.runtime.iteration.check_iteration"),
                   patch("kit.runtime.migration.linked_pull_inventory",
                         return_value=dict(pulls=[pull()] if pulls is None else pulls)),
                   patch.object(reviewer_launch, "task_evidence", return_value=task or self.task),
                   patch.object(reviewer_launch, "inspect_pull", return_value=checks or self.checks),
                   patch.object(reviewer_launch, "review_checkout", checkout),
                   patch.object(reviewer_launch.subprocess, "run"),
                   patch.object(reviewer_launch.subprocess, "check_output", return_value=rev + "\n"),
                   patch("kit.runtime.dispatch.reserve", side_effect=lambda state, *a, **k: dict(id="receipt")),
                   patch.object(reviewer_launch, "deliver", deliver or fake_deliver),
                   patch.object(reviewer_launch, "send_reviewer", return_value="terminal")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return reviewer_launch.delegate_existing_qa(channel or self.channel, 7, expected=expected)

    def test_unverified_criteria_on_a_green_pull_are_reserved_once_for_an_independent_qa_worker(self):
        result = self.delegate()
        self.assertEqual(result["next"], "existing-pr-qa")
        self.assertEqual((result["pr"], result["head"], result["receipt"]), (4, HEAD, "receipt"))
        stage, cause, row = self.delivered[0]
        self.assertEqual(stage, "qa")
        self.assertTrue(cause.startswith("existing-pr-qa/"))
        self.assertEqual((row["existingPr"], row["inputHead"], row["criteria"]), (4, HEAD, CRITERIA))
        self.assertEqual(self.delegate(expected=dict(cause=cause))["receipt"], "receipt")
        with self.assertRaisesRegex(Refused, "candidate changed"):
            self.delegate(expected=dict(cause="existing-pr-qa/other"))
        sent = []
        def send_through(store, issue, stage, cause, epoch, send, *, admit):
            sent.append(send(admit(copy.deepcopy(store.state), issue, stage, cause, epoch)))
            return dict(id="receipt", status="reserved")
        self.delegate(deliver=send_through)
        self.assertEqual(sent, ["terminal"])
        files = reviewer_launch.send_reviewer.call_args.args[7]
        self.assertEqual(files["packet.json"], canonical(dict(issue=7, pr=4, head=HEAD, criteria=CRITERIA, hostedChecks=[])))

    def test_a_turn_whose_worker_vanished_is_replaced_on_the_same_evidence(self):
        self.delegate()
        cause = self.delivered[0][1]
        self.store.state["actions"]["gone"] = dict(id="gone", cause=cause, status="settled", disposition="interrupted",
                                                   transport="send-claimed", issue=7, stage="qa")
        self.store.state["stages"]["7/qa"] = ["gone"]
        self.delegate()
        self.assertEqual(self.delivered[1][1], cause + "/after/gone")

    def test_every_other_state_hands_the_task_back_without_reserving_a_worker(self):
        verified = dict(self.task, qaRecords={"1": dict(evidence=HEAD + " passed")})
        self.assertEqual(self.delegate(task=verified), dict(next="resume-existing-pr", issue=7, pr=4, head=HEAD, qa="verified"))
        self.assertEqual(self.delegate(checks=dict(checkRollup="FAILURE", pendingChecks=[]))["next"], "correct-existing-pr-ci")
        self.assertEqual(self.delegate(checks=dict(checkRollup="SUCCESS", pendingChecks=["QA"]))["next"],
                         "await-existing-pr-ci")
        def exhausted(*a, **k):
            raise BudgetExhausted("QA turns used")
        routed = self.delegate(deliver=exhausted)
        self.assertEqual((routed["next"], routed["stage"], routed["reason"]), ("route-owner-decision", "qa", "QA turns used"))
        self.assertEqual(self.delivered, [])
        # A draft is verified like any head: no role can take it out of draft, the process does at completion.
        self.assertEqual(self.delegate(pulls=[pull(draft=True)])["next"], "existing-pr-qa")
        self.assertEqual(len(self.delivered), 1)
        cause = self.delivered[0][1]
        self.store.state["actions"]["old"] = dict(cause=cause, transport="sent", id="old", status="launched",
                                                  terminal="t9", disposition=None)
        handoff = self.delegate()
        self.assertEqual((handoff["receipt"], handoff["terminal"], handoff["status"]), ("old", "t9", "launched"))

    def test_registration_ownership_and_pull_identity_are_checked_before_any_checkout(self):
        cases = {
            "not migrating": lambda: self.store.state["migrationInventory"]["7"].update(next="verify-landed-task"),
            "intake held": lambda: self.store.state.update(taskIntakePaused=True),
            "other owner": lambda: self.store.state["owner"].update(machine="x"),
        }
        for name, mutate in cases.items():
            with self.subTest(name):
                saved = copy.deepcopy(self.store.state)
                mutate()
                with self.assertRaisesRegex(Refused, "active registered migration"):
                    self.delegate()
                self.store.state = saved
        with self.assertRaisesRegex(Refused, "active registered migration"):
            self.delegate(channel=SimpleNamespace(cfg=self.cfg, store=self.store, enabled=lambda: False,
                                                  broker=SimpleNamespace(capacity=None)))
        for pulls, message in (([], "one open closing PR"), ([pull(), pull(pr=5)], "one open closing PR"),
                               ([pull(pr=5)], "one open closing PR"), ([pull(base="dev")], "outside its registered"),
                               ([pull(headRepository="fork/repo")], "outside its registered")):
            with self.subTest(message, pulls=pulls), self.assertRaisesRegex(Refused, message):
                self.delegate(pulls=pulls)
        with self.assertRaisesRegex(Refused, "written acceptance criteria"):
            self.delegate(task=dict(self.task, criteria=[]))
        with self.assertRaisesRegex(ReviewTargetChanged, "head moved"):
            self.delegate(rev="b" * 40)
        self.assertEqual(self.delivered, [])


if __name__ == "__main__":
    unittest.main()
