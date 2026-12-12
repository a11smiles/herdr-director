"""Run a real disconnected Docker worker and inspect its observable boundary."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from uuid import uuid4
from kit.runtime.worker import worker_argv


class IsolatedWorkerTests(unittest.TestCase):
    def test_cleanup_stops_only_the_settled_containers_verified_read_only_grant(self):
        from kit.runtime.guard_sessions import cleanup_candidates,reap_worker
        from kit.runtime.worker_receipts import action_area,issue_grant
        from kit.runtime.journal import Journal
        from kit.runtime.dispatch import new_state
        from kit.runtime.herdr import owned_session
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            project="vetting/"+uuid4().hex
            receipt=uuid4().hex+uuid4().hex
            owner=dict(machine="fixture",terminal="t1")
            image=subprocess.check_output(["docker","image","inspect","python:3.14-slim","--format","{{.Id}}"],text=True).strip()
            cfg=dict(project=project,machine="fixture",workerImage=image,checkoutRoot=str(root),
                     worktree=str(root),targets={})
            remote=root/"fixture.git"
            subprocess.run(["git","init","-q","--bare",remote],check=True)
            store=Journal(root/"cache",str(remote))
            state=new_state(project)
            row=dict(status="settled",id=receipt,epoch=1,stage="plan",issue=7,terminal="t2")
            state.update(owner=owner,epoch=1,actions={receipt:row})
            store.append(None,state)
            action_area(cfg,receipt).mkdir()
            argv=issue_grant(cfg,row,worker_argv(image,["sleep","60"]))
            argv.insert(2,"-d")
            ident=subprocess.check_output(argv,text=True,timeout=30).strip()
            # The real Docker installation is shared. Clean up only the container this test started.
            self.addCleanup(subprocess.run,["docker","rm","-f",ident],capture_output=True,timeout=30)
            self.assertEqual(cleanup_candidates(cfg,state,owner),[receipt])
            def missing_terminal(*args):
                def isolated_hc(cmd,**kwargs):
                    self.assertEqual(cmd[:3],["hc","ls","--all"])
                    return subprocess.CompletedProcess(cmd,0,'{"terminals":[]}')
                return owned_session(*args,run=isolated_hc)
            result=reap_worker(cfg,store,owner,receipt,observe=missing_terminal)
            self.assertEqual(result,dict(state="clear",epoch=1,container=ident))
            self.assertEqual(cleanup_candidates(cfg,store.read()[1],owner),[])

    def test_host_authority_is_absent(self):
        image = subprocess.check_output(
            ["docker", "image", "inspect", "python:3.14-slim", "--format", "{{.Id}}"],
            text=True,
        ).strip()
        script = """
import errno,json,os,pathlib,socket,sys
with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as probe:
    try:
        probe.connect(('192.0.2.1',443))
        unreachable = False
    except OSError as e:
        unreachable = e.errno == errno.ENETUNREACH
print(json.dumps({
 "uid":os.getuid(),
 "docker":pathlib.Path('/var/run/docker.sock').exists(),
 "host":any(pathlib.Path(path).exists() for path in sys.argv[1:]),
 "operator_variable":os.getenv('PROCESS_VETTING_SECRET'),
 "no_route":unreachable,
 "caps":next(x.split()[1] for x in pathlib.Path('/proc/self/status').read_text().splitlines() if x.startswith('CapEff:')),
 "root":next(x.split()[3].split(',')[0] for x in pathlib.Path('/proc/mounts').read_text().splitlines() if x.split()[1]=='/')
}))
"""
        host_marker = Path(__file__).resolve()
        self.assertTrue(host_marker.is_file())
        result = subprocess.run(
            worker_argv(image, ["python", "-I", "-", str(host_marker), str(Path.home()/".config")]),
            input=script,
            text=True,
            capture_output=True,
            timeout=30,
            check=True,
            env=dict(os.environ, PROCESS_VETTING_SECRET="synthetic"),
        )
        evidence = json.loads(result.stdout)
        self.assertEqual(
            evidence,
            {
                "uid": 65534,
                "docker": False,
                "host": False,
                "operator_variable": None,
                "no_route": True,
                "caps": "0000000000000000",
                "root": "ro",
            },
        )
