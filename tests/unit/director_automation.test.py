"""Run the installed automation helper with local and remote checkouts in its registry."""
import json
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


PROGRAM = Path(__file__).resolve().parents[2] / "director/bin/director-automation"


class ManagedRegistrationTests(unittest.TestCase):
    def test_tick_displays_the_progress_report_without_repeating_the_slot(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            profile = home / "app/director"
            project = home / "checkout/.process"
            client = home / ".process/bin/process"
            for folder in (profile,project,client.parent):
                folder.mkdir(parents=True)
            slug = "sample/progress"
            identity = "process-"+hashlib.sha256((slug+"/progress").encode()).hexdigest()[:24]
            (profile/"config.json").write_text(json.dumps({"repos":[{"repo":slug,"machines":{
                "":{"clone":str(project.parent)}}}]}))
            (project/"project.json").write_text(json.dumps({"repository":{"slug":slug}}))
            (profile/"automations.json").write_text(json.dumps({"items":[{
                "id":identity,"repo":slug,"processJob":"progress","active":True}]}))
            record = {"job":"progress","state":"complete","slot":slug+"/progress/stable",
                      "report":{"tracker":{"notReady":[8]},"work":[{"acknowledgedSeconds":90}]}}
            client.write_text("#!/bin/sh\n[ \"$1\" = job-tick ] && [ \"$5\" = progress ] || exit 2\n"
                              + "cat <<'JSON'\n" + json.dumps([record]) + "\nJSON\n")
            client.chmod(0o700)
            env = dict(HOME=str(home),PATH=os.defpath,HERDR_APP_HOME=str(profile.parent))
            for _ in range(2):
                tick = subprocess.run([PROGRAM,"tick"],env=env,capture_output=True,text=True,timeout=10)
                self.assertEqual(tick.returncode,0,tick.stderr)
            runs = json.loads((profile/"automations/runs"/(identity+".json")).read_bytes())["runs"]
            self.assertEqual([row["processReceipt"] for row in runs],[record["slot"]])
            self.assertEqual(json.loads(runs[0]["screen"].split("\n",1)[1]),record["report"])

    def test_registration_uses_only_the_selected_machines_checkout(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            profile = home / "app/director"
            profile.mkdir(parents=True)
            slug = "sample/managed"
            repo = home / "a checkout"
            installed = home / ".process"
            (installed / "runtime").mkdir(parents=True)
            source = PROGRAM.parents[2] / ".process"
            for name in ("config.json", "runtime/settings.py"):
                (installed / name).write_bytes((source / name).read_bytes())
            project = repo / ".process"
            (project / "project").mkdir(parents=True)
            jobs = {"completed-work-review":{"minutes":[0]}, "train-build":{"minutes":[15]},
                    "train-promotion":{"minutes":[30],"hours":[1,13]}}
            (project / "project/schedules.json").write_text(json.dumps({"jobs":jobs}))
            binding = project / "project.json"
            binding.write_text(json.dumps({"repository":{"slug":slug}}))
            registry = profile / "automations.json"
            unrelated = {"id":"unmanaged","name":"Keep my job","active":True}
            registry.write_text(json.dumps({"items":[unrelated]}))
            machines = {"remote":{"clone":str(repo)}}
            env = dict(HOME=str(home), PATH=os.defpath, HERDR_APP_HOME=str(profile.parent))

            def register():
                (profile / "config.json").write_text(json.dumps({"repos":[{"repo":slug,"machines":machines}]}))
                return subprocess.run([PROGRAM,"register-process",slug],env=env,text=True,capture_output=True,timeout=10)

            def items():
                return json.loads(registry.read_bytes())["items"]

            remote = register()
            self.assertNotEqual(remote.returncode,0)
            self.assertIn("no registered local checkout",remote.stderr)
            self.assertEqual(items(),[unrelated])
            machines[""] = {"clone":str(repo)}
            binding.write_text(json.dumps({"repository":{"slug":"other/project"}}))
            wrong = register()
            self.assertNotEqual(wrong.returncode,0)
            self.assertIn("belongs to another project",wrong.stderr)
            self.assertEqual(items(),[unrelated])
            binding.write_text(json.dumps({"repository":{"slug":slug},
                                           "baselineCompare":{"qaMatrix":".process/scripts/qa-matrix.sh","bugLabel":"bug"},
                                           "review":{"queue":{"needsReviewStatus":"Triage","notReadyStatus":"Not Ready"}}}))
            first = register()
            self.assertEqual(first.returncode,0,first.stderr)
            registered = items()
            self.assertEqual(registered[0],unrelated)
            expected = {*jobs, "question-sweep", "progress", "stall-watchdog", "review-repair", "coaching"}
            self.assertEqual({entry["processJob"] for entry in registered[1:]}, expected)
            self.assertTrue(all(entry["active"] for entry in registered[1:]))
            self.assertEqual(json.loads(binding.read_bytes())["schedules"], {"jobs":{"train-build":{"minutes":[15]}}})
            self.assertEqual(json.loads(binding.read_bytes())["review"], {"queue":{"needsReviewStatus":"Triage"}})
            self.assertEqual(json.loads(binding.read_bytes())["baselineCompare"], {})
            self.assertFalse((project/"project/schedules.json").exists())
            self.assertEqual(next(e["schedule"]["cron"] for e in registered[1:] if e["processJob"]=="train-build"),"15 * * * *")
            second = register()
            self.assertEqual(second.returncode,0,second.stderr)
            self.assertEqual(items(),registered)
            settings = json.loads((repo/".claude/settings.local.json").read_text())
            hooks = settings["hooks"]["UserPromptSubmit"]
            self.assertEqual(len(hooks),1)
            self.assertIn("director-start",hooks[0]["hooks"][0]["command"])


if __name__ == "__main__":
    unittest.main()
