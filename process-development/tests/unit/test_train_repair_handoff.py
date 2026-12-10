import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime.authority import canonical
from kit.runtime.plans import save_bytes
from kit.runtime.review_repair import collect
from test_effects import MemoryStore


class TrainRepairHandoffTests(unittest.TestCase):
    def test_a_repeated_rejection_of_the_same_head_reuses_the_recorded_final_repair_decision(self):
        from kit.runtime.review_repair import delegate_repair
        rejection = {"drop": {"pr": 440, "head": self.head}}
        channel = SimpleNamespace(store=self.store)
        for disposition in ("exhausted", "referred-to-owner"):
            with self.subTest(disposition=disposition):
                self.store.state["stages"]["413/development"] = ["prior-repair"]
                self.store.state["actions"]["prior-repair"] = {
                    "id": "prior-repair", "issue": 413, "repairPr": 440,
                    "inputHead": self.head, "disposition": disposition}
                with patch("kit.runtime.review_repair.deliver_repair") as launch:
                    decision = delegate_repair(channel, 413, rejection)
                launch.assert_not_called()
                self.assertEqual(decision, {"next": "route-owner-decision", "issue": 413, "stage": "development",
                                            "receipt": "prior-repair", "reason": disposition})

    def test_qa_repair_retry_follows_only_proven_interrupted_attempts(self):
        from kit.runtime.effects import NotDelivered
        from kit.runtime.review_repair import verified_repair_source
        from unittest.mock import Mock
        action=dict(criteria=["current criterion"])
        for load in (Mock(side_effect=OSError("checkout missing")),Mock(return_value={"criteria":["changed"]})):
            with self.assertRaises(NotDelivered):
                verified_repair_source({},action,load=load)
        from kit.runtime.review_repair import repair_cause
        cause="qa-correction/qa"
        state=dict(stages={"8/development":["first","second"]},actions={
            "first":dict(cause=cause,disposition="interrupted"),
            "second":dict(cause="repair-recovery/first",status="acknowledged")})
        self.assertEqual(repair_cause(state,8,cause),"repair-recovery/first")
        state["actions"]["second"].update(status="settled",disposition="revision-required")
        self.assertEqual(repair_cause(state,8,cause),"repair-recovery/second")
        state["actions"]["second"].update(disposition="not-delivered",transport="exec-refused")
        self.assertEqual(repair_cause(state,8,cause),"repair-recovery/second")

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.witness = Path(scratch.name) / "head"
        self.store = MemoryStore()
        self.store.state["owner"] = {"machine": "m", "terminal": "t1"}
        self.branch = "train/2026-12-09-0130"
        self.head = "a" * 40
        self.drop = dict(pr=440, head=self.head, reason="conflict", against_pr=459,
                         files=["apps/mobile/App.tsx", "docs/data-model.md"])
        self.item = dict(issue=413, status="Not Ready", item="item", comments=[],
                         pulls=[dict(pr=440, head=self.head, comments=[], reviews=[])])

    def publish(self, slot="hour", record=None):
        record = record or dict(train=self.branch, head="b"*40, dropped=[self.drop], included=[])
        digest = save_bytes(self.witness.with_suffix(".build-evidence"), canonical(record))
        self.store.state.setdefault("jobs", {})["r/train-build/" + slot] = dict(
            job="train-build", state="complete", publication=dict(branch=record["train"], head=record["head"], record=digest))
        return digest

    def route(self, slot="hour"):
        result = collect(dict(machine="m", witness=str(self.witness)), self.store, 1,
                         "r/review-repair/"+slot, dict(slug="r"), date(2026,12,8),
                         read_inventory=lambda *_:dict(iteration="week", items=[self.item], needsReview=[]))
        return result["routes"][0]

    def test_repair_for_current_revision_carries_the_train_conflict_and_its_source(self):
        self.route()
        self.store.state["repairQueue"]["routes"][0]["selection"] = dict(receipt="previous-qa")
        digest = self.publish()
        route = self.route("later")
        self.assertNotIn("selection", route, "previous QA must not suppress a newly confirmed repair")
        rejection = route.get("trainRejection")
        self.assertIsNotNone(rejection, "repair assignment lost the published train rejection")
        self.assertEqual(rejection, dict(record=digest, train=self.branch, drop=self.drop))

    def test_changed_pr_head_does_not_inherit_the_old_conflict(self):
        from kit.runtime.review_repair import conflict_for_pull
        self.assertIsNone(conflict_for_pull([self.drop], dict(pr=440,head="c"*40)))

    def test_restarted_director_observes_later_train_drop_without_replaying_the_hourly_job(self):
        from kit.runtime.review_repair import refresh_after_start
        saved = self.route()
        digest = self.publish()
        self.store.state["epoch"] = 2
        channel = SimpleNamespace(store=self.store, enabled=lambda:True,
                                  cfg=dict(machine="m",project="r",witness=str(self.witness)))
        packet = dict(iteration="week",items=[self.item],needsReview=[])
        refresh_after_start(channel, dict(slug="r"), lambda *_:packet)
        state = self.store.state
        self.assertEqual(state["repairQueue"]["epoch"],2)
        self.assertEqual(state["repairQueue"]["routes"][0]["trainRejection"]["record"],digest)
        self.assertEqual(state["jobs"]["r/review-repair/hour"]["routes"],[saved])
        refresh_after_start(channel, dict(slug="r"), lambda *_:self.fail("duplicate inventory"))

    def test_other_pr_at_same_revision_does_not_inherit_the_conflict(self):
        from kit.runtime.review_repair import conflict_for_pull
        self.assertIsNone(conflict_for_pull([self.drop], dict(pr=441,head=self.head)))

    def test_successor_with_inherited_workers_refreshes_train_rejections_once_in_the_same_epoch(self):
        from kit.runtime.review_repair import refresh_after_start
        self.store.state["directorLaunch"] = dict(id="first")
        self.route()
        digest = self.publish()
        self.store.state["directorLaunch"] = dict(id="second")
        channel = SimpleNamespace(store=self.store, enabled=lambda:True,
                                  cfg=dict(machine="m", project="r", witness=str(self.witness)))
        packet = dict(iteration="week", items=[self.item], needsReview=[])
        refresh_after_start(channel, dict(slug="r"), lambda *_:packet)
        route = self.store.state["repairQueue"]["routes"][0]
        self.assertEqual(route.get("trainRejection", {}).get("record"), digest)
        refresh_after_start(channel, dict(slug="r"), lambda *_:self.fail("duplicate inventory"))

    def test_repair_and_normal_development_respect_each_others_write_claims(self):
        from kit.runtime.admission import check_files, LaunchHeld
        from kit.runtime.review_repair import reserve_repair_files
        binding = dict(root=self.witness.parent)
        self.publish()
        rejection = self.route()["trainRejection"]
        state = self.store.state
        state["migrationInventory"] = {"413":dict(next="resume-existing-pr",pr=440,head=self.head)}
        path = rejection["drop"]["files"][0]
        state.setdefault("tasks", {})["15"] = dict(launchAdmission=dict(writeFiles=[path]))
        with self.assertRaises(LaunchHeld):
            reserve_repair_files(binding,state,413,rejection,1)
        self.assertFalse(state["actions"])
        del state["tasks"]["15"]
        repair = reserve_repair_files(binding,state,413,rejection,1)
        with self.assertRaises(LaunchHeld):
            check_files(binding,state,15,[path])
        repair.update(status="settled",disposition="interrupted")
        self.assertEqual(check_files(binding,state,15,[path])[0],[path])

    def test_issue_comment_alone_does_not_authorize_train_repair(self):
        self.item["comments"] = [dict(id=1, body=f"<!-- train-drop train={self.branch} pr=440 head={self.head} -->")]
        self.assertNotIn("trainRejection", self.route())

    def test_newer_build_failure_supersedes_older_conflict_on_the_same_head(self):
        from kit.runtime.review_repair import published_conflicts
        self.publish()
        rejected = dict(self.drop, reason="build", files=[], against_pr=None)
        branch = "train/2026-12-09-0230"
        record = dict(train=branch, head="d"*40, included=[], dropped=[rejected])
        self.publish("later", record)
        conflicts = published_conflicts(dict(witness=str(self.witness)), self.store.state, self.item["pulls"])
        self.assertEqual(conflicts, {})

    def test_later_inclusion_clears_repair_for_that_revision(self):
        from kit.runtime.review_repair import published_conflicts
        self.publish()
        branch = "train/2026-12-09-0230"
        record = dict(train=branch, head="d"*40, dropped=[],
                      included=[dict(pr=440, head=self.head)])
        self.publish("later", record)
        self.assertEqual(published_conflicts(dict(witness=str(self.witness)), self.store.state,
                                             self.item["pulls"]), {})

    def test_start_assigns_rejected_pull_to_architect_who_dispatches_one_repair(self):
        from kit.runtime.bootstrap import first_action
        from kit.runtime.director_channel import DirectorChannel
        from kit.runtime.issue_team import admit_team,member_request
        self.publish()
        self.route()
        owner = self.store.state["owner"]
        row = dict(issue=413, status="Not Ready")
        observed = dict(issue=413, next="resume-existing-pr", pr=440, head=self.head,
                        row=row, delivery=dict(missingQa=[], qaWithoutExactHead=[]))
        self.store.state["migrationInventory"] = {"413": observed}
        cfg = dict(project="r", machine="m", worktree=str(self.witness.parent),
                   witness=str(self.witness), automaticSources=True,
                   targets={"development": dict(role="developer", harness="codex")})
        channel = DirectorChannel(cfg, self.store, SimpleNamespace(capacity=lambda:(3,set())), None,
                                  enabled=lambda:True)
        self.addCleanup(channel.close)
        binding = dict(slug="r", project=dict(tracker=dict(number=1)))
        def assigned(issue,state):
            lead=admit_team(channel,self.store.state,issue,1)
            lead.update(status="acknowledged",terminal="t4")
            return lead
        with patch("kit.runtime.director_channel.project_binding", return_value=binding), \
             patch.object(channel,"assign_team",side_effect=assigned), \
             patch("kit.runtime.director_channel.selected_iteration", return_value="MVP1"), \
             patch("kit.runtime.director_channel.selection_queue", return_value=dict(issues=[row])), \
             patch("kit.runtime.director_channel.register_selected", return_value=observed), \
             patch("kit.runtime.review_repair.prepare_repair_checkout", return_value={"root":self.witness.parent,"criteria":["Keep both rows."]}), \
             patch("kit.runtime.reviewer_launch.send_reviewer", return_value="t2"):
            for _ in range(2):
                first_action(channel,self.witness.parent,owner,1)
            lead=self.store.state["actions"][self.store.state["issueTeams"]["413"]]
            self.assertEqual(list(self.store.state["actions"]),[lead["id"]])
            for _ in range(2):
                member_request(channel,self.witness.parent,self.store.read()[1],lead,
                               dict(operation="dispatch-role",issue=413,role="developer",nonce="repair"))
        assignments = [a for a in self.store.read()[1]["actions"].values() if a.get("stage")=="development"]
        self.assertEqual(len(assignments),1,"start must deliver one repair assignment for the rejected issue")
        self.assertEqual(assignments[0]["terminal"],"t2")
        self.assertEqual(assignments[0]["inputHead"],self.head)

    def test_failed_source_preparation_leaves_no_reserved_or_claimed_worker(self):
        from kit.runtime.dispatch import Refused
        from kit.runtime.review_repair import delegate_repair
        self.publish()
        rejection = self.route()["trainRejection"]
        self.store.state["migrationInventory"] = {"413":dict(next="resume-existing-pr",pr=440,head=self.head)}
        channel = SimpleNamespace(store=self.store, enabled=lambda:True, broker=SimpleNamespace(capacity=lambda:(3,set())),
             cfg=dict(machine="m",worktree=str(self.witness.parent),targets={"development":dict(harness="codex",role="developer")}))
        with patch("kit.runtime.review_repair.prepare_repair_checkout",side_effect=Refused("PR moved")), \
             self.assertRaisesRegex(Refused,"PR moved"):
            delegate_repair(channel,413,rejection)
        self.assertEqual(self.store.state["actions"], {})

    def test_retry_after_another_build_uses_the_original_pending_repair(self):
        from kit.runtime.review_repair import admit_repair
        self.publish()
        original = self.route()["trainRejection"]
        state = self.store.state
        state["migrationInventory"] = {"413":dict(next="resume-existing-pr",pr=440,head=self.head)}
        pending = admit_repair(state,413,original,1)
        later = dict(original,record="e"*64)
        state["repairQueue"]["routes"][0]["trainRejection"] = later
        for supplied in (original,later):
            resumed = admit_repair(state,413,supplied,1)
            self.assertEqual((resumed["id"],resumed["trainRejection"]), (pending["id"],original))
        self.assertEqual(len(state["actions"]),1)

    def test_exhausted_issue_returns_its_own_decision_without_opening_a_terminal(self):
        from kit.runtime.review_repair import delegate_repair
        self.publish()
        rejection = self.route()["trainRejection"]
        self.store.state["migrationInventory"] = {"413":dict(next="resume-existing-pr",pr=440,head=self.head,
            registration=dict(historyBaseline=dict(remaining=dict(development=0))))}
        channel = SimpleNamespace(store=self.store, enabled=lambda:True, broker=SimpleNamespace(capacity=lambda:(3,set())),
                                  cfg=dict(machine="m",worktree=str(self.witness.parent)))
        result = delegate_repair(channel,413,rejection)
        self.assertEqual((result["issue"],result["next"],result["stage"]),(413,"route-owner-decision","development"))
        self.assertEqual(self.store.state["actions"],{})
