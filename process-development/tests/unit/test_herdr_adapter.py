import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from kit.runtime.director_channel import request_at


KIT=Path(__file__).resolve().parents[2]/"kit"
RECEIPT="a"*64


class HerdrAdapterTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.inbox=self.root/"in"
        self.replies=self.root/"out"
        self.inbox.mkdir()
        self.replies.mkdir()
        cfg=self.root/".process/project.json"
        cfg.parent.mkdir()
        cfg.write_text(json.dumps({"repository":{"slug":"org/repo"}}))
        self.brief=self.root/"prompt"
        self.brief.write_text("Implement only the existing written criterion.")
        self.session=dict(project="org/repo",receipt=RECEIPT,issue=7,stage="development",delivery="settled",
                          terminal="t2",herdr="finished")

    def invoke(self, entry,args,replies):
        observed=[]
        stop=threading.Event()
        def relay():
            while not stop.wait(.01):
                source=self.inbox/"request"
                if not source.exists():continue
                packet=request_at(source)
                source.unlink()
                nonce=packet.pop("nonce")
                op=packet["operation"]
                observed.append(packet)
                response=self.replies/"temporary"
                response.write_text(json.dumps(dict(nonce=nonce,accepted=op in replies,result=replies.get(op))))
                response.replace(self.replies/"response")
        thread=threading.Thread(target=relay)
        thread.start()
        try:
            env=dict(os.environ,HOME=str(self.root),PROCESS_DIRECTOR_REQUESTS=str(self.inbox),
                     PROCESS_DIRECTOR_REPLIES=str(self.replies))
            program=KIT/"adapters/herdr"/entry
            prefix=[sys.executable,"-IB"] if entry.endswith(".py") else []
            result=subprocess.run([*prefix,program,*args],capture_output=True,text=True,env=env,cwd=self.root,timeout=15)
            return result,observed
        finally:
            stop.set()
            thread.join()

    def test_published_herdr_command_contracts(self):
        fixtures = sorted((KIT.parent / "tests/contracts").glob("K__adapters__herdr__*.json"))
        expected = {"director-guards", "director_guards.py", "herdr-adapter", "herdr-adapter.py"}
        self.assertEqual({path.stem.split("__")[-1] for path in fixtures}, expected)
        for fixture in fixtures:
            contract = json.loads(fixture.read_text())
            entry = Path(contract["path"]).name
            self.assertEqual(contract["effects"], "director-mailbox")
            self.assertEqual({case["status"] for case in contract["cases"]}, {0, 3})
            for case in contract["cases"]:
                with self.subTest(entry=entry, args=case["argv"]):
                    result, calls = self.invoke(entry, case["argv"], case["replies"])
                    self.assertEqual(result.returncode, case["status"], result.stderr)
                    self.assertEqual(calls, case["calls"])
                    if "result" in case:
                        self.assertEqual(json.loads(result.stdout), case["result"])

    def test_both_installed_entries_start_only_the_named_issue_through_the_project_director(self):
        args=["start","--repo",str(self.root),"--name","issue-7-example","--session","t1",
              "--agent","application-architect","--prompt-file",str(self.brief)]
        replies=dict(resume={"brief":{"project":"org/repo","owner":{"terminal":"t1"}}},
                     dispatch={"id":RECEIPT,"terminal":"t2","status":"launched"})
        for entry in ("herdr-adapter","herdr-adapter.py"):
            result,called=self.invoke(entry,args,replies)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(json.loads(result.stdout),dict(paneId=RECEIPT,panelId="t2",delivery="launched"))
            self.assertEqual(called,[dict(operation="resume"),dict(operation="dispatch",issue=7)])
            result,called=self.invoke(entry,args,dict(resume={"brief":{"project":"other/repo","owner":{"terminal":"t1"}}}))
            self.assertEqual(result.returncode,3)
            self.assertEqual(called,[dict(operation="resume")])

    def test_wait_and_close_measure_the_same_receipt_and_never_remove_a_foreign_terminal(self):
        shared=dict(session=self.session)
        for args,status in ((["alive","--pane",RECEIPT],{"paneId":RECEIPT,"alive":False}),
                            (["wait","--pane",RECEIPT,"--as","director","--status-file",str(self.brief)],
                             {"event":self.session,"status":self.brief.read_text()})):
            result,called=self.invoke("herdr-adapter",args,shared)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(json.loads(result.stdout),status)
            self.assertEqual(called,[dict(operation="session",id=RECEIPT)])
        for mode in ("close","close-tab"):
            for panel,ops,code in (("t2",["session","archive-session"],0),("t3",["session"],3)):
                result,called=self.invoke("herdr-adapter",[mode,"--pane",RECEIPT,"--panel",panel],
                                          dict(shared,**{"archive-session":{"terminal":"t2","state":"archived"}}))
                self.assertEqual(result.returncode,code,result.stderr)
                self.assertEqual(called,[dict(operation=op,id=RECEIPT) for op in ops])

    def test_role_and_scheduler_requests_never_launch_an_unassigned_agent_or_timer(self):
        args=["tab","--pane",RECEIPT,"--role","qa-analyst","--prompt-file",str(self.brief)]
        result,called=self.invoke("herdr-adapter",args,dict(session=self.session))
        self.assertEqual(result.returncode,3)
        self.assertEqual(called[-1],dict(operation="dispatch-role",issue=7,role="qa-analyst"))
        result,called=self.invoke("herdr-adapter",["schedule","--session","t1","--name","again","--cron","* * * * *",
                                                  "--agent","claude","--prompt-file",str(self.brief)],{})
        self.assertEqual(result.returncode,3)
        self.assertEqual(called,[])

    def test_both_guard_entries_count_idle_sessions_and_only_reap_after_settlement(self):
        for entry in ("director-guards","director_guards.py"):
            result,called=self.invoke(entry,["sessions","--worktrees",str(self.root)],{"sessions":{"live":3,"cap":3}})
            self.assertEqual((result.returncode,result.stdout),(0,"3\n"),result.stderr)
            self.assertEqual(called,[{"operation":"sessions"}])
            replies={"resume":{"brief":{"project":"org/repo","pending_count":1}},
                     "cleanup-candidates":[RECEIPT],"session":dict(self.session,herdr="live")}
            result,called=self.invoke(entry,["supervise"],replies)
            self.assertEqual(json.loads(result.stdout),{"watch":replies["resume"]["brief"],"cleanup":[]})
            self.assertNotIn("reap-session",[r["operation"] for r in called])
            replies.update(session=self.session,**{"reap-session":{"state":"clear"}})
            report=self.root/(entry+".log")
            result,called=self.invoke(entry,["reap","--log",str(report)],replies)
            self.assertEqual(json.loads(result.stdout)["cleanup"],[dict(receipt=RECEIPT,result={"state":"clear"})])
            self.assertEqual(called[-1],dict(operation="reap-session",id=RECEIPT))
            self.assertEqual(json.loads(report.read_text()),json.loads(result.stdout)["cleanup"][0])
            self.assertEqual(report.stat().st_mode&0o777,0o600)
