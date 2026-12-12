"""Exercise the registered reviewer verdict against a disposable GitHub Project and real PR head."""
import json
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import runpy
import shlex
import shutil
import subprocess
import tempfile
import time
import unittest
import uuid

from kit.runtime.assembly_service import build_bundle, file_digest
from kit.runtime.assembly_source import assembly_inputs
from kit.runtime.assembly_worker import assemble_snapshot
from kit.runtime.assembly_publish import publish_build, train_metadata
from kit.runtime.config import project_binding
from kit.runtime.authority import Authority
from kit.runtime.dispatch import Refused, new_state
from kit.runtime.journal import Journal, SignedJournal
from kit.runtime.promotion import observe_train, reconcile_train
from kit.runtime.promotion_finish import finish
from kit.runtime.promotion_matrix import snapshot_matrix
from kit.runtime.promotion_record import final_description, publish_final_description
from kit.runtime.train_provenance import draft_provenance
from kit.runtime.train_report import publish_report, report_confirmed
from kit.runtime.train_source import train_source
from kit.runtime.task_completion import complete_task
from kit.runtime.metadata_correction import BLOCK, architect_identity
from kit.runtime.plans import save_bytes
from kit.runtime.pull_review import _read_metadata, inspect_pull, refresh_attribution


ROOT = Path(__file__).resolve().parents[2]


