import csv
import hashlib
import json
from pathlib import Path
import re
import subprocess
import shutil
import tempfile
import unittest

from kit.runtime.instruction_sources import registered_rules, write_grant


ROOT = Path(__file__).resolve().parents[2]


class ProjectRoleTests(unittest.TestCase):
    def test_project_skill_inputs_reach_isolated_workers_at_both_harness_paths(self):
        from kit.runtime.workspace import checkout
        names=("architecture-scaffolding","database-migrations","design-fidelity","domain-rule-testing",
               "record-exemption","requirement-selection","test-environment")
        with (ROOT/"register/migration.tsv").open() as stream:
            records={row["source"]:row for row in csv.DictReader(stream,delimiter="\t")}
        with tempfile.TemporaryDirectory() as tmp:
            repo=Path(tmp)/"project"
            for name in names:
                for harness in (".claude",".github"):
                    relative=f"{harness}/skills/{name}/SKILL.md"
                    target=repo/relative
                    target.parent.mkdir(parents=True)
                    shutil.copyfile(ROOT/"integration/multipli"/relative,target)
            git=["git","-C",repo,"-c","user.name=Fixture","-c","user.email=fixture@invalid"]
            for args in (["init","-q"],["add","."],["commit","-qm","publish specialized procedures"]):
                subprocess.run([*git,*args],check=True)
            revision=subprocess.check_output([*git,"rev-parse","HEAD"],text=True).strip()
            (repo/".claude/skills/design-fidelity/SKILL.md").write_text("Unpublished host instruction")
            tree=checkout(Path(tmp)/"actions",repo,"test/project","1"*64,revision,writable=False)
            for name in names:
                for harness in (".claude",".github"):
                    relative=f"{harness}/skills/{name}/SKILL.md"
                    row=records[relative]
                    with self.subTest(path=relative):
                        self.assertEqual(row["destination"],relative)
                        self.assertEqual(row["unit binding"],f"{Path(__file__).stem}.{type(self).__name__}.{self._testMethodName}")
                        data=(tree/relative).read_bytes()
                        self.assertEqual(hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest(),row["blob"])
                        self.assertIn(f"name: {name}".encode(),data)
    def test_pinned_guidance_reaches_both_hosted_checkout_and_worker_grant(self):
        from kit.runtime.skills import herdr_guidance
        groups = {"definitions":("definition-of-complete","definition-of-done","definition-of-ready",
                                 "qa-gate","qa-matrix","risk-lanes"),
                  "roles":("business-analyst","designer","document-writer","performance-coach","project-manager","reviewer"),
                  "templates":("bug-issue","feature-issue","question-issue","requirement-issue","task-brief","task-issue")}
        with (ROOT/"register/migration.tsv").open() as stream:
            records = {row["source"]:row for row in csv.DictReader(stream,delimiter="\t")}
        with tempfile.TemporaryDirectory() as tmp:
            grant = Path(tmp)/"guidance"
            herdr_guidance(grant,"worker","qa")
            def hosted(relative,data):
                # The hosted checkout resolves portable kit links at the installed kit mount instead of the guidance tree.
                if relative.split("/")[0] in ("roles","templates"):
                    for linked in (b"guide",b"skills"):
                        data = data.replace(b"](../"+linked+b"/",b"](/run/process-kit/"+linked+b"/")
                return data
            def check_source(path,blob,relative):
                data = hosted(relative,path.read_bytes())
                if path.name=="reviewer.md":
                    title,managed,original = data.split(b"\n\n",2)
                    self.assertEqual(title,b"# Reviewer")
                    self.assertTrue(managed.startswith(b"For a broker-assigned review,"))
                    for verdict in (b"approved",b"revision-required"):
                        self.assertIn(b"process-worker settle "+verdict+b" /tmp/assessment.json",managed)
                    self.assertIn(b"The broker verifies the signed assessment",managed)
                    data = title+b"\n\n"+original
                self.assertEqual(hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest(),blob)
            for folder,names in groups.items():
                for name in names:
                    relative = f"{folder}/{name}.md"
                    row = records[".process/"+relative]
                    with self.subTest(relative=relative):
                        self.assertEqual(row["destination"],".process/"+relative)
                        self.assertEqual(row["unit binding"],f"{Path(__file__).stem}.{type(self).__name__}.{self._testMethodName}")
                        for path in (grant/relative,ROOT/"integration/multipli"/row["destination"]):
                            check_source(path,row["blob"],relative)
                        self.assertEqual(hosted(relative,(grant/relative).read_bytes()),
                                         (ROOT/"integration/multipli"/row["destination"]).read_bytes())
                        self.assertEqual((grant/relative).stat().st_mode & 0o222,0)
            damaged = Path(tmp)/"damaged.md"
            damaged.write_text("Skip QA.")
            with self.assertRaises(AssertionError):
                check_source(damaged,records[".process/definitions/qa-gate.md"]["blob"],"definitions/qa-gate.md")
    def test_registered_role_grants_resolve_each_migrated_caller(self):
        case = ".".join((Path(__file__).stem, type(self).__name__, self._testMethodName))
        with (ROOT / "register/caller-proofs.tsv").open() as stream:
            routes = [row for row in csv.DictReader(stream, delimiter="\t") if row["proof case"] == case]
        self.assertTrue(routes)
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp) / "project"
            staged = ROOT / "integration/multipli"
            for folder in (".github/agents", ".claude/agents"):
                shutil.copytree(staged / folder, repo / folder)
            (repo / ".process").mkdir()
            config = {"repository":{"slug":"test/project","defaultBranch":"main"}}
            (repo / ".process/project.json").write_text(json.dumps(config))
            git = ["git", "-C", repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@invalid"]
            for args in (["init","-q"], ["add","."], ["commit","-qm","publish role sources"],
                         ["update-ref","refs/remotes/origin/main","HEAD"]):
                subprocess.run([*git,*args], check=True)
            rules = registered_rules({"root":repo, "project":config, "branch":"main"})
            for caller in sorted({row["caller"] for row in routes}):
                with self.subTest(caller=caller):
                    role = Path(caller).name.split(".")[0]
                    harness = "claude" if caller.startswith(".claude/") else "copilot"
                    directory = Path(temp) / harness / role
                    directory.mkdir(parents=True)
                    cfg = {"instructionSources":rules, "project":"test/project", "worktree":repo,
                           "targets":{"qa":{"role":role,"harness":harness}}}
                    write_grant(cfg, directory, "qa")
                    meta = json.loads((directory/"instructions.json").read_bytes())["projectRole"]
                    self.assertEqual(meta["source"], caller)
                    published = (directory/meta["file"]).read_text()
                    for row in routes:
                        if row["caller"] == caller:
                            name = row["installed target"].removeprefix("kit/")
                            self.assertIn("](/run/process-kit/" + name + ")", published)
                            self.assertGreater((ROOT/"kit"/name).stat().st_size, 0)

    def test_role_supplement_matches_published_revision_after_checkout_edits(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)/"project"
            subprocess.run(["git","init","-q",repo],check=True)
            def git(*args):
                return subprocess.check_output(["git","-C",repo,"-c","user.name=Fixture",
                                                "-c","user.email=fixture@invalid",*args],text=True).strip()
            config = {"repository":{"slug":"test/roles","defaultBranch":"main"},
                      "coaching":{"folder":"project-training/","changelog":"project-training/history.md"}}
            settings = repo/".process/project.json"
            settings.parent.mkdir()
            settings.write_text(json.dumps(config))
            for name in (".github/agents/qa-analyst.agent.md",".claude/agents/qa-analyst.md"):
                target = repo/name
                target.parent.mkdir(parents=True)
                target.write_text("Published project rules from "+name)
            coaching = repo/"project-training"
            coaching.mkdir()
            for role in ("qa-analyst","director","another","history"):
                (coaching/(role+".md")).write_text("Published coaching for "+role)
            git("add",".")
            git("commit","-qm","publish")
            git("update-ref","refs/remotes/origin/main","HEAD")
            registered = registered_rules(dict(project=config,root=str(repo),branch="main"))
            (coaching/"qa-analyst.md").write_text("Unpublished coaching")
            for harness,relative in (("copilot",".github/agents/qa-analyst.agent.md"),
                                     ("codex",".github/agents/qa-analyst.agent.md"),
                                     ("claude",".claude/agents/qa-analyst.md")):
                (repo/relative).write_text("unpublished edits")
                folder=Path(tmp)/harness
                folder.mkdir()
                spec=dict(harness=harness,role="qa-analyst")
                write_grant(dict(instructionSources=registered,targets={"qa":spec},project="test/roles",
                                 worktree=str(repo)),folder,"qa")
                meta=json.loads((folder/"instructions.json").read_text())["projectRole"]
                self.assertEqual((meta["source"],meta["revision"]),(relative,git("rev-parse","HEAD")))
                self.assertEqual((folder/meta["file"]).read_text(),"Published project rules from "+relative)
                note=json.loads((folder/"instructions.json").read_bytes())["projectCoaching"]
                self.assertEqual(note["source"],"project-training/qa-analyst.md")
                self.assertEqual((folder/note["file"]).read_text(),"Published coaching for qa-analyst")
                self.assertEqual(note["blob"],git("rev-parse","HEAD:"+note["source"]))
            folder = Path(tmp)/"fresh-director"
            folder.mkdir()
            write_grant(dict(instructionSources=registered,director=dict(harness="codex",role="director"),
                             project="test/roles",worktree=str(repo)),folder,"director")
            self.assertEqual((folder/"project-coaching.md").read_text(),"Published coaching for director")

    def test_all_project_role_mirrors_resolve_their_installed_references(self):
        root=ROOT/"integration/multipli"
        roles=list((root/".claude/agents").glob("*.md"))
        self.assertEqual(len(roles),14)
        for role in roles:
            mirror=root/".github/agents"/(role.stem+".agent.md")
            with self.subTest(role=role.stem):
                def links(file):
                    return set(re.findall(r"\]\(/run/process-kit/([^()#]+)\)",file.read_text()))
                refs=links(role)
                self.assertTrue(refs)
                self.assertEqual(refs,links(mirror))
                for name in refs:
                    self.assertTrue((ROOT/"kit"/name).is_file(),name)
                self.assertNotIn("model: claude-",role.read_text())
