from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.source_owners import landed_source_owners,source_commits


class SourceOwnerTests(unittest.TestCase):
    def test_cited_lines_resolve_to_another_tasks_merged_pr_through_the_actual_git_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            def git(*args):
                return subprocess.check_output(["git","-C",root,*args],text=True).strip()
            git("init","-qb","main")
            def commit():
                git("add",".")
                git("-c","user.name=Fixture","-c","user.email=fixture@example.invalid","commit","-qm","change")
                return git("rev-parse","HEAD")
            (root/"value").write_text("first delivery\ncommon\ncommon\n")
            old=commit()
            (root/"tests").write_text("assert first delivery\n")
            head=commit()
            code=dict(path="value",quote="first delivery",blob=git("rev-parse","HEAD:value"))
            test=dict(path="tests",quote="assert first delivery",blob=git("rev-parse","HEAD:tests"))
            self.assertEqual(source_commits(root,head,code),[old])
            self.assertEqual(source_commits(root,head,dict(code,quote="common")),[])
            calls=[]
            def read(args):
                calls.append(args)
                if args[:3]==["api","--paginate","--slurp"]:
                    if head in args[-1]:
                        return [[]]
                    self.assertIn(old,args[-1])
                    return [[dict(number=37,merged_at="2026-12-01",base=dict(repo=dict(full_name="o/r"),ref="train/week"),
                                  merge_commit_sha=old)]]
                self.assertIn("pr=37",args)
                link=dict(id="I9",number=9,repository=dict(nameWithOwner="o/r"),issueType=dict(name="Task"))
                pr=dict(number=37,state="MERGED",mergeCommit=dict(oid=old),closingIssuesReferences=dict(
                    totalCount=1,nodes=[link],pageInfo=dict(hasNextPage=False,endCursor=None)))
                return dict(data=dict(repository=dict(nameWithOwner="o/r",pullRequest=pr)))
            report=dict(criteria=[dict(criterion=1,implementation=[code],verification=[test]),
                                  dict(criterion=2,implementation=[code],verification=[])])
            result=list(landed_source_owners(dict(slug="o/r",branch="main"),root,dict(revision=head),report,read=read))
            self.assertEqual(result,[dict(criterion=n,pulls=[dict(pr=37,merge=old,tasks=[9])]) for n in (1,2)])
            self.assertEqual(len(calls),3)