class HostedPipelineTests(unittest.TestCase):
    def test_reviewed_head_moves_complete_to_ready_once_on_the_linked_project(self):
        self.exercise_pipeline(promote=False)

    def test_verified_train_merges_the_exact_task_on_the_disposable_default_branch(self):
        self.exercise_pipeline(promote=True)

    def exercise_pipeline(self,promote):
        slug = os.environ["PROCESS_VETTING_HOSTED_REPO"]
        evidence = Path(os.environ["PROCESS_VETTING_HOSTED_EVIDENCE"])
        scratch = Path.home()/".process/vetting/scratch"
        self.assertTrue(evidence.resolve().is_relative_to(scratch.resolve()))

        def gh(*args):
            return subprocess.check_output(["gh", *args], text=True, timeout=90).strip()

        repo = json.loads(gh("repo","view",slug,"--json","nameWithOwner,id,owner,isPrivate,defaultBranchRef"))
        self.assertTrue(repo["isPrivate"] and repo["nameWithOwner"]==slug)
        self.assertTrue(slug.split("/")[1].startswith("herdr-process-vetting-"))
        owner = repo["owner"]["login"]
        key = uuid.uuid4().hex
        create = """mutation($owner:ID!, $repo:ID!, $name:String!) {
          createProjectV2(input:{ownerId:$owner,repositoryId:$repo,title:$name}) {
            projectV2{id number public title owner{... on User{login} ... on Organization{login}}}
          }}"""
        title = "Disposable delivery pipeline "+key
        board = json.loads(gh("api","graphql","-f","query="+create,"-f","owner="+repo["owner"]["id"],
                              "-f","repo="+repo["id"],"-f","name="+title))["data"]["createProjectV2"]["projectV2"]
        self.assertEqual((board["title"],board["owner"]["login"]),(title,owner))
        number = str(board["number"])
        self.addCleanup(gh,"project","delete",number,"--owner",owner)
        self.assertFalse(board["public"])
        field = json.loads(gh("project","field-create",number,"--owner",owner,"--name","Delivery state",
                              "--data-type","SINGLE_SELECT","--single-select-options","In Progress,Complete,Ready,Not Ready,Merged,Done",
                              "--format","json"))
        criterion = "The delivery file contains this run's unique identifier."
        task_url = gh("issue","create","-R",slug,"--type","Task","--title",title,
                      "--body","### Acceptance criteria\n- [ ] 1. "+criterion)
        issue = int(task_url.rsplit("/",1)[1])
        self.addCleanup(gh,"issue","close",str(issue),"-R",slug)
        item = json.loads(gh("project","item-add",number,"--owner",owner,"--url",task_url,"--format","json"))
        options = {opt["name"]:opt["id"] for opt in field["options"]}
        gh("project","item-edit","--id",item["id"],"--project-id",board["id"],"--field-id",field["id"],
           "--single-select-option-id",options["In Progress"])

        def tracker_status():
            result = gh("api","graphql","-f","id="+item["id"],"-f",
                        'query=query($id:ID!){node(id:$id){... on ProjectV2Item {fieldValueByName(name:"Delivery state"){... on ProjectV2ItemFieldSingleSelectValue{name}}}}}')
            return json.loads(result)["data"]["node"]["fieldValueByName"]["name"]

        self.assertEqual(tracker_status(),"In Progress")
        with tempfile.TemporaryDirectory(dir=scratch) as tmp:
            checkout = Path(tmp)/"repo"
            default = repo["defaultBranchRef"]["name"]
            base = default if promote else "fixture/base-"+key
            branch = "fixture/pipeline-"+key
            gh("repo","clone",slug,str(checkout),"--","--single-branch","--branch",default)
            def git(*args,cwd=checkout):
                return subprocess.check_output(["git","-c","core.hooksPath=/dev/null","-C",cwd,*args],
                                               text=True,stderr=subprocess.PIPE,timeout=120).strip()
            original_base=git("rev-parse","HEAD")
            if promote:
                self.assertEqual(json.loads(git("show",original_base+":.process/project.json")),
                                 dict(repository=dict(slug=slug,defaultBranch=default)),
                                 "The disposable default branch must start with its synthetic repository registration")
            owned_files=["fixture-exemptions.py","fixture-set-status","fixture-verify-exemptions","fixture-delivery.txt"]
            self.assertEqual(git("ls-tree","--name-only",original_base,"--",*owned_files),"")
            def close_open_pr(number):
                if gh("pr","view",str(number),"-R",slug,"--json","state","--jq",".state")=="OPEN":
                    gh("pr","close",str(number),"-R",slug)
            fixture = runpy.run_path(str(ROOT/"tests/carried/adapters/codex/scripts/tests/run_set_verdict.py"))
            config = fixture["fixture"](slug=slug,owner=owner,number=board["number"],field="Delivery state")
            config["repository"]["defaultBranch"]=base
            config["tracker"]["doneStatus"]="Done"
            config["tracker"]["openStatuses"]=["In Progress"]
            config["review"]=dict(codeReviewer=gh("api","user","--jq",".login"))
            config["scripts"]=dict(setStatus="fixture-set-status")
            config["tracker"]["statuses"].append(dict(name="Merged",setBy=["example-lead"]))
            config["baselineCompare"]=dict(bugLabel="bug",qaMatrix="qa-matrix.sh")
            config["labels"]=dict(type=["bug"],question="question")
            config["matrix"]=[dict(id="check",command=["sh","-c","test -s fixture-delivery.txt"],
                                   failures=dict(parser="unittest",path="check.log"))]
            config["train"]=dict(branchPrefix="train/fixture-"+key+"-",promotions=["01:30","13:30"],timeZone="UTC",
                                 generatedFiles=[],exemptionCheck="fixture-exemptions.py",exemptionVerifier="fixture-verify-exemptions",
                                 dropStatus="Not Ready",readyStatus="Ready",mergedStatus="Merged",mergeMethod="merge",
                                 messages=dict(conflict="conflict {files}",build="failed {check}"),
                                 buildCommands=[["sh","-c","test -s fixture-delivery.txt"]])
            if not promote:
                git("switch","-c",base)
            (checkout/".process/project.json").write_text(json.dumps(config))
            validator = ".process/scripts/pr-metadata.py"
            self.assertTrue((checkout/validator).is_file())
            shutil.copy2(ROOT/"integration/multipli"/validator, checkout/validator)
            signer = ".process/project/journal.allowed-signers"
            workflow = ".github/workflows/trusted-train.yml"
            hosted_sources = [".github/process-validator/"+name for name in
                              ("pr-metadata.py","train_project.py","agent_logs.py")]
            if promote:
                (checkout/workflow).parent.mkdir(parents=True,exist_ok=True)
                shutil.copy2(ROOT/"kit/templates/trusted-train.yml",checkout/workflow)
                (checkout/hosted_sources[0]).parent.mkdir(parents=True)
                for name in hosted_sources:
                    shutil.copy2(ROOT/"kit/scripts"/Path(name).name,checkout/name)
                git("add",workflow,*hosted_sources)
                self.assertFalse((checkout/signer).exists())
                signing_key = Path(tmp)/"fixture-journal"
                subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",signing_key],check=True)
                (checkout/signer).parent.mkdir(exist_ok=True)
                (checkout/signer).write_text("process-journal "+signing_key.with_suffix(".pub").read_text())
                git("add", signer)
                journal = SignedJournal(Journal(Path(tmp)/"journal-cache",git("remote","get-url","origin")),
                                        slug,Authority(checkout/signer),signing_key)
                self.assertEqual(journal.read(), (None, None))
            (checkout/"fixture-exemptions.py").write_text("import re\nENTRY=re.compile('(?!)')\ndef parse_exemption(body): return None\n")
            writer = checkout/"fixture-set-status"
            edit = ["gh","project","item-edit","--id",item["id"],"--project-id",board["id"],"--field-id",field["id"],
                    "--single-select-option-id",options["Complete"]]
            writer.write_text("#!/bin/sh\nset -eu\n"+f'test "$1" = {issue}\ntest "$2" = Complete\n'+
                              shlex.join(edit)+'\nprintf "#%s Status: %s\\n" "$1" "$2"\n')
            writer.chmod(0o755)
            verifier = checkout/"fixture-verify-exemptions"
            verifier.write_text("#!/bin/sh\nset -eu\n"+'test "$1" = verify-train\n'+
                                'head=$(gh pr view "$2" --repo '+shlex.quote(slug)+' --json headRefOid --jq .headRefOid)\n'+
                                'comments=$(gh api --paginate "repos/'+slug+'/issues/$2/comments" --jq ".[].body")\n'+
                                'if printf "%s" "$comments" | grep -iq "delivery-exemption"; then exit 1; fi\n'+
                                'printf "verify-train: include: #%s@%s\\nverify-train: 1 joined, 0 dropped, 0 errors\\n" "$2" "$head"\n')
            verifier.chmod(0o755)
            git("add",".process/project.json",validator,"fixture-exemptions.py",writer.name,verifier.name)
            git("-c","user.name=Fixture","-c","user.email=fixture@localhost","commit","-m","Configure synthetic project")
            setup_head=git("rev-parse","HEAD")
            git("push","origin",base)
            if promote:
                def restore_owned_files():
                    with tempfile.TemporaryDirectory(dir=scratch) as recovery:
                        gh("repo","clone",slug,recovery,"--","--single-branch","--branch",default)
                        configured=[".process/project.json",validator,signer,workflow,*hosted_sources,*owned_files[:-1]]
                        self.assertEqual(git("diff","--name-only",setup_head,"HEAD","--",*configured,cwd=recovery),"")
                        delivery=Path(recovery)/owned_files[-1]
                        if delivery.exists():
                            self.assertEqual(delivery.read_text(),key+"\n")
                            configured.append(owned_files[-1])
                        git("restore","--source",original_base,"--staged","--worktree","--",*configured,cwd=recovery)
                        git("-c","user.name=Fixture","-c","user.email=fixture@localhost","commit","-m",
                            "Restore synthetic delivery fixture "+key,cwd=recovery)
                        git("push","origin",default,cwd=recovery)
                        self.assertEqual(git("diff","--name-only",original_base,"HEAD","--",*configured,cwd=recovery),"")
                self.addCleanup(restore_owned_files)
            else:
                self.addCleanup(gh,"api","-X","DELETE","repos/"+slug+"/git/refs/heads/"+base)
            # Single-branch clones otherwise track only the repository's actual default.
            if base!=default:
                git("remote","set-branches","--add","origin",base)
            git("fetch","--no-tags","origin",base)
            self.assertEqual(git("rev-parse","refs/remotes/origin/"+base),git("rev-parse","HEAD"))
            git("switch","-c",branch)
            (checkout/"fixture-delivery.txt").write_text(key+"\n")
            git("add","fixture-delivery.txt")
            git("-c","user.name=Fixture","-c","user.email=fixture@localhost","commit","-m",title)
            head = git("rev-parse","HEAD")
            git("push","origin",branch)
            def remove_fixture_branch():
                if json.loads(gh("api","repos/"+slug+"/git/matching-refs/heads/"+branch)):
                    gh("api","-X","DELETE","repos/"+slug+"/git/refs/heads/"+branch)
            self.addCleanup(remove_fixture_branch)
            pr = int(gh("pr","create","-R",slug,"--base",base,"--head",branch,"--title",title,
                        "--body",f"Closes #{issue}\n\nLane: Trivial\n\nQA verified the synthetic change.").rsplit("/",1)[1])
            self.addCleanup(close_open_pr,pr)
            # GitHub automatically links closing keywords only on the repository's default branch.
            # This private pipeline uses a per-run base, so establish the native development link explicitly.
            task_id = gh("issue","view",str(issue),"-R",slug,"--json","id","--jq",".id")
            pr_id = gh("pr","view",str(pr),"-R",slug,"--json","id","--jq",".id")
            if base!=default:
                gh("api","graphql","-f","task="+task_id,"-f","pr="+pr_id,"-f",
                   "query=mutation($task:ID!,$pr:ID!){addCloseIssueReferences(input:{issueId:$task,pullRequestIds:[$pr]}){__typename}}")
            git("switch",base)
            binding = project_binding(checkout)
            refresh_attribution(binding,pr,head)
            original = gh("pr","view",str(pr),"-R",slug,"--json","body","--jq",".body")
            match = BLOCK.search(original)
            self.assertIsNotNone(match)
            payload = json.loads(match[1])
            actor = architect_identity(dict(role="application-architect",harness="codex",model="fixture-only"))
            payload["agents"].append(actor)
            initial = _read_metadata(binding,pr,head)
            for name,level in (("confidence","C0"),("risk","R0")):
                payload["assessments"][name]["assessor"]=actor["id"]
                if "- assessments."+name+".level " in initial["validationReport"]:
                    payload["assessments"][name]["level"]=level
            body=original[:match.start(1)]+json.dumps(payload,indent=2)+original[match.end(1):]
            gh("api","--method","PATCH",f"repos/{slug}/pulls/{pr}","-f","body="+body,"--silent")
            checked=_read_metadata(binding,pr,head)
            self.assertTrue(checked["current"] and checked["valid"],checked["validationReport"])
            self.assertEqual(git("show",head+":fixture-delivery.txt"),key)
            gh("api","--method","POST",f"repos/{slug}/pulls/{pr}/reviews","-f","event=COMMENT",
               "-f","commit_id="+head,"-f","body=Verified fixture-delivery.txt at the published commit.","--silent")
            storage = Path(tmp)/"head.matrix-evidence"
            plan = save_bytes(storage,criterion.encode())
            qa = dict(issue=issue,head=head,plan=plan,report="QA verified the synthetic change.",
                      criteria=[dict(criterion=criterion,evidence="git show matched the unique fixture identifier "+key)])
            state = dict(tasks={str(issue):dict(publication=dict(pr=pr,head=head),qaReceipt="qa",approvedPlan=plan)},
                         actions=dict(qa=dict(stage="qa",disposition="approved",assessment=save_bytes(storage,json.dumps(qa).encode()))))
            completed = complete_task(binding,state,issue,storage,storage,lambda:None)
            if completed["next"]=="await-task-checks":
                self.assertEqual(tracker_status(),"In Progress")
                deadline = time.monotonic()+180
                while inspect_pull(binding,pr,head)["pendingChecks"]:
                    self.assertLess(time.monotonic(),deadline,"The fixture's hosted checks did not finish")
                    time.sleep(2)
                completed = complete_task(binding,state,issue,storage,storage,lambda:None)
            self.assertEqual(completed,dict(next="complete",pr=pr,head=head,status="Complete"))
            self.assertEqual(tracker_status(),"Complete")
            def verdict(revision):
                return subprocess.run([ROOT/"kit/adapters/codex/scripts/set-verdict",str(issue),"Ready",
                                       "--head",revision,"--expected-pr",str(pr),"--json"],cwd=checkout,
                                      env=dict(os.environ,PROCESS_PROJECT_ROOT=str(checkout),TMPDIR=tmp),
                                      capture_output=True,text=True,timeout=90)
            # GitHub indexes closing references asynchronously. Wait only on its read API.
            deadline = time.monotonic()+60
            while pr not in json.loads(gh("issue","view",str(issue),"-R",slug,"--json","closedByPullRequestsReferences",
                                         "--jq","[.closedByPullRequestsReferences[].number]")):
                self.assertLess(time.monotonic(),deadline,"GitHub has not indexed the fixture PR")
                time.sleep(2)
            stale = verdict(git("rev-parse","HEAD^"))
            self.assertEqual(stale.returncode,2,stale.stderr+stale.stdout)
            self.assertEqual(tracker_status(),"Complete")
            for expected in ("done","already set"):
                reply = verdict(head)
                self.assertEqual(reply.returncode,0,reply.stderr+reply.stdout)
                receipt = json.loads(reply.stdout)
                self.assertEqual((receipt["result"],receipt["head"],receipt["issue"]),(expected,head,issue))
                self.assertEqual(tracker_status(),"Ready")
            comments = json.loads(gh("api",f"repos/{slug}/issues/{issue}/comments"))
            self.assertEqual(sum("review-verdict head="+head in c["body"] for c in comments),1)
            at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            slot = slug+"/train-build/"+at
            rows = [dict(pr=pr,head=head,issues=[issue])]
            deadline = time.monotonic()+90
            while True:
                packet = assembly_inputs(binding,slot,rows)
                if packet["prs"]:
                    break
                self.assertLess(time.monotonic(),deadline,"Ready PR did not reach the hourly assembly query")
                time.sleep(2)
            self.assertEqual(packet["prs"],[dict(pr=pr,head=head)])
            image = subprocess.check_output(["docker","image","inspect","--format","{{.Id}}",
                                             "process-vetting-native-director:disposable"],text=True).strip()
            bundle = Path(tmp)/"assembled.bundle"
            assembly = assemble_snapshot(binding,packet,at,image,bundle)
            self.assertEqual(assembly["exit"],0)
            record = assembly["record"]
            self.assertEqual([(r["issue"],r["pr"],r["head"]) for r in record["included"]],[(issue,pr,head)])
            saved=dict(assembly=save_bytes(storage,json.dumps(assembly).encode()),bundle=file_digest(bundle))
            bundle.rename(storage/saved["bundle"])
            verified=build_bundle(binding,storage,saved,image)
            self.assertTrue(verified["passed"],verified)
            saved["build"]=save_bytes(storage,json.dumps(verified).encode())
            def clean_train():
                for result in json.loads(gh("pr","list","-R",slug,"--head",packet["branch"],"--base",base,
                                            "--json","number")):
                    gh("pr","close",str(result["number"]),"-R",slug)
                if git("ls-remote","--heads","origin","refs/heads/"+packet["branch"]):
                    gh("api","-X","DELETE","repos/"+slug+"/git/refs/heads/"+packet["branch"])
            try:
                with (storage/"publish.lock").open("w") as lock:
                    published=publish_build(binding,packet,storage,saved,slot,lock.fileno())
                    self.assertEqual(published["head"],record["head"])
                    metadata=train_metadata(binding,published,storage,lock.fileno())
                    self.assertTrue((storage/metadata).is_file())
                    if promote:
                        state = new_state(slug)
                        state["jobs"] = {slot: dict(job="train-build", slot=slot, publication=published, metadata=metadata)}
                        repository_remote = git("remote","get-url","origin")
                        revision = journal.append(None, state)
                        def remove_fixture_journal():
                            with tempfile.TemporaryDirectory(dir=scratch) as recovery:
                                subprocess.run(["git","init","--bare","-q",recovery],check=True)
                                subprocess.run(["git","-C",recovery,"-c","core.hooksPath=/dev/null","push",
                                                "--force-with-lease=refs/heads/process-state:"+revision,
                                                repository_remote,":refs/heads/process-state"],check=True,
                                               capture_output=True,timeout=90)
                        self.addCleanup(remove_fixture_journal)
                        self.assertEqual(journal.read(), (revision, state))
                    train=dict(pr=published["pr"],base=record["base"],head=record["head"])
                    source=train_source(Path(tmp)/"cache",binding,train)
                    measured=snapshot_matrix(binding,source,train,image,["check"],lambda data:save_bytes(storage,data))
                    self.assertEqual(measured["rows"],{"check":"PASS"})
                    receipt=dict(evidence=save_bytes(storage,json.dumps(measured).encode()),rows=measured["rows"])
                    build_provenance=draft_provenance(binding,published,metadata,storage)
                    self.assertEqual(build_provenance["report"]["exit"],0,build_provenance["report"])
                    observation=dict(branch=packet["branch"],train=dict(train,body=build_provenance["body"]))
                    prepared=dict(rows=["check"],matrix=receipt)
                    recorded=json.loads((storage/published["record"]).read_bytes())
                    intent=final_description(binding,observation,prepared,storage,recorded)
                    final_record=json.loads((storage/intent["publication"]["record"]).read_bytes())
                    self.assertEqual(final_record["matrix"][0]["result"],"PASS")
                    final_body=publish_final_description(binding,intent,storage,lock.fileno())
                    final_provenance=draft_provenance(binding,intent["publication"],intent["metadata"],storage)
                    self.assertEqual(final_provenance["body"],final_body)
                    self.assertEqual(final_provenance["report"]["exit"],0,final_provenance["report"])
                    scheduled=datetime.strptime(packet["branch"].removeprefix(config["train"]["branchPrefix"]),
                                                "%Y-%m-%d-%H%M").replace(tzinfo=timezone.utc)
                    promotion_slot=slug+"/train-promotion/"+scheduled.isoformat()
                    settle_review=runpy.run_path(str(ROOT/"tests/integration/test_pipeline.py"))["settle_measured_provenance"]
                    job,action=settle_review(slug,storage,promotion_slot,intent["publication"],final_provenance)
                    reported=publish_report(binding,job,action,storage,lock.fileno())
                    reread=draft_provenance(binding,intent["publication"],intent["metadata"],storage)
                    self.assertEqual(reported["body"],reread["body"])
                    self.assertTrue(report_confirmed(final_provenance,reread))
                    if promote:
                        live=observe_train(binding,promotion_slot)
                        self.assertEqual(live["train"],dict(train,body=reported["body"],merge=None))
                        ready=dict(next="merge-verified-train",verifiedProvenance=save_bytes(storage,json.dumps(reread).encode()),
                                   provenanceReport=reported)
                        deadline=time.monotonic()+360
                        while True:
                            landed=observe_train(binding,promotion_slot)
                            if landed["train"]["merge"]:
                                self.assertEqual((landed["branch"],landed["train"]["pr"],landed["train"]["head"]),
                                                 (live["branch"],live["train"]["pr"],live["train"]["head"]))
                                try:
                                    result=reconcile_train(binding,landed,lock.fileno())
                                except Refused as error:
                                    if str(error)!="merged train reconciliation incomplete (exit 3)":
                                        raise
                                    self.assertLess(time.monotonic(),deadline,str(error))
                                    time.sleep(5)
                                    continue
                            else:
                                try:
                                    landed,again,result=finish(binding,live,promotion_slot,ready,{},storage,lock.fileno(),None,
                                                               observe_train,lambda:None,None)
                                except Refused as error:
                                    # GitHub can confirm the train merge before indexing its included PR.
                                    # Only the exact already-merged train may enter reconciliation.
                                    if not str(error).startswith("promotion requires hosted reconciliation (exit 3,"):
                                        raise
                                    observed=observe_train(binding,promotion_slot)
                                    if not observed["train"] or not observed["train"]["merge"]:
                                        raise
                                    self.assertLess(time.monotonic(),deadline,str(error))
                                    continue
                            if result:
                                break
                            self.assertEqual(again,ready)
                            self.assertEqual(tracker_status(),"Ready")
                            self.assertLess(time.monotonic(),deadline,"Ready train did not obtain passing hosted checks")
                            time.sleep(5)
                        self.assertEqual(result["verified_merge"],landed["train"]["merge"])
                        self.assertEqual(result["verified_tasks"],[dict(issue=issue,node=task_id,changes=[dict(pr=pr,head=head)])])
                        self.assertEqual(tracker_status(),"Merged")
                        self.assertEqual(gh("pr","view",str(pr),"-R",slug,"--json","state","--jq",".state"),"MERGED")
                    else:
                        with self.assertRaisesRegex(Refused,"promotion default branch identity changed"):
                            observe_train(binding,promotion_slot)
            except Refused as failure:
                diagnostic = re.search(r"log ([0-9a-f]{64})\)",str(failure))
                if diagnostic:
                    evidence.with_suffix(".diagnostic.log").write_bytes((storage/diagnostic[1]).read_bytes())
                raise
            finally:
                # Cleanup must run before the private checkout leaves its context.
                clean_train()
            evidence.write_text(json.dumps(dict(project=board["id"],issue=issue,pr=pr,head=head,
                                                statuses=["In Progress","Complete","Ready"]+(["Merged"] if promote else []),
                                                staleExit=stale.returncode,
                                                assembled=record["head"],build=verified["passed"],
                                                trainPr=published["pr"],metadata=metadata,matrix=receipt,
                                                finalBody=reported["body"],assessment=action["assessment"],
                                                provenance=reread["report"]["counts"],
                                                promotion=result if promote else "refused nondefault fixture base")))
