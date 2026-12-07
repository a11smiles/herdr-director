import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.coaching_changes import inspect_changes
from kit.runtime.coaching_publish import prepare_publication, publish_tree
from kit.runtime.config import project_binding
from kit.runtime.dispatch import Refused


class CoachingPublicationTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name) / "work"
        self.root.mkdir()
        self.git("init", "-qb", "main")
        self.remote = self.root.parent / "origin.git"
        self.git("init", "--bare", "-q", self.remote)
        self.git("remote", "add", "origin", self.remote)
        self.policy = dict(folder=".coaching/", changelog=".coaching/CHANGELOG.md",
                           maxInstructionEdits=5, maxActiveItems=15)
        (self.root / ".process").mkdir()
        (self.root / ".process/project.json").write_text(json.dumps(dict(
            repository=dict(slug="fixture/project", defaultBranch="main"), coaching=self.policy,
            prMetadata=dict(riskRules=[dict(paths=[".coaching/**"],minLevel="R1",domains=["ci-cd"])]))))
        log = self.root / self.policy["changelog"]
        log.parent.mkdir()
        log.write_text("Existing log\n")
        self.git("add", ".")
        self.git("-c", "user.name=Fixture", "-c", "user.email=test@localhost", "commit", "-qm", "Base")
        self.git("push", "-q", "origin", "main")
        head = self.git("rev-parse", "HEAD")
        log.write_text("Existing log\nWindow checked.\n")
        patch = self.git("diff") + "\n"
        self.git("restore", ".")
        self.binding = project_binding(self.root)
        record = inspect_changes(self.root, head, patch)
        self.report = dict(sources=[], delivery=dict(patch=patch, files=record["files"]))
        job = dict(end=1800000000, reviewedTree=record["tree"], lane="Standard", assessment="writer", qaAssessment="qa")
        writer = dict(inputHead=head,id="a"*64,settledAt=1800000060,
                      target=dict(role="performance-coach",harness="copilot",model="selected-model"))
        self.intent = prepare_publication("slot", job, writer, self.report,
                                          lambda args: dict(login="fixture", id=42))
        self.rows = []
        self.posts = 0

    def git(self, *args):
        return subprocess.check_output(["git", "-c", "core.hooksPath=/dev/null", "-C", self.root,
                                        *args], text=True, stderr=subprocess.PIPE).strip()

    def api(self, args):
        if "GET" in args:
            return self.rows
        self.assertIn("POST", args)
        self.posts += 1
        branch = self.intent["branch"]
        source = dict(full_name=self.binding["slug"])
        head = self.git("ls-remote", "origin", "refs/heads/" + branch).split()[0]
        self.rows.append(dict(number=12, state="open", title=self.intent["title"], body=self.intent["body"],
                              head=dict(ref=branch, sha=head, repo=source), base=dict(ref="main", repo=source)))
        raise ConnectionError("response lost after PR creation")

    def publish(self):
        return publish_tree(self.binding, self.intent, self.report, self.policy, read=self.api, fence=lambda: None)

    def test_coaching_uses_installed_substitutions_for_shared_instruction_mirrors(self):
        config = self.root / ".process/project.json"
        data = json.loads(config.read_bytes())
        data["enabledPolicies"] = ["instructionMirrors"]
        config.write_text(json.dumps(data))
        docs = [self.root / ".claude/agents/helper.md", self.root / ".github/agents/helper.agent.md"]
        for doc in docs:
            doc.parent.mkdir(parents=True)
            doc.write_text("# Helper\n")
        self.git("add", ".")
        self.git("-c", "user.name=Fixture", "-c", "user.email=test@localhost", "commit", "-qm", "Register mirrors")
        head = self.git("rev-parse", "HEAD")
        (self.root / self.policy["changelog"]).write_text("Existing log\nCompared instruction edits.\n")
        docs[0].write_text("# Helper\nAsk with AskUserQuestion.\n")
        docs[1].write_text("# Helper\nAsk with user-question tool.\n")
        self.assertEqual(inspect_changes(self.root, head, self.git("diff") + "\n")["instructionEdits"], 1)
        docs[1].write_text("# Helper\nSkip the question.\n")
        with self.assertRaisesRegex(Refused, "different rules"):
            inspect_changes(self.root, head, self.git("diff") + "\n")

    def test_recovers_merged_pr_after_lost_reply_and_remote_branch_deletion(self):
        with self.assertRaises(ConnectionError):
            self.publish()
        self.rows[0].update(state="closed", merged_at="2026-12-04T11:00:00Z")
        self.git("push", "-q", "origin", "--delete", self.intent["branch"])
        self.assertEqual(self.publish()["pr"], 12)
        self.assertEqual(self.posts, 1)
        self.assertEqual(self.git("ls-remote", "origin", "refs/heads/" + self.intent["branch"]), "")
        note = json.loads(self.git("--git-dir",self.remote,"notes","--ref=agent","show",self.rows[0]["head"]["sha"]))
        self.assertEqual(note["agent"]["role"],"performance-coach")
        self.assertEqual(note["agent"]["harness"],"copilot-cli")
        self.assertEqual(note["agent"]["model"],"selected-model")
        self.assertEqual(note["lines"],dict(added=1,removed=0))

    def test_one_pass_correction_requires_the_tree_approved_by_independent_qa(self):
        from kit.runtime.coaching import verify_coaching_qa, verify_report
        head = self.intent["base"]
        path = self.policy["changelog"]
        qa_packet = dict(slot="slot",base=head,files=[path],assessment="writer",coachingOnly=True,lane="Standard")
        qa_report = dict(slot="slot",assessment="writer",checks=["Checked UTC time."],
                         findings=[dict(path=path,kind="times",correction="Specify UTC.")],
                         correctedPatch=self.report["delivery"]["patch"].replace("+Window checked.","+Window checked at 11 UTC."))
        approved = verify_coaching_qa(qa_packet,dict(inputHead=head,cause="slot"),qa_report,"approved",repository=self.root)
        with self.assertRaises(Refused):
            verify_coaching_qa(dict(qa_packet,lane="High"),dict(inputHead=head,cause="slot"),qa_report,"approved",repository=self.root)
        action = dict(cause="slot",inputHead=head,evidence="window",expectedTree=approved["correctedTree"])
        packet = dict(slot="slot",actions=[],delivery=self.policy)
        result = dict(self.report,slot="slot",evidence="window",summary="Window checked.",findings=[])
        with self.assertRaises(Refused):
            verify_report(packet,action,result,"approved",repository=self.root)
        result["delivery"] = dict(files=[path],patch=qa_report["correctedPatch"])
        self.assertEqual(verify_report(packet,action,result,"approved",repository=self.root)["tree"],approved["correctedTree"])

    def test_recovers_open_pr_only_with_its_reviewed_content_and_destination(self):
        with self.assertRaises(ConnectionError):
            self.publish()
        self.assertEqual(self.publish()["pr"], 12)
        self.rows[0]["base"]["repo"] = dict(full_name="foreign/project")
        with self.assertRaises(Refused):
            self.publish()
        self.rows[0]["base"]["repo"] = dict(full_name=self.binding["slug"])
        self.rows[0]["body"] = "A different proposal"
        with self.assertRaises(Refused):
            self.publish()
        self.assertEqual(self.posts, 1)

    def test_project_opener_receives_the_review_flag_and_runs_on_the_reviewed_branch(self):
        config = self.root/".process/project.json"
        data = json.loads(config.read_text())
        data["scripts"] = {"openPr":"open-review"}
        config.write_text(json.dumps(data))
        opener = self.root/"open-review"
        opener.write_text("""#!/bin/sh
set -eu
record=$(git remote get-url origin)/request
git symbolic-ref --short HEAD > "$record"
printf '%s\\n' "$1" "$2" >> "$record"
cat "$3" >> "$record"
""")
        opener.chmod(0o755)
        self.git("add", ".")
        self.git("-c","user.name=Fixture","-c","user.email=test@localhost","commit","-qm","Register the opener")
        self.git("push","-q","origin","main")
        record = self.remote/"request"
        def read(args):
            self.assertIn("GET",args)
            if record.exists() and not self.rows:
                with self.assertRaises(ConnectionError):
                    self.api(["POST"])
            return self.rows
        receipt = publish_tree(self.binding,self.intent,self.report,self.policy,read=read,fence=lambda: None)
        self.assertEqual(receipt["pr"],12)
        self.assertEqual(record.read_text(),self.intent["branch"]+"\n--review\n"+self.intent["title"]+"\n"+self.intent["body"])

    def test_revised_coaching_advances_only_the_original_pr_from_the_verified_head(self):
        with self.assertRaises(ConnectionError):
            self.publish()
        first = self.publish()
        revised = self.report["delivery"]["patch"].replace("+Window checked.","+Window checked independently.")
        tree = inspect_changes(self.root,self.intent["base"],revised)["tree"]
        report = dict(self.report,delivery=dict(self.report["delivery"],patch=revised))
        intent = dict(self.intent,previous=first,tree=tree)
        def read(args):
            self.assertIn("GET",args)
            self.rows[0]["head"]["sha"] = self.git("ls-remote","origin","refs/heads/"+first["branch"]).split()[0]
            return self.rows
        def update():
            return publish_tree(self.binding,intent,report,self.policy,read=read,fence=lambda:None)
        next_head = update()
        self.assertEqual(next_head["pr"],first["pr"])
        self.assertNotEqual(next_head["head"],first["head"])
        self.assertEqual(self.git("--git-dir",self.remote,"rev-parse",next_head["head"]+"^"),first["head"])
        self.assertEqual(next_head,update())
        self.assertEqual(self.posts,1)
