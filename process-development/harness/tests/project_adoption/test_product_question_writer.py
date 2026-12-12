"""Exercise the adopted Question writer, including its placement gate and board readback."""
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_matrix_tools import BASELINE,DEVELOPMENT


class NativeQuestionTests(unittest.TestCase):
    def test_filing_sets_asked_and_parent_iteration_only_after_placement_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            repo=root/"repo"
            repo.mkdir()
            archive=root/"native.tar"
            subprocess.run(["git","-C",os.environ["PROCESS_VETTING_MULTIPLI_CLONE"],"archive","--output="+str(archive),
                            BASELINE,".claude/scripts",".claude/hooks/lib",".process"],check=True)
            subprocess.run(["tar","-xf",archive,"-C",repo],check=True)
            scripts=repo/".claude/scripts"
            shutil.copyfile(DEVELOPMENT/"integration/multipli/.claude/scripts/new_issue.py",scripts/"new_issue.py")
            with patch.object(sys,"path",sys.path.copy()),patch.dict(sys.modules):
                fixture=runpy.run_path(str(scripts/"tests/run_new_issue.py"))
            body=root/"question.md"
            body.write_text(fixture["body_for"]("Question"))
            args=[fixture["TITLE"],str(body),"Asked",*fixture["QUESTION"]]
            fake=fixture["fake"]
            def prepare(home):
                # This fixture implements the creation receipt. The separate hosted test runs the real broker mutation.
                cli=Path(home)/".process/bin/process"
                cli.parent.mkdir(parents=True)
                cli.write_text("""#!/usr/bin/env python3
import json,sys,subprocess,pathlib
assert sys.argv[1]=='create-question'
spec=json.load(sys.stdin)['proposal']
token='a'*48
body=pathlib.Path('receipt.md')
body.write_text('<!-- process-question:'+token+' -->\\n\\n'+spec['body'])
args=['gh','issue','create','--repo','DiscipledChurch/multipli','--title',spec['title'],'--body-file',str(body),
      '--type','Question','--milestone',spec['milestone']]
for label in spec['labels']:args.extend(['--label',label])
url=subprocess.check_output([*args,'--parent',str(spec['parent'])],text=True).strip()
print(json.dumps(dict(number=int(url.rsplit('/',1)[1]),token=token)))
""")
                cli.chmod(0o700)
            def run(prefix,state):
                return fake.run([*prefix,*args],state,command=str(scripts/"new-issue.sh"),prepare=prepare)
            for prefix in (["--check-question-placement"],["--product-question","b"*64]):
                rejected=run(prefix,fixture["new"](rest_issues=fixture["known"]()))
                self.assertEqual(rejected.code,2,rejected.err)
                self.assertFalse(any(map(fixture["is_mutation"],rejected.calls)))
            state=fixture["asked"](rest_issues=fixture["known"]())
            checked=run(["--check-question-placement"],state)
            self.assertEqual(checked.code,0,checked.err)
            self.assertFalse(any(map(fixture["is_mutation"],checked.calls)))
            created=run(["--product-question","b"*64],state)
            self.assertEqual(created.code,0,created.err)
            for value in ("#901 Status: Asked","#901 Iteration: MVP2","#901 Parent: #500","#901 Body: matches the body file"):
                self.assertIn(value,created.out)
