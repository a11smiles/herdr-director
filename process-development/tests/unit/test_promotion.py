import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock,patch
from contextlib import nullcontext
from types import SimpleNamespace

from kit.runtime.promotion import (observe_train, stamp_promotion, prepare_open_train, promotion_screen, PromotionService, Refused,
                                   reconcile_train, train_source, snapshot_matrix, compare_baseline, baseline_bugs,
                                   file_baseline_bugs, principal_packet, publish_principal)
from kit.runtime.plans import read_plan,save_bytes
from test_effects import MemoryStore


class PromotionTests(unittest.TestCase):
    def test_failed_member_is_returned_to_its_own_task_at_its_checked_head(self):
        from kit.runtime.promotion_record import member_failures,TrainRejected
        from kit.runtime.promotion_rebuild import drop_messages
        from kit.runtime.pull_review import ReviewEvidenceChanged
        good=dict(pr=11,issue=101,head="a"*40)
        bad=dict(pr=22,issue=202,head="b"*40)
        members=[good,bad]
        refs="\n".join(row["head"]+"\trefs/pull/"+str(row["pr"])+"/head" for row in members)
        def check(binding,row,*,member):
            self.assertTrue(member)
            if row==bad:
                raise TrainRejected("failed hosted checks: verify")
            return True
        failures=member_failures({"root":"checkout"},members,check=check,refs=Mock(return_value=refs))
        train=dict(pr=33,base="c"*40,head="d"*40)
        record=dict(train="train/fixture",base=train["base"],head=train["head"],included=members)
        route=prepare_open_train({},dict(branch=record["train"],train=train),record=lambda *_:record,
                                 member_checks=lambda *_:failures)
        self.assertEqual(route["next"],"drop-failed-member-checks")
        drops=drop_messages(record,train,route,None)
        self.assertEqual(set(drops),{"22"})
        self.assertEqual((drops["22"]["issue"],drops["22"]["head"]),(202,bad["head"]))
        self.assertIn("failed hosted checks: verify",drops["22"]["message"])
        with self.assertRaises(ReviewEvidenceChanged):
            member_failures({"root":"checkout"},members,check=check,refs=Mock(side_effect=[refs,refs.replace("b"*40,"e"*40)]))
        with self.assertRaises(ReviewEvidenceChanged):
            member_failures({"root":"checkout"},members,check=Mock(return_value=True),refs=Mock(side_effect=[refs,""]))
        refresh=prepare_open_train({},dict(branch=record["train"],train=train),record=lambda *_:record,
                                   member_checks=Mock(side_effect=ReviewEvidenceChanged("new head")))
        self.assertEqual(refresh,dict(next="refresh-train-assembly"))

    def test_only_the_train_workflow_is_excluded_from_member_checks(self):
        from kit.runtime.promotion_record import member_check_rows
        link="https://github.com/o/r/actions/runs/"
        train=dict(name="validate",bucket="fail",workflow="trusted-train",link=link+"23/job/3")
        same_name=dict(train,link=link+"24/job/4")
        verify=dict(name="verify",bucket="fail",workflow="ci",link=link+"25/job/5")
        read=Mock(side_effect=[dict(path=".github/workflows/trusted-train.yml"),dict(path=".github/workflows/member.yml")])
        self.assertEqual(member_check_rows("o/r",[train,same_name,verify],read=read),[same_name,verify])

    slot = "example/repo/train-promotion/2026-12-03T06:30:00+00:00"
    branch = "train/2026-12-03-0130"
    head = "a"*40
    merge = "c"*40

    def setUp(self):
        self.project = dict(repository=dict(slug="example/repo",defaultBranch="main"),
                            train=dict(timeZone="America/New_York",promotions=["01:30","13:30"],branchPrefix="train/"))
        self.binding = dict(slug="example/repo",branch="main",project=self.project)
        self.store = MemoryStore()
        self.store.state.update(project="example/repo",owner=dict(machine="local",terminal="t1"),
                                jobs={self.slot:dict(job="train-promotion",slot=self.slot,state="reserved")})

    def advance_slot(self, service, **seams):
        """Run one pending slot through the service with the named seams replaced."""
        names = dict(observe=observe_train, reconcile=reconcile_train, prepare=prepare_open_train, source=train_source,
                     measure=snapshot_matrix, compare=compare_baseline, bugs=baseline_bugs, file_bugs=file_baseline_bugs,
                     screen=promotion_screen, principal_source=principal_packet, principal_write=publish_principal)
        names.update(seams)
        _, state = self.store.read()
        return service.advance_slot(SimpleNamespace(seam=SimpleNamespace(**names), binding=self.binding, slot=self.slot,
                                                    lock=Mock(), state=state))

    def test_baseline_filing_finishes_children_before_a_new_bug_lookup_can_release_the_train(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git","init","-q",root],check=True)
            (root/".process").mkdir()
            (root/".process/project.json").write_text(json.dumps(self.project))
            storage = root/"witness.matrix-evidence"
            digest = save_bytes(storage,b'{"verdict":"verify-bugs","rows":[]}')
            train = dict(pr=17,head=self.head,base="b"*40,merge=None)
            found = dict(branch=self.branch,train=train)
            job = self.store.state["jobs"][self.slot]
            job.update(promotion=found,next="verify-baseline-bugs",preparation=dict(next="verify-baseline-bugs",
                       baseline={"evidence":digest},matrix={"input":"id"},principal=[]))
            service = PromotionService(dict(worktree=tmp,witness=str(root/"witness"),machine="local"),self.store,lambda:True)
            self.addCleanup(service.close)
            missing = dict(verified=False,bugs={"test":None})
            read = Mock(side_effect=[missing,missing,dict(verified=True,bugs={"test":25})])
            file = Mock(side_effect=[Refused("lost child readback"),{"receipt":"confirmed"}])
            def advance():
                service.advance(observe=lambda *_:found,bugs=read,file_bugs=file)
            advance()
            with self.assertRaisesRegex(Refused,"child readback"):
                advance()
            advance()
            advance()
            advance()
            self.assertEqual(file.call_count,2)
            self.assertEqual(file.call_args_list[0].args[3],missing)
            self.assertEqual(file.call_args_list[0].args[5],file.call_args_list[1].args[5])
            self.assertEqual(self.store.state["jobs"][self.slot]["next"],"verify-promotion-exemptions")

    def page(self,number,repository,cursor):
        pr = dict(id="PR"+str(number),number=number,state="MERGED",headRepository=dict(nameWithOwner=repository),
                  headRefOid=self.head,baseRefName="main",headRefName=self.branch,merged=True,mergeCommit=dict(oid=self.merge))
        return dict(data=dict(repository=dict(nameWithOwner=self.binding["slug"],pullRequests=dict(totalCount=2,
                    nodes=[pr],pageInfo=dict(hasNextPage=bool(cursor),endCursor=cursor)))))

    def test_exact_promotion_train_is_observed_across_all_pages(self):
        read = Mock(side_effect=[self.page(7,"example/fork","next"),self.page(17,"example/repo",None)])
        found = observe_train(self.binding,self.slot,read=read)
        self.assertEqual(found,dict(branch=self.branch,train=dict(pr=17,head=self.head,merge=self.merge)))
        self.assertIn("head="+self.branch,read.call_args.args[0])
        self.assertIn("cursor=next",read.call_args.args[0])
        with self.assertRaises(Refused):
            observe_train(self.binding,self.slot,read=Mock(return_value=self.page(7,"example/fork",None)))

    def test_open_train_requires_every_project_row_and_uses_configured_principal_floor(self):
        train = dict(pr=17,head=self.head,base="b"*40,merge=None,body="d"*64)
        found = dict(branch=self.branch,train=train)
        self.project.update(matrix=[dict(id="lint"),dict(id="sql")],
                            prMetadata=dict(security=dict(principalMinLevel="R3")))
        record = dict(train=self.branch,head=self.head,base=train["base"],
                      included=[dict(pr=i,head=str(i)*40) for i in [1,2]],matrix=[dict(id="lint",result="PASS")])
        def meta(binding,pr,head):
            return dict(pr=pr,head=head,current=True,valid=True,evidence=dict(risk=dict(floor={1:"R2",2:"R3"}[pr])))
        checks = prepare_open_train(self.binding,found,record=lambda *args:record,metadata=meta,aggregate=lambda *_:None,member_checks=lambda *_:{})
        self.assertEqual(checks["next"],"screen-promotion-inventory")
        self.assertEqual(checks["rows"],["lint","sql"])
        self.assertEqual(checks["principal"],[dict(pr=2,head="2"*40,risk="R3")])
        # A security pass stands for its Task PR's head whatever the default branch is: the train's principal review is
        # unchanged. Each member at the level is reviewed on its own diff, and the assembled result on its base.
        whole = dict(pr=17,head=self.head,risk="R3",members=[dict(pr=1,head="1"*40),dict(pr=2,head="2"*40)])
        checks = prepare_open_train(self.binding,found,record=lambda *args:record,metadata=meta,aggregate=lambda *_:whole,member_checks=lambda *_:{})
        self.assertEqual(checks["principal"],[dict(pr=2,head="2"*40,risk="R3"),whole])
        ready = dict(candidates=[dict(pr=i,head=str(i)*40) for i in [1,2]])
        checks = prepare_open_train(self.binding,found,record=lambda *args:record,member_checks=lambda *_:{},
                                    metadata=lambda *args:dict(meta(*args),current=False),queue=lambda *_:ready)
        self.assertEqual((checks["next"],checks["invalidMetadata"]),("repair-included-metadata",[1,2]))
        self.assertEqual([(row["pr"],row["reasons"]) for row in checks["blockedMembers"]],
                         [(1,["its block is not current"]),(2,["its block is not current"])])
        # A valid block whose band predates the journal's developer notes blocks its member with the reason the process repairs.
        for owed,expected in ((0,"screen-promotion-inventory"),(2,"repair-included-metadata")):
            checks = prepare_open_train(self.binding,found,record=lambda *args:record,metadata=meta,aggregate=lambda *_:None,
                                        member_checks=lambda *_:{},queue=lambda *_:ready,
                                        unrecorded=lambda change:owed if change["pr"]==2 else 0)
            self.assertEqual(checks["next"],expected)
        self.assertEqual([(row["pr"],row["reasons"]) for row in checks["blockedMembers"]],
                         [(2,["attribution not yet recorded for 2 developer commits"])])
        metadata = Mock(side_effect=AssertionError("stale base must stop before reading PR metadata"))
        checks = prepare_open_train(self.binding,found,record=lambda *args:dict(record,base="f"*40),metadata=metadata)
        self.assertEqual(checks,dict(next="refresh-train-assembly"))

    def test_screening_uses_the_current_ordered_ready_heads_and_verified_exemptions(self):
        included = [dict(pr=12,head=self.head)]
        self.project["train"]["readyStatus"]="Ready"
        queue = Mock(return_value=dict(candidates=[dict(included[0],issues=[17])]))
        screen = Mock(return_value=dict(joined=included,report="joined"))
        with tempfile.TemporaryDirectory() as tmp,patch("kit.runtime.promotion.review_checkout",return_value=nullcontext(self.binding)):
            def check():
                return promotion_screen(self.binding,self.branch,included,9,Path(tmp),queue=queue,screen=screen)
            passed = check()
            self.assertTrue(passed["matched"])
            screen.assert_called_once_with(self.binding,self.branch,included,9)
            # A member that joined a rebuilt train later sits last in its record and first in the inventory.
            older = dict(pr=3,head="e"*40)
            screen.return_value = dict(joined=[older,*included],report="joined")
            self.assertTrue(promotion_screen(self.binding,self.branch,[*included,older],9,Path(tmp),queue=queue,screen=screen)["matched"])
            self.assertFalse(promotion_screen(self.binding,self.branch,[*included,dict(older,head="f"*40)],9,Path(tmp),
                                              queue=queue,screen=screen)["matched"])
            # Work that became Ready after the train was built rides the next train; an empty train is rebuilt for it.
            self.assertTrue(check()["matched"])
            self.assertFalse(promotion_screen(self.binding,self.branch,[],9,Path(tmp),queue=queue,screen=screen)["matched"])
            screen.reset_mock()
            screen.return_value = dict(joined=included,report="joined")
            check()
            screen.return_value = dict(joined=[],report="verification dropped #12")
            failed = check()
            self.assertFalse(failed["matched"])
            self.assertEqual(json.loads(read_plan(tmp,failed["evidence"]))["screen"]["report"],"verification dropped #12")
            queue.return_value = dict(candidates=[])
            self.assertFalse(check()["matched"])
            self.assertEqual(screen.call_count,2)

    def test_hosted_validator_accepts_only_the_confirmed_final_record(self):
        import hashlib
        import runpy
        validator = runpy.run_path(str(Path(__file__).resolve().parents[2]/"kit/scripts/pr-metadata.py"))
        digest = lambda value: hashlib.sha256(validator["canonical"](value)).hexdigest()
        member = dict(pr=2,head="c"*40)
        final = dict(base="b"*40,included=[member],matrix=[dict(id="unit",result="PASS")])
        metadata = dict(prs=[member])
        pr = dict(number=17,headRefName=self.branch,headRefOid=self.head)
        observed = dict(branch=self.branch,train=dict(pr=17,head=self.head,base=final["base"],merge=None,body="d"*64))
        publication = dict(pr=17,head=self.head,branch=self.branch,record=digest(final))
        earlier = dict(publication,record="e"*64)
        self.store.state["jobs"]["build"] = dict(job="train-build",publication=earlier,metadata=digest(metadata))
        intent = dict(publication=publication,body="f"*64)
        stamp_promotion(self.store,"local",1,self.slot,observed,None,dict(next="publish-final-description",descriptionIntent=intent))
        check = validator["hosted_principal_matches"]
        with patch.dict(check.__globals__,signed_project_state=lambda *_:(final["base"],self.store.state)):
            def accepted(record):
                return check("example/repo",pr,"main",record,metadata,False)
            self.assertFalse(accepted(final))
            confirmed = dict(observed,train=dict(observed["train"],body=intent["body"]))
            stamp_promotion(self.store,"local",1,self.slot,confirmed,None,
                            dict(next="review-train-provenance",publication=publication))
            self.assertTrue(accepted(final))
            self.assertFalse(accepted(dict(final,matrix=[])))
            self.assertEqual(self.store.state["jobs"]["build"]["metadata"],digest(metadata))

    def test_rebuilt_publication_binding_survives_loading_the_new_promotion_record(self):
        observed = dict(branch=self.branch, train=dict(pr=17, head=self.head, merge=None))
        publication = dict(pr=17, branch=self.branch, head=self.head, record="a"*64)
        stamp_promotion(self.store, "local", 1, self.slot, observed, None,
                        dict(next="read-promotion-metadata", publication=publication))
        stamp_promotion(self.store, "local", 1, self.slot, observed, None,
                        dict(next="reload-rebuilt-record", metadata="b"*64))
        reloaded = stamp_promotion(self.store, "local", 1, self.slot, observed, None,
                                   dict(next="screen-promotion-inventory"))
        self.assertEqual((reloaded["publication"], reloaded["metadata"]), (publication, "b"*64))

    def test_interrupted_rebuilt_metadata_reuses_publication_only_on_same_refs(self):
        train = dict(pr=17,head=self.head,base="b"*40,merge=None,body="1"*64)
        original = dict(branch=self.branch,train=train)
        published = dict(pr=17,branch=self.branch,head=self.head,record="a"*64,promotion=True)
        pending = dict(next="read-promotion-metadata",publication=published)
        stamp_promotion(self.store,"local",1,self.slot,original,None,pending)
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(worktree=tmp,witness=str(Path(tmp)/"witness"),machine="local",workerImage="image")
            service = PromotionService(cfg,self.store,lambda:True)
            self.addCleanup(service.close)
            for changes in (dict(head="c"*40),dict(body="2"*64)):
                updated = dict(branch=self.branch,train=dict(train,**changes))
                prepare = Mock(side_effect=Refused("restart preparation"))
                with patch("kit.runtime.promotion.project_binding",return_value=self.binding), \
                     patch("kit.runtime.promotion_rebuild.rebuild",return_value=(updated,dict(next="reload-rebuilt-record",metadata="b"*64))) as rebuild:
                    if "head" in changes:
                        with self.assertRaisesRegex(Refused,"restart preparation"):
                            self.advance_slot(service,observe=lambda *_:updated,prepare=prepare)
                        rebuild.assert_not_called()
                    else:
                        self.advance_slot(service,observe=lambda *_:updated,prepare=prepare)
                        self.assertEqual(rebuild.call_args.args[3]["publication"],published)
                        prepare.assert_not_called()

    def test_already_merged_train_releases_matching_claims_once_after_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git","init","-q",root],check=True)
            (root/".process").mkdir()
            (root/".process/project.json").write_text(json.dumps(self.project))
            state = self.store.state
            state["tasks"] = {"21":dict(artifact="dev",launchAdmission=dict(hotFiles=["file"],writeFiles=["file","ordinary"]))}
            state["actions"] = {"dev":dict(head=self.head)}
            observed = dict(branch=self.branch,train=dict(pr=17,head=self.head,merge=self.merge))
            record = stamp_promotion(self.store,"local",1,self.slot,observed,None)
            self.assertEqual(record["next"],"reconcile-merged-train")
            observe = Mock(return_value=observed)
            reconcile = Mock(return_value=dict(verified_tasks=[dict(issue=21,changes=[dict(head=self.head,pr=19)])]))
            enabled = Mock(return_value=False)
            service = PromotionService(dict(worktree=tmp,witness=str(root/"witness"),machine="local"),self.store,enabled)
            try:
                service.advance(observe=observe,reconcile=reconcile)
                observe.assert_not_called()
                enabled.return_value = True
                service.advance(observe=observe,reconcile=reconcile)
                service.advance(observe=observe,reconcile=reconcile)
            finally:
                service.close()
            self.assertEqual(self.store.state["jobs"][self.slot]["state"],"complete")
            self.assertEqual(self.store.state["tasks"]["21"]["launchAdmission"]["hotFiles"],[])
            self.assertEqual(self.store.state["tasks"]["21"]["launchAdmission"]["writeFiles"],[])
            reconcile.assert_called_once()

    def test_open_train_source_receipt_requires_stable_observation(self):
        found = dict(branch=self.branch, train=dict(pr=17,head=self.head,base="b"*40,merge=None))
        prep = dict(next="verify-train-matrix",head=self.head,base="b"*40)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git","init","-q",root],check=True)
            (root/".process").mkdir()
            (root/".process/project.json").write_text(json.dumps(self.project))
            service = PromotionService(dict(worktree=tmp,witness=str(root/"witness"),machine="local"),
                                       self.store,lambda:True)
            self.addCleanup(service.close)
            source = Mock(return_value=root/"immutable-source")
            with self.assertRaises(Refused):
                self.advance_slot(service,observe=Mock(side_effect=[found,dict(branch=self.branch,train=None)]),
                                prepare=Mock(return_value=prep),source=source)
            self.assertNotIn("preparation",self.store.state["jobs"][self.slot])
            self.advance_slot(service,observe=Mock(return_value=found),prepare=Mock(return_value=prep),source=source)
            saved = self.store.state["jobs"][self.slot]
            self.assertEqual(saved["preparation"]["source"], "immutable-source")
            self.assertEqual(saved["next"], "verify-train-matrix")
            paused = Mock(side_effect=AssertionError("accepted metadata should survive restart"))
            missing = Mock(side_effect=Refused("local source unavailable"))
            with self.assertRaises(Refused):
                self.advance_slot(service,observe=Mock(return_value=found),prepare=paused,source=missing)

    def test_matrix_cache_cannot_reuse_a_container_result_for_a_native_worker(self):
        train = dict(pr=17, head=self.head, base="b"*40)
        binding = dict(slug="example/repo")
        candidate = dict(rows=["gate"], principal=[])
        container_image = "sha256:" + "a"*64
        native_image = "sha256:" + "c"*64
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(workerImage=container_image, witness=str(Path(tmp)/"witness"))
            service = PromotionService(cfg, self.store, lambda: True)
            self.addCleanup(service.close)
            def measure(binding, path, source, image, rows, save):
                return dict(source, image=image, exit=0, rows={"gate":"PASS"},
                            files={"evidence.md":save(b"measured")})
            first = service.measured_preparation(binding, Path(tmp), train, candidate, {}, measure)["matrix"]
            saved = {"matrices":{first["input"]:first}}
            cfg["matrixExecutor"] = dict(kind="macos", image=native_image)
            observed = Mock(side_effect=measure)
            second = service.measured_preparation(binding, Path(tmp), train, candidate, saved, observed)["matrix"]
            observed.assert_called_once()
            self.assertEqual(observed.call_args.args[3], native_image)
            self.assertNotEqual(first["input"], second["input"])

    def test_scheduler_records_measured_matrix_once_then_routes_by_actual_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git","init","-q",root],check=True)
            (root/".process").mkdir()
            (root/".process/project.json").write_text(json.dumps(self.project))
            image = "sha256:"+"a"*64
            cfg = dict(worktree=tmp,witness=str(root/"witness"),machine="local",workerImage=image)
            service = PromotionService(cfg,self.store,lambda:True)
            self.addCleanup(service.close)
            train = dict(pr=17,head=self.head,base="b"*40,merge=None)
            found = dict(branch=self.branch,train=train)
            prep = dict(next="verify-train-matrix",head=self.head,base=train["base"],rows=["check"],principal=[])
            result = dict(pr=17,head=self.head,base=train["base"],image=image,exit=1,rows=dict(check="FAIL"),
                          files={"evidence.md":"a"*64},log="b"*64)
            measure = Mock(return_value=result)
            for _ in range(2):
                service.advance(observe=Mock(return_value=found),prepare=Mock(return_value=prep),
                                source=Mock(return_value=root/"source"),measure=measure)
            measure.assert_called_once()
            saved = self.store.state["jobs"][self.slot]
            self.assertEqual(saved["next"],"compare-matrix-baseline")
            self.assertNotEqual(saved["state"],"complete")
            self.assertEqual(saved["preparation"]["matrix"]["rows"],result["rows"])
            compare = Mock(return_value=dict(verdict="blocked",rows=[]))
            for _ in range(2):
                service.advance(observe=Mock(return_value=found),prepare=Mock(return_value=prep),
                                source=Mock(return_value=root/"source"),measure=measure,compare=compare)
            compare.assert_called_once()
            self.assertEqual(self.store.state["jobs"][self.slot]["next"],"reconcile-matrix-evidence")
            updated = dict(found,train=dict(train,body="d"*64))
            for _ in range(2):
                service.advance(observe=Mock(return_value=updated),prepare=Mock(return_value=prep),
                                source=Mock(return_value=root/"source"),measure=measure)
            measure.assert_called_once()
