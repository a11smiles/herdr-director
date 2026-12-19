import copy
import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import reviewer_launch
from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.effects import team_request
from kit.runtime.plans import save_bytes
from kit.runtime.pull_review import ReviewTargetChanged
from test_effects import MemoryStore

HEAD = "a" * 40
BASE = "b" * 40


class SecurityDispatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.storage = Path(self.tmp.name) / "evidence"
        self.store = MemoryStore()
        self.store.state["owner"] = dict(machine="m", terminal="t")
        self.store.state["tasks"] = {"7": dict(publication=dict(pr=4, head=HEAD))}
        self.store.state["jobs"] = {"slot": dict(published=dict(pr=4, head=HEAD), securityRechecks=["recheck"])}
        self.store.state["issueTeams"] = {"7": "lead"}
        token = team_request.set(dict(lead="lead"))
        self.addCleanup(team_request.reset, token)
        self.cfg = dict(machine="m", targets=dict(security=dict(harness="codex", role="security", model="sec-1"),
                                                  development=dict(model="dev-1"), coaching=dict(model="coach-1")))
        self.binding = dict(slug="o/r", branch="main", root="/r",
                            project=dict(prMetadata=dict(security=dict(blockAtLevel="R2"))))
        self.pull = dict(state="OPEN", base="main", baseOid=BASE, body=json.dumps(dict(agents=[dict(model="dev-1")])))
        self.fence = Mock()
        self.delivered = []

    def run_it(self, *, coaching_slot=None, pull=None, binding=None, state=None, base=BASE, prior=(), metadata=None):
        tools = dict(PR_BLOCK="block", blocks=lambda body, block, name: (None, json.loads(body) if metadata is None else metadata))
        @contextmanager
        def checkout(_binding):
            yield dict(root="/src")
        pulls = pull or self.pull
        patches = [patch.object(reviewer_launch, "inspect_pull", side_effect=lambda *a, **k: dict(pulls)),
                   patch.object(reviewer_launch.runpy, "run_path", return_value=tools),
                   patch.object(reviewer_launch, "review_checkout", checkout),
                   patch.object(reviewer_launch, "git", return_value=base),
                   patch.object(reviewer_launch, "review_patch",
                                side_effect=lambda root, pr, head, base, since, archive: dict(sha256=archive(b"diff"), n=1)),
                   patch.object(reviewer_launch, "prior_security_findings", return_value=list(prior)),
                   patch.object(reviewer_launch, "deliver_train_review", side_effect=lambda *a, **k: self.delivered.append((a, k)))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return reviewer_launch.run_task_security(self.cfg, self.store, None, lambda: True, binding or self.binding,
                                                 state or self.store.state, 7, self.storage, self.fence,
                                                 coaching_slot=coaching_slot)

    def test_a_task_review_packages_the_final_patch_with_recheck_instructions_for_the_independent_reviewer(self):
        self.assertEqual(self.run_it(prior=[dict(id="f1")]), {})
        args, kwargs = self.delivered[0]
        packet = json.loads(args[9]["packet.json"])
        self.assertEqual((packet["issue"], packet["pr"], packet["head"], packet["base"], packet["model"]), (7, 4, HEAD, BASE, "sec-1"))
        self.assertEqual((packet["blockAtLevel"], packet["rechecks"], kwargs), ("R2", [dict(id="f1")], dict(pr=4)))
        self.assertEqual(args[9]["change.patch"], b"diff")
        self.assertIn("packet.rechecks", args[8])
        self.assertEqual(args[5][:2], (7, "security"))
        self.assertTrue(args[5][2].startswith("security/"))
        self.assertEqual(json.loads(args[9]["assignment-evidence.json"])["head"], HEAD)
        self.delivered.clear()
        self.run_it()
        self.assertNotIn("rechecks", json.loads(self.delivered[0][0][9]["packet.json"]))
        self.assertNotIn("packet.rechecks", self.delivered[0][0][8])
        self.delivered.clear()
        self.run_it(coaching_slot="slot")
        packet = json.loads(self.delivered[0][0][9]["packet.json"])
        self.assertEqual((packet["slot"], packet["rechecks"]), ("slot", ["recheck"]))
        self.assertEqual(self.delivered[0][0][5][:2], (7, "security"))
        admit = self.delivered[0][0][6]
        with self.assertRaisesRegex(Refused, "published coaching PR and exact head"):
            admit(self.store.state, 7, "security", "c", 1)
        moved = copy.deepcopy(self.store.state)
        moved["owner"] = dict(machine="other")
        with self.assertRaisesRegex(Refused, "ownership changed"):
            admit(moved, 7, "security", "c", 1)

    def test_an_unregistered_or_non_independent_reviewer_or_a_changed_pull_is_refused_before_checkout(self):
        refusals = [
            ("same model", dict(binding=dict(self.binding, project=dict(stageTargets=dict(security=dict(model="dev-1"))))),
             "independent model"),
            ("no model", dict(binding=dict(self.binding, project=dict(stageTargets=dict(security=dict(model=""))))),
             "independent model"),
            ("harness differs", dict(binding=dict(self.binding, project=dict(stageTargets=dict(security=dict(harness="claude"))))),
             "independent model"),
            ("closed", dict(pull=dict(self.pull, state="MERGED")), ReviewTargetChanged),
            ("other base", dict(pull=dict(self.pull, base="dev")), ReviewTargetChanged),
            ("no base oid", dict(pull=dict(self.pull, baseOid="zz")), ReviewTargetChanged),
            ("no metadata", dict(metadata={}), "measured PR attribution"),
            ("agents shape", dict(metadata=dict(agents="x")), "measured PR attribution"),
            ("unknown author", dict(metadata=dict(agents=[dict(model="unknown")])), "independent intermediate"),
            ("reviewer authored", dict(metadata=dict(agents=[dict(model="SEC-1")])), "independent intermediate"),
            ("author unnamed", dict(metadata=dict(agents=[dict()])), "independent intermediate"),
            ("checkout moved", dict(base="c" * 40), ReviewTargetChanged),
            ("bad level", dict(binding=dict(self.binding, project=dict(prMetadata=dict(security=dict(blockAtLevel="R9"))))),
             "unknown intermediate security blocking level"),
        ]
        for name, kwargs, error in refusals:
            with self.subTest(name):
                with self.assertRaisesRegex(Refused, error) if isinstance(error, str) else self.assertRaises(error):
                    self.run_it(**kwargs)
        self.assertEqual(self.delivered, [])
        self.cfg["targets"]["development"]["model"] = "SEC-1"
        with self.assertRaisesRegex(Refused, "independent model"):
            self.run_it()

    def test_a_recorded_review_is_verified_and_published_for_its_exact_head_and_base(self):
        packet = dict(model="sec-1", harness="codex", blockAtLevel="R2")
        report = dict(verdict="pass")
        evidence = save_bytes(self.storage, canonical(packet))
        assessment = save_bytes(self.storage, canonical(report))
        action = dict(id="sec", head=HEAD, reviewBase=BASE, status="settled", disposition="approved", evidence=evidence,
                      assessment=assessment)
        self.store.state["stages"] = {"7/security": ["sec"]}
        self.store.state["actions"] = {"sec": action}
        with patch.object(reviewer_launch, "verify_security") as verify, \
                patch.object(reviewer_launch, "publish_security", return_value=52) as publish:
            result = self.run_it()
            self.assertEqual(result["securityReview"], dict(action="sec", head=HEAD, base=BASE, issue=7, verdict="pass",
                                                            review=52, assessor="codex:sec-1"))
            verify.assert_called_once_with(packet, action, report, "approved")
            self.assertIs(publish.call_args.args[3], "sec-1")
            action["disposition"] = "exhausted"
            self.run_it()
            self.assertEqual(verify.call_args.args[3], "revision-required")
            action["status"] = "launched"
            self.assertEqual(self.run_it(), {})
            action["status"] = "settled"
            for change in (dict(model="other"), dict(harness="claude"), dict(blockAtLevel="R3")):
                changed = save_bytes(self.storage, canonical(dict(packet, **change)))
                action["evidence"] = changed
                with self.subTest(change), self.assertRaisesRegex(Refused, "policy changed after assignment"):
                    self.run_it()
            action["evidence"] = evidence
            # covered by the train's principal review, the pass stands for its head: made on another base, it is
            # published as it is and no review is made again
            action["reviewBase"] = "d" * 40
            action["disposition"] = "approved"
            self.delivered.clear()
            with patch("kit.runtime.review_coverage.covered", return_value=True):
                result = self.run_it()
            self.assertEqual((result["securityReview"]["base"], result["securityReview"]["action"]), ("d" * 40, "sec"))
            self.assertEqual(self.delivered, [])
            # not covered, it counts only on the base it was made on: the review is made again on this one
            with patch("kit.runtime.review_coverage.covered", return_value=False), \
                    patch.object(reviewer_launch, "base_changes", return_value="changes"):
                self.assertEqual(self.run_it(), {})
            self.assertEqual(len(self.delivered), 1)
            packet = json.loads(self.delivered[0][0][9]["packet.json"])
            self.assertEqual(packet["baseMove"], dict(passedOn="d" * 40, review="sec"))
            self.delivered.clear()
            # a review that did not pass on another base stands for nothing: the head is reviewed on this one
            action["disposition"] = "revision-required"
            self.assertEqual(self.run_it(), {})
            self.assertEqual(len(self.delivered), 1)



    def lose_lead(self):
        """Task #7 finished, its lead was stood down, and its head owes a security review."""
        token = team_request.set(None)
        self.addCleanup(team_request.reset, token)
        state = self.store.state
        state["tasks"]["7"].update(stage="verify-task-completion", completionCheck=dict(next="review-task-security", head=HEAD, pr=4))
        state["actions"]["lead"] = dict(id="lead", issue=7, epoch=1, status="settled", disposition="awaits-delivery-review")
        state["actions"]["old"] = dict(id="old", issue=7, stage="security", head=HEAD, reviewBase="e" * 40, status="settled",
                                       disposition="approved", evidence="x")
        state["stages"] = {"7/security": ["old"]}

    def test_a_task_with_no_lead_gets_its_moved_base_review_from_the_process_when_no_principal_review_covers_it(self):
        self.lose_lead()
        with patch.object(reviewer_launch, "base_changes", return_value="changes"), \
                patch("kit.runtime.review_coverage.covered", return_value=False):
            self.assertEqual(self.run_it(), {})
        self.assertEqual(len(self.delivered), 1)
        args, _ = self.delivered[0]
        packet = json.loads(args[9]["packet.json"])
        self.assertEqual((packet["base"], packet["baseMove"]["passedOn"]), (BASE, "e" * 40))
        self.assertEqual(args[9]["base-changes.txt"], b"changes")
        # the review costs no stage turn
        from kit.runtime import dispatch
        self.assertTrue(dispatch.uncounted(dict(baseMove=dict(review="old", base="e" * 40))))

    def test_a_task_the_principal_review_covers_gets_no_moved_base_review_and_keeps_its_pass(self):
        self.lose_lead()
        self.store.state["actions"]["old"].update(assessment="a", evidence="x")
        with patch.object(reviewer_launch, "verify_security"), patch.object(reviewer_launch, "publish_security", return_value=9), \
                patch.object(reviewer_launch, "read_plan", side_effect=[json.dumps(dict(model="sec-1", harness="codex", blockAtLevel="R2")).encode(),
                                                                       json.dumps(dict(verdict="pass")).encode()]), \
                patch("kit.runtime.review_coverage.covered", return_value=True):
            result = self.run_it()
        self.assertEqual(self.delivered, [])
        self.assertEqual((result["securityReview"]["action"], result["securityReview"]["base"]), ("old", "e" * 40))

    def test_a_lead_that_is_seated_or_on_its_way_dispatches_it_itself(self):
        self.lose_lead()
        for status in ("reserved", "launched", "acknowledged"):
            with self.subTest(status):
                self.store.state["actions"]["lead"].update(status=status, disposition=None)
                self.assertEqual(self.run_it(), {})
                self.assertEqual(self.delivered, [])
        self.assertTrue(reviewer_launch.no_lead_to_dispatch(dict(epoch=1, issueTeams={}, actions={}), 7))


if __name__ == "__main__":
    unittest.main()
