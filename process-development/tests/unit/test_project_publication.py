"""Exercise installed publication commands against a disposable checkout and a recording GitHub CLI."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parents[2] / "kit/scripts"
if not SCRIPTS.is_dir():
    SCRIPTS = Path(__file__).resolve().parents[3] / ".process/scripts"


class PublicationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / ".process").mkdir()
        self.env = dict(os.environ, PROCESS_PROJECT_ROOT=str(self.root),
                        PATH=str(self.root) + os.pathsep + os.environ["PATH"])
        self.project = {"repository": {"slug": "team/example"}, "tracker": {"owner": "board-owner",
                        "ownerType": "User", "number": 5, "statuses": {}}}
        self.body = self.root / "body"
        self.body.write_text("### Outcome\n\nA result.\n\n### Acceptance criteria\n\n- [ ] A check.\n")

    def invoke(self, program, args, fake):
        (self.root / ".process/project.json").write_text(json.dumps(self.project))
        gh = self.root / "gh"
        gh.write_text("#!/usr/bin/env python3\nimport json,os,sys\na=sys.argv[1:]\n" + fake)
        gh.chmod(0o755)
        result = subprocess.run([SCRIPTS / program, *args], cwd=self.root, env=self.env,
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_review_pr_checks_and_targets_the_configured_default_branch(self):
        subprocess.run(["git", "init", "-q", self.root], check=True)
        subprocess.run(["git", "-C", self.root, "-c", "user.name=Test", "-c", "user.email=t@example.invalid",
                        "commit", "-qm", "base", "--allow-empty"], check=True)
        self.env["TEST_HEAD"] = subprocess.check_output(["git", "-C", self.root, "rev-parse", "HEAD"], text=True).strip()
        responses = """
if a[:2]==['pr','status']: print('{}')
elif a==['api','repos/team/example/branches/'+os.environ['TEST_REF']]: print(json.dumps({'commit':{'sha':os.environ['TEST_HEAD']}}))
elif a[:2]==['pr','create'] and a[a.index('--base')+1]==os.environ['TEST_BRANCH']: print('https://github.com/team/example/pull/1')
elif a[:2]==['pr','view']: print(json.dumps({'number':1,'baseRefName':os.environ['TEST_BRANCH'],'mergeable':'MERGEABLE'}))
else: sys.exit('unexpected '+repr(a))
"""
        for branch, ref in (("main", "main"), ("release/candidate", "release%2Fcandidate")):
            with self.subTest(branch=branch):
                if branch != "main":
                    self.project["repository"]["defaultBranch"] = branch
                self.env.update(TEST_BRANCH=branch, TEST_REF=ref)
                output = self.invoke("open-pr.sh", ["--review", "[performance review] result", self.body], responses)
                self.assertIn("Base: " + branch, output)

    def test_requirement_placement_reads_the_personal_boards_parent_iteration_and_capacity(self):
        responses = """
from datetime import date,timedelta
q=a[3]
kind=os.environ['TEST_KIND']
if 'l0: label' in q:
 data={'repository':{'l0':{'name':'feature'},'m':{'nodes':[{'title':'M'}]},'p':{'__typename':'Issue','state':'OPEN'}}}
elif 'blockedBy' in q:
 login={'login':'board-owner'} if '... on '+kind+' { login }' in q else {}
 item={'project':{'number':5,'owner':login},'iteration':{'title':'Next'},'status':None}
 data={'repository':{'issue':{'issueType':{'name':'Feature'},'labels':{'nodes':[]},'parent':None,'blockedBy':{'nodes':[]},
      'projectItems':{'nodes':[item]},'milestone':None,'body':''}}}
elif kind.lower()+'(login: $owner)' in q and 'owner=board-owner' in a:
 if 'configuration' in q:
  iterations=[{'id':i,'title':i,'startDate':str(date.today()+timedelta(days=n)),'duration':1} for n,i in enumerate(['Now','Next'])]
  board={'field':{'id':'F','configuration':{'iterations':iterations,'completedIterations':[]}}}
 else: board={'items':{'nodes':[],'pageInfo':{'hasNextPage':False}}}
 data={kind.lower():{'projectV2':board}}
else: sys.exit('unexpected '+repr(a))
print(json.dumps({'data':data}))
"""
        for kind in ("User", "Organization"):
            with self.subTest(kind=kind):
                if kind == "Organization":
                    del self.project["tracker"]["ownerType"]
                self.env["TEST_KIND"] = kind
                output = self.invoke("new-issue.sh", ["--check-requirement-placement", "Scope", self.body, "Todo",
                                     "--kind", "Requirement", "--milestone", "M", "--label", "feature", "--parent", "1"], responses)
                self.assertEqual(json.loads(output), {"iteration": "Next"})
