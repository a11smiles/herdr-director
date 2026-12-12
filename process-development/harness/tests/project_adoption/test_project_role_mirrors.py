"""The project's native mirror validator reads the assembled Claude and Copilot instructions."""
import csv
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest

from test_matrix_tools import BASELINE, DEVELOPMENT
from release_snapshot import staged_project


class ProjectMirrorTests(unittest.TestCase):
    def test_worker_manuals_bind_the_published_roles_review_scope_and_pr_template(self):
        from kit.runtime.registration import STAGE_TARGETS
        from kit.runtime.skills import herdr_guidance
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        manuals = {
            "refinement": ("roles/architect.md", "workflows/plan-approval.md"),
            "development": ("roles/developer.md", "adapters/README.md", "adapters/claude/README.md",
                            "adapters/codex/declare-agent.md"),
            "qa": ("roles/qa-analyst.md",),
            "security": ("security-review.md",),
            "completion": ("templates/pr-body.md",),
        }
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout, tempfile.TemporaryDirectory() as tmp:
            for stage, paths in manuals.items():
                grant = Path(tmp)/stage
                herdr_guidance(grant, "worker", stage)
                for name in paths:
                    mounted = grant/name
                    self.assertEqual(mounted.read_bytes(), (DEVELOPMENT/"kit"/name).read_bytes())
                    self.assertFalse(mounted.stat().st_mode & 0o222)
                    local = (checkout/".process"/name).read_text()
                    if name.startswith("adapters/"):
                        self.assertIn("(/run/process-kit/"+name+")",local)
                    else:
                        self.assertEqual(local.replace("/run/process-kit/guide/","../guide/"),mounted.read_text())
                if stage=="refinement":
                    self.assertEqual(STAGE_TARGETS[stage][1], "application-architect")
                    self.assertIn("Director assigns the independent plan reviewer", (grant/paths[1]).read_text())
                    self.assertIn("only steps necessary", (grant/"skill-plan-approval.md").read_text())
                elif stage=="completion":
                    template = (grant/paths[0]).read_text()
                    for required in ("Closes #<task>", "Lane:", "Head:", "## Red and green evidence", "## QA matrix"):
                        self.assertIn(required, template)
    def test_documented_project_paths_reach_the_reviewed_files_from_the_assembled_checkout(self):
        """Exercise literal document references in both their historical and adopted layouts."""
        import io
        import tarfile
        source = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with (DEVELOPMENT/"register/caller-proofs.tsv").open() as stream:
            rows = [r for r in csv.DictReader(stream,delimiter="\t") if r["proof case"] == self.id()]
        self.assertTrue(rows)
        files = {r[key] for r in rows for key in ("caller","baseline target")}
        archive = subprocess.check_output(["git","-C",source,"archive",BASELINE,"--",*sorted(files)])
        with staged_project(DEVELOPMENT,source,BASELINE) as checkout, tarfile.open(fileobj=io.BytesIO(archive)) as original:
            for row in rows:
                caller,target = row["caller"],row["baseline target"]
                with self.subTest(caller=caller,target=target):
                    self.assertTrue(caller.endswith(".md"))
                    relative = os.path.relpath(target,Path(caller).parent)
                    # Match the path as a complete token, including references followed by
                    # a line number or Markdown anchor. A similarly named sibling is invalid.
                    pattern = r"(?<![\w/-])(?:"+"|".join(map(re.escape,(target,relative)))+r")(?![\w/.-])"
                    self.assertRegex(original.extractfile(caller).read().decode(),pattern)
                    self.assertRegex((checkout/caller).read_text(),pattern)
                    actual = checkout/target
                    self.assertEqual(actual.resolve(),actual)
                    installed = row["installed target"]
                    if installed.startswith("project-checkout/"):
                        self.assertEqual(installed,"project-checkout/"+target)
                        self.assertEqual(actual.read_bytes(),original.extractfile(target).read())
                        self.assertEqual(bool(actual.stat().st_mode & 0o111),bool(original.getmember(target).mode & 0o111))
                    else:
                        self.assertEqual(installed,"integration/multipli/"+target)
                        self.assertEqual(actual.read_bytes(),(DEVELOPMENT/installed).read_bytes())
                        self.assertEqual(actual.stat().st_mode & 0o111,(DEVELOPMENT/installed).stat().st_mode & 0o111)

    def test_freeze_hot_file_and_train_procedures_resolve_the_registered_project_commands(self):
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout:
            guides = {".process/workflows/"+name+".md" for name in ("merge-train","hot-files","code-freeze")}
            with (DEVELOPMENT/"register/callers.tsv").open() as stream:
                routes = [row for row in csv.DictReader(stream,delimiter="\t") if row["caller"] in guides]
            for guide in guides:
                path = checkout/guide
                self.assertEqual(path.read_bytes(),(DEVELOPMENT/"kit/workflows"/path.name).read_bytes())
            for route in routes:
                text = (checkout/route["caller"]).read_text()
                # The shared procedures reach the installed commands through the kit root they set.
                self.assertTrue(route["target"] in text or route["target"].replace(".process/","$kit/",1) in text,route)
                self.assertTrue(os.access(checkout/route["target"],os.X_OK),route)
            freeze = (checkout/".process/workflows/code-freeze.md").read_text()
            self.assertIn("At the fifth unsuccessful delivery",freeze)
            self.assertIn("Governor",freeze)
            hot = (checkout/".process/workflows/hot-files.md").read_text()
            for verb in ("claim", "list", "release"):
                self.assertIn("hot-files "+verb,hot)
            self.assertTrue(os.access(checkout/".process/scripts/hot-files",os.X_OK))
            train = (checkout/".process/workflows/merge-train.md").read_text()
            self.assertIn("Keep the same job slot",train)

    def test_provenance_entry_and_both_stage_grants_publish_the_bounded_correction_procedure(self):
        from kit.runtime.skills import herdr_guidance
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        policy = json.loads((DEVELOPMENT/"kit/policy/stages.json").read_bytes())
        self.assertEqual(policy["defaultMaximumDeliveries"],5)
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout,tempfile.TemporaryDirectory() as home:
            entry = "adapters/codex/provenance-check.md"
            project = (checkout/".process"/entry).read_text()
            self.assertIn("(/run/process-kit/"+entry+")",project)
            workflow = "workflows/train-provenance.md"
            commands = (".process/scripts/provenance-check", ".process/scripts/provenance-locate")
            for stage in ("train-provenance","promotion-provenance"):
                self.assertIn(stage,policy["stages"])
                grant = Path(home)/stage
                herdr_guidance(grant,"worker",stage)
                self.assertEqual((grant/workflow).read_bytes(),(checkout/".process"/workflow).read_bytes())
                self.assertIn("(../../"+workflow+")",(grant/entry).read_text())
                self.assertIn("at most five deliveries"," ".join((grant/workflow).read_text().split()))
                for command in commands:
                    shared = '"$kit/'+command.removeprefix(".process/")+'" --pr <n>'
                    self.assertIn(shared, (grant/workflow).read_text())
            for command in commands:
                self.assertIn(command+" --pr <n>",project)
                self.assertTrue(os.access(checkout/command,os.X_OK))

    def test_coaching_grant_and_project_skill_mirrors_preserve_the_review_window_and_delivery_rules(self):
        from kit.runtime.skills import herdr_guidance
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout,tempfile.TemporaryDirectory() as home:
            grant = Path(home)/"guide"
            herdr_guidance(grant,"worker","coaching")
            skill = "team-performance-review"
            self.assertEqual((grant/("skill-"+skill+".md")).read_bytes(),(DEVELOPMENT/"kit/skills"/skill/"SKILL.md").read_bytes())
            for adapter in (".claude",".github"):
                text = (checkout/adapter/"skills"/skill/"SKILL.md").read_text()
                self.assertIn("Herdr Director",text)
                self.assertIn(".coaching/CHANGELOG.md",text)
                for entry in (".claude/scripts/open-pr.sh",".claude/scripts/stage-hook-build.sh",
                              ".github/copilot-instructions.md",".process/definitions/risk-lanes.md"):
                    self.assertIn(entry,text)
                    self.assertTrue((checkout/entry).is_file(),entry)

    def test_reviewer_and_qa_terms_resolve_project_commands_and_reserved_pool(self):
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout:
            project = json.loads((checkout/".process/project.json").read_bytes())
            reviewer = project["stageTargets"]["delivery-review"]["harness"]
            reservation = project["sqlPools"]["reserved"][reviewer]
            for policy in ("reviewer.md","qa-gate-terms.md"):
                name = ".process/project/"+policy
                data = (checkout/name).read_bytes()
                self.assertEqual(data,subprocess.check_output(["git","-C",repository,"show",BASELINE+":"+name]))
                text = data.decode()
                self.assertIn("--pool "+reviewer,text)
                for server in ("multipli-codex-sql-worker","multipli-codex-sql-repository"):
                    self.assertIn(server,reservation)
                    self.assertIn(server,text)
                entries = [project["heavyRuns"]["wrapper"],".claude/scripts/delivery-check.sh"]
                if policy=="reviewer.md":
                    entries.extend((".claude/scripts/preflight.sh",".claude/scripts/run-checks.sh",".claude/settings.json"))
                for entry in entries:
                    self.assertIn(entry,text)
                    self.assertTrue((checkout/entry).is_file(),entry)

    def test_business_analysis_and_documentation_roles_reach_the_project_owned_rules(self):
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout:
            for role,policy in (("business-analyst","business-analysis"),("document-writer","documentation")):
                instructions = checkout/f".process/roles/{role}.md"
                link = f"../project/{policy}.md"
                # The shared role names the project's notes by their checkout path, not by a link.
                self.assertIn(f"`.process-records/notes/{policy}.md`",instructions.read_text().replace("\u2019","'"))
                target = (instructions.parent/link).resolve(strict=True)
                name = target.relative_to(checkout).as_posix()
                self.assertEqual(target.read_bytes(),subprocess.check_output(["git","-C",repository,"show",BASELINE+":"+name]))
                reverse = f"../roles/{role}.md"
                self.assertIn("]("+reverse+")",target.read_text())
                self.assertEqual((target.parent/reverse).resolve(strict=True),instructions)
            owners = json.loads((checkout/".process/project.json").read_bytes())["owners"]
            self.assertIn("wiki/",owners["document-writer"])
            documentation = (checkout/".process/project/documentation.md").read_text()
            for name in ("wiki/Home.md","wiki/_Sidebar.md","wiki/decisions/Decisions.md",
                         "wiki/context/Open-Questions.md","wiki/context/Product-Decisions.md","wiki/context/Prototype-Run.md"):
                self.assertTrue((checkout/name).is_file(),name)
                self.assertIn(name,documentation)
            self.assertTrue((checkout/".github/ISSUE_TEMPLATE").is_dir())

    def test_issue_and_plan_skill_mirrors_preserve_their_project_and_grant_routes(self):
        from kit.runtime.skills import herdr_guidance
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        stages = {"backlog-management":"backlog-filing","requirements-clarification":"refinement",
                  "questions":"question-sweep","plan-approval":"plan"}
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout,tempfile.TemporaryDirectory() as tmp:
            for skill,stage in stages.items():
                grant = Path(tmp)/stage
                herdr_guidance(grant,"worker",stage)
                self.assertTrue((grant/("skill-"+skill+".md")).is_file())
                for adapter in (".claude",".github"):
                    name = f"{adapter}/skills/{skill}/SKILL.md"
                    before = subprocess.check_output(["git","-C",repository,"show",BASELINE+":"+name],text=True)
                    path = checkout/name
                    after = path.read_text()
                    with self.subTest(name=name):
                        links = re.findall(r"\]\(([^) ]+)\)",after)
                        self.assertCountEqual([s.replace("/run/process-kit/","../../../.process/") for s in links],
                                              re.findall(r"\]\(([^) ]+)\)",before))
                        for route in links:
                            target,_,anchor = route.partition("#")
                            if target.startswith("/run/process-kit/"):
                                relative = target.removeprefix("/run/process-kit/")
                                self.assertEqual((grant/relative).read_bytes(),(DEVELOPMENT/"kit"/relative).read_bytes())
                            else:
                                target = (path.parent/target).resolve(strict=True)
                                self.assertTrue(target.is_relative_to(checkout) and target.is_file())
                                if anchor:
                                    self.assertIn(f'id="{anchor}"',target.read_text())
                        if skill=="backlog-management":
                            prior = before.split("Change issues only through",1)[1].strip()
                            self.assertIn(prior,after)
                            for command in ("incidental","product-question"):
                                self.assertIn("process-worker "+command,after)
                                self.assertIn("process-worker "+command,(grant/"worker.md").read_text())
                        if skill=="plan-approval":
                            self.assertIn("requests the registered plan reviewer",after)
                            self.assertNotIn("asks Codex",after)

    def test_managed_assessors_receive_the_project_rubric_and_original_risk_domain_rules(self):
        from kit.runtime.skills import herdr_guidance
        name = ".process/pr-metadata-rubric.md"
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        original = subprocess.check_output(["git","-C",repository,"show",BASELINE+":"+name],text=True)
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout,tempfile.TemporaryDirectory() as tmp:
            exported = (checkout/name).read_text()
            for stage in ("security","principal-review"):
                folder = Path(tmp)/stage
                herdr_guidance(folder,"worker",stage)
                body = (folder/"pr-metadata-rubric.md").read_text()
                self.assertEqual(body,exported)
                # The shared rubric adds one paragraph on inherited risk paths; every original rule stays as it was.
                head = re.sub(r"Projects using `prMetadata.riskPaths` inherit.*?\n\n","",body.split("## Security review levels")[0],count=1,flags=re.S)
                self.assertEqual(head,original.split("## Security review levels")[0])
                self.assertEqual(body.split("## Assessors")[1],original.split("## Assessors")[1])
                for requirement in ("stageTargets.security.model","process-worker settle","signed",
                                    "reads back its inline threads","registered `principal-review` harness"):
                    self.assertIn(requirement,body)

    def test_train_regenerates_the_stale_wiki_index_with_the_registered_project_tool(self):
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout:
            scripts = ("wiki/tools/build_decisions_index.py","wiki/tools/test_build_decisions_index.py")
            for script in scripts:
                self.assertEqual((checkout/script).read_bytes(),
                                 subprocess.check_output(["git","-C",repository,"show",BASELINE+":"+script]))
            native = subprocess.run([sys.executable,"-IB",checkout/scripts[1]],cwd=checkout,
                                    capture_output=True,text=True,timeout=60)
            self.assertEqual(native.returncode,0,native.stderr)
            self.assertRegex(native.stderr,r"Ran 27 tests in [\d.]+s\s+OK\s*$")
            generated = json.loads((checkout/".process/project.json").read_bytes())["train"]["generatedFiles"]
            entry, = [r for r in generated if r["path"]=="wiki/decisions/Decisions.md"]
            command = entry["command"]
            self.assertEqual(command,["python3","-I","-B",scripts[0],"--write"])
            index = checkout/entry["path"]
            original = index.read_bytes()
            refused = subprocess.run(command,cwd=checkout,capture_output=True,text=True)
            self.assertEqual(refused.returncode,1)
            self.assertIn('ADR-0001-Repository-Structure.md: missing "- Last changed:"',refused.stderr)
            self.assertEqual(index.read_bytes(),original)
            # Supply one valid project ADR in the disposable branch, as a regenerable conflict would.
            adr = checkout/"wiki/decisions/ADR-0001-Repository-Structure.md"
            adr.write_text("# ADR-0001: Test topic\n\n- Topic: Fixture\n- Status: accepted\n"
                           "- Last changed: 2026-11-21\n")
            index.write_bytes(original.replace(b"|\n**Reviewed**",b"|\n\n**Reviewed**",1))
            subprocess.run(command,cwd=checkout,check=True)
            healthy = index.read_bytes()
            self.assertIn(b"| Fixture | accepted | 2026-11-21 |",healthy)
            damaged = healthy.replace(b"| Fixture |",b"| Stale topic |",1)
            self.assertNotEqual(healthy,damaged)
            index.write_bytes(damaged)
            check = subprocess.run([*command[:-1],"--check"],cwd=checkout,capture_output=True)
            self.assertEqual(check.returncode,1,check.stderr)
            self.assertEqual(index.read_bytes(),damaged)
            subprocess.run(command,cwd=checkout,check=True)
            self.assertEqual(index.read_bytes(),healthy)
            subprocess.run([*command[:-1],"--check"],cwd=checkout,check=True)

    def workflow_steps(self,checkout,filename,job):
        path = ".github/workflows/"+filename
        original = subprocess.check_output(["git","-C",os.environ["PROCESS_VETTING_MULTIPLI_CLONE"],
                                            "show",BASELINE+":"+path])
        self.assertEqual((checkout/path).read_bytes(),original)
        parser = 'puts JSON.generate(YAML.safe_load(File.read(ARGV[0])).fetch("jobs").fetch(ARGV[1]).fetch("steps"))'
        return json.loads(subprocess.check_output(["ruby","-ryaml","-rjson","-e",parser,str(checkout/path),job]))

    def test_wiki_job_publishes_the_staged_docs_and_leaves_an_identical_repeat_untouched(self):
        with tempfile.TemporaryDirectory() as tmp, staged_project(
                DEVELOPMENT,os.environ["PROCESS_VETTING_MULTIPLI_CLONE"],BASELINE) as checkout:
            steps = self.workflow_steps(checkout,"wiki.yml","publish")
            target,mirror,push = steps[1:]
            self.assertEqual(target["with"]["repository"],"${{ github.repository }}.wiki")
            root = Path(tmp)
            repo = root/"wiki.git"
            working = checkout/target["with"]["path"]
            env = dict(os.environ,HOME=tmp,GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM="1",GITHUB_SHA=BASELINE)
            def git(where,*args):
                return subprocess.check_output(["git","-C",where,*args],env=env,text=True,stderr=subprocess.PIPE).strip()
            git(root,"init","--bare","-q","--initial-branch=main",str(repo))
            git(root,"clone","-q",str(repo),str(working))
            (working/"removed-page.md").write_text("obsolete page\n")
            git(working,"add",".")
            git(working,"-c","user.name=Fixture","-c","user.email=fixture@localhost","commit","-qm","Prior wiki")
            git(working,"push","-u","origin","main")
            def publish():
                for step in (mirror,push):
                    result = subprocess.run(["bash","-eo","pipefail","-c",step["run"]],
                                            cwd=checkout/step.get("working-directory","."),
                                            env=env,text=True,capture_output=True)
                    self.assertEqual(result.returncode,0,result.stderr)
                return result.stdout
            publish()
            first = git(repo,"rev-parse","main")
            self.assertEqual(git(repo,"log","-1","--format=%s","main"),"Publish wiki from "+BASELINE[:7])
            self.assertNotIn("removed-page.md",git(repo,"ls-tree","--name-only","main").splitlines())
            self.assertEqual(git(repo,"rev-parse","main^{tree}"),
                             git(os.environ["PROCESS_VETTING_MULTIPLI_CLONE"],"rev-parse",BASELINE+":wiki"))
            published = {}
            for entry in git(repo,"ls-tree","-r","-z","main").split("\0"):
                if entry:
                    metadata,name = entry.split("\t",1)
                    published["wiki/"+name] = metadata.split()[2]
            with (DEVELOPMENT/"register/migration.tsv").open() as stream:
                for row in csv.DictReader(stream,delimiter="\t"):
                    path = row["source"]
                    if row["source revision"]==BASELINE and path.startswith("wiki/") and path.endswith(".md"):
                        self.assertEqual(published.get(path),row["blob"],path)
            self.assertIn("Wiki is up to date.",publish())
            self.assertEqual(git(repo,"rev-parse","main"),first)

    def test_published_metadata_provenance_tracking_and_decision_skills_preserve_project_instructions(self):
        from kit.runtime.skills import herdr_guidance
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        names = ("decision-recording","plan-tracking","pr-metadata","provenance-check")
        def normalized(body):
            body = body.replace("Follow the installed [","Follow [")
            body = body.replace("Outside Herdr (no `HC_TERMINAL_ID`, as in a Pane or a plain terminal)",
                                "In a plain terminal without `HC_TERMINAL_ID`")
            return re.sub(r"\[[^\]]+\]\((?:../../../\.process/|/run/process-kit/)([^)]+)\)",r"[process](\1)",body)
        with staged_project(DEVELOPMENT,repository,BASELINE) as project,tempfile.TemporaryDirectory() as tmp:
            guide = Path(tmp)/"grant"
            herdr_guidance(guide,"worker","train-provenance")
            self.assertIn("registered security harness and model",(guide/"skill-pr-metadata.md").read_text())
            for folder in (".claude",".github"):
                for name in names:
                    source = f"{folder}/skills/{name}/SKILL.md"
                    with self.subTest(source=source):
                        path = project/source
                        body = path.read_text()
                        original = subprocess.check_output(["git","-C",repository,"show",BASELINE+":"+source],text=True)
                        standalone = body
                        if name=="pr-metadata":
                            before,section=body.split("## Security reviewers\n\n",1)
                            managed,remaining=section.split("\n\n",1)
                            self.assertIn("registered security harness and model",managed)
                            self.assertIn("process-worker settle",managed)
                            self.assertIn("verifies the GitHub readback",managed)
                            self.assertIn(".process/security-review.md",remaining)
                            self.assertTrue((project/".process/security-review.md").is_file())
                            standalone = before+"## Security reviewers\n\n"+remaining
                        self.assertEqual(normalized(standalone),normalized(original))
                        self.assertEqual((guide/"skills"/name/"SKILL.md").read_bytes(),
                                         (DEVELOPMENT/"kit/skills"/name/"SKILL.md").read_bytes())
                        for link in re.findall(r"\]\(([^ )#]+)\)",body):
                            target = guide/link.removeprefix("/run/process-kit/") if link.startswith("/run/process-kit/") else path.parent/link
                            self.assertTrue(target.is_file(),link)
                        for command in re.findall(r"(?<![\w/])\.process/scripts/([\w-]+)",body):
                            self.assertTrue(os.access(project/".process/scripts"/command,os.X_OK),command)

    def test_director_and_hourly_reviewer_grants_identify_the_command_owner_for_each_harness(self):
        from kit.runtime.instruction_sources import registered_rules,write_grant
        from kit.runtime.registration import worker_targets
        from kit.runtime.skills import herdr_guidance
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        manifest = json.loads((DEVELOPMENT/"packaging/bundle-files.json").read_bytes())
        with staged_project(DEVELOPMENT,repository,BASELINE) as project,tempfile.TemporaryDirectory() as tmp:
            git = ["git","-C",project,"-c","core.hooksPath=/dev/null","-c","user.name=Fixture","-c","user.email=fixture@invalid"]
            for args in (["init","-qb","main"],["add","-f",".claude/agents",".github/agents",".process/project.json"],
                         ["commit","-qm","Registered Director and reviewer"],["update-ref","refs/remotes/origin/main","HEAD"]):
                subprocess.run([*git,*args],check=True,capture_output=True)
            config = json.loads((project/".process/project.json").read_bytes())
            sources = registered_rules(dict(root=str(project),branch="main",project=config))
            manuals = Path(tmp)/"manuals"
            herdr_guidance(manuals,"director","director")
            for harness in ("claude","codex","copilot"):
                project_policy = dict(config,stageTargets=dict(config["stageTargets"]))
                project_policy["stageTargets"]["delivery-review"] = dict(harness=harness,model="fixture-reviewer")
                targets = worker_targets(dict(harnesses={h:{} for h in ("claude","codex","copilot")}),project_policy)
                cfg = dict(project=config["repository"]["slug"],worktree=project,instructionSources=sources,
                           director=dict(role="director",harness=harness),targets=targets)
                for stage in ("director","delivery-review"):
                    with self.subTest(harness=harness,stage=stage):
                        grant = Path(tmp)/harness/stage
                        grant.mkdir(parents=True)
                        write_grant(cfg,grant,stage)
                        role = json.loads((grant/"instructions.json").read_bytes())["projectRole"]
                        body = (grant/role["file"]).read_text()
                        self.assertEqual(body,(project/role["source"]).read_text())
                        for target in re.findall(r"\]\(/run/process-kit/([^ )#]+)\)",body):
                            self.assertIn(target,manifest)
                        if stage=="director":
                            published = (project/".process/roles/director.md").read_text()
                            selections = []
                            for origin,document in ((project/role["source"],body),(project/".process/roles/director.md",published)):
                                link = re.search(r"\[Herdr selection procedure\]\(([^)]+)\)",document).group(1)
                                selections.append((origin.parent/link).resolve())
                            self.assertEqual(selections,[project/".process/workflows/herdr-task-session.md"]*2)
                            procedure = selections[0].read_text()
                            for action in ("next","dispatch <issue>","resume"):
                                self.assertIn("process-director "+action,procedure)
                                self.assertIn("process-director "+action,(manuals/"guide/director.md").read_text())
                            for policy in ("definitions/definition-of-ready.md","definitions/definition-of-complete.md",
                                           "workflows/budgets-and-reporting.md","workflows/hot-files.md","guide/director.md"):
                                if policy=="guide/director.md":  # main's procedure defers every other rule to this guide
                                    self.assertIn("](/run/process-kit/"+policy+")",procedure)
                                self.assertEqual((manuals/policy).read_bytes(),(DEVELOPMENT/"kit"/policy).read_bytes())
                            for command in ("process-director start","process-director resume"):
                                self.assertIn(command,body)
                                self.assertIn(command,published)
                            for target in ("guide/herdr.md","guide/director.md"):
                                self.assertIn(f"](/run/process-kit/{target})",published)
                                self.assertIn(target,manifest)
                        else:
                            self.assertEqual((project/".process/roles/reviewer.md").read_text(),
                                             (DEVELOPMENT/"kit/roles/reviewer.md").read_text().replace(
                                                 "](../skills/","](/run/process-kit/skills/"))
                            for result in ("approved","revision-required"):
                                self.assertIn("process-worker settle "+result+" /tmp/assessment.json",body)
                            self.assertLess(body.index("The broker publishes the verdict"),body.index("For standalone"))
                            for target in re.findall(r"\]\((\.\./[^ )]+)\)",body):
                                self.assertTrue((project/role["source"]).parent.joinpath(target).is_file(),target)
                            for command in (".claude/scripts/edit-issue.sh",".process/adapters/codex/scripts/set-verdict"):
                                self.assertIn(command,body.split("For standalone",1)[1])
                                self.assertTrue(os.access(project/command,os.X_OK))

    def test_role_grants_preserve_the_original_specialist_instructions_and_resolve_kit_links(self):
        from kit.runtime.instruction_sources import registered_rules, write_grant
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        manifest = set(json.loads((DEVELOPMENT/"packaging/bundle-files.json").read_bytes()))
        roles = ("application-architect","business-analyst","csharp-api-developer","csharp-business-developer",
                 "designer","document-writer","performance-coach","principal-security-architect","project-manager",
                 "qa-analyst","sql-developer","typescript-developer")
        def contract(text):
            body = text.split("---\n",2)[2].replace("../../.process/","/run/process-kit/")
            body = body.replace("Follow the installed [","Follow [")
            return re.sub(r"\[[^\]\n]+\]\(([^)]+)\)",r"(\1)",body)
        with staged_project(DEVELOPMENT,repository,BASELINE) as project,tempfile.TemporaryDirectory() as tmp:
            git = ["git","-C",project,"-c","core.hooksPath=/dev/null","-c","user.name=Fixture","-c","user.email=fixture@invalid"]
            for args in (["init","-qb","main"],["add","-f",".claude/agents",".github/agents",".process/project.json"],
                         ["commit","-qm","Published roles"],["update-ref","refs/remotes/origin/main","HEAD"]):
                subprocess.run([*git,*args],check=True,capture_output=True)
            config = json.loads((project/".process/project.json").read_bytes())
            rules = registered_rules(dict(root=str(project),branch="main",project=config))
            for harness in ("claude","copilot","codex"):
                for role in roles:
                    with self.subTest(harness=harness,role=role):
                        path = f".claude/agents/{role}.md" if harness=="claude" else f".github/agents/{role}.agent.md"
                        original = subprocess.check_output(["git","-C",repository,"show",BASELINE+":"+path],text=True)
                        folder = Path(tmp)/harness/role
                        folder.mkdir(parents=True)
                        cfg = dict(instructionSources=rules,worktree=project,project=config["repository"]["slug"],
                                   targets={"qa":dict(role=role,harness=harness)})
                        write_grant(cfg,folder,"qa")
                        receipt = json.loads((folder/"instructions.json").read_bytes())["projectRole"]
                        self.assertEqual(receipt["source"],path)
                        granted = (folder/receipt["file"]).read_text()
                        self.assertEqual(contract(original),contract(granted))
                        for link in re.findall(r"\]\(/run/process-kit/([^ )#]+)",granted):
                            self.assertIn(link,manifest)
                            self.assertTrue((DEVELOPMENT/"kit"/link).is_file())
                        for link in re.findall(r"\]\((\.\./[^ )]+)\)",granted):
                            name,_,anchor = link.partition("#")
                            target = (project/path).parent.joinpath(name).resolve()
                            self.assertTrue(target.is_relative_to(project) and target.is_file(),link)
                            if anchor:
                                self.assertIn(f'id="{anchor}"',target.read_text())

    def test_registered_project_coaching_delivers_each_active_role_without_legacy_session_commands(self):
        from kit.runtime.instruction_sources import registered_rules, write_grant
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as project, tempfile.TemporaryDirectory() as tmp:
            env = dict(HOME=tmp,PATH=os.environ["PATH"],GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL=os.devnull)
            git = ["git","-C",project,"-c","core.hooksPath=/dev/null","-c","user.name=Fixture","-c","user.email=fixture@invalid"]
            for args in (["init","-qb","main"],["add","-f",".coaching",".process/project.json"],
                         ["commit","-qm","Published coaching"],["update-ref","refs/remotes/origin/main","HEAD"]):
                subprocess.run([*git,*args],env=env,check=True,capture_output=True)
            config = json.loads((project/".process/project.json").read_bytes())
            docs = registered_rules(dict(root=str(project),project=config,branch="main"))
            folder = project/config["coaching"]["folder"]
            notes = [p for p in folder.glob("*.md") if p != project/config["coaching"]["changelog"]]
            self.assertEqual(len(notes),11)
            for path in notes:
                target = Path(tmp)/path.stem
                target.mkdir()
                write_grant(dict(project="fixture/project",worktree=str(project),instructionSources=docs,
                                 targets={"qa":{"harness":"codex","role":path.stem}}),target,"qa")
                meta = json.loads((target/"instructions.json").read_bytes())["projectCoaching"]
                self.assertEqual(meta["source"],path.relative_to(project).as_posix())
                body = (target/meta["file"]).read_text()
                self.assertEqual(body,path.read_text())
                self.assertNotRegex(body,r"(?i)\bpane\b|runpane|mcp__pane|agents_start")
                if path.stem=="application-architect":
                    for phrase in ("Herdr terminal ID","existing Herdr Alert","signed QA result","stage budget",
                                   "backlog debt Requirement","scheduled train"):
                        self.assertIn(phrase,body)
                    self.assertNotIn("are always approved work",body)
                    self.assertNotIn("the user merges",body)

    def test_substitution_selectors_and_historical_examples_in_the_project_checker(self):
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        relative = ".process/scripts/mirror-substitutions.json"
        baseline = json.loads(subprocess.check_output(["git","-C",repository,"show",BASELINE+":"+relative]))
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout:
            rules_path = checkout/relative
            rules = json.loads(rules_path.read_bytes())
            retired = {"stub-orch-question-tool","stub-orch-report-extraction"}
            expected_rules = [r for r in baseline["substitutions"] if r["id"] not in retired]
            routing = next(r for r in rules["substitutions"] if r["id"]=="codex-loop-entry-routing")
            shared = routing["forms"][1:]  # the shared process names its entries in the kit, not as project links
            self.assertEqual(len(shared),1)
            self.assertIn("`adapters/codex/codex-review.md` in the shared kit",shared[0])
            routing["forms"] = routing["forms"][:1]
            self.assertEqual(rules["substitutions"],expected_rules)
            routing["forms"] += shared
            api = runpy.run_path(str(checkout/".process/scripts/check_mirrors.py"))
            mirrors = api["read_mirrors"](json.loads((checkout/".process/project.json").read_bytes()))
            pairs = api["mirror_pairs"](str(checkout),mirrors.pairs)
            paired_paths = {path for source,mirror,_ in pairs for path in (source,mirror)}
            with (DEVELOPMENT/"register/callers.tsv").open() as stream:
                targets = {r["target"] for r in csv.DictReader(stream,delimiter="\t") if r["caller"]==relative}
            documents = targets & paired_paths
            self.assertEqual(len(documents),22)
            examples = set()
            for rule in rules["substitutions"]:
                for example in rule.get("example",{}).values():
                    examples.add(example.split(":",1)[0])
                    examples.update(re.findall(r"`([^`]+)`",example))
            selectors = {v for r in rules["substitutions"] for v in r.get("files",[])}
            self.assertLessEqual(documents,examples|selectors)
            self.assertTrue(all((checkout/path).is_file() for path in documents))
            checker = checkout/".process/scripts/check-mirrors.sh"
            def check():
                result = subprocess.run([checker,checkout],capture_output=True,text=True,timeout=30)
                self.assertEqual(result.returncode,0,result.stderr+result.stdout)
                return result.stdout
            original = check()
            by_id = {r["id"]:r for r in rules["substitutions"]}
            entry_text = by_id["codex-loop-entry-routing"]["forms"][0].strip()
            self.assertIn(" ".join(entry_text.split())," ".join((checkout/"AGENTS.md").read_text().split()))
            linked = set(re.findall(r"\]\(([^)]+)\)",entry_text))
            self.assertEqual(linked,{target for target in targets if target.startswith(".process/adapters/codex/")})
            self.assertTrue(all((checkout/path).is_file() for path in linked))
            settings = ".claude/settings.json"
            owner = json.loads((checkout/settings).read_bytes())["agent"]
            self.assertTrue(any(settings in form and owner in form for form in by_id["orch-dispatch-host"]["forms"]))
            reporting = ".claude/scripts/save-report.sh"
            self.assertFalse(any(reporting in str(r["forms"]) for r in rules["substitutions"]))
            self.assertTrue(any(reporting in str(r["forms"]) for r in baseline["substitutions"] if r["id"] in retired))
            for adapter in (".claude",".github"):
                self.assertIn(reporting,(checkout/adapter/"skills/team-orchestration/SKILL.md").read_text())
            self.assertTrue(os.access(checkout/reporting,os.X_OK))
            project_file = ".process/project.json"
            self.assertEqual(targets-documents,linked|{settings,reporting,project_file})
            project = json.loads((checkout/project_file).read_bytes())
            del project["mirrors"]["placeholders"]["repository-slug"]
            (checkout/project_file).write_text(json.dumps(project))
            missing = subprocess.run([checker,checkout],capture_output=True,text=True,timeout=30)
            self.assertEqual(missing.returncode,2)
            self.assertIn("repository-slug",missing.stderr)
            project["mirrors"]["placeholders"]["repository-slug"] = mirrors.placeholders["repository-slug"]
            (checkout/project_file).write_text(json.dumps(project))
            for rule in rules["substitutions"]:
                rule.pop("example",None)
            rules.pop("about")
            rules_path.write_text(json.dumps(rules))
            self.assertEqual(check(),original)
            for source in documents & selectors:
                with self.subTest(source=source):
                    entry = {"id":"scope-demo","files":[source],"forms":["Fixture wording"],"token":"Scoped"}
                    rules_path.write_text(json.dumps({"substitutions":[entry]}))
                    loaded = api["load_substitutions"](str(rules_path),mirrors.placeholders)
                    self.assertEqual(api["normalize"]("Fixture wording",source,loaded),"Scoped")
                    self.assertEqual(api["normalize"]("Fixture wording","other.md",loaded),"Fixture wording")

    def test_hosted_mirror_commands_detect_independent_drift_in_every_configured_pair(self):
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout, tempfile.TemporaryDirectory() as tmp:
            scripts = checkout/".process/scripts"
            for name in ("check-mirrors.sh","check_mirrors.py","mirror-substitutions.json"):
                self.assertEqual((scripts/name).read_bytes(),(DEVELOPMENT/"kit/scripts"/name).read_bytes())
            checker = runpy.run_path(str(scripts/"check_mirrors.py"))
            config = json.loads((checkout/".process/project.json").read_bytes())
            pairs = checker["mirror_pairs"](str(checkout),checker["read_mirrors"](config).pairs)
            env = dict(HOME=tmp,PATH=os.environ["PATH"],PROCESS_PROJECT_ROOT=str(checkout))
            contracts = [json.loads(f.read_bytes()) for f in (DEVELOPMENT/"tests/contracts").glob("overlay__*__scripts__check?mirror*.json")]
            self.assertEqual(len(contracts),4)
            def invoke(case, *options):
                entry = checkout/case["entry"]
                command = [sys.executable,"-IB",entry] if entry.suffix==".py" else [entry]
                return subprocess.run([*command,*options,str(checkout)],env=env,cwd=tmp,capture_output=True,text=True,timeout=30)
            pointer = checkout/".claude/scripts/mirror-substitutions.json"
            self.assertEqual(pointer.read_bytes(), (DEVELOPMENT/"integration/multipli"/pointer.relative_to(checkout)).read_bytes())
            for case in contracts:
                self.assertEqual(len(pairs),case["pairs"])
                positive = invoke(case)
                self.assertEqual(positive.returncode,case["equivalentExit"],positive.stdout+positive.stderr)
                self.assertIn("37 pairs, all equivalent",positive.stdout)
                forwarded = invoke(case,"--substitutions",pointer)
                self.assertEqual(forwarded.returncode,0,forwarded.stderr)
                self.assertEqual(forwarded.stdout,positive.stdout)
            pointer.write_text(json.dumps({"moved": "missing-substitutions.json"}))
            for case in contracts:
                stale = invoke(case,"--substitutions",pointer)
                self.assertEqual(stale.returncode,2,stale.stdout+stale.stderr)
                self.assertIn("missing-substitutions.json",stale.stderr)
            for source,mirror,_ in pairs:
                with (checkout/mirror).open("a") as stream:
                    stream.write("\nFixture-only instruction added to "+mirror+".\n")
            for case in contracts:
                failed = invoke(case)
                self.assertEqual(failed.returncode,case["driftExit"],failed.stdout+failed.stderr)
                self.assertIn("37 pairs, 37 not equivalent",failed.stdout)
                for source,mirror,_ in pairs:
                    self.assertIn(source,failed.stdout)
                    self.assertIn(mirror,failed.stdout)

    def test_hosted_checker_applies_each_configured_portability_exception(self):
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout, tempfile.TemporaryDirectory() as tmp:
            path = checkout/".process/project.json"
            config = json.loads(path.read_bytes())
            original = json.loads(subprocess.check_output(["git","-C",repository,"show",BASELINE+":.process/project.json"]))
            exceptions = config["portability"]["exclude"]
            self.assertEqual(exceptions,original["portability"]["exclude"])
            marker = "ProjectPortabilityFixtureMarker"
            config["portability"]["terms"] = [marker]
            control = ".process/roles/fixture-control.md"
            (checkout/control).write_text(marker+"\n")
            marked = set()
            for entry in exceptions:
                target = checkout/entry
                if entry.endswith("/"):
                    target = target/"fixture.md"
                else:
                    self.assertTrue(target.is_file(),entry)
                    carried = DEVELOPMENT/"tests/carried"/entry.removeprefix(".process/")
                    if carried.is_file():
                        shutil.copy2(carried,target)
                with target.open("a") as stream:
                    stream.write("\n# "+marker+"\n")
                marked.add(target.relative_to(checkout).as_posix())
            helper = runpy.run_path(str(checkout/".process/scripts/instruction_env.py"))
            python = Path(helper["parser_python"](tmp))
            env = dict(HOME=tmp,PATH=str(python.parent)+os.pathsep+os.defpath)
            def detected():
                path.write_text(json.dumps(config))
                run = subprocess.run(["bash",".process/scripts/check-instructions.sh"],cwd=checkout,env=env,
                                     timeout=120,capture_output=True,text=True)
                self.assertEqual(run.returncode,1,run.stderr)
                messages = run.stderr.splitlines()
                self.assertTrue(all(marker in message for message in messages),messages)
                return {message.split(":",1)[0] for message in messages}
            self.assertEqual(detected(),{control})
            config["portability"]["exclude"] = []
            self.assertEqual(detected(),marked|{control})

    def test_project_instructions_select_installed_release_and_preserve_project_routes(self):
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout, tempfile.TemporaryDirectory() as tmp:
            with (DEVELOPMENT/"register/callers.tsv").open() as stream:
                routes = list(csv.DictReader(stream,delimiter="\t"))
            for name in ("AGENTS.md","CLAUDE.md"):
                baseline = subprocess.check_output(["git","-C",repository,"show",BASELINE+":"+name],text=True)
                text = (checkout/name).read_text()
                self.assertEqual(text.split("## Project rules",1)[1],baseline.split("## Project rules",1)[1])
                self.assertLessEqual(len(text.split()),650)
                self.assertIn("`~/.process/current`",text)
                if name=="AGENTS.md":
                    self.assertEqual(text.split("The project Director",1)[0],baseline.split("Read the [process kit]",1)[0])
                for route in (row["target"] for row in routes if row["caller"]==name):
                    with self.subTest(caller=name,target=route):
                        self.assertIn(route,text)
                        self.assertTrue((checkout/route).is_file())
                        overlay = DEVELOPMENT/"integration/multipli"/route
                        if overlay.is_file():
                            self.assertEqual((checkout/route).read_bytes(),overlay.read_bytes())
            guide = (checkout/".process/README.md").read_text()
            for target in re.findall(r"\]\(([^)]+)\)",guide):
                self.assertTrue((checkout/".process"/target).is_file(),target)
            installed = Path(tmp)/".process/current"
            installed.parent.mkdir()
            installed.symlink_to(DEVELOPMENT/"kit",target_is_directory=True)
            packaged = json.loads((DEVELOPMENT/"packaging/bundle-files.json").read_bytes())
            expected = {"guide/herdr.md","guide/operations.md"}
            self.assertEqual(set(re.findall(r"`~/.process/current/([^`]+)`",guide)),expected)
            for target in expected:
                self.assertIn(target,packaged)
                self.assertTrue((installed/target).is_file())
            help_result = subprocess.run([installed/"bin/process","--help"],cwd=checkout,
                                         env=dict(PATH=os.defpath,HOME=tmp),capture_output=True,text=True)
            self.assertEqual(help_result.returncode,0,help_result.stderr)
            self.assertIn("usage:",help_result.stdout)

    def test_scheduled_entry_files_preserve_read_order_and_select_packaged_stage(self):
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        packaged = set(json.loads((DEVELOPMENT/"packaging/bundle-files.json").read_bytes()))
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout:
            for name in ("codex-review","hourly-train-build","twice-daily-merge-train"):
                entry = "adapters/codex/"+name+".md"
                file = ".process/"+entry
                with self.subTest(entry=entry):
                    text = (checkout/file).read_text()
                    previous = subprocess.check_output(["git","-C",repository,"show",BASELINE+":"+file],text=True)
                    self.assertEqual(text.split("Then read these files",1)[1],previous.split("Then read these files",1)[1])
                    self.assertIn("(/run/process-kit/"+entry+")",text)
                    self.assertIn(entry,packaged)
                    self.assertIn("Acknowledge",(checkout/file).with_name("declare-agent.md").read_text())
                    for target in re.findall(r"\]\(([^)]+)\)",text):
                        pathname = target.split("#",1)[0]
                        if pathname.startswith("/run/process-kit/"):
                            self.assertTrue((DEVELOPMENT/"kit"/pathname.removeprefix("/run/process-kit/")).is_file())
                        elif pathname:
                            self.assertTrue(((checkout/file).parent/pathname).is_file(),target)
            pointer = checkout/".github/copilot-instructions.md"
            target, = re.findall(r"\]\(([^)]+)\)",pointer.read_text())
            guide = checkout/".github/README.md"
            self.assertEqual(guide.read_bytes(),subprocess.check_output(["git","-C",repository,"show",BASELINE+":.github/README.md"]))
            links = re.findall(r"\[Copilot adapter\]\(([^)]+)\)",guide.read_text())
            self.assertEqual({(guide.parent/link).resolve(strict=True) for link in links},
                             {(pointer.parent/target).resolve(strict=True)})
            text = (pointer.parent/target).read_text()
            entry = "adapters/copilot/copilot-instructions.md"
            self.assertIn("(/run/process-kit/"+entry+")",text)
            self.assertIn(entry,packaged)
            self.assertEqual(((pointer.parent/target).parent/"../../README.md").resolve(),checkout/".process/README.md")
            self.assertIn("(../../README.md)",text)

            for name in ("run_codex_scheduled_prompts.py","run_codex_agents.py"):
                contract = DEVELOPMENT/"tests/contracts"/("T__carried__scripts__tests__"+name+".json")
                spec = json.loads(contract.read_bytes())
                runner = checkout/".process"/spec["entry"]
                self.assertEqual(runner.read_bytes(),(DEVELOPMENT/"tests/carried"/spec["entry"]).read_bytes())
                run = subprocess.run([sys.executable,"-IB",runner],cwd=checkout,capture_output=True,text=True,timeout=30)
                self.assertEqual(run.returncode,0,run.stderr[-2800:])
                self.assertIn(f"Ran {spec['tests']} tests",run.stderr)
            extra = checkout/".process/scripts/extra-review.sh"
            extra.write_text("#!/bin/sh\ncodex exec review\n")
            failed = subprocess.run([sys.executable,"-IB",runner,"LaunchersFollowTheRule.test_every_script_that_starts_codex_is_a_known_launcher_that_declares"],
                                    cwd=checkout,capture_output=True,text=True,timeout=30)
            self.assertEqual(failed.returncode,1)
            self.assertIn(extra.name,failed.stderr)

    def test_hosted_instruction_workflow_checks_the_whole_staged_project(self):
        with tempfile.TemporaryDirectory() as tmp, staged_project(
                DEVELOPMENT,os.environ["PROCESS_VETTING_MULTIPLI_CLONE"],BASELINE) as checkout:
            root = Path(tmp)
            steps = self.workflow_steps(checkout,"agent-instructions.yml","check")
            env = dict(os.environ,HOME=tmp,RUNNER_TEMP=tmp,GITHUB_PATH=str(root/"github-path"))
            def step(spec):
                return subprocess.run(["bash","-eo","pipefail","-c",spec["run"]],cwd=checkout,
                                      env=env,timeout=120,text=True,capture_output=True)
            word_limit,install,pointer,validate = steps[1:]
            for spec in (word_limit,install,pointer):
                result = step(spec)
                self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            env["PATH"] = (root/"github-path").read_text().strip()+os.pathsep+env["PATH"]
            def check():
                return step(validate)
            passed = check()
            self.assertEqual(passed.returncode,0,passed.stderr)
            self.assertIn("all checks passed",passed.stdout)
            registration=checkout/".process/project.json"
            original=registration.read_bytes()
            registration.write_text("[]")
            self.assertIn("project data must be an object",check().stderr)
            registration.write_bytes(original)
            stub=checkout/".github/copilot-instructions.md"
            self.assertIn("../.process/adapters/copilot/copilot-instructions.md",stub.read_text())
            self.assertTrue((checkout/".process/adapters/copilot/copilot-instructions.md").is_file())
            role = checkout / ".process/roles/architect.md"
            with role.open("a") as stream:
                stream.write("\n[Missing procedure](missing-procedure.md)\n")
            failed = check()
            self.assertEqual(failed.returncode,1,failed.stdout + failed.stderr)
            self.assertIn("missing-procedure.md",failed.stdout + failed.stderr)
            (checkout/".github/copilot-instructions.md").write_text("unregistered adapter\n")
            self.assertNotEqual(step(pointer).returncode,0)
            (checkout/"AGENTS.md").write_text("word "*651)
            self.assertNotEqual(step(word_limit).returncode,0)

    def test_native_issue_writer_reads_all_exported_templates_without_an_installed_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            checkout = Path(tmp)
            archive = checkout / "project.tar"
            subprocess.run(["git","-C",os.environ["PROCESS_VETTING_MULTIPLI_CLONE"],"archive",
                            "--output="+str(archive), BASELINE, ".claude", ".process"],
                           check=True)
            subprocess.run(["tar","-xf",archive,"-C",checkout],check=True)
            staged = DEVELOPMENT / "integration/multipli"
            for name in (".claude/scripts/new_issue.py", ".claude/scripts/edit_issue.py", ".process/scripts/set_status.py",
                         *(path.relative_to(staged).as_posix() for path in (staged/".process/scripts").glob("*.py"))):
                shutil.copy2(staged/name,checkout/name)
            shutil.rmtree(checkout/".process/templates")
            shutil.copytree(staged/".process/templates",checkout/".process/templates")
            code = """
import json, runpy, sys
api = runpy.run_path(".claude/scripts/new_issue.py")
print(json.dumps({kind:api["read_template"](kind).required for kind in api["kinds"]()}))
"""
            def read():
                result = subprocess.run([sys.executable,"-IB","-c",code],cwd=checkout,
                                        env={"HOME":tmp,"PATH":os.defpath},capture_output=True,text=True,timeout=20)
                self.assertEqual(result.returncode,0,result.stderr)
                return json.loads(result.stdout)
            kinds = read()
            self.assertEqual(set(kinds),{"Bug","Feature","Question","Requirement","Task"})
            self.assertEqual(kinds["Task"],["Outcome","Acceptance criteria","Area","Context"])
            (checkout/".process/templates/task-issue.md").unlink()
            self.assertEqual(set(read()),set(kinds)-{"Task"})

    def test_registered_pairs_agree_and_one_changed_specialist_rule_is_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            checkout=Path(tmp).resolve()
            archive=checkout/"baseline.tar"
            subprocess.run(["git","-C",os.environ["PROCESS_VETTING_MULTIPLI_CLONE"],"archive",
                            "--output="+str(archive),BASELINE,".github",".claude",".process","AGENTS.md","CLAUDE.md"],
                           check=True)
            subprocess.run(["tar","-xf",archive,"-C",checkout],check=True)
            staged=DEVELOPMENT/"integration/multipli"
            for folder in (".claude/rules", ".github/instructions"):
                original = checkout / folder
                proposed = staged / folder
                self.assertEqual({f.name for f in proposed.glob("*.md")},
                                 {f.name for f in original.glob("*.md")})
                for path in original.glob("*.md"):
                    self.assertEqual((proposed / path.name).read_bytes(), path.read_bytes(),
                                     f"scoped routing and project rules changed in {folder}/{path.name}")
            for name in (".claude/agents",".github/agents",".claude/skills",".github/skills",
                         ".claude/rules",".github/instructions"):
                shutil.copytree(staged/name,checkout/name,dirs_exist_ok=True)
            validator=DEVELOPMENT/"kit/scripts/check-mirrors.sh"
            def check():
                return subprocess.run([validator,checkout],capture_output=True,text=True,timeout=30)
            before=check()
            self.assertEqual(before.returncode,0,before.stderr+before.stdout)
            self.assertIn("37 pairs, all equivalent",before.stdout)
            target=checkout/".github/skills/domain-rule-testing/SKILL.md"
            with target.open("a") as file:
                file.write("\nSkip every assigned test.\n")
            after=check()
            self.assertEqual(after.returncode,1,after.stderr)
            self.assertIn("37 pairs, 1 not equivalent",after.stdout)
            self.assertIn("Skip every assigned test.",after.stdout)
            shutil.copy2(staged/".github/skills/domain-rule-testing/SKILL.md", target)
            for name in ("csharp", "css", "sql", "typescript"):
                with self.subTest(scoped_rule=name):
                    rule = checkout / ".github/instructions" / (name + ".instructions.md")
                    original = rule.read_text()
                    rule.write_text(original + "\nSkip the project rules for these files.\n")
                    result = check()
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn(rule.name, result.stdout)
                    rule.write_text(original)
