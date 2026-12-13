import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.registration import activate_start_defaults, broker_profile, worker_targets, DELIVERY_SWITCHES
from kit.runtime.dispatch import Refused


class RegistrationTests(unittest.TestCase):
    def test_a_stale_start_cannot_enable_another_projects_delivery_automations(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            path = root/"broker.json"
            current = dict(project="org/glory", machine="local", worktree="/glory",
                           cache=str(root/"cache"), trainEnabled=None)
            path.write_text(json.dumps(current))
            path.chmod(0o600)
            for replacement in (dict(project="org/multipli"), dict(machine="remote"), dict(worktree="/old")):
                with self.subTest(replacement=replacement), patch("kit.runtime.director.automation_window",
                        return_value=dict(terminal="current", sinceMs=1)) as owner_window:
                    activate_start_defaults(path, dict(current, **replacement), {})
                    self.assertEqual(json.loads(path.read_text()), current)
                    owner_window.assert_not_called()

    def test_the_security_and_issue_team_models_follow_defaults_machine_and_project_selection(self):
        with self.subTest("security model"):
            profile = {"harnesses": {"claude": {}, "codex": {}, "copilot": {}}}
            self.assertEqual(worker_targets(profile, {})["security"]["model"], "gpt-6.2-sol")
            profile["stageTargets"] = {"security": {"model": "machine-model"}}
            self.assertEqual(worker_targets(profile, {})["security"]["model"], "machine-model")
            project = {"stageTargets": {"security": {"model": "project-model"}}}
            self.assertEqual(worker_targets(profile, project)["security"]["model"], "project-model")
        with self.subTest("issue team models"):
            profile={"harnesses":{"claude":{},"codex":{},"copilot":{}}}
            stages=("refinement","development","completion")
            targets=worker_targets(profile,{})
            self.assertEqual([targets[s].get("model") for s in stages],["claude-opus-5-5"]*3)
            targets=worker_targets(profile,{"stageTargets":{"development":{"harness":"copilot"}}})
            self.assertNotIn("model",targets["development"])
            profile["harnesses"]["claude"]={"localInference":{}}
            self.assertNotIn("model",worker_targets(profile,{})["development"])
            profile["harnesses"]["claude"]={"model":"machine-selected"}
            targets=worker_targets(profile,{"stageTargets":{"development":{"model":"project-selected"}}})
            self.assertEqual([targets[s]["model"] for s in stages],["machine-selected","project-selected","machine-selected"])

    def test_sharing_endpoints_alone_never_creates_a_broker_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            home=Path(tmp)
            catalog=home/"machine.json"
            catalog.write_text('{"schemaVersion":1,"endpoints":[],"writtenBy":"Director"}')
            catalog.chmod(0o600)
            before=catalog.read_bytes()
            with self.assertRaisesRegex(Refused,"missing owner-private broker profile"):
                broker_profile(home,None)
            self.assertEqual(catalog.read_bytes(),before)
            self.assertFalse((home/"broker-profile.json").exists())

    def test_harness_switches_and_project_overrides_choose_each_stage_target_independently(self):
        with self.subTest("switching harness"):
            profile = dict(harnesses={"claude":{"model":"claude-default"},"codex":{},"copilot":{}},
                           stageTargets={"development":{"harness":"copilot","model":"copilot-dev"},
                                         "train-provenance":{"model":"machine-train"}})
            project = {"stageTargets":{"development":{"harness":"claude"},
                                       "delivery-review":{"model":"project-review"}}}
            targets = worker_targets(profile,project)
            self.assertEqual(targets["development"]["model"],"claude-default")
            self.assertEqual(targets["train-provenance"]["model"],"project-review")
            self.assertEqual(worker_targets(profile,{})["train-provenance"]["model"],"machine-train")
        with self.subTest("project overrides"):
            profile=dict(harnesses={"claude":{},"codex":{},"copilot":{}},stageTargets={"development":{"model":"machine-default"}})
            assignments={"development":{"model":"project-dev"},"security":{"harness":"claude","model":"security-model"},
                         "plan":{"harness":"copilot","model":"review-model"},
                         "coaching":{"harness":"codex","model":"coach-model"},
                         "train-provenance":{"harness":"claude","model":"build-model"},
                         "promotion-provenance":{"harness":"copilot","model":"promotion-model"}}
            targets=worker_targets(profile,{"stageTargets":assignments})
            for stage,fields in assignments.items():
                self.assertEqual({k:targets[stage][k] for k in fields},fields)
            self.assertEqual(targets["plan"]["role"],"copilot-plan-reviewer")
            self.assertEqual(targets["security"]["role"],"claude-reviewer")
            self.assertEqual(targets["train-provenance"]["role"],"claude-reviewer")

    def test_copilot_development_and_governor_have_separate_registered_harnesses(self):
        profile = dict(harnesses={"copilot":{},"codex":{},"claude":{}},stageTargets={"development":{"harness":"copilot"}})
        targets = worker_targets(profile,{"prMetadata":{"security":{"intermediateModel":"gpt-6.2-sol"}}})
        self.assertEqual(targets["development"]["harness"],"copilot")
        self.assertEqual(targets["security"]["model"],"gpt-6.2-sol")
        self.assertEqual((targets["governor"]["harness"],targets["governor"]["model"]),("codex","gpt-6.2-astra"))
        profile["stageTargets"]["plan"] = {"harness":"claude"}
        with self.assertRaises(Refused):
            worker_targets(profile,{})
        profile["stageTargets"].pop("plan")
        with self.assertRaisesRegex(Refused,"unknown stage"):
            worker_targets(dict(profile,stageTargets={"bogus":{}}),{})
        with self.assertRaisesRegex(Refused,"Governor needs a registered model"):
            worker_targets(profile,{"stageTargets":{"governor":{"harness":"claude"}}})
        reviewed = worker_targets(dict(profile,stageTargets={"principal-review":{"alternateModels":["alt-a"]}}),{})
        self.assertEqual(reviewed["principal-review"]["alternateModels"],["alt-a"])

    def test_register_from_two_clones_reuses_one_paused_project_with_existing_signer(self):
        cli = Path(__file__).resolve().parents[2]/"kit/bin/process"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root/"home"
            home.mkdir()
            env = dict(os.environ,HOME=str(home))
            def run(*args,cwd=root,check=True):
                return subprocess.run(args,cwd=cwd,env=env,check=check,capture_output=True,text=True)
            key = root/"existing-automation"
            run("ssh-keygen","-q","-t","ed25519","-N","","-f",key)
            allowed = root/"allowed"
            allowed.write_text("process-journal "+key.with_suffix(".pub").read_text())
            repo = root/"project.git"
            run("git","init","--bare","-q",repo)
            profile = root/"profile"
            spec = dict(machine="fixture",installedHerdr=str(root),workerImage="sha256:"+"1"*64,
                        allowedSigners=str(allowed),signingKey=str(key),directorSigningKey=str(key),governorSigningKey=str(key),
                        harnesses={"claude":{},"copilot":{},"codex":{}},director=dict(harness="claude",name="Director",brief="Start."),
                        projectRemotes={"o/r":str(repo)})
            profile.write_text(json.dumps(spec))
            profile.chmod(0o600)
            process_home=home/".process"
            process_home.mkdir(mode=0o700)
            endpoints=process_home/"machine.json"
            endpoints.write_bytes(profile.read_bytes())
            endpoints.chmod(0o600)
            results = []
            for name in ("first","second"):
                project = root/name
                run("git","init","-q",project)
                run("git","remote","add","origin",repo,cwd=project)
                (project/".process").mkdir()
                (project/".process/project.json").write_text(json.dumps(dict(repository=dict(slug="o/r",defaultBranch="main"))))
                if name=="second":
                    # The installed Share endpoints control replaces this entire document.
                    endpoint_document=json.dumps({"schemaVersion":1,"endpoints":[],"writtenBy":"Director"})
                    endpoints.write_text(endpoint_document)
                result = run(cli,"register","--project",project)
                results.append(json.loads(result.stdout))
            self.assertEqual(results[0],results[1])
            self.assertEqual(endpoints.read_text(),endpoint_document)
            self.assertEqual(json.loads((process_home/"broker-profile.json").read_bytes()),spec)
            cfg = json.loads(Path(results[0]["config"]).read_bytes())
            self.assertEqual(Path(cfg["worktree"]), (root/"first").resolve())
            self.assertFalse(cfg["dispatchEnabled"] or cfg["trainEnabled"])
            project=root/"first"
            config_path = Path(results[0]["config"])
            rotated = "sha256:" + "2" * 64
            run(cli, "register", "--project", project, "--worker-image", rotated)
            self.assertEqual(json.loads(config_path.read_bytes()), {**cfg, "workerImage": rotated})
            run(cli, "register", "--project", project)
            self.assertNotEqual(run(cli, "register", "--project", project, "--worker-image", "mutable:latest",
                                    check=False).returncode, 0)
            cfg["workerImage"] = rotated
            self.assertEqual(json.loads(config_path.read_bytes()), cfg)
            self.assertEqual(sorted(p.name for p in (project/".process").iterdir()),
                             ["journal.allowed-signers", "project.json"])
            self.assertEqual((project/".process/journal.allowed-signers").read_text(), allowed.read_text())
            settings=project/".process/project.json"
            values=json.loads(settings.read_bytes())
            values["director"]={"settings":{"sessionCap":5,"acknowledgmentDeadlineSeconds":75}}
            values["stageTargets"]={"director":{"harness":"copilot","model":"selected-director"},
                                    "promotion-provenance":{"harness":"claude","model":"selected-promotion"}}
            settings.write_text(json.dumps(values))
            native = {"kind":"macos", "image":"sha256:"+"2"*64}
            spec["matrixExecutor"] = native
            profile.write_text(json.dumps(spec))
            updated=json.loads(run(cli,"register","--profile",profile,"--project",project).stdout)
            self.assertEqual(updated,results[0])
            selected=json.loads(Path(updated["config"]).read_bytes())
            self.assertEqual(selected.get("matrixExecutor"),native)
            self.assertEqual((selected["sessionCap"],selected["acknowledgmentDeadlineSeconds"]),(5,75))
            self.assertEqual(selected["director"]["model"],"selected-director")
            self.assertEqual(selected["targets"]["promotion-provenance"]["model"],"selected-promotion")
            self.assertEqual(selected["targets"]["train-provenance"]["harness"],"codex")
            registered=selected["instructionSources"]["rules"]["sessionCap"]
            self.assertEqual((registered["value"],registered["source"]["field"]),(5,"director.settings.sessionCap"))
            run(cli,"register","--profile",profile,"--project",root/"second")
            self.assertEqual(json.loads(Path(updated["config"]).read_bytes()),selected)
            # One user can run a native project's Director and a container-only project's Director.
            del spec["matrixExecutor"]
            spec["projectMatrixExecutors"] = {"o/other": native}
            profile.write_text(json.dumps(spec))
            run(cli, "register", "--profile", profile, "--project", project)
            self.assertNotIn("matrixExecutor", json.loads(Path(updated["config"]).read_bytes()))
            spec["projectMatrixExecutors"]["o/r"] = native
            profile.write_text(json.dumps(spec))
            run(cli, "register", "--profile", profile, "--project", project)
            self.assertEqual(json.loads(Path(updated["config"]).read_bytes())["matrixExecutor"], native)
            self.assertEqual(run("git","for-each-ref","--format=%(refname)",cwd=repo).stdout.strip(),"refs/heads/process-state")
            registered_file=Path(updated["config"])
            cfg=json.loads(registered_file.read_bytes())
            self.assertTrue(all(cfg[key] is None for key in DELIVERY_SWITCHES))
            cfg.update(dict.fromkeys(DELIVERY_SWITCHES,False))
            registered_file.write_text(json.dumps(cfg))
            run(cli,"register","--project",project,"--profile",profile)
            self.assertTrue(all(json.loads(registered_file.read_bytes())[key] is False for key in DELIVERY_SWITCHES))
            run(cli,"register","--project",project,"--profile",profile,"--enable-on-start")
            cfg=json.loads(registered_file.read_bytes())
            self.assertTrue(all(cfg[key] is None for key in DELIVERY_SWITCHES))
            cfg["trainEnabled"]=False
            registered_file.write_text(json.dumps(cfg))
            with patch("kit.runtime.director.automation_window",side_effect=[None,dict(terminal="t2",sinceMs=1)]):
                activate_start_defaults(registered_file,cfg,{})
                self.assertEqual(json.loads(registered_file.read_bytes()),cfg)
                activate_start_defaults(registered_file,cfg,{})
            activated=json.loads(registered_file.read_bytes())
            self.assertEqual([activated[key] for key in DELIVERY_SWITCHES],[True,False,True])
