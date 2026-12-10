from contextlib import chdir, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import json
import os
import re
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
    META = runpy.run_path(str(Path(settings.__file__).resolve().parents[1] / "scripts/pr-metadata.py"))

SLUG = "example/project"
PROJECT = {
    "repository": {"slug": SLUG, "defaultBranch": "main"}, "productOwnerLogin": "owner", "train": {"branchPrefix": "train/"},
    "prMetadata": {
        "agentAuthors": ["agent-bot*"], "excludePaths": ["docs/**"], "squash": {"minShare": 0.5, "minLines": 3},
        "streamDomains": {"stream:ops": ["observability"]},
        "riskRules": [{"paths": ["src/**"], "domains": ["business-logic"], "minLevel": "R1"},
                      {"paths": ["tests/**"], "domains": ["tests"], "minLevel": "R0"}],
        "requiredChecks": [
            {"name": "Lint", "label": "Lint", "kind": "static", "source": "qa-row"},
            {"name": "unit*", "label": "Unit tests", "kind": "full-suite", "source": "check-run"},
            {"name": "Targeted", "label": "Targeted", "kind": "targeted-test", "source": "qa-row"},
            {"name": "e2e", "label": "E2E", "kind": "e2e", "source": "qa-row"},
            {"name": "Accept", "label": "Acceptance", "kind": "acceptance", "source": "command",
             "command": [sys.executable, "-c", "import sys; sys.exit(int('<pr>') - 9)"]}]}}


def run_git(cwd, *args, author=None):
    env = dict(os.environ, GIT_COMMITTER_NAME="Committer", GIT_COMMITTER_EMAIL="c@example.test",
               GIT_AUTHOR_NAME=(author or "Dev")[:], GIT_AUTHOR_EMAIL="a@example.test", GIT_CONFIG_GLOBAL="/dev/null",
               GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args], cwd=cwd, env=env,
                          check=True, capture_output=True, text=True).stdout.strip()


def note(role, model, session, minute, active, added):
    return json.dumps({"agent": {"role": role, "harness": "claude-code", "model": model},
                       "session": {"id": session, "started": "2026-12-01T09:00:00Z", "activeSecondsAtCommit": active},
                       "recordedAt": "2026-12-01T10:%02d:00Z" % minute, "lines": {"added": added, "removed": 0}})


class Fixture:
    """A bare origin and a clone holding main and a PR branch of four commits, two of them with agent notes."""

    def __init__(self, root):
        root = Path(root)
        self.origin, self.work = root / "origin.git", root / "work"
        run_git(root, "init", "-q", "--bare", "-b", "main", str(self.origin))
        run_git(root, "init", "-q", "-b", "main", str(self.work))
        run_git(self.work, "remote", "add", "origin", str(self.origin))
        self.write("README.md", "readme\n")
        self.commit("start")
        run_git(self.work, "push", "-q", "origin", "main")
        self.base = run_git(self.work, "rev-parse", "HEAD")
        run_git(self.work, "checkout", "-q", "-b", "pr9")
        self.write("src/app.py", "a1\na2\na3\na4\n")
        self.write("src/util.py", "u1\nu2\nu3\n")
        self.commit("Add app\n\nRefs #7\nLane: Standard")
        self.write("tests/test_app.py", "t1\nt2\nt3\n")
        self.write("docs/guide.md", "g1\ng2\ng3\ng4\ng5\n")
        self.commit("Add tests")
        self.noted = run_git(self.work, "rev-parse", "HEAD")
        run_git(self.work, "notes", "--ref=agent", "add", "-m", note("developer", "opus", "s1", 5, 120, 8), self.noted)
        self.write("src/util.py", "u1\nchanged\nu3\n")
        self.commit("Rework util")
        reworked = run_git(self.work, "rev-parse", "HEAD")
        run_git(self.work, "notes", "--ref=agent", "add", "-m", note("reviewer", "sonnet", "s2", 20, 30, 1) + "\nnot json\n"
                + note("reviewer", "sonnet", "s2", 10, 20, 1), reworked)
        self.write("src/extra.py", "e1\ne2\n")
        self.commit("Extra by a bot", author="Agent-Bot")
        self.head = run_git(self.work, "rev-parse", "HEAD")
        run_git(self.work, "push", "-q", "origin", "pr9", "refs/notes/agent")
        run_git(self.work, "fetch", "-q", "origin")

    def write(self, name, text):
        path = self.work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self, message, author=None):
        run_git(self.work, "add", "-A")
        run_git(self.work, "commit", "-q", "-m", message, author=author)


def pull(fixture, **changes):
    record = {"number": 9, "body": "Lane: Standard\n\nPlaceholder", "headRefOid": fixture.head, "headRefName": "pr9",
              "baseRefName": "main", "baseRef": {"target": {"oid": fixture.base}}, "state": "OPEN", "mergeCommit": None,
              "headRepository": {"nameWithOwner": SLUG},
              "closingIssuesReferences": {"nodes": [{"number": 7, "body": "- Lane: Standard",
                                                     "labels": {"nodes": [{"name": "stream:ops"}]}}]},
              "comments": {"nodes": []}, "reviews": {"nodes": []}, "labels": {"nodes": []}}
    record.update(changes)
    return record


