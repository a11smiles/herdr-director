import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from tests.integration.provider_fixture import stop_private_core

from kit.runtime.authority import Authority,InvalidSignature
from kit.runtime.broker import Broker
from kit.runtime.dispatch import new_state
from kit.runtime.director_channel import DirectorChannel,mailbox,mount_mailbox
from kit.runtime.journal import Journal,SignedJournal
from kit.runtime.receipts import ObservedHead
from test_matrix_tools import BASELINE,DEVELOPMENT
from test_plan_limits import account_command


class ProtectedReviewTests(unittest.TestCase):
    native_source=DEVELOPMENT/"integration/multipli/.process"
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as folder:
            source=Path(folder)
            (source/"Dockerfile").write_text("FROM process-vetting-harnesses:disposable\n"
                "ENV PATH=/review-test:$PATH\nCOPY --chmod=755 probe /review-test/copilot\n")
            (source/"probe").write_text("""#!/bin/sh
set -eu
test "$PROCESS_ROLE" = copilot-plan-reviewer
test -t 0
/run/process-grant/process-worker ack
node -e 'const {subject}=require("/run/process-grant/packet.json");
const {evidence}=require("/run/process-grant/assignment-evidence.json");
const verdict=subject.operation==="conform"?"CONFORMANCE: CONFORMS":"VERDICT: APPROVED";
console.log(JSON.stringify({subject,evidence,text:verdict+"\\nVerified the assigned fixture."}));' >/tmp/result.json
/run/process-grant/process-worker settle approved /tmp/result.json
""")
            cls.image=subprocess.check_output(["docker","build","--pull=false","--quiet",source],text=True,timeout=180).strip()
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root=Path(temp.name)
        archive=root/"source.tar"
        subprocess.run(["git","-C",os.environ["PROCESS_VETTING_MULTIPLI_CLONE"],"archive","--output="+str(archive),
                        BASELINE,".process/scripts",".process/project.json"],check=True)
        subprocess.run(["tar","-xf",archive,"-C",root],check=True)
        scripts=root/".process/scripts"
        self.native=scripts/"plan_review.py"
        shutil.copy2(self.native_source/"scripts/plan_review.py",self.native)
        shutil.copy2(self.native_source/"scripts/plan-review",scripts/"plan-review")
        hook=".process/adapters/claude/hooks/review-limit.py"
        self.hook=root/hook
        self.hook.parent.mkdir(parents=True)
        shutil.copy2(self.native_source/"adapters/claude/hooks/review-limit.py",self.hook)
        self.fixture=runpy.run_path(str(scripts/"tests/run_plan_review.py"))
        self.suite=self.fixture["EscalationTests"]()
        self.addCleanup(self.suite.doCleanups)
        self.repo=self.suite.repository()
        self.number=self.repo.number
        native_config=json.loads((Path(self.repo.main)/".process/project.json").read_text())
        native_config["repository"]["defaultBranch"]="main"
        self.slug=native_config["repository"]["slug"]
        self.repo.base({".process/project.json":json.dumps(native_config),"a.py":"base\n",
                        ".process/project/review-dispositions.json":json.dumps({str(self.number):1})})
        self.home=root/"protected-home"
        install=self.home/".process"
        (install/"bin").mkdir(parents=True)
        channels=tempfile.TemporaryDirectory(dir="/tmp",prefix="hc-review-")
        self.addCleanup(channels.cleanup)
        env=dict(HOME=str(self.home),HC_SOCKET=str(Path(channels.name)/"socket"),HC_SESSION="review",
                 DOCKER_HOST=subprocess.check_output(["docker","context","inspect","--format",
                     "{{.Endpoints.docker.Host}}"],text=True).strip())
        for var in ("XDG_RUNTIME_DIR","XDG_CONFIG_HOME","XDG_STATE_HOME","XDG_DATA_HOME","XDG_CACHE_HOME"):
            path=root/var
            path.mkdir(mode=0o700)
            env[var]=str(path)
        helpers=root/"helpers"
        helpers.mkdir()
        gh=helpers/"gh"
        gh.write_text("#!"+sys.executable+"\nimport json,sys\nassert sys.argv[1:3]==['issue','view']\n"
                      +"print(json.dumps(dict(json.load(open("+repr(self.repo.issue_file)+")), number=int(sys.argv[3]))))\n")
        gh.chmod(0o755)
        env["PATH"]=os.pathsep.join([str(helpers),str(Path(shutil.which("hc")).parent),
                                      str(Path(shutil.which("docker")).parent),os.defpath])
        private_env=dict(os.environ,**env)
        self.addCleanup(stop_private_core, private_env)
        self.terminal=json.loads(subprocess.check_output(["hc","run","--bg","--cwd",self.repo.main,
            "--","/bin/sleep","180"],env=private_env,text=True,timeout=30))["address"]
        (install/"bin/process").write_text("import os,runpy,sys\nos.environ.update("+repr(env)+")\n"
            "sys.argv[0]="+repr(str(DEVELOPMENT/"kit/bin/process"))+"\nrunpy.run_path(sys.argv[0],run_name='__main__')\n")
        (install/"brokers").mkdir()
        self.key=root/"issuer"
        self.worker=root/"worker"
        for key in (self.key,self.worker):
            subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",key],check=True)
        signers=root/"signers"
        signers.write_text("process-owner,process-journal "+self.key.with_suffix(".pub").read_text())
        self.authority=Authority(signers)
        remote=root/"journal.git"
        subprocess.run(["git","init","--bare","-q",remote],check=True)
        config=dict(project=self.slug,machine="fixture",allowedSigners=str(signers),cache=str(root/"cache"),remote=str(remote),
                    witness=str(root/"head"),signingKey=str(self.key),dispatchEnabled=True,worktree=self.repo.main,
                    checkoutRoot=str(root/"workers"),workerImage=self.image,sessionCap=3,
                    targets={stage:dict(harness="copilot",model="fixture-model",role="copilot-plan-reviewer")
                             for stage in ("plan","conformance")})
        self.director_config=dict(config,directorSigningKey=str(self.key),workerImage="fixture")
        file=install/"brokers"/(hashlib.sha256(self.slug.encode()).hexdigest()+".json")
        file.write_text(json.dumps(config))
        file.chmod(0o600)
        self.store=SignedJournal(Journal(root/"cache",str(remote)),self.slug,self.authority,self.key,ObservedHead(root/"head"))
        state=new_state(self.slug)
        state.update(epoch=1,owner=dict(machine="fixture",terminal=self.terminal))
        self.store.append(None,state)
        self.broker=Broker(self.slug,self.store,self.authority,{},machine="fixture")
        self.repo.env["HOME"]=str(root/"worker-home")
        self.native_lib=runpy.run_path(str(self.native))

    def check(self,op,*args):
        cmd=" ".join([".process/scripts/plan-review",op,str(self.number),*args])
        return subprocess.run(account_command(self.home,self.hook),cwd=self.repo.main,env=self.repo.env,
                              input=json.dumps(dict(cwd=self.repo.main,tool_input=dict(command=cmd))),capture_output=True,text=True)

    def execute(self,op,*args):
        return self.repo.run(op,str(self.number),*args,command=account_command(self.home,self.native))

    def subject(self,op,version,digest):
        return self.native_lib["review_subject"](self.repo.main,self.number,op,version,digest)

    def assert_isolated_verdict(self,stage):
        self.assertFalse(self.repo.codex_calls())
        state=self.store.read()[1]
        receipt,=state["nativeReviewWorkers"].values()
        action=state["actions"][receipt]
        self.assertEqual((action["status"],action["reviewStage"],action["disposition"]),("settled",stage,"approved"))
        self.assertEqual(action["assignedAgent"],{"harness":"copilot","model":"fixture-model"})
        record=json.loads(Path(self.repo.record_file()).read_text())
        review=record["versions"][-1]["reviews"][-1] if stage=="plan" else record["conformance"][-1]
        self.assertEqual((review["receipt"],review["reviewer"],review["reviewerVersion"]),
                         (receipt,"copilot","fixture-model"))

    def issue(self,subject):
        request=dict(schema=1,operation="issue-review-permit",epoch=1,project=self.slug,subject=subject,
                     source="Recorded implementation ruling",reason="The exact corrected material requires one review.",
                     expires=int(time.time())+600)
        with self.assertRaises(InvalidSignature):
            self.broker.apply(request,self.authority.sign(request,self.worker))
        return self.broker.apply(request,self.authority.sign(request,self.key))

    def record_earlier_plan_approval(self):
        """Seed the fixture's signed prior plan decision independently of the current conformance diff."""
        record = json.loads(Path(self.repo.record_file()).read_bytes())
        approval = record["approved"]["sha256"]
        receipt = hashlib.sha256(("prior plan "+approval).encode()).hexdigest()
        tip, state = self.store.read()
        state["actions"][receipt] = dict(id=receipt, issue=self.number, stage="plan", ordinal=1,
                                        status="settled", disposition="approved", plan=approval)
        state["stages"][f"{self.number}/plan"] = [receipt]
        self.store.append(tip, state)

    def test_revised_plan_requires_the_protected_issuer_and_is_consumed_once(self):
        self.suite.history(self.repo,("rejected",),("rejected",))
        path=self.suite.next_plan(self.repo)
        subject=self.subject("revise",2,hashlib.sha256(Path(path).read_bytes()).hexdigest())
        legacy=Path(self.repo.main)/".git/multipli-review-permits"/str(self.number)
        legacy.parent.mkdir()
        legacy.write_text(json.dumps(dict(cwd=self.repo.main,path=path,sha256=subject["candidate"])))
        self.assertEqual(self.check("revise",path).returncode,2)
        self.assertNotEqual(self.execute("revise",path).code,0)
        self.assertFalse(self.repo.codex_calls())
        tip,state=self.store.read()
        owner=dict(machine="fixture",terminal=self.terminal)
        receipt="d"*64
        state.update(owner=owner,directorLaunch=dict(owner,id=receipt,state="launched"))
        self.store.append(tip,state)
        cfg=self.director_config
        mount_mailbox(cfg,receipt,["docker","run","fixture"])
        area=mailbox(cfg,receipt)
        decision=self.home/"decision.json"
        decision.write_text(json.dumps(dict(subject=subject,source="Original review receipt",reason="Check the corrected plan",
                                            expires=int(time.time())+600)))
        env=dict(os.environ,PROCESS_DIRECTOR_REQUESTS=str(area/"requests"),PROCESS_DIRECTOR_REPLIES=str(area/"replies"))
        channel=DirectorChannel(cfg,self.store,self.broker,self.authority)
        self.addCleanup(channel.close)
        with patch("kit.runtime.director_channel.find_director",return_value=self.terminal), subprocess.Popen(
                [DEVELOPMENT/"kit/bin/process-director","permit-review",decision],env=env,text=True,
                stdout=subprocess.PIPE,stderr=subprocess.PIPE) as child:
            try:
                deadline=time.monotonic()+10
                while child.poll() is None and time.monotonic()<deadline:
                    channel.process(area)
                    time.sleep(.02)
                out,err=child.communicate(timeout=1)
                self.assertEqual(child.returncode,0,err)
                self.assertEqual(json.loads(out)["status"],"issued")
            finally:
                if child.poll() is None:
                    child.kill()
        first=self.check("revise",path)
        self.assertEqual(first.returncode,0,first.stderr)
        self.assertEqual(self.check("revise",path).returncode,2)
        self.repo.replies(self.fixture["APPROVED"])
        response=self.execute("revise",path)
        self.assertEqual(response.code,0,response.err)
        self.assertNotEqual(self.execute("revise",path).code,0)
        self.assert_isolated_verdict("plan")

    def test_refused_unchanged_revision_preserves_issued_exception_and_stage_budget(self):
        self.suite.history(self.repo,("rejected",))
        record = json.loads(Path(self.repo.record_file()).read_text())
        original = record["versions"][0]["text"]
        path = self.repo.plan_file(original)
        subject = self.subject("revise",1,hashlib.sha256(original.encode()).hexdigest())
        issued = self.issue(subject)
        reply = self.execute("revise",path)
        self.assertIn("must differ",reply.err)
        _,state = self.store.read()
        self.assertEqual(state["nativeReviewPermits"][issued["id"]]["status"],"issued")
        self.assertFalse(state.get("nativeReviewCharges"))
        self.assertFalse(self.repo.codex_calls())

    def test_corrected_diff_includes_staged_unstaged_and_untracked_bytes_even_without_deviations(self):
        self.suite.history(self.repo,("approved",))
        self.repo.write("a.py","corrected\n")
        path=self.native_lib["record_relative"](self.repo.main,self.repo.record_file())
        digest=self.native_lib["task_diff"](self.repo.main,path).digest
        subject=self.subject("conform",1,digest)
        legacy=Path(self.repo.main)/".git"/f"conformance-{self.number}-v1-{digest}.json"
        legacy.write_text(json.dumps(dict(evidence="local file",diffSha256=digest)))
        self.assertEqual(self.check("conform").returncode,2)
        self.assertNotEqual(self.execute("conform").code,0)
        self.issue(subject)
        unsupported = self.execute("conform")
        self.assertNotEqual(unsupported.code,0)
        self.assertIn("authenticated plan approval",unsupported.err)
        self.assertFalse(self.store.read()[1].get("nativeReviewCharges"))
        self.record_earlier_plan_approval()
        for kind in ("unstaged","staged","untracked"):
            with self.subTest(kind=kind):
                if kind=="untracked":
                    self.repo.write("unrelated.txt","unexpected")
                else:
                    self.repo.write("a.py",kind+"\n")
                    if kind=="staged":
                        self.repo.git("add","a.py")
                self.assertEqual(self.check("conform").returncode,2)
                self.assertNotEqual(self.execute("conform").code,0)
                self.repo.git("reset","-q","HEAD","--","a.py")
                self.repo.write("a.py","corrected\n")
                (Path(self.repo.main)/"unrelated.txt").unlink(missing_ok=True)
        self.assertFalse(self.repo.codex_calls())
        first=self.check("conform")
        self.assertEqual(first.returncode,0,first.stderr)
        self.assertEqual(self.check("conform").returncode,2)
        self.repo.replies(b"CONFORMANCE: CONFORMS\nMeasured corrected diff.\n")
        response=self.execute("conform")
        self.assertEqual(response.code,0,response.err)
        self.assertNotEqual(self.execute("conform").code,0)
        self.assert_isolated_verdict("conformance")

    def test_ordinary_native_call_and_broker_reviews_share_the_stage_limit(self):
        self.repo.base({".process/project/review-dispositions.json":"{}"})
        self.suite.history(self.repo,("approved",))
        self.record_earlier_plan_approval()
        tip,state=self.store.read()
        key=f"{self.number}/conformance"
        state["stages"][key]=["earlier-"+str(i) for i in range(4)]
        for receipt in state["stages"][key]:
            state["actions"][receipt]=dict(status="settled",disposition="revision-required")
        self.store.append(tip,state)
        self.repo.write("a.py","first change\n")
        self.repo.replies(b"CONFORMANCE: CONFORMS\nVerified\n")
        last=self.execute("conform")
        self.assertEqual(last.code,0,last.err)
        self.assertEqual(self.store.read()[1]["nativeReviewCharges"][key],1)
        self.repo.write("a.py","another change\n")
        self.assertNotEqual(self.execute("conform").code,0)
        self.assert_isolated_verdict("conformance")


class InstalledProtectedReviewTests(ProtectedReviewTests):
    native_source=DEVELOPMENT/"kit"

    def test_renamed_default_branch_uses_the_observed_origin_ruling(self):
        self.repo.git("update-ref","refs/remotes/origin/trunk","refs/remotes/origin/main")
        self.repo.git("symbolic-ref","refs/remotes/origin/HEAD","refs/remotes/origin/trunk")
        self.repo.git("update-ref","-d","refs/remotes/origin/main")
        self.assertEqual(self.native_lib["review_dispositions"](self.repo.main),{str(self.number):1})
