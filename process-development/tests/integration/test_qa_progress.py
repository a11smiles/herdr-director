import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from kit.runtime.dispatch import new_state,reserve,acknowledge
from kit.runtime.journal import Journal
from kit.runtime.monitor import DeliveryWatch
from kit.runtime.worker import worker_argv
from kit.runtime.worker_receipts import action_area,issue_grant


class QAProgressTests(unittest.TestCase):
    def test_1852_real_long_test_keeps_qa_but_the_stale_working_badge_after_exit_cannot_hold_its_slot(self):
        image=subprocess.check_output(["docker","image","inspect","--format","{{.Id}}","process-vetting-harnesses:disposable"],text=True).strip()
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            cfg=dict(project="test/progress",machine="m",worktree=tmp,witness=tmp+"/witness",checkoutRoot=tmp,
                     workerImage=image,acknowledgmentDeadlineSeconds=10)
            remote=root/"journal.git"
            subprocess.run(["git","init","--bare","-q",remote],check=True)
            store=Journal(root/"cache",str(remote))
            state=new_state(cfg["project"])
            owner=dict(machine="m",terminal="director")
            state.update(epoch=1,owner=owner)
            action=reserve(state,1852,"qa","review",1)
            receipt=action["id"]
            action.update(plan="a"*64,inputHead="b"*40,reservedAt=0)
            acknowledge(state,receipt,1,"qa-worker")
            state["tasks"]={"1852":dict(active=receipt,criteria=["Verify the delivered Task."],stage="qa")}
            store.append(None,state)
            area=action_area(cfg,receipt)
            area.mkdir()
            test=("const fs=require('fs');let i=0;const t=setInterval(()=>{"
                  "fs.writeFileSync('/run/process-outbox/ticks',String(++i));"
                  "if(fs.existsSync('/run/process-outbox/release'))clearInterval(t);},50)")
            command=["sh","-c",'node /run/process-grant/process-worker test node -e "$1"; sleep 90',"_",test]
            argv=issue_grant(cfg,action,worker_argv(image,command),qa_commands=[["node","-e",test]])
            argv.insert(2,"--detach")
            container=subprocess.check_output(argv,text=True).strip()
            watch=DeliveryWatch(cfg,store,lambda:True,{})
            try:
                def until(check):
                    end=time.monotonic()+12
                    while time.monotonic()<end:
                        if check():
                            return
                        time.sleep(.05)
                    self.fail("QA observation did not reach its expected state")
                ticks=area/"outbox/ticks"
                until(lambda:ticks.is_file() and int(ticks.read_text() or 0)>2)
                seen=int(ticks.read_text())
                def observe():
                    return store.read()[1]["actions"][receipt]
                now=[10]
                with patch("kit.runtime.herdr.launch_info",return_value=dict(address="qa-worker",state="live")), \
                     patch("kit.runtime.monitor.time.time",side_effect=lambda:now[0]), \
                     patch("kit.runtime.monitor.request_qa_result",create=True) as delivery:
                    watch.advance()
                    self.assertEqual(observe().get("qaProgress",{}).get("state"),"verified-test",
                                     "the watcher must verify the real test behind the working badge")
                    now[0]=20
                    until(lambda:int(ticks.read_text() or 0)>seen)
                    watch.advance()
                    self.assertEqual(observe()["status"],"acknowledged")
                    (area/"outbox/release").touch()
                    until(lambda:any(json.loads(p.read_bytes())["state"]=="exited" for p in (area/"outbox").glob("test-*.json")))
                    now[0]=30
                    watch.advance()
                    delivery.assert_called_once_with("qa-worker")
                    self.assertEqual(observe()["qaProgress"]["state"],"collect-report")
                    now[0]=40
                    def capacity_released():
                        watch.advance()
                        return observe().get("capacityReleased")
                    until(capacity_released)
                    _,final=store.read()
                    self.assertEqual(list(final["reviewAssignments"]),[receipt])
                    self.assertEqual(final["reviewAssignments"][receipt]["owner"],"director")
                    self.assertIsNone(final["tasks"]["1852"]["active"])
                    self.assertEqual(len(final["stages"]["1852/qa"]),1)
                    self.assertEqual(final["actions"][receipt]["capacityReleased"]["container"],container)
                    self.assertTrue(ticks.exists())
            finally:
                watch.close()
                subprocess.run(["docker","rm","-f",container],capture_output=True)
