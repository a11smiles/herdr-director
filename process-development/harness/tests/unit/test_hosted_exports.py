"""Exercise the retained Actions shell steps with a clean checkout, local origin and fixture GitHub responses."""
import hashlib
import json
import os
import runpy
from pathlib import Path
import shutil
import subprocess
import sys
import textwrap
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
OVERLAY = ROOT/"integration/multipli"
sys.path.insert(0,str(ROOT/"tests/carried/scripts/tests"))
import run_pr_metadata as fixture


class HostedExportTests(unittest.TestCase):
    def test_hosted_policy_and_templates_match_the_installed_portable_sources(self):
        packaged = ROOT / "kit"
        hosted = OVERLAY / ".process"
        files = [Path("pr-metadata-rubric.md"), Path("security-review.md")]
        for group, count in (("definitions",6),("templates",7),("roles",10)):
            names = sorted(path.relative_to(packaged) for path in (packaged/group).glob("*.md"))
            self.assertEqual(len(names), count, group)
            files.extend(names)
        for name in files:
            with self.subTest(source=name):
                expected = (packaged/name).read_text()
                if name.parent in (Path("roles"),Path("templates")):
                    for linked in ("guide","skills"):
                        expected = expected.replace(f"](../{linked}/", f"](/run/process-kit/{linked}/")
                self.assertEqual((hosted/name).read_text(), expected)

    def test_project_security_assignment_requires_the_matching_harness_and_model_on_both_checkers(self):
        project=dict(repository=dict(slug="o/r",defaultBranch="main"),prMetadata={"security":{"intermediateModel":"old"}},
                     stageTargets={"security":{"harness":"claude","model":"chosen"}})
        head,base="a"*40,"b"*40
        for script in [ROOT/"kit/scripts/pr-metadata.py",OVERLAY/".process/scripts/pr-metadata.py"]:
            tools=runpy.run_path(str(script))
            settings=tools["settings_of"](project)
            for harness,expected in (("codex","not run"),("claude","passed")):
                assessor=harness+":chosen"
                body="<!-- security-review: "+json.dumps(dict(level="intermediate",assessor=assessor,verdict="pass"))+" -->"
                review=dict(databaseId=19,state="COMMENTED",commit={"oid":head},body=body)
                pr=dict(number=4,reviews={"nodes":[review]},baseRef={"target":{"oid":base}})
                # Only a settled signed action that recorded this exact review authenticates the marker.
                signed=dict(project="o/r",jobs={},
                            tasks={"7":dict(securityReview=dict(review=19,head=head,verdict="pass",assessor=assessor,
                                                                base=base,issue=7,action="s"))},
                            actions={"s":dict(stage="security",status="settled",pr=4,head=head,issue=7,reviewBase=base,
                                              slot="security/s",disposition="approved")})
                with self.subTest(script=script.parent.parent.name,harness=harness), \
                        patch.dict(tools["intermediate_review"].__globals__,signed_project_state=lambda *args:(base,signed)):
                    result,_=tools["intermediate_review"](pr,head,settings)
                    self.assertEqual(result["verdict"],expected)
    def test_pinned_export_and_copilot_contract(self):
        scripts = OVERLAY/".process/scripts"
        for name in ("pr-metadata","pr-metadata.py","agent_logs.py","train_project.py"):
            self.assertEqual((scripts/name).read_bytes(),(ROOT/"kit/scripts"/name).read_bytes())
            self.assertEqual(os.access(scripts/name,os.X_OK),os.access(ROOT/"kit/scripts"/name,os.X_OK))
        self.assertEqual((OVERLAY/".github/copilot-instructions.md").read_text(),
            'Follow [`copilot-instructions.md`](../.process/adapters/copilot/copilot-instructions.md).\n')

    def test_workflow_warns_on_draft_fails_ready_and_updates_one_sticky_comment(self):
        workflow = (ROOT/"tests/fixtures/hosted/pr-metadata.workflow.txt").read_bytes()
        self.assertEqual(hashlib.sha256(workflow).hexdigest(),"3191d579892f472be37335efe1a33dad573a1f0dd518289a660c39972027248f")
        def step(name):
            after = workflow.decode().split("      - name: "+name+"\n",1)[1].split("        run: |\n",1)[1]
            return textwrap.dedent(after.split("\n      - name:",1)[0])
        # The fixture builds real commits, notes and a bare origin. Replace all local
        # tools it installed with exactly the hosted export before invoking any step.
        case = fixture.Metadata()
        case.setUp()
        self.addCleanup(case.tearDown)
        shutil.rmtree(case.scripts)
        shutil.copytree(OVERLAY/".process/scripts",case.scripts)
        temp = Path(case.root)
        repo = Path(case.repo)
        home = temp/"runner-home"
        home.mkdir()
        bin_dir = temp/"workflow-bin"
        bin_dir.mkdir()
        gh = bin_dir/"gh"
        gh.write_text("""#!/bin/sh
set -eu
case "$1 $2" in
  "api repos/"*/issues/12/comments) if test -f "$COMMENTS"; then echo 42; fi ;;
  "pr comment") test ! -e "$COMMENTS"; cp comment.md "$COMMENTS" ;;
  "api -X") test "$3" = PATCH && test "$4" = "repos/$REPO/issues/comments/42"; cp comment.md "$COMMENTS" ;;
  *) exec "$GH_FIXTURE" "$@" ;;
esac
""")
        gh.chmod(0o755)
        comments = temp/"sticky"
        output = temp/"step-output"
        state = temp/"gh-state"
        env = dict(PATH=str(bin_dir)+os.pathsep+os.environ["PATH"],HOME=str(home),PR="12",REPO=fixture.SLUG,
                   GH_FIXTURE=str(Path(fixture.FAKE_GH)/"gh"),FAKE_GH_STATE=str(state),
                   FAKE_GH_LOG=str(temp/"calls"),COMMENTS=str(comments),GITHUB_OUTPUT=str(output))
        def shell(name,**variables):
            return subprocess.run(["bash","-eo","pipefail","-c",step(name)],cwd=repo,
                                  env=dict(env,**variables),text=True,capture_output=True)
        def validate(pr,draft):
            state.write_text(json.dumps({"prs":{"12":pr}}))
            output.write_text("")
            result = shell("Validate the pr-metadata block")
            self.assertEqual(result.returncode,0,result.stderr)
            code = output.read_text().strip().removeprefix("code=")
            reply = shell("Update the sticky comment",CODE=code)
            self.assertEqual(reply.returncode,0,reply.stderr)
            return shell("Warn on drafts, fail when ready",CODE=code,DRAFT=draft)
        body = "Fixture change.\n\nLane: Trivial\n"
        draft = validate(case.pr(body=body),"true")
        self.assertEqual(draft.returncode,0)
        self.assertIn("::warning::",draft.stdout)
        self.assertIn("no pr-metadata block",comments.read_text())
        self.assertEqual(validate(case.pr(body=body),"false").returncode,1)
        meta = json.loads(subprocess.check_output([repo/".process/scripts/pr-metadata","12","--json"],
                                                  cwd=repo,env=env,text=True))
        agent = meta["agents"][0]["id"]
        meta["assessments"]["risk"].update(level="R0",assessor=agent)
        meta["assessments"]["confidence"].update(level="C0",assessor=agent)
        corrected = validate(case.pr(body=body+"\n"+fixture.block(meta)),"false")
        self.assertEqual(corrected.returncode,0,comments.read_text())
        self.assertIn("the block is valid",comments.read_text())
        self.assertEqual(comments.read_text().count("<!-- pr-metadata-validate -->"),1)
        self.assertFalse((home/".process").exists())
