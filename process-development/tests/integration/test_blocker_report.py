"""Exercise the operator's blocker report without network access or tracker writes."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock,patch
from kit.runtime.director_channel import DirectorChannel,mailbox,mount_mailbox


class BlockerReportTests(unittest.TestCase):
    def test_only_native_relationships_are_reported_and_failed_read_is_inconclusive(self):
        program=Path(__file__).resolve().parents[2]/"kit/bin/process"
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            subprocess.run(["git","init","-q",root],check=True)
            (root/".process").mkdir()
            (root/".process/project.json").write_text(json.dumps(dict(repository=dict(slug="team/project",defaultBranch="main"))))
            gh=root/"gh"
            gh.write_text("""#!/usr/bin/env python3
import json,os,sys
from pathlib import Path
d=Path(os.environ["FIXTURE"])
args=sys.argv[1:]
with (d/"calls").open("a") as f: f.write(json.dumps(args)+"\\n")
native="repos/team/project/issues/2359"
if args==["api",native]:
    print(json.dumps({"number":2359,"type":{"name":"Task"},"url":"https://api.github.com/"+native,
                      "parent_issue_url":"https://api.github.com/repos/team/project/issues/2280"}))
elif args==["api","--paginate","--slurp",native+"/dependencies/blocked_by?per_page=100"]:
    if (d/"fail").exists(): sys.exit(19)
    print((d/"edges").read_text())
elif args[0]=="api" and (d/"nested").exists():
    graph=json.loads((d/"nested").read_text())
    target=args[-1].split("/issues/")[1].split("/")[0]
    issue=graph[target]["issue"]
    print(json.dumps([[graph[str(n)]["issue"] for n in graph[target]["peers"]]] if "--paginate" in args else issue))
else: sys.exit(91)
""")
            gh.chmod(0o755)
            env=dict(os.environ,PATH=tmp+os.pathsep+os.environ["PATH"],FIXTURE=tmp)
            def report():
                return subprocess.run([program,"blockers","--project",root,"--issue","2359"],env=env,
                                      capture_output=True,text=True,timeout=15)
            (root/"edges").write_text("[[]]")
            initial=report()
            self.assertEqual(initial.returncode,0,initial.stderr)
            self.assertEqual(json.loads(initial.stdout)["relationships"],[])
            def issue(n,kind,parent):
                return dict(number=n,state="open",type=dict(name=kind),url=f"https://api.github.com/repos/team/project/issues/{n}",
                            parent_issue_url=f"https://api.github.com/repos/team/project/issues/{parent}")
            (root/"edges").write_text(json.dumps([[issue(3030,"Bug",88)],[issue(2363,"Task",2280),issue(27,"Question",2280)]]))
            rows=json.loads(report().stdout)["relationships"]
            self.assertEqual({r["number"]:r["rule"] for r in rows},{27:"question",2363:"same-parent-peer",3030:"different-type"})
            (root/"fail").touch()
            failed=report()
            self.assertNotEqual(failed.returncode,0)
            self.assertNotIn("relationships",failed.stdout)
            # The GitHub gateway reads the budget once (a free call); every request of a report is made exactly once,
            # the failed read included: a plain failure is never sent again.
            calls=[json.loads(line) for line in (root/"calls").read_text().splitlines()]
            requests=[call for call in calls if call!=["api","rate_limit"]]
            self.assertEqual(len(requests),6)
            self.assertLessEqual(len(calls)-len(requests),1)
            self.assertEqual(sum(call[-1].endswith("/dependencies/blocked_by?per_page=100") for call in requests),3)
            (root/"fail").unlink()
            graph={n:dict(issue=issue(n,"Task",2280),peers=peers) for n,peers in
                   [(2363,[14,15,16]),(14,[]),(15,[17]),(16,[2363]),(17,[])]}
            (root/"nested").write_text(json.dumps(graph))
            cfg=dict(project="team/project",machine="m",worktree=tmp,witness=tmp+"/head",workerImage="fixture")
            owner=dict(machine="m",terminal="t1")
            receipt="a"*64
            store=Mock()
            store.read.return_value=("tip",dict(owner=owner,epoch=1,directorLaunch=dict(owner,state="launched",id=receipt)))
            broker=Mock()
            channel=DirectorChannel(cfg,store,broker,Mock())
            mount_mailbox(cfg,receipt,["docker","run","fixture"])
            box=mailbox(cfg,receipt)
            env.update(PROCESS_DIRECTOR_REQUESTS=str(box/"requests"),PROCESS_DIRECTOR_REPLIES=str(box/"replies"))
            try:
                with patch.dict(os.environ,env),patch("kit.runtime.director_channel.find_director",return_value="t1"), \
                        subprocess.Popen([program.with_name("process-director"),"blockers","2359"],
                                         env=env,text=True,stdout=subprocess.PIPE) as director:
                    try:
                        for _ in range(100):
                            channel.process(box)
                            if director.poll() is not None:
                                break
                            time.sleep(.02)
                        observed=json.loads(director.communicate(timeout=2)[0])
                        self.assertEqual(observed["relationships"],rows)
                        self.assertEqual(observed["leaves"],[14,17])
                        self.assertEqual(observed["cycles"],[[16,2363]])
                    finally:
                        if director.poll() is None:
                            director.kill()
                store.append.assert_not_called()
                broker.apply.assert_not_called()
            finally:
                channel.close()
