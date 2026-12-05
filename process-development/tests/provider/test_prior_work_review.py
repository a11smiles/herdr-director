import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.prior_work import BRIEF,compare_task
from kit.runtime.delivery_review import assessment_bytes
from kit.runtime.worker_receipts import action_area,issue_grant


class PriorWorkProviderTests(unittest.TestCase):
    def test_model_separates_delivered_default_work_from_an_open_pr(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            def git(*args):
                return subprocess.check_output(["git","-C",root,*args],text=True).strip()
            def commit(label):
                git("add",".")
                git("-c","user.name=Fixture","-c","user.email=test@example.invalid","commit","-qm",label)
                return git("rev-parse","HEAD")
            git("init","-qb","main")
            (root/"value.py").write_text("def current(): return 3\n")
            (root/"test_value.py").write_text("from value import current\nassert current() == 3\n")
            base=commit("return three")
            git("switch","-qc","future")
            (root/"future.py").write_text("def next_value(): return 4\n")
            head=commit("return four")
            git("switch","-q","main")
            git("update-ref","refs/process/prior/base/10",base)
            context=dict(task=3,revision=base,digest="a"*64,linkedPulls=[],openPulls=[dict(number=10,headRefOid=head,baseRefOid=base)],
                         criteria=[dict(number=1,text="current() returns 3 with a regression assertion."),
                                   dict(number=2,text="next_value() returns 4 on the default branch.")])
            files={}
            for revision in (base,head):
                names=git("ls-tree","-r","--name-only",revision).splitlines()
                files[revision]=[dict(path=n,blob=git("rev-parse",revision+":"+n),content=git("show",revision+":"+n)) for n in names]
            prompt=BRIEF+"\nFor this read-only rehearsal, the harness relays your criteria object to the settlement command. "
            prompt+="The complete grant and every file at each revision follow.\n"+json.dumps(dict(packet=context,files=files))
            answer=root/"answer.json"
            argv=["codex","--no-daemon","exec","--ignore-user-config","--ephemeral","--skip-git-repo-check","--sandbox",
                  "read-only","--model","gpt-6.2-astra","--disable","shell_tool","--disable","unified_exec","--disable",
                  "apps","--disable","plugins","--disable","multi_agent","-c",'web_search="disabled"',
                  "--output-last-message",str(answer),"--json","-"]
            run=subprocess.run(argv,cwd=root,input=prompt,text=True,capture_output=True,check=True,timeout=180)
            events=[json.loads(line) for line in run.stdout.splitlines()]
            self.assertEqual(sum(e["type"]=="turn.completed" for e in events),1)
            self.assertEqual(set(json.loads(answer.read_bytes())),{"criteria"})
            action=dict(id="b"*64,stage="prior-work-review",issue=context["task"],epoch=1)
            cfg=dict(project="fixture",checkoutRoot=directory,workerImage="fixture")
            area=action_area(cfg,action["id"])
            area.mkdir()
            issue_grant(cfg,action,["docker","run","fixture"])
            (area/"grant/packet.json").write_text(json.dumps(context))
            env=dict(PATH=os.environ["PATH"],HOME=directory,HC_TERMINAL_ID="fixture-terminal",
                     PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"))
            subprocess.run([area/"grant/process-worker","settle","approved",answer],check=True,cwd=root,env=env,capture_output=True)
            signed=json.loads((area/"outbox/settle.json").read_bytes())
            rows=compare_task(root,context,json.loads(assessment_bytes(area,signed["request"]["assessment"])))["criteria"]
            self.assertEqual([r["status"] for r in rows],["delivered","outstanding"])
            self.assertEqual(rows[1]["inFlight"],[10])
