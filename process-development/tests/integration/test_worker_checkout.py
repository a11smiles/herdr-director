"""Dispatch through the broker and inspect the actual checkout from inside a disposable worker."""
import json
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import nullcontext
from unittest.mock import patch

from kit.runtime.authority import Authority
from kit.runtime.director import claim
from kit.runtime.dispatch import new_state
from kit.runtime.journal import Journal, SignedJournal
from kit.runtime.receipts import ObservedHead
from kit.runtime.workflow import begin_task
from tests.integration.provider_fixture import configure_provider, send_when_ready, stop_private_core


class WorkerCheckoutTests(unittest.TestCase):
    def test_review_receives_only_committed_contents_and_is_readonly(self):
        self.exercise_checkout()

    def test_exited_developer_resumes_its_uncommitted_work_in_a_new_isolated_worker(self):
        self.exercise_checkout(interrupt=True)

    def exercise_checkout(self, weights=None,*,interrupt=False,hosted_review=None):
        docker = shutil.which("docker")
        hc = shutil.which("hc")
        endpoint = subprocess.check_output([docker,"context","inspect","--format",
                                            "{{.Endpoints.docker.Host}}"],text=True).strip()
        # Darwin Unix socket addresses are limited to 104 bytes even under a deep vetting root.
        with tempfile.TemporaryDirectory(dir=os.environ.get("PROCESS_TEST_SHORT") or "/tmp", prefix="hc-test-") as channels, tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = dict(HOME=tmp,HC_SESSION="checkout",HC_SOCKET=str(Path(channels)/"hc"),DOCKER_HOST=endpoint,
                       PATH=os.pathsep.join([str(Path(hc).parent),str(Path(docker).parent),"/usr/bin","/bin"]))
            if hosted_review:
                configure_provider(root,env,hosted_review)
            for var in ("XDG_RUNTIME_DIR","XDG_CONFIG_HOME","XDG_STATE_HOME","XDG_DATA_HOME","XDG_CACHE_HOME"):
                (root/var).mkdir(mode=0o700)
                env[var] = str(root/var)
            def run(*args, input=None):
                result = subprocess.run(args,env=env,input=input,capture_output=True,text=True,timeout=90)
                self.assertEqual(result.returncode, 0, result.stderr[-2000:])
                return result

            # A purpose-built, non-model harness reports what actually reached its terminal.
            build = root/"build"
            build.mkdir()
            (build/"Dockerfile").write_text("FROM process-vetting-harnesses:disposable\nENV PATH=/probe:$PATH\nCOPY --chmod=755 probe /probe/codex\n")
            incidental_reports=(
                "for kind in Requirement Task Bug Question; do "
                "printf '{\"title\":\"Proposed %s\",\"observed\":\"Independent observation\","
                "\"outcome\":\"File this %s for later\"}\\n' \"$kind\" \"$kind\" >/tmp/incidental; "
                "/run/process-grant/process-worker incidental /tmp/incidental; done; ")
            (build/"probe").write_text("#!/bin/sh\nset -eu\ntest -t 0\ntest -t 1\n"
                "if test -e /run/process-grant/packet.json; then test ! -w content; "
                "/run/process-grant/process-worker ack; node -e 'const p=require(\"/run/process-grant/packet.json\"); "
                "const row=title=>({title,body:\"### Acceptance criteria\\n- [ ] 1. One result.\\n\\nSource #2\"}); "
                "console.log(JSON.stringify({finding:p.finding,feature:10,milestone:\"Later\",labels:[\"debt\"],"
                "requirement:row(\"Display result\"),tasks:[row(\"Render result\")]}));' >/tmp/filing; "
                "/run/process-grant/process-worker settle approved /tmp/filing; echo VERIFIED-BACKLOG; exit 0; fi\n"
                "if grep -Fxq 'Inspect the folder.' /run/process-grant/plan.md; then "
                "/run/process-grant/process-worker ack; "
                "node -e 'const fs=require(\"fs\"); const gap={kind:\"criterion-gap\",criterion:\"AC1\",expected:\"Check tracked content\",observed:\"Only folder inspected\"}; "
                "const extra={kind:\"extra-step\",step:\"Change the stylesheet.\",expected:\"Scoped plan\",observed:\"Unrelated style change\"}; "
                "const emit=(p,findings)=>fs.writeFileSync(p,JSON.stringify({kind:\"plan-findings\",findings})); "
                "emit(\"/tmp/gap\",[gap,extra]); emit(\"/tmp/outside\",[gap,{...gap,criterion:\"AC2\"}]);'; "
                "if /run/process-grant/process-worker settle revision-required /tmp/outside; then exit 8; fi; "
                "/run/process-grant/process-worker settle revision-required /tmp/gap; echo VERIFIED-PLAN-GAP; exit 0; fi\n"
                "grep -Fx 'Verify the committed content.' /run/process-grant/plan.md\n"
                "if test -e /run/process-grant/review-history.json; then node -e '"
                "const h=require(\"/run/process-grant/review-history.json\"); "
                "const changes=require(\"/run/process-grant/review-changes.json\"); "
                "if(changes.length!==2 || changes.some((r,i)=>!r.changed || r.reference!==h[0].references[i] || !r.difference.length)) process.exit(2); "
                "if(h.length!==1 || !h[0].reviewedPlan.includes(\"Inspect the folder.\") || "
                "h[0].finding.findings.length!==2 || h[0].finding.findings[0].observed!==\"Only folder inspected\" || "
                "h[0].finding.findings[1].step!==\"Change the stylesheet.\") process.exit(1);'; echo VERIFIED-PRIOR-PLAN; fi\n"
                "case \"$*\" in *'Assigned role: conformance'*|*'Address the verified finding'*) test \"$(cat content)\" = worker;; "
                "*) test \"$(cat content)\" = committed;; esac\ntest ! -e local-only\ntest -z \"$(git remote)\"\n"
                "test \"$(git rev-parse --is-shallow-repository)\" = true\n"
                "if [ -n \"${PROCESS_INFERENCE_TOKEN:-}\" ]; then node --input-type=module -e '"
                "const url = \"http://127.0.0.1:8000/v1/chat/completions\";"
                "const send = token => fetch(url,{method:\"POST\",headers:{Authorization:\"Bearer \"+token,"
                "\"Content-Type\":\"application/json\"},body:JSON.stringify({model:\"fixture\","
                "messages:[{role:\"user\",content:\"Reply with a digit.\"}],max_tokens:8})});"
                "if ((await send(\"invalid\")).status !== 401) process.exit(5);"
                "const reply=await send(process.env.PROCESS_INFERENCE_TOKEN);"
                "if (!reply.ok || (await reply.json()).usage.completion_tokens<1) process.exit(6);"
                "console.log(\"AUTHENTICATED-INFERENCE\");'; fi\n"
                "test -s /run/process-grant/guidance/herdr.md && test -s /run/process-grant/guidance/worker.md\n"
                "test -s /run/process-grant/guidance/hc.md && test -s /run/process-grant/guidance/herdr-app.md\n"
                "test ! -w /run/process-grant/guidance/herdr.md\n"
                "case \"$*\" in *'Assigned role: developer'*) test -s /run/process-grant/guidance/skill-plan-tracking.md;; "
                "*'Assigned role: conformance'*) test ! -e /run/process-grant/guidance/skill-plan-approval.md;; "
                "*) test -s /run/process-grant/guidance/skill-plan-approval.md;; esac\n"
                "/run/process-grant/process-worker ack\n"
                "case \"$*\" in *'exercise worker stop'*) if test ! -e /run/process-grant/interrupted-work.tar; then "
                "mkdir -p .plans/director; echo 'WAITING: synthetic observation' >.plans/director/status.md; "
                "echo 'interrupted content' >content; echo CONFIRMED-PARTIAL-WORK; exit 0; fi;; esac\n"
                "case \"$*\" in *'Assigned role: developer'*) if test -f /run/process-grant/correction.json; "
                "then grep -q AC1 /run/process-grant/correction.json; echo corrected > content; "
                "elif test -f /run/process-grant/interrupted-work.tar; then "
                "tar -xOf /run/process-grant/interrupted-work.tar files/content >content; grep -Fxq 'interrupted content' content; "
                "else echo worker > content; fi; "
                "if /run/process-grant/process-worker settle approved; then exit 7; fi; "
                "git add content; git -c user.name=fixture -c user.email=fixture@example.test commit -qm implement; "
                "/run/process-grant/process-worker settle approved; echo VERIFIED-DEVELOPMENT; exit 0;; esac\n"
                "case \"$*\" in *'Assigned role: conformance'*) "
                "test \"$(git rev-list --count HEAD)\" -eq 2; "
                +incidental_reports+
                "echo '{\"kind\":\"criterion-gap\",\"criterion\":\"unrelated\",\"expected\":\"a\",\"observed\":\"b\"}' >/tmp/finding; "
                "if /run/process-grant/process-worker settle revision-required /tmp/finding; then exit 8; fi; "
                "echo '{\"kind\":\"criterion-gap\",\"criterion\":\"AC1\",\"expected\":\"a\",\"observed\":\"b\"}' >/tmp/finding; "
                "/run/process-grant/process-worker settle revision-required /tmp/finding; "
                "echo VERIFIED-HANDOFF; exit 0;; esac\n"
                "if touch forbidden 2>/dev/null; then exit 3; fi\n"
                +incidental_reports+
                "case \"$*\" in *AC1*) if test -e /run/process-grant/review-history.json; then "
                "node -e 'const fs=require(\"fs\"),g=\"/run/process-grant/\"; const plan=require(\"crypto\").createHash(\"sha256\")"
                ".update(fs.readFileSync(g+\"plan.md\")).digest(\"hex\"); const [a,b]=require(g+\"review-history.json\")[0].references; "
                "const rows=[{reference:a,evidence:\"New check reads committed content.\"},{reference:b,evidence:\"Stylesheet step removed.\"}]; "
                "fs.writeFileSync(\"/tmp/missing\",JSON.stringify({plan,resolutions:rows.slice(0,1)})); "
                "fs.writeFileSync(\"/tmp/complete\",JSON.stringify({plan,resolutions:rows}));'; "
                "if /run/process-grant/process-worker settle approved /tmp/missing; then exit 9; fi; "
                "/run/process-grant/process-worker settle approved /tmp/complete; else /run/process-grant/process-worker settle approved; fi; "
                "echo VERIFIED-CHECKOUT;; *) exit 4;; esac\n")
            subprocess.run([docker,"build","-q","--iidfile",root/"iid",build],
                           capture_output=True,text=True,check=True,timeout=90)
            image = (root/"iid").read_text().strip()
            try:
                repo = root/"project"
                run("git","init","-q",repo)
                slug = "example/worker"
                (repo/".process").mkdir()
                (repo/".process/project.json").write_text(json.dumps(dict(repository=dict(slug=slug,defaultBranch="main"),
                    tracker=dict(kind="github-project",owner="example",number=1,iterationField="Iteration"))))
                env["DIRECTOR_SETTINGS_DIR"]=tmp
                (root/"director.json").write_text(json.dumps(dict(iteration="MVP1")))
                iteration=root/"iteration"
                iteration.write_text("MVP1")
                gh=root/"gh"
                gh.write_text("""#!/usr/bin/env python3
import json,os,sys
from pathlib import Path
if sys.argv[1]=="api" and "/issues/" in sys.argv[2]:
    print(json.dumps(dict(title="Task",state="open",body="")))
    sys.exit(0)
assert sys.argv[1:3]==["api","graphql"] and "issue=2" in sys.argv and "repo=worker" in sys.argv
row=dict(isArchived=False,project=dict(number=1,owner=dict(login="example"),field=dict(__typename="ProjectV2IterationField")),
         iteration=dict(title=(Path(os.environ["HOME"])/"iteration").read_text()))
print(json.dumps(dict(data=dict(repository=dict(nameWithOwner="example/worker",issue=dict(number=2,
    projectItems=dict(nodes=[row],pageInfo=dict(hasNextPage=False,endCursor=None))))))))
""")
                gh.chmod(0o755)
                env["PATH"]=tmp+os.pathsep+env["PATH"]
                (repo/"content").write_text("committed")
                hooks = repo/".githooks"
                hooks.mkdir()
                hook = hooks/"post-commit"
                hook.write_text("#!/bin/sh\nset -eu\ntest \"$PROCESS_ROLE\" = developer\n"
                                "git -c user.name=fixture -c user.email=f@example.test notes --ref=agent add -m "
                                "'{\"schemaVersion\":1,\"agent\":{\"role\":\"developer\"},\"session\":{},\"lines\":{}}' HEAD\n")
                hook.chmod(0o755)
                run("git","-C",repo,"add",".")
                run("git","-C",repo,"-c","user.name=fixture","-c","user.email=f@example.test","commit","-qm","fixture")
                revision = run("git","-C",repo,"rev-parse","HEAD").stdout.strip()
                (repo/"content").write_text("dirty")
                (repo/"local-only").write_text("private")
                owner = json.loads(run(hc,"run","--bg","--cwd",repo,"--","/bin/sleep","120").stdout)["address"]
                key = root/"key"
                run("ssh-keygen","-q","-t","ed25519","-N","","-f",key)
                trust = root/"trust"
                trust.write_text("process-owner,process-journal,process-scope "+key.with_suffix(".pub").read_text())
                remote = root/"remote.git"
                run("git","init","--bare","-q",remote)
                authority = Authority(trust)
                store = SignedJournal(Journal(root/"cache",str(remote)),slug,authority,key,ObservedHead(root/"head"))
                state = new_state(slug)
                claim(state,"machine",owner)
                criterion="The content file contains the text committed." if hosted_review else "AC1"
                begin_task(state,2,[criterion])
                store.append(None,state)
                config = root/"broker.json"
                config.write_text(json.dumps(dict(project=slug,machine="machine",cache=str(root/"cache"),
                    witness=str(root/"head"),remote=str(remote),allowedSigners=str(trust),signingKey=str(key),
                    worktree=str(repo),workerImage=image,dispatchEnabled=True,checkoutRoot=str(root/"checkouts"),agentSocket=str(Path(channels)/"broker"),
                    taskSources={"2":{"repository":str(repo),"revision":revision}},
                    targets={"plan":{"harness":"codex","role":"reviewer","brief":"Check AC1"},
                             "development":{"harness":"codex","role":"developer","brief":"exercise worker stop" if interrupt else "Implement AC1"},
                             "backlog-filing":{"harness":"codex","role":"application-architect","brief":"File independent debt"},
                             "conformance":{"harness":"codex","role":"conformance","brief":"Check delivered AC1"}})))
                config.chmod(0o600)
                if hosted_review:
                    cfg=json.loads(config.read_text())
                    cfg["targets"]["plan"].update(harness=hosted_review,hostedWorker=True)
                    if hosted_review=="codex":
                        cfg["targets"]["plan"]["model"]="gpt-6.2-astra"
                    cfg["targets"]["plan"]["brief"]=("Acknowledge immediately. Wait for a second message in this terminal "
                        "before settling. It supplies a verification value. Write that value to "
                        "/run/process-outbox/steering-proof using the workspace tool, then complete the review.")
                    config.write_text(json.dumps(cfg))
                if weights:
                    cfg = json.loads(config.read_text())
                    model_hash = hashlib.sha256()
                    with weights.open("rb") as stream:
                        for block in iter(lambda: stream.read(1024 * 1024), b""):
                            model_hash.update(block)
                    server_image = subprocess.check_output([docker,"image","inspect",
                        "ghcr.io/ggml-org/llama.cpp@sha256:7749304db2a3d77d469eaebd7c7d094a54e132ad3e060955531bca4cdcba0373",
                        "--format","{{.Id}}"],text=True).strip()
                    cfg["targets"]["plan"].update(model="fixture",localInference={
                        "weights":str(weights),"weightsSha256":model_hash.hexdigest(),"serverImage":server_image,"ttlSeconds":120})
                    config.write_text(json.dumps(cfg))
                request = dict(schema=1,operation="dispatch",project=slug,issue=2,epoch=1,stage="plan",
                               target="plan",cause="initial",expires=int(time.time())+90)
                broker = Path(__file__).resolve().parents[2]/"kit/bin/process-broker"
                def apply(event=request, signer=key):
                    raw = json.dumps(dict(request=event,signature=authority.sign(event,signer)))
                    return json.loads(run(broker,"apply","--config",config,input=raw).stdout)
                def check_screen(receipt, marker):
                    for _ in range(40):
                        screen = run(hc,"read",receipt["terminal"]).stdout
                        if marker in screen:
                            break
                        time.sleep(.2)
                    self.assertIn(marker,screen)
                with self.assertRaisesRegex(AssertionError,"submitted plan"):
                    apply()
                plan_request=dict(schema=1,operation="submit-plan",project=slug,issue=2,epoch=1,
                                  expires=int(time.time())+90)
                if hosted_review:
                    apply(dict(plan_request,previous=None,text=f"## Criterion 1\n> {criterion}\n"
                               "Set content to the literal text committed. Verify with grep -Fxq committed content.\n"
                               "## Scope\n- `content`\n"))
                    receipt=apply(request)
                    out,=(root/"checkouts").glob("*-"+receipt["id"]+"/outbox")
                    deadline=time.monotonic()+90
                    while not (out/"ack.json").exists() and time.monotonic()<deadline:
                        time.sleep(.5)
                    self.assertTrue((out/"ack.json").is_file(),run(hc,"read",receipt["terminal"]).stdout[-800:])
                    import secrets
                    value=secrets.token_hex(12)
                    delivery = send_when_ready(hc,receipt["terminal"],
                                               "Your verification value is "+value+". Finish the assigned review.",env)
                    self.assertEqual(delivery.returncode,0,delivery.stderr)
                    deadline=time.monotonic()+120
                    while not (out/"settle.json").exists() and time.monotonic()<deadline:
                        time.sleep(.5)
                    self.assertTrue((out/"settle.json").is_file(),run(hc,"read",receipt["terminal"]).stdout[-600:])
                    result=json.loads(run(broker,"receive-worker","--config",config,"--action",receipt["id"]).stdout)
                    self.assertEqual(result["disposition"],"approved")
                    self.assertEqual((out/"steering-proof").read_text().strip(),value)
                    raw=(out.parent/"grant/hosted-coaching-settle.json").read_bytes()
                    proof=json.loads((out/"settle.json").read_bytes())["request"]["coaching"]
                    self.assertEqual(hashlib.sha256(raw).hexdigest(),proof)
                    self.assertEqual((out/(proof+".assessment")).read_bytes(),raw)
                    metrics=json.loads(raw)
                    self.assertGreater(sum(counts["entries"] for session in metrics["sessions"]
                                           for _,counts in session["rows"]),0,metrics)
                    self.assertEqual(store.read()[1]["actions"][receipt["id"]]["ordinal"],1)
                    return
                original=apply(dict(plan_request,previous=None,text="## Criterion 1\n> AC1\nInspect the folder.\nChange the stylesheet.\n"
                                    "## Scope\n- `content`\n"))
                def verify_iteration_refusal(event):
                    iteration.write_text("MVP3")
                    before=store.read()[0]
                    checkouts=set((root/"checkouts").glob("*"))
                    with self.assertRaisesRegex(AssertionError,"selected iteration is MVP1"):
                        apply(event)
                    self.assertEqual(store.read()[0],before)
                    self.assertEqual(set((root/"checkouts").glob("*")),checkouts)
                    iteration.write_text("MVP1")
                verify_iteration_refusal(dict(request,cause="first-plan"))
                first=apply(dict(request,cause="first-plan"))
                check_screen(first,"VERIFIED-PLAN-GAP")
                first_result=json.loads(run(broker,"receive-worker","--config",config,"--action",first["id"]).stdout)
                self.assertEqual(first_result["disposition"],"revision-required")
                submitted = apply(dict(plan_request,previous=original["plan"],text="## Criterion 1\n> AC1\nVerify the committed content.\n"
                    "## Scope\n- `content`\n"))
                verify_iteration_refusal(request)
                receipt = apply()
                self.assertEqual(receipt["plan"],submitted["plan"])
                check_screen(receipt,"VERIFIED-PRIOR-PLAN")
                check_screen(receipt,"VERIFIED-CHECKOUT")
                if weights:
                    check_screen(receipt,"AUTHENTICATED-INFERENCE")
                    peer_file, = (root/"checkouts").glob("*-"+receipt["id"]+"/inference/receipt.json")
                    peer = json.loads(peer_file.read_text())["container"]
                self.assertEqual(apply(),receipt)
                def receive(action):
                    return json.loads(run(broker,"receive-worker","--config",config,"--action",action["id"]).stdout)
                service = subprocess.Popen([broker,"serve","--config",config],env=env)
                def stop_service():
                    service.terminate()
                    service.wait(timeout=10)
                self.addCleanup(stop_service)
                def wait_collected(action, marker):
                    for _ in range(100):
                        if list((root/"checkouts").glob("*-"+action["id"]+"/received-"+marker)):
                            return
                        self.assertIsNone(service.poll())
                        time.sleep(.1)
                    self.fail("broker service did not collect " + marker)
                wait_collected(receipt, "settle")
                self.assertEqual(receive(receipt)["disposition"],"approved")
                resume=dict(operation="resume",schema=1,project=slug,epoch=1,machine="machine",terminal=owner)
                brief=apply(resume)["brief"]
                self.assertEqual(brief["waiting_tasks"],[dict(issue=2,stage="development")])
                wait_collected(receipt,"reports")
                recovered=apply(resume)["brief"]
                self.assertEqual(recovered["waiting_tasks"],brief["waiting_tasks"])
                self.assertEqual(recovered["incidental_count"],4)
                if weights:
                    self.assertFalse(peer_file.exists())
                    self.assertNotEqual(subprocess.run([docker,"inspect",peer],capture_output=True).returncode,0)
                revision_after_review = store.read()[0]
                self.assertEqual(receive(receipt)["disposition"],"approved")
                self.assertEqual(store.read()[0],revision_after_review)
                dev_request = dict(request,stage="development",target="development",cause="approved-plan")
                dev = apply(dev_request)
                if interrupt:
                    from kit.runtime.refill import observe_release
                    check_screen(dev,"CONFIRMED-PARTIAL-WORK")
                    wait_collected(dev,"ack")
                    with patch.dict(os.environ,env):
                        for _ in range(60):
                            observe_release(json.loads(config.read_bytes()),store,dev["id"],lambda:True)
                            if store.read()[1]["tasks"]["2"]["stage"]=="recover-development":
                                break
                            time.sleep(.1)
                    self.assertEqual(store.read()[1]["tasks"]["2"]["stage"],"recover-development")
                    continued=apply(dict(dev_request,cause="recover-partial-work"))
                    self.assertEqual(continued["ordinal"],2)
                    check_screen(continued,"VERIFIED-DEVELOPMENT")
                    wait_collected(continued,"settle")
                    approved=receive(continued)
                    self.assertEqual(approved["disposition"],"approved")
                    verified,=(root/"checkouts").glob("*-"+continued["id"]+"/verified-"+approved["head"]+".git")
                    self.assertEqual(run("git","-C",verified,"show",approved["head"]+":content").stdout,"interrupted content\n")
                    return
                check_screen(dev,"VERIFIED-DEVELOPMENT")
                replay = apply(dev_request)
                for field in ("id","epoch","issue","stage","cause","ordinal","plan","terminal"):
                    self.assertEqual(replay[field],dev[field])
                self.assertIn(replay["status"],{"launched","acknowledged","settled"})
                self.assertEqual(store.read()[1]["stages"]["2/development"],[dev["id"]])
                wait_collected(dev, "settle")
                result = receive(dev)
                self.assertEqual(result["status"],"settled")
                self.assertNotEqual(result["head"], revision)
                saved, = (root/"checkouts").glob("*-"+dev["id"]+"/checkout/content")
                self.assertEqual(saved.read_text(),"worker\n")
                self.assertEqual((repo/"content").read_text(),"dirty")
                review = apply(dict(request,stage="conformance",target="conformance",cause="developer-head"))
                check_screen(review,"VERIFIED-HANDOFF")
                wait_collected(review,"settle")
                rejected = receive(review)
                self.assertEqual(rejected["disposition"], "revision-required")
                evidence, = (root/"checkouts").glob("*-"+review["id"]+"/finding-"+rejected["finding"])
                self.assertEqual(json.loads(evidence.read_bytes())["criterion"],"AC1")
                fix_request = dict(schema=1,operation="correct-finding",project=slug,issue=2,epoch=1,
                                   receipt=review["id"],expires=int(time.time())+90)
                fixed = apply(fix_request)
                grant,=(root/"checkouts").glob("*-"+fixed["id"]+"/grant/correction.json")
                correction=json.loads(grant.read_bytes())
                self.assertIn("AC1",json.dumps(correction))
                self.assertNotIn("Proposed",json.dumps(correction))
                self.assertEqual(fixed["ordinal"],2)
                check_screen(fixed,"VERIFIED-DEVELOPMENT")
                wait_collected(fixed,"settle")
                delivered = receive(fixed)
                self.assertNotEqual(delivered["head"], result["head"])
                self.assertEqual(apply(fix_request)["id"],fixed["id"])
                saved, = (root/"checkouts").glob("*-"+fixed["id"]+"/checkout/content")
                self.assertEqual(saved.read_text(),"corrected\n")
                artifact, = (root/"checkouts").glob("*-"+fixed["id"]+"/verified-"+delivered["head"]+".git")
                self.assertEqual(run("git","-C",artifact,"rev-list","--count",delivered["head"]).stdout.strip(),"3")
                for commit in (result["head"],delivered["head"]):
                    note = json.loads(run("git","-C",artifact,"notes","--ref=agent","show",commit).stdout)
                    self.assertEqual(note["agent"]["role"],"developer")
                from kit.runtime.debt_filing import assign_filing
                pending=store.read()[1]["incidentalFindings"]
                self.assertEqual(len(pending),4)
                for row in pending.values():
                    self.assertEqual(set(row["sources"]),{review["id"],receipt["id"]})
                    self.assertEqual(row["status"],"awaiting-architect")
                identity=next(iter(pending))
                binding=dict(slug=slug,root=str(repo),branch="main")
                context=dict(source=dict(number=2),features=[dict(number=10,title="Test")],labels=["debt"],milestones=["Later"])
                with patch.dict(os.environ,env),patch("kit.runtime.pull_review.review_checkout",return_value=nullcontext(binding)):
                    filing=assign_filing(json.loads(config.read_text()),store,binding,identity,lambda:True,None,
                                         context=lambda *_, **__:context)
                check_screen(filing,"VERIFIED-BACKLOG")
                wait_collected(filing,"settle")
                self.assertEqual(store.read()[1]["incidentalFindings"][identity]["status"],"ready-to-file")
                self.assertEqual(set(store.read()[1]["incidentalFindings"][identity]["sources"]),{review["id"],receipt["id"]})
            finally:
                try:
                    self.doCleanups()
                    stop_private_core(env)
                finally:
                    # Linux bind mounts retain the container writer's UID. Hand
                    # only this fixture's clones back to TemporaryDirectory.
                    clones = root / "checkouts"
                    if sys.platform == "linux" and clones.is_dir() and not clones.is_symlink():
                        subprocess.run([docker, "run", "--rm", "--network", "none",
                                        "--mount", f"type=bind,src={clones},dst=/fixture",
                                        "--entrypoint", "/bin/chown", image, "-hRP",
                                        f"{os.getuid()}:{os.getgid()}", "/fixture"], check=True, timeout=30)
