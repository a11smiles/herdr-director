import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.assembly_service import build_bundle,isolate_build_failure
from kit.runtime.assembly_source import file_digest
from kit.runtime.authority import canonical
from kit.runtime.plans import read_plan,save_bytes
from kit.runtime.train_bisect import train_prefixes
from kit.runtime.train_source import git


class BuildBisectionTests(unittest.TestCase):
    def test_disconnected_build_identifies_the_first_breaking_pr_on_the_actual_merged_prefix(self):
        image = subprocess.check_output(["docker","image","inspect","--format","{{.Id}}",
                                         "process-vetting-native-director:disposable"],text=True).strip()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            git(root,"init","-qb","main")
            git(root,"config","user.name","Fixture")
            git(root,"config","user.email","fixture@localhost")
            cfg = root/".process/project.json"
            cfg.parent.mkdir()
            cfg.write_text(json.dumps(dict(repository=dict(slug="o/r",defaultBranch="main"),
                           train=dict(buildCommands=[["sh","-c","test ! -f broken || { echo fixture-build-failed; exit 19; }"]]))))
            git(root,"add",".")
            git(root,"commit","-qm","base")
            base = git(root,"rev-parse","HEAD")
            rows,prefixes = [],[base]
            git(root,"branch","train/test")
            for number in range(1,5):
                git(root,"checkout","-qb","pr-"+str(number),"main")
                (root/("broken" if number==2 else "file-"+str(number))).write_text("fixture")
                git(root,"add",".")
                git(root,"commit","-qm","change "+str(number))
                head = git(root,"rev-parse","HEAD")
                git(root,"checkout","-q","train/test")
                git(root,"merge","--no-edit",head)
                prefixes.append(git(root,"rev-parse","HEAD"))
                rows.append(dict(pr=number,head=head,issue=number+20,added_by_run="run"))
            record = dict(head=prefixes[-1],base=base,included=rows)
            self.assertEqual(train_prefixes(root,record),prefixes)
            storage = root/"archive"
            receipt = save_bytes(storage,canonical(dict(record=record,run="run")))
            bundle = root/"assembly.bundle"
            git(root,"update-ref","refs/process/assembled",record["head"])
            git(root,"bundle","create",bundle,"refs/process/assembled")
            digest = file_digest(bundle)
            bundle.rename(storage/digest)
            job = dict(assembly=receipt,bundle=digest)
            binding = dict(root=root,branch="main",slug="o/r")
            failed = build_bundle(binding,storage,job,image)
            self.assertFalse(failed["passed"])
            job["build"]=save_bytes(storage,canonical(failed))
            for _ in range(3):
                job.update(isolate_build_failure(binding,storage,job,image))
            self.assertEqual(job["next"],"assemble-train")
            self.assertEqual(list(job["buildDrops"]),["2"])
            drop = job["buildDrops"]["2"]
            self.assertEqual(drop["head"],rows[1]["head"])
            self.assertIn(b"fixture-build-failed",read_plan(storage,drop["log"]))
            previous = json.loads(read_plan(storage,drop["boundary"]["passing"]))
            self.assertTrue(previous["passed"])
            self.assertEqual(previous["head"],prefixes[1])
