"""An existing PR opened before plan records existed finishes on its QA, review and checks."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.migration import pull_files
from kit.runtime.migration_completion import eligible, owed_security, record_security, remeasure_approved
from kit.runtime.issue_team import failed_security
from kit.runtime.task_security import admit_adopted_security

HEAD = "a" * 40
DELIVERY = dict(criteria=2, missingQa=[], qaWithoutExactHead=[], criterionProblems=[], reviewedHead=True,
                unresolved=[], pendingChecks=[], mergeable="MERGEABLE")


class PlanlessPullTests(unittest.TestCase):
    def test_a_planless_pull_is_verifiable_once_its_delivery_is_clean(self):
        gate = dict(approved=False, scope=False, conforms=False, reason="no-record")
        self.assertTrue(eligible(dict(planGate=gate, delivery=DELIVERY)))
        self.assertFalse(eligible(dict(planGate=gate, delivery=dict(DELIVERY, qaWithoutExactHead=[1]))))
        self.assertFalse(eligible(dict(planGate=dict(gate, reason="no-unique-record"), delivery=DELIVERY)))

    def test_the_correction_scope_of_a_planless_pull_is_every_page_of_its_changed_files(self):
        pages = {1: [dict(filename=f"src/{n:03}.ts") for n in range(100)], 2: [dict(filename="ci.yml")]}
        read = lambda argv: pages[int(argv[1].rsplit("=", 1)[1])]
        names = pull_files(dict(slug="org/repo"), 8, read=read)
        self.assertEqual(len(names), 101)
        self.assertIn("ci.yml", names)
        with self.assertRaises(Refused):
            pull_files(dict(slug="org/repo"), 8, read=lambda argv: dict(message="Not Found"))

    def test_an_approved_pull_left_waiting_is_measured_again(self):
        qa = dict(id="qa", epoch=3, existingPr=8, inputHead=HEAD, status="settled", disposition="approved")
        entry = dict(next="resume-existing-pr", pr=8, head=HEAD, observedAt=100)
        state = dict(epoch=3, actions=dict(qa=qa), stages={"7/qa": ["qa"]}, migrationInventory={"7": entry})
        seen = []
        refresh = lambda cfg, store, binding, action, enabled: seen.append(action["id"])
        self.assertEqual(remeasure_approved({}, None, {}, state, None, clock=lambda: 500, refresh=refresh), 7)
        self.assertEqual(seen, ["qa"])
        self.assertIsNone(remeasure_approved({}, None, {}, state, None, clock=lambda: 200, refresh=refresh))
        entry["verifyCompletion"] = True
        self.assertIsNone(remeasure_approved({}, None, {}, state, None, clock=lambda: 500, refresh=refresh))
        self.assertEqual(seen, ["qa"])


class ExistingPullSecurityTests(unittest.TestCase):
    def state(self):
        check = dict(next="resolve-existing-pr-gates", pr=8, head=HEAD, failed=["metadata", "security"])
        entry = dict(next="resume-existing-pr", pr=8, head=HEAD, completionCheck=check, completionSource="e", evidence="e")
        return dict(project="org/repo", epoch=3, owner=dict(machine="m"), actions={}, stages={}, tasks={},
                    migrationInventory={"7": entry})

    def test_a_failed_security_gate_is_owed_only_for_the_checked_head(self):
        entry = self.state()["migrationInventory"]["7"]
        self.assertTrue(owed_security(entry))
        self.assertFalse(owed_security(dict(entry, head="b" * 40)))
        self.assertFalse(owed_security(dict(entry, completionCheck=dict(entry["completionCheck"], failed=["metadata"]))))

    def test_the_review_is_reserved_for_the_registered_head_alone(self):
        state = self.state()
        packet = dict(issue=7, pr=8, head=HEAD, base="c" * 40)
        action = admit_adopted_security(state, 7, "security", "security/ev", 3, packet=packet, evidence="ev")
        self.assertEqual((action["pr"], action["head"], action["reviewBase"]), (8, HEAD, "c" * 40))
        with self.assertRaises(Refused):
            admit_adopted_security(state, 7, "security", "security/ev", 3, packet=dict(packet, head="b" * 40), evidence="ev")

    def test_a_settled_verdict_is_recorded_once_and_reopens_the_completion_check(self):
        state = self.state()
        state["actions"]["s"] = dict(id="s", issue=7, stage="security", status="settled", head=HEAD)
        state["stages"]["7/security"] = ["s"]
        saved = []
        store = SimpleNamespace(read=lambda: ("tip", state), append=lambda tip, new: saved.append(new))
        review = lambda *args, **kw: dict(securityReview=dict(action="s", head=HEAD, verdict="pass", review=5))
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(witness=str(Path(tmp) / "head"))
            storage = Path(tmp) / "head.pr-evidence"
            state["actions"]["s"].update(evidence=save_bytes(storage, canonical(dict(blockAtLevel="R3"))),
                                         assessment=save_bytes(storage, canonical(dict(findings=[]))))
            self.assertTrue(record_security(cfg, store, {}, state, lambda: True, review=review))
            entry = state["migrationInventory"]["7"]
            self.assertEqual(entry["securityReview"]["verdict"], "pass")
            self.assertNotIn("completionSource", entry)
            self.assertFalse(record_security(cfg, store, {}, state, lambda: True, review=review))
        self.assertEqual(len(saved), 1)

    def test_a_blocking_verdict_keeps_its_findings_for_the_recheck(self):
        state = self.state()
        finding = dict(level="R3", path="a.ts", line=4, body="leaks the token")
        saved = []
        store = SimpleNamespace(read=lambda: ("tip", state), append=lambda tip, new: saved.append(new))
        review = lambda *args, **kw: dict(securityReview=dict(action="s", head=HEAD, verdict="fail", review=5))
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp) / "head.pr-evidence"
            state["actions"]["s"] = dict(id="s", issue=7, stage="security", status="settled", head=HEAD,
                                         evidence=save_bytes(storage, canonical(dict(blockAtLevel="R3"))),
                                         assessment=save_bytes(storage, canonical(dict(findings=[finding]))))
            state["stages"]["7/security"] = ["s"]
            record_security(dict(witness=str(Path(tmp) / "head")), store, {}, state, lambda: True, review=review)
        kept = state["migrationInventory"]["7"]["securityFindings"]
        self.assertEqual(kept, [dict(id="s/0", review=5, head=HEAD, finding=finding)])

    def test_a_blocking_review_of_the_current_head_goes_back_to_development(self):
        state = self.state()
        state["actions"]["s"] = dict(id="s", stage="security", status="settled", head=HEAD, assessment="a")
        pull = dict(state["migrationInventory"]["7"], securityReview=dict(action="s", head=HEAD, verdict="fail"))
        self.assertEqual(failed_security(state, pull)["id"], "s")
        self.assertIsNone(failed_security(state, dict(pull, head="b" * 40)))
        self.assertIsNone(failed_security(state, dict(pull, securityReview=dict(action="s", head=HEAD, verdict="pass"))))


class FailedCheckTests(unittest.TestCase):
    def test_each_failed_check_carries_the_end_of_its_log(self):
        from kit.runtime.review_repair import failed_check_logs
        rows = [dict(name="verify", state="FAILURE", link="https://github.com/o/r/actions/runs/42/job/7"),
                dict(name="validate", state="SUCCESS", link="https://github.com/o/r/actions/runs/41/job/6")]
        def run(argv):
            if argv[0] == "pr":
                return SimpleNamespace(stdout=json.dumps(rows))
            self.assertEqual(argv[:3], ["run", "view", "42"])
            return SimpleNamespace(stdout="x" * 50 + "2 over the limit")
        report = failed_check_logs(dict(slug="o/r", root="/w"), 8, run=run, limit=16)
        self.assertEqual(report, [dict(name="verify", state="FAILURE", link=rows[0]["link"], log="2 over the limit")])
        with self.assertRaises(Refused):
            failed_check_logs(dict(slug="o/r", root="/w"), 8, run=lambda argv: SimpleNamespace(stdout="[]"))


class LostLaunchTests(unittest.TestCase):
    def test_a_claimed_repair_launch_that_never_reached_herdr_is_released(self):
        from kit.runtime.monitor import release_lost_send
        action = dict(id="d", issue=7, stage="development", status="reserved", transport="send-claimed", repairPr=8,
                      epoch=3, sendClaimedAt=100)
        state = dict(epoch=3, owner=dict(machine="m", terminal="t0"), actions=dict(d=action))
        saved = []
        store = SimpleNamespace(read=lambda: ("tip", state), append=lambda tip, new: saved.append(new))
        cfg = dict(worktree="/w")
        self.assertFalse(release_lost_send(cfg, store, "d", find=lambda *a: None, clock=lambda: 200))
        self.assertFalse(release_lost_send(cfg, store, "d", find=lambda *a: "t9", clock=lambda: 900))
        self.assertTrue(release_lost_send(cfg, store, "d", find=lambda *a: None, clock=lambda: 900))
        self.assertEqual((action["status"], action["disposition"]), ("settled", "not-delivered"))
        self.assertEqual(len(saved), 1)


if __name__ == "__main__":
    unittest.main()