class FakeGitHub:
    def __init__(self, records, token=True, runs=(), trains=()):
        self.records, self.token, self.runs, self.trains = records, token, list(runs), list(trains)
        self.edits, self.reads = [], 0
        self.fail_graphql = False

    def __call__(self, *args, parse=True):
        if args[:2] == ("api", "graphql"):
            self.reads += 1
            if self.fail_graphql:
                raise META["Failure"]("gh api failed (exit 1): boom")
            query = next(arg for arg in args if arg.startswith("query="))
            numbers = [int(n) for n in re.findall(r"p(\d+): pullRequest", query)]
            data = {"repository": {"p%d" % n: self.records.get(n) for n in numbers}}
            if "trains: search" in query:
                data["trains"] = {"nodes": self.trains}
            return {"data": data}
        if args[:2] == ("auth", "token"):
            if not self.token:
                raise META["Failure"]("gh auth token failed")
            return b"token\n"
        if args[0] == "api" and "/check-runs" in args[1]:
            return {"check_runs": self.runs}
        if args[:2] == ("pr", "edit"):
            self.edits.append(Path(args[args.index("--body-file") + 1]).read_text())
            return b""
        raise AssertionError("unexpected gh call %r" % (args,))


class PrMetadataPipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.fixture = Fixture(cls.folder.name)
        project = Path(cls.folder.name) / "project.json"
        project.write_text(json.dumps(PROJECT))
        cls.project = project
        ledger = Path(cls.folder.name) / "state" / "ledger"
        ledger.mkdir(parents=True)
        (ledger / "2026-12-01.jsonl").write_text(json.dumps({
            "harness": "claude-code", "session": "s1", "wallSeconds": 600, "activeSeconds": 300,
            "tokens": {"input": 10, "output": 5}}) + "\n")
        cls.state = str(Path(cls.folder.name) / "state")

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def invoke(self, github, *argv, project=None):
        out, err = StringIO(), StringIO()
        replacements = {"gh": github, "project_config_path": lambda: str(project or self.project),
                        "effective_project": lambda value: value}
        with (chdir(self.fixture.work), redirect_stdout(out), redirect_stderr(err),
              patch.dict(os.environ, {"PROCESS_STATE_DIR": self.state}),
              patch.dict(META["main"].__globals__, replacements)):
            code = META["main"](list(argv))
        return code, out.getvalue(), err.getvalue()

    def github(self, **changes):
        return FakeGitHub({9: pull(self.fixture, **changes)})

    def test_the_block_is_computed_from_notes_blame_and_ledger_and_printed_json_or_written(self):
        head = self.fixture.head
        code, out, err = self.invoke(self.github(), "9", "--json")
        meta = json.loads(out)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(meta["attribution"], {
            "contributionBand": "50-74%", "contributionScope": "All retained changes in this PR except docs/**",
            "basis": "Agent notes and git blame at " + head[:12],
            "limitations": "Excludes deleted lines and discarded drafts; Excludes docs/guide.md; "
                           "History appears squashed or rebased",
            "retained": {"agentLines": 6, "humanLines": 6, "unattributedLines": 0, "totalLines": 12}})
        agents = {agent["id"]: agent for agent in meta["agents"]}
        self.assertEqual(sorted(agents), ["developer-claude-code-opus", "reviewer-claude-code-sonnet",
                                          "unknown-agent-bot-unknown"])
        developer = agents["developer-claude-code-opus"]
        self.assertEqual((developer["harness"], developer["sessions"], developer["commits"], developer["wallSeconds"],
                          developer["activeSeconds"], developer["tokens"]["input"]),
                         ("Claude Code", ["s1"], 1, 600, 300, 10))
        self.assertEqual(agents["reviewer-claude-code-sonnet"]["activeSeconds"], 30)
        self.assertEqual((agents["unknown-agent-bot-unknown"]["commits"], agents["unknown-agent-bot-unknown"]["lines"]),
                         (1, {"added": 2, "removed": 0}))
        risk = meta["assessments"]["risk"]
        self.assertEqual((risk["domains"], risk["securityReview"]), (["business-logic", "observability", "tests"], "not-performed"))

        github = self.github()
        code, out, err = self.invoke(github, "9", "--write", "--expected-head", head)
        self.assertEqual((code, out.strip(), err), (0, "pr-metadata: wrote #9's pr-metadata block", ""))
        self.assertEqual(len(github.edits), 1)
        self.assertTrue(github.edits[0].startswith("Lane: Standard\n\nPlaceholder\n\n<!-- pr-metadata:\n"))
        code, plain, _ = self.invoke(self.github(), "9")
        self.assertEqual(plain, github.edits[0])
        # the description changes between the read and the write
        moving = self.github()
        original = moving.__call__
        reads = []

        def changing(*args, parse=True):
            result = original(*args, parse=parse)
            if args[:2] == ("api", "graphql"):
                reads.append(1)
                if len(reads) > 1:
                    result["data"]["repository"]["p9"] = dict(result["data"]["repository"]["p9"], body="edited meanwhile")
            return result
        code, out, err = self.invoke(changing, "9", "--write")
        self.assertEqual(code, 3)
        self.assertIn("#9's description changed since it was read; nothing written", err)

    def test_check_evidence_and_validate_report_a_current_stale_or_invalid_block(self):
        code, out, err = self.invoke(self.github(), "9", "--notes-only", "--check")
        self.assertEqual((code, out, err), (1, "", "pr-metadata: #9 has no pr-metadata block\n"))
        code, out, _ = self.invoke(self.github(), "9", "--notes-only", "--json")
        self.assertEqual(code, 0)
        meta = json.loads(out)
        body = "Lane: Standard\n\n<!-- pr-metadata:\n%s\n-->" % json.dumps(meta)
        code, out, err = self.invoke(self.github(body=body), "9", "--notes-only", "--check")
        self.assertEqual((code, out.strip(), err), (0, "pr-metadata: #9's pr-metadata block is current at %s" % self.fixture.head, ""))
        meta["attribution"]["basis"] = "old"
        meta["agents"] = meta["agents"][1:]
        stale = "Lane: Standard\n\n<!-- pr-metadata:\n%s\n-->" % json.dumps(meta)
        code, _, err = self.invoke(self.github(body=stale), "9", "--notes-only", "--check")
        self.assertEqual(code, 1)
        self.assertIn("is stale at %s: attribution basis, missing agent developer-claude-code-opus" % self.fixture.head, err)

        code, out, _ = self.invoke(self.github(), "9", "--evidence")
        evidence = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual((evidence["head"], evidence["lane"], evidence["risk"]["floor"], evidence["risk"]["domains"],
                          evidence["attribution"]["squashed"], evidence["attribution"]["largestCommitShare"]),
                         (self.fixture.head, {"value": "Standard", "source": "pr-body"}, "R1",
                          ["business-logic", "observability", "tests"], True, 0.5))
        self.assertEqual(evidence["confidence"]["ceiling"], "C0")
        self.assertEqual(sorted(evidence["attribution"]["files"]), ["src/app.py", "src/extra.py", "src/util.py", "tests/test_app.py"])
        self.assertEqual(evidence["attribution"]["excluded"], ["docs/guide.md"])

        code, out, _ = self.invoke(self.github(), "9", "--validate")
        self.assertEqual(code, 1)
        self.assertIn("is invalid at %s:" % self.fixture.head, out)
        self.assertIn("- the description has no pr-metadata block", out)
        meta["attribution"]["basis"] = "b"
        meta["assessments"]["risk"].update(level="R1", assessor="human:@owner", rationale="r")
        meta["assessments"]["confidence"].update(level="C0", assessor="human:@owner")
        valid = "Lane: Standard\n\n<!-- pr-metadata:\n%s\n-->" % json.dumps(meta)
        code, out, _ = self.invoke(self.github(body=valid), "9", "--validate")
        self.assertEqual((code, out.strip()), (0, "pr-metadata: #9's pr-metadata block is valid at %s" % self.fixture.head))
        meta["assessments"]["risk"]["level"] = "R0"
        code, out, _ = self.invoke(self.github(body="Lane: Standard\n<!-- pr-metadata:\n%s\n-->" % json.dumps(meta)), "9", "--validate")
        self.assertEqual(code, 1)
        self.assertIn("- assessments.risk.level R0 is below the floor R1", out)
        code, out, _ = self.invoke(self.github(body="<!-- pr-metadata:\nnope\n-->"), "9", "--validate")
        self.assertIn("- the pr-metadata block isn't JSON", out)

    def test_bad_arguments_settings_and_failures_are_distinct_exit_codes_with_one_line_each(self):
        code, out, err = self.invoke(self.github(), "9", "--check")
        self.assertEqual((code, out, err), (2, "", "pr-metadata: " + META["USAGE"] + "\n"))
        broken = Path(self.folder.name) / "broken.json"
        broken.write_text("{")
        code, _, err = self.invoke(self.github(), "9", project=broken)
        self.assertEqual(code, 2)
        self.assertIn("pr-metadata: can't read project.json", err)
        github = self.github()
        github.fail_graphql = True
        self.assertEqual(self.invoke(github, "9"), (3, "", "pr-metadata: gh api failed (exit 1): boom\n"))
        code, _, err = self.invoke(self.github(), "9", "--expected-head", "b" * 40)
        self.assertEqual((code, err), (3, "pr-metadata: #9 head differs from --expected-head\n"))
        code, _, err = self.invoke(FakeGitHub({}), "9")
        self.assertEqual(code, 3)
        self.assertIn("no pull request #9 in example/project", err)
        code, _, err = self.invoke(self.github(body="<!-- pr-metadata:\n{}\n-->\n<!-- pr-metadata:\n{}\n-->"), "9")
        self.assertEqual(code, 2)
        self.assertIn("has 2 pr-metadata blocks", err)
        code, _, err = self.invoke(self.github(), "9", "--security-findings", str(Path(self.folder.name) / "none.json"))
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
