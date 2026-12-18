"""Tests for ../pr-metadata. Each test makes a bare "origin" and a clone under a scratch folder with the scripts and
a minimal project.json copied in, a PR branch with an agent commit (with a note on refs/notes/agent) and a human
commit, ledger day files under a scratch PROCESS_STATE_DIR, and the fake gh (fake-gh-pr-metadata/) first on PATH,
so no test calls GitHub. Each TestCase class covers one rule of pr-metadata.py's docstring.

Usage: python3 -I -B run_pr_metadata.py
"""
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import attribution_fixtures as fx  # noqa: E402

FAKE_GH = os.path.join(fx.HERE, "fake-gh-pr-metadata")
SLUG = "example-org/example-repo"
PROJECT = {"repository": {"slug": SLUG, "defaultBranch": "main"}, "productOwnerLogin": "agent"}
ASSESSMENTS = {"confidence": {"level": "high", "assessor": "qa-claude-code-claude-opus-5-5", "basis": ["matrix"],
                              "limitations": []},
               "risk": {"level": "low", "assessor": "x", "domains": [], "rationale": "r", "securityReview": "unknown"}}
EARLIER = {"id": "reviewer-codex-gpt-6-astra", "harness": "Codex", "model": "gpt-6-astra", "note": "kept"}


def note(role="developer", session="s1", added=30, recorded="2026-11-20T10:30:00Z"):
    return {"schemaVersion": 1, "agent": {"role": role, "harness": "claude-code", "harnessVersion": "2.1.330",
                                          "model": "claude-opus-5-5", "effort": "high"},
            "session": {"id": session, "started": "2026-11-20T10:00:00Z", "activeSecondsAtCommit": 600},
            "lines": {"added": added, "removed": 0}, "recordedAt": recorded}


def block(value):
    return "<!-- pr-metadata:\n%s\n-->" % json.dumps(value, indent=2)


class Metadata(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(prefix="pr-metadata-")
        self.root = self.scratch.name
        self.home = os.path.join(self.root, "home")
        os.makedirs(self.home)
        self.state_dir = os.path.join(self.root, "state")
        self.env = fx.environment(self.home)
        origin = os.path.join(self.root, "origin.git")
        fx.git(self.root, self.env, "init", "-q", "--bare", "-b", "main", origin)
        self.repo = fx.repository(self.root, self.env)
        fx.git(self.repo, self.env, "remote", "add", "origin", origin)
        fx.git(self.repo, self.env, "push", "-q", "origin", "main")
        self.scripts = fx.install_scripts(self.repo, PROJECT)
        fx.git(self.repo, self.env, "checkout", "-q", "-b", "feature")
        self.agent_commit = self.commit("a.txt", "".join("agent %d\n" % i for i in range(30)), note())
        self.human_commit = self.commit("b.txt", "".join("human %d\n" % i for i in range(10)))
        with open(os.path.join(self.repo, "a.txt"), "w", encoding="utf-8") as f:
            f.write("".join("agent %d\n" % i for i in range(25)))
        fx.git(self.repo, self.env, "commit", "-q", "-am", "trim")
        self.head = fx.git(self.repo, self.env, "rev-parse", "HEAD").stdout.strip()
        fx.git(self.repo, self.env, "fetch", "-q", "origin")
        self.ledger({"harness": "claude-code", "session": "s1", "day": "2026-11-20", "wallSeconds": 1800,
                     "activeSeconds": 700, "tokens": {"input": 1, "cachedInput": 2, "cacheWrite": 3, "output": 4,
                                                      "reasoning": 5}})

    def tearDown(self):
        self.scratch.cleanup()

    def commit(self, name, text, value=None, author=None):
        path = os.path.join(self.repo, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        env = self.env if author is None else dict(self.env, GIT_AUTHOR_NAME=author[0], GIT_AUTHOR_EMAIL=author[1])
        fx.git(self.repo, env, "add", name)
        fx.git(self.repo, env, "commit", "-q", "-m", "add " + name)
        sha = fx.git(self.repo, self.env, "rev-parse", "HEAD").stdout.strip()
        if value is not None:
            fx.git(self.repo, self.env, "notes", "--ref=agent", "add", "-m", json.dumps(value), sha)
        return sha

    def ledger(self, *rows):
        folder = os.path.join(self.state_dir, "ledger")
        os.makedirs(folder, exist_ok=True)
        fx.write_lines(os.path.join(folder, "2026-11-20.jsonl"), rows)

    def pr(self, number=12, body="Summary text.\n", head=None, state="OPEN", issue=40, comments=(), reviews=(),
           labels=(), issue_labels=(), issue_body=""):
        task = {"number": issue, "body": issue_body, "labels": {"nodes": [{"name": n} for n in issue_labels]}}
        return {"number": number, "body": body, "headRefOid": head or self.head, "headRefName": "feature",
                "baseRefName": "main", "baseRef": {"target": {"oid": self.head}}, "state": state, "mergeCommit": None,
                "closingIssuesReferences": {"nodes": [] if issue is None else [task]},
                "comments": {"nodes": [c if isinstance(c, dict) else {"body": c} for c in comments]},
                "reviews": {"nodes": list(reviews)},
                "labels": {"nodes": [{"name": n} for n in labels]}}

    def run_tool(self, args, prs, after=None, command=None, before=(), token=None, check_runs=None, trains=(), new_head=None, packet=None):
        state_file = os.path.join(self.root, "gh-state.json")
        with open(state_file, "w", encoding="utf-8") as f:
            json.dump({"prs": {str(p["number"]): p for p in prs}, "bodyAfterFirstRead": after or {},
                       "headAfterFirstRead": new_head or {}, "token": token, "checkRuns": check_runs or {}, "trains": list(trains),
                       "journal": getattr(self, "journal", {}), **(packet or {})}, f)
        log = os.path.join(self.root, "gh-log.jsonl")
        open(log, "w").close()
        env = fx.environment(self.home, {"FAKE_GH_STATE": state_file, "FAKE_GH_LOG": log,
                                         "PROCESS_STATE_DIR": self.state_dir}, path_first=[*before, FAKE_GH])
        command = command or ["bash", os.path.join(self.scripts, "pr-metadata")]
        result = subprocess.run([*command, *args], cwd=self.repo, env=env,
                                capture_output=True, text=True, timeout=60)
        with open(log, encoding="utf-8") as f:
            result.calls = [json.loads(line) for line in f if line.strip()]
        return result

    def meta(self, result, name="pr-metadata:"):
        self.assertEqual(result.returncode, 0, result.stderr)
        start = result.stdout.index("<!-- " + name) + len("<!-- " + name) + 1
        return json.loads(result.stdout[start:result.stdout.index("\n-->", start)])


class Attribution(Metadata):
    """Retained lines by git blame: noted commits are the agent's, others human, and the band follows the share."""

    def test_band_and_agents(self):
        result = self.run_tool(["12"], [self.pr()])
        meta = self.meta(result)
        self.assertTrue(result.stdout.startswith("Summary text.\n\n<!-- pr-metadata:\n"))
        self.assertTrue(result.stdout.endswith("\n-->\n"))
        self.assertEqual(meta["attribution"]["retained"],
                         {"agentLines": 25, "humanLines": 10, "unattributedLines": 0, "totalLines": 35})
        self.assertEqual(meta["attribution"]["contributionBand"], "50-74%")
        self.assertEqual(meta["agents"], [{
            "id": "developer-claude-code-claude-opus-5-5", "role": "developer", "harness": "Claude Code",
            "model": "claude-opus-5-5", "sessions": ["s1"], "commits": 1, "wallSeconds": 1800, "activeSeconds": 700,
            "tokens": {"input": 1, "cachedInput": 2, "cacheWrite": 3, "output": 4, "reasoning": 5},
            "lines": {"added": 30, "removed": 0}}])
        self.assertEqual(meta["assessments"]["risk"]["securityReview"], "not-performed", "computed, never kept")
        self.assertEqual(len([c for c in result.calls if "argv" in c]), 1, "one GraphQL read")

    def test_without_notes_is_unknown(self):
        fx.git(self.repo, self.env, "update-ref", "-d", "refs/notes/agent")
        meta = self.meta(self.run_tool(["12"], [self.pr()]))
        self.assertEqual(meta["attribution"]["contributionBand"], "unknown")
        self.assertEqual(meta["attribution"]["retained"]["unattributedLines"], 35)
        self.assertEqual(meta["agents"], [])

    def test_newest_note_line_wins_and_ledger_missing(self):
        merged = json.dumps(note(role="qa-analyst", recorded="2026-11-20T09:00:00Z")) + "\n" + json.dumps(note())
        fx.git(self.repo, self.env, "notes", "--ref=agent", "add", "-f", "-m", merged, self.agent_commit)
        os.remove(os.path.join(self.state_dir, "ledger", "2026-11-20.jsonl"))
        agent = self.meta(self.run_tool(["12"], [self.pr()]))["agents"][0]
        self.assertEqual((agent["role"], agent["wallSeconds"], agent["activeSeconds"], agent["tokens"]),
                         ("developer", None, 600, None))

    def test_deleted_and_replaced_agent_lines_are_not_credited_to_the_agent(self):
        lines = ["agent %d\n" % i for i in range(25)]
        edited = lines[5:10] + ["human edit %d\n" % i for i in range(5)] + lines[15:]
        with open(os.path.join(self.repo, "a.txt"), "w", encoding="utf-8") as f:
            f.write("".join(edited))
        fx.git(self.repo, self.env, "commit", "-q", "-am", "delete five agent lines and replace five")
        head = fx.git(self.repo, self.env, "rev-parse", "HEAD").stdout.strip()
        meta = self.meta(self.run_tool(["12"], [self.pr(head=head)]))
        self.assertEqual(meta["attribution"]["retained"],
                         {"agentLines": 15, "humanLines": 15, "unattributedLines": 0, "totalLines": 30})
        self.assertEqual(meta["attribution"]["contributionBand"], "50-74%")
        self.assertEqual(meta["agents"][0]["lines"], {"added": 30, "removed": 0}, "the note's own counts are unchanged")


class Bands(unittest.TestCase):
    """The band thresholds."""

    def test_thresholds(self):
        sys.path.insert(0, fx.SCRIPTS)
        import importlib.util
        spec = importlib.util.spec_from_file_location("pr_metadata", os.path.join(fx.SCRIPTS, "pr-metadata.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for agent, human, noted, expected in ((0, 5, True, "0%"), (1, 99, True, "1-24%"), (24, 76, True, "1-24%"),
                                              (25, 75, True, "25-49%"), (50, 50, True, "50-74%"),
                                              (75, 25, True, "75-99%"), (999, 1, True, "75-99%"),
                                              (5, 0, True, "100%"), (0, 0, True, "unknown"), (5, 5, False, "unknown")):
            with self.subTest((agent, human, noted)):
                self.assertEqual(module.band(agent, human, noted), expected)


class ProjectRiskRules(unittest.TestCase):
    """The repository's own riskRules put every High-lane category of risk-lanes.md at R2 or higher."""

    def test_high_lane_paths_are_r2(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("pr_metadata", os.path.join(fx.SCRIPTS, "pr-metadata.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with open(os.path.join(fx.HERE, "../../../fixtures/example-risk-rules.json"), encoding="utf-8") as f:
            settings = module.settings_of(json.load(f))
        for path in (".claude/hooks/lib/library.py", ".process/adapters/codex/hooks/guard.py", ".githooks/commit-msg",
                     ".claude/settings.json", ".claude/settings.local.json", ".codex/config.toml", "AGENTS.md",
                     "CLAUDE.md", ".github/copilot-instructions.md", ".claude/skills/pr-metadata/SKILL.md",
                     ".github/skills/domain-rule-testing/SKILL.md", ".coaching/application-architect.md"):
            with self.subTest(path):
                self.assertIn(module.risk_floor([path], settings)[0], ("R2", "R3"))


class Preservation(Metadata):
    """The block is updated in place; outside text, assessments, earlier agents and unknown fields are kept."""

    def test_existing_block(self):
        existing = {"schemaVersion": 1, "agents": [EARLIER], "attribution": {"contributionBand": "unknown", "x": 1},
                    "assessments": ASSESSMENTS, "custom": [1, 2]}
        body = "Intro.\n\n%s\n\nTrailing note.\n" % block(existing)
        result = self.run_tool(["12"], [self.pr(body=body)])
        meta = self.meta(result)
        self.assertTrue(result.stdout.startswith("Intro.\n\n<!-- pr-metadata:\n"))
        self.assertTrue(result.stdout.endswith("-->\n\nTrailing note.\n"))
        computed = json.loads(json.dumps(ASSESSMENTS))
        computed["confidence"]["basis"] = []
        computed["risk"]["securityReview"] = "not-performed"
        # A risk level that is not one of the rubric's becomes the matrix floor; every other assessed field is kept.
        computed["risk"]["level"] = "R0"
        self.assertEqual((meta["assessments"], meta["custom"], meta["attribution"]["x"]), (computed, [1, 2], 1))
        self.assertEqual([a["id"] for a in meta["agents"]],
                         ["reviewer-codex-gpt-6-astra", "developer-claude-code-claude-opus-5-5"])
        self.assertEqual(meta["agents"][0], EARLIER)

    def test_bad_blocks_exit_2(self):
        for body in (block({}) + "\n" + block({}), "<!-- pr-metadata:\n{not json\n-->"):
            with self.subTest(body):
                result = self.run_tool(["12"], [self.pr(body=body)])
                self.assertEqual(result.returncode, 2, result.stderr)


class Write(Metadata):
    """--write edits the description, and refuses when it changed since it was read."""

    def test_write(self):
        before = "Résumé  \n\n"
        after = "\n\nOwner’s closing note.  \n\n\n"
        result = self.run_tool(["12", "--write"], [self.pr(body=before + block({}) + after)])
        self.assertEqual(result.returncode, 0, result.stderr)
        edits = [c for c in result.calls if "edit" in c]
        self.assertEqual(len(edits), 1)
        self.assertIn('"contributionBand": "50-74%"', edits[0]["body"])
        written = edits[0]["body"].encode("utf-8")
        prefix, marker, rest = written.partition(b"<!-- pr-metadata:")
        self.assertEqual(prefix, before.encode("utf-8"))
        self.assertTrue(marker)
        self.assertEqual(rest.partition(b"-->")[2], after.encode("utf-8"))
        self.assertEqual(written.count(marker), 1)

    def test_head_change_with_identical_body_refuses_write(self):
        result = self.run_tool(["12","--expected-head",self.head,"--write"], [self.pr()], new_head={"12":"b"*40})
        self.assertEqual(result.returncode, 3)
        self.assertIn("head changed", result.stderr)
        self.assertFalse(any("edit" in call for call in result.calls))

    def test_changed_body_is_refused(self):
        result = self.run_tool(["12", "--write"], [self.pr()], after={"12": "Edited by someone.\n"})
        self.assertEqual(result.returncode, 3)
        self.assertIn("changed since it was read", result.stderr)
        self.assertEqual([c for c in result.calls if "edit" in c], [])


class Train(Metadata):
    """--train sums its listed PRs at their listed heads into the train-metadata block."""

    def test_train(self):
        fx.git(self.repo, self.env, "checkout", "-q", "-b", "second", "main")
        other = self.commit("c.txt", "c1\nc2\n", note(role="qa-analyst", session="s2", added=2))
        body = "Train.\n\n## Included PRs\n\n- #12 — `%s` — closing issue #40.\n- #13 — `%s` — closing issue #41.\n" % (
            self.head, other)
        train = dict(self.pr(number=99, body=body), headRefName="train/2026-11-20-1330")
        result = self.run_tool(["--train", "99"], [train, self.pr(), self.pr(number=13, head=other, issue=41)])
        meta = self.meta(result, "train-metadata:")
        self.assertEqual(meta["train"], "train/2026-11-20-1330")
        self.assertEqual(meta["prs"], [{"pr": 12, "issue": 40, "head": self.head}, {"pr": 13, "issue": 41, "head": other}])
        self.assertEqual(meta["retained"], {"agentLines": 27, "humanLines": 10, "unattributedLines": 0, "totalLines": 37})
        self.assertEqual([a["id"] for a in meta["agents"]],
                         ["developer-claude-code-claude-opus-5-5", "qa-analyst-claude-code-claude-opus-5-5"])
        self.assertEqual(meta["totals"]["lines"], {"added": 32, "removed": 0})
        self.assertEqual(meta["totals"]["wallSeconds"], 1800)
        self.assertEqual(len([c for c in result.calls if "argv" in c]), 2, "the train, then its PRs in one call")

    def test_no_train_prs_exit_2(self):
        self.assertEqual(self.run_tool(["--train", "99"], [self.pr(number=99, body="Nothing.")]).returncode, 2)


class Arguments(Metadata):
    """Bad arguments exit 2 before any gh call."""

    def test_bad(self):
        for args in ([], ["x"], ["12", "--bogus"], ["--train"], ["12", "--write", "--write"]):
            with self.subTest(args):
                result = self.run_tool(args, [self.pr()])
                self.assertEqual((result.returncode, result.calls), (2, []))


DEV = "developer-claude-code-claude-opus-5-5"
QA = "qa-analyst-claude-code-claude-opus-5-5"
TOKENS = {"input": 10, "cachedInput": 0, "cacheWrite": 0, "output": 5, "reasoning": 0}
AUDIT = """
import json, os, runpy, sys
seen = []
def hook(event, args):
    if event in ("open", "os.listdir", "os.scandir") and args and isinstance(args[0], (str, bytes, os.PathLike)):
        seen.append(os.fsdecode(args[0]))
sys.addaudithook(hook)
script, out = sys.argv[1], sys.argv[2]
sys.argv = [script] + sys.argv[3:]
code = 0
try:
    runpy.run_path(script, run_name="__main__")
except SystemExit as error:
    code = error.code or 0
with open(out, "w") as f:
    json.dump(list(seen), f)
sys.exit(code)
"""


def agent_entry(ident=DEV, wall=4321, active=999, tokens=TOKENS, commits=7, lines=(5, 5), sessions=("old",)):
    role, harness, model = ident.split("-claude-code-")[0], "Claude Code", "claude-opus-5-5"
    return {"id": ident, "role": role, "harness": harness, "model": model, "sessions": list(sessions),
            "commits": commits, "wallSeconds": wall, "activeSeconds": active, "tokens": tokens,
            "lines": {"added": lines[0], "removed": lines[1]}}


def recorded(*agents):
    return {"schemaVersion": 1, "agents": list(agents), "attribution": {"contributionBand": "unknown"},
            "assessments": ASSESSMENTS}


class NotesMetadata(Metadata):
    """Notes-only fixtures: the agent notes are on origin's refs/notes/agent."""

    def setUp(self):
        super().setUp()
        self.push_notes()
        self.locked = []

    def tearDown(self):
        for path in self.locked:
            os.chmod(path, 0o755)
        super().tearDown()

    def push_notes(self):
        fx.git(self.repo, self.env, "push", "-q", "--force", "origin", "refs/notes/agent:refs/notes/agent")

    def noted_commit(self, name, text, value):
        sha = self.commit(name, text, value)
        self.push_notes()
        return sha

    def only(self, args, prs, **more):
        return self.run_tool(args, prs, **more)

    def edits(self, result):
        return [c for c in result.calls if "edit" in c]

    def current_body(self, body="Summary text.\n", number="12", pr=None):
        result = self.run_tool([number, "--notes-only"], [pr or self.pr(body=body)])
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def lock_state(self):
        other = os.path.join(self.home, ".process", "state", "ledger")
        os.makedirs(other)
        fx.write_lines(os.path.join(other, "2026-11-20.jsonl"),
                       [{"harness": "claude-code", "session": "s1", "wallSeconds": 9999, "activeSeconds": 7000}])
        for path in (self.state_dir, os.path.join(self.home, ".process")):
            os.chmod(path, 0)
            self.locked.append(path)

    def audit(self, args, prs):
        out = os.path.join(self.root, "audit.json")
        result = self.run_tool(args, prs, command=[sys.executable, "-I", "-B", "-c", AUDIT,
                                                   os.path.join(self.scripts, "pr-metadata.py"), out])
        with open(out, encoding="utf-8") as f:
            result.paths = [os.path.realpath(p) for p in json.load(f)]
        return result

    def assert_no_state_paths(self, result):
        self.assertTrue(result.paths, "the audit hook recorded nothing")
        forbidden = [os.path.realpath(self.state_dir), os.path.realpath(os.path.join(self.home, ".process"))]
        for path in result.paths:
            for root in forbidden:
                self.assertFalse(path == root or path.startswith(root + os.sep), path)


class NotesOnlyReads(NotesMetadata):
    """Criterion 1: notes-only reads origin's notes, git and gh, and never the ledger or state folders."""

    def test_reads_origins_notes_not_the_local_ref(self):
        fx.git(self.repo, self.env, "notes", "--ref=agent", "add", "-f", "-m", json.dumps(note(role="qa-analyst")),
               self.agent_commit)
        result = self.run_tool(["12", "--notes-only"], [self.pr()])
        self.assertEqual([a["id"] for a in self.meta(result)["agents"]], [DEV])

    def test_unreadable_state_folders(self):
        self.lock_state()
        result = self.run_tool(["12", "--notes-only"], [self.pr()])
        agent = self.meta(result)["agents"][0]
        self.assertEqual((agent["wallSeconds"], agent["tokens"], agent["activeSeconds"]), (None, None, 600))

    def test_no_ledger_path_is_opened(self):
        self.lock_state()
        result = self.audit(["12", "--notes-only"], [self.pr()])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_no_state_paths(result)

    def test_no_notes_on_origin(self):
        fx.git(self.repo, self.env, "fetch", "-q", "origin", "+refs/notes/agent:refs/notes/agent-remote")
        fx.git(self.repo, self.env, "push", "-q", "origin", "--delete", "refs/notes/agent")
        meta = self.meta(self.run_tool(["12", "--notes-only"], [self.pr()]))
        self.assertEqual((meta["attribution"]["contributionBand"], meta["agents"]), ("unknown", []))
        gone = fx.git(self.repo, self.env, "rev-parse", "--verify", "--quiet", "refs/notes/agent-remote", check=False)
        self.assertNotEqual(gone.returncode, 0)


    def test_a_failed_delete_of_the_stale_remote_ref_exits_3(self):
        fx.git(self.repo, self.env, "fetch", "-q", "origin", "+refs/notes/agent:refs/notes/agent-remote")
        fx.git(self.repo, self.env, "push", "-q", "origin", "--delete", "refs/notes/agent")
        open(os.path.join(self.repo, ".git", "refs", "notes", "agent-remote.lock"), "w").close()
        result = self.run_tool(["12", "--notes-only"], [self.pr()])
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertNotIn("<!-- pr-metadata:", result.stdout)


class NotesOnlyKeeps(NotesMetadata):
    """Criterion 2: recorded wall time, active time and tokens are kept, never set to null."""

    def test_recorded_values_are_kept(self):
        body = "Intro.\n\n" + block(recorded(agent_entry())) + "\n"
        result = self.run_tool(["12", "--notes-only", "--write"], [self.pr(body=body)])
        self.assertEqual(result.returncode, 0, result.stderr)
        written = self.edits(result)[0]["body"]
        start = written.index("<!-- pr-metadata:\n") + len("<!-- pr-metadata:\n")
        agent = json.loads(written[start:written.index("\n-->", start)])["agents"][0]
        self.assertEqual((agent["wallSeconds"], agent["activeSeconds"], agent["tokens"]), (4321, 999, TOKENS))
        self.assertEqual((agent["commits"], agent["sessions"], agent["lines"]), (1, ["s1"], {"added": 30, "removed": 0}))

    def test_recorded_null_stays_null(self):
        body = block(recorded(agent_entry(wall=None, tokens=None)))
        agent = self.meta(self.run_tool(["12", "--notes-only"], [self.pr(body=body)]))["agents"][0]
        self.assertEqual((agent["wallSeconds"], agent["tokens"]), (None, None))

    def test_new_agent_has_null_wall_and_tokens(self):
        head = self.noted_commit("q.txt", "q1\n", note(role="qa-analyst", session="s9", added=1))
        meta = self.meta(self.run_tool(["12", "--notes-only"], [self.pr(body=block(recorded(agent_entry())), head=head)]))
        added = [a for a in meta["agents"] if a["id"] == QA][0]
        self.assertEqual((added["wallSeconds"], added["tokens"], added["activeSeconds"]), (None, None, 600))


class NotesOnlyCheck(NotesMetadata):
    """Criterion 3: --check reports a missing or stale block, exits 1 without writing; a current block exits 0."""

    def test_review_packet_binds_prior_head_typed_task_and_scoped_checks(self):
        fx.git(self.repo,self.env,"checkout","-q","main")
        config = dict(PROJECT,train={"exemptionVerifier":"check-exemption"},review=dict(codeReviewer="reviewer",scopes=[
            dict(id="text",paths=["*.txt"],checks=[dict(id="focused",command=["echo","fixture"],note="local")])]))
        fx.install_scripts(self.repo,config)
        verifier = os.path.join(self.repo,"check-exemption")
        with open(verifier,"w") as script:
            script.write("#!/bin/sh\n[ \"$#:$1:$2\" = '2:verify-train:12' ] || exit 3\n"
                         f"echo 'verify-train: include: #12@{self.head}'\necho 'verify-train: 1 joined, 0 dropped, 0 errors'\n")
        os.chmod(verifier,0o755)
        fx.git(self.repo,self.env,"add",".process/project.json","check-exemption")
        fx.git(self.repo,self.env,"commit","-qm","Register review scope")
        base = fx.git(self.repo,self.env,"rev-parse","HEAD").stdout.strip()
        fx.git(self.repo,self.env,"push","-q","origin","main",self.head+":refs/pull/12/head")
        task = dict(number=40,id="I40",parent=None,
                    blockedBy=dict(totalCount=0,nodes=[],pageInfo=dict(hasNextPage=False,endCursor=None)),
                    body="### Acceptance criteria\n- [ ] 1. Display the result.",
                    issueType=dict(name="Task"),closedByPullRequestsReferences=dict(totalCount=1,nodes=[
                        dict(number=12,headRefOid=self.head,baseRefOid=self.human_commit,
                             baseRef=dict(target=dict(oid=base)),repository=dict(nameWithOwner=SLUG))]))
        pr = dict(id="P12",number=12,state="OPEN",isDraft=False,baseRefName="main",headRefOid=self.head,body="QA fixture body",
                  mergeable="MERGEABLE",updatedAt="2026-11-20",reviews=dict(nodes=[]),
                  commits=dict(nodes=[dict(commit=dict(oid=self.head,statusCheckRollup=None))]),
                  reviewThreads=dict(nodes=[],totalCount=0,pageInfo=dict(hasNextPage=False,endCursor=None)))
        packet = dict(packetTask=dict(nameWithOwner=SLUG,issue=task),packetReview=dict(nameWithOwner=SLUG,pullRequest=pr))
        cmd = [os.path.join(fx.KIT,"bin","process-job")]
        archive = os.path.join(self.repo,"private-evidence")
        args = ["review-packet","--project",self.repo,"--pr","12","--head",self.head,"--issue","40",
                "--previous-head",self.human_commit,"--evidence-dir",archive]
        result = self.run_tool(args,[self.pr()],command=cmd,packet=packet)
        self.assertEqual(result.returncode,0,result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["task"]["criteria"][0]["text"],"Display the result.")
        self.assertEqual(report["task"]["base"],base)
        self.assertEqual(report["task"]["pullBase"],self.human_commit)
        self.assertEqual(report["pull"]["body"],"QA fixture body")
        self.assertEqual(len(report["task"]["criterionProblems"]),1)
        self.assertEqual(report["scope"]["since"],self.human_commit)
        self.assertEqual(report["patch"]["fromCommit"],self.human_commit)
        self.assertEqual(report["patch"]["pathCount"],1)
        self.assertGreater(report["patch"]["bytes"],0)
        with open(os.path.join(archive,report["patch"]["sha256"]),"rb") as file:
            self.assertIn(b"diff --git a/a.txt b/a.txt", file.read())
        self.assertEqual(report["scope"]["scopes"][0]["paths"],["a.txt"])
        self.assertFalse(report["metadata"]["valid"])
        self.assertTrue(report["exemptions"]["eligible"])
        self.assertEqual(self.edits(result),[])
        link = task["closedByPullRequestsReferences"]["nodes"][0]
        link["baseRef"]["target"]["oid"] = self.human_commit
        moved = self.run_tool(args,[self.pr()],command=cmd,packet=packet)
        self.assertNotEqual(moved.returncode,0)
        self.assertIn("PR base moved",moved.stderr)
        link["baseRef"]["target"]["oid"] = base
        task["issueType"]["name"] = "Requirement"
        denied = self.run_tool(args,[self.pr()],command=cmd,packet=packet)
        self.assertNotEqual(denied.returncode,0)
        self.assertIn("typed Task",denied.stderr)

    def test_scheduled_metadata_reports_the_missing_block_without_writing(self):
        fx.git(self.repo,self.env,"checkout","-q","main")
        fx.git(self.repo,self.env,"add",".process/project.json")
        fx.git(self.repo,self.env,"commit","-qm","Register fixture project")
        fx.git(self.repo,self.env,"push","-q","origin","main",self.head+":refs/pull/12/head")
        fx.git(self.repo,self.env,"checkout","-q","feature")
        fx.install_scripts(self.repo,PROJECT)
        before = fx.git(self.repo,self.env,"show-ref").stdout
        entry = os.path.join(fx.KIT, "bin", "process-job")
        args = ["metadata", "--project", self.repo, "--pr", "12", "--head", self.head]
        result = self.run_tool(args, [self.pr()], command=[entry])
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual((report["evidence"]["head"], report["current"], report["valid"]), (self.head, False, False))
        self.assertIn("no pr-metadata block", report["validationReport"])
        self.assertEqual(self.edits(result), [])
        self.assertEqual(fx.git(self.repo,self.env,"show-ref").stdout,before)
        moved = self.run_tool(args, [self.pr()], command=[entry], new_head={"12":"b"*40})
        self.assertNotEqual(moved.returncode, 0)
        self.assertIn("head differs", moved.stderr)

    def check(self, body, head=None):
        return self.run_tool(["12", "--notes-only", "--check"], [self.pr(body=body, head=head)])

    def test_missing_block(self):
        result = self.check("Summary text.\n")
        self.assertEqual(result.returncode, 1)
        self.assertIn("no pr-metadata block", result.stderr)
        self.assertEqual(self.edits(result), [])

    def test_stale_attribution(self):
        body = self.current_body()
        head = self.noted_commit("d.txt", "d1\nd2\n", note(session="s3", added=2))
        result = self.check(body, head)
        self.assertEqual(result.returncode, 1)
        self.assertIn("stale", result.stderr)
        self.assertIn("attribution", result.stderr)
        self.assertEqual(self.edits(result), [])

    def test_obsolete_agent(self):
        meta = json.loads(self.current_body()[len("Summary text.\n\n<!-- pr-metadata:\n"):].split("\n-->")[0])
        meta["agents"].append(agent_entry(QA, commits=2))
        result = self.check(block(meta))
        self.assertEqual(result.returncode, 1)
        self.assertIn("obsolete agent " + QA, result.stderr)
        self.assertEqual(self.edits(result), [])

    def test_rewrite_zeroes_an_obsolete_agent_and_keeps_its_record(self):
        meta = json.loads(self.current_body()[len("Summary text.\n\n<!-- pr-metadata:\n"):].split("\n-->")[0])
        meta["agents"].append(agent_entry(QA, commits=2, wall=77))
        rewritten = self.current_body(body=block(meta))
        old = [a for a in self.meta(self.run_tool(["12", "--notes-only"], [self.pr(body=block(meta))]))["agents"]
               if a["id"] == QA][0]
        self.assertEqual((old["commits"], old["lines"], old["sessions"], old["wallSeconds"], old["tokens"]),
                         (0, {"added": 0, "removed": 0}, [], 77, TOKENS))
        self.assertEqual(self.check(rewritten).returncode, 0)

    def test_agent_without_commits_is_not_compared(self):
        meta = json.loads(self.current_body()[len("Summary text.\n\n<!-- pr-metadata:\n"):].split("\n-->")[0])
        meta["agents"].append(EARLIER)
        self.assertEqual(self.check(block(meta)).returncode, 0)

    def test_current_block(self):
        result = self.check(self.current_body())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("current", result.stdout)
        self.assertEqual(self.edits(result), [])

    def test_bad_combinations_exit_2(self):
        for args in (["--write"], ["--json"], ["--train"], []):
            with self.subTest(args):
                full = ["--train", "12", "--notes-only", "--check"] if args == ["--train"] else \
                    ["12", "--notes-only", "--check", *args]
                if not args:
                    full = ["12", "--check"]
                result = self.run_tool(full, [self.pr()])
                self.assertEqual((result.returncode, result.calls), (2, []))


class NotesOnlyTrain(NotesMetadata):
    """Criterion 4: the train block sums each PR's own block; retained lines are checked at the train head."""

    def setUp(self):
        super().setUp()
        fx.git(self.repo, self.env, "checkout", "-q", "-b", "second", "main")
        self.other = self.noted_commit("c.txt", "c1\nc2\n", note(session="s2", added=2))
        fx.git(self.repo, self.env, "checkout", "-q", "-b", "train", "main")
        fx.git(self.repo, self.env, "merge", "-q", "--no-ff", "-m", "merge one", self.head)
        fx.git(self.repo, self.env, "merge", "-q", "--no-ff", "-m", "merge two", self.other)
        self.train_head = fx.git(self.repo, self.env, "rev-parse", "HEAD").stdout.strip()
        first = recorded(agent_entry(wall=4321, active=600, commits=1, lines=(30, 0), sessions=("s1",)))
        first["attribution"]["retained"] = {"agentLines": 25, "humanLines": 10, "unattributedLines": 0,
                                            "totalLines": 35}
        second = recorded(agent_entry(wall=100, active=600, commits=1, lines=(2, 0), sessions=("s2",),
                                      tokens=dict(TOKENS, input=1)))
        second["attribution"]["retained"] = {"agentLines": 2, "humanLines": 0, "unattributedLines": 0,
                                             "totalLines": 2}
        self.pr12 = self.pr(body=block(first))
        self.pr13 = self.pr(number=13, head=self.other, issue=41, body=block(second))

    def train_pr(self, head=None):
        body = "Train.\n\n## Included PRs\n\n- #12 — `%s`\n- #13 — `%s`\n" % (self.head, self.other)
        return dict(self.pr(number=99, body=body, head=head or self.train_head), headRefName="train/2026-11-20-1330")

    def run_train(self, *flags, train=None):
        return self.run_tool(["--train", "99", "--notes-only", *flags], [train or self.train_pr(), self.pr12, self.pr13])

    def test_train_sums_the_prs_own_blocks(self):
        result = self.run_train()
        meta = self.meta(result, "train-metadata:")
        self.assertEqual(meta["retained"], {"agentLines": 27, "humanLines": 10, "unattributedLines": 0, "totalLines": 37})
        agent = meta["agents"][0]
        self.assertEqual((len(meta["agents"]), agent["commits"], agent["wallSeconds"], agent["sessions"]),
                         (1, 2, 4421, ["s1", "s2"]))
        self.assertEqual(agent["tokens"]["input"], 11)
        self.assertEqual((meta["totals"]["wallSeconds"], meta["totals"]["lines"]), (4421, {"added": 32, "removed": 0}))
        self.assertEqual(len([c for c in result.calls if "argv" in c]), 2)

    def test_train_reads_no_ledger_path(self):
        self.lock_state()
        result = self.audit(["--train", "99", "--notes-only"], [self.train_pr(), self.pr12, self.pr13])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_no_state_paths(result)

    def test_retained_lines_that_differ_at_the_train_head_exit_1(self):
        path = os.path.join(self.repo, "a.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("".join("agent %d\n" % i for i in range(20)))
        fx.git(self.repo, self.env, "commit", "-q", "-am", "resolve")
        late = fx.git(self.repo, self.env, "rev-parse", "HEAD").stdout.strip()
        result = self.run_train("--write", train=self.train_pr(head=late))
        self.assertEqual(result.returncode, 1)
        self.assertIn("#12", result.stderr)
        self.assertIn(late, result.stderr)
        self.assertEqual(self.edits(result), [])

    def test_the_train_head_is_blamed_once_per_changed_file(self):
        wrapper = os.path.join(self.root, "git-wrapper")
        os.makedirs(wrapper)
        log = os.path.join(self.root, "git-log.txt")
        real = shutil.which("git", path=fx.environment(self.home)["PATH"])
        path = os.path.join(wrapper, "git")
        with open(path, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\nprintf '%%s\\n' \"$*\" >> '%s'\nexec '%s' \"$@\"\n" % (log, real))
        os.chmod(path, 0o755)
        result = self.run_tool(["--train", "99", "--notes-only"], [self.train_pr(), self.pr12, self.pr13],
                               before=[wrapper])
        self.assertEqual(result.returncode, 0, result.stderr)
        with open(log, encoding="utf-8") as f:
            blames = [line for line in f if line.startswith("blame ") and self.train_head in line]
        self.assertEqual(len(blames), 3, blames)

    def test_pr_without_a_block_exits_1(self):
        result = self.run_tool(["--train", "99", "--notes-only"],
                               [self.train_pr(), self.pr12, dict(self.pr13, body="No block.\n")])
        self.assertEqual(result.returncode, 1)
        self.assertIn("#13", result.stderr)


class NotesOnlyUsage(Metadata):
    """Criterion 5: the usage text names the mode."""

    def test_usage_names_the_mode(self):
        result = self.run_tool(["x"], [self.pr()])
        self.assertEqual(result.returncode, 2)
        self.assertIn("--notes-only", result.stderr)
        self.assertIn("--check", result.stderr)


BOT = ("renovate[bot]", "29139614+renovate[bot]@users.noreply.github.com")
RULES = [
    {"paths": ["**/tests/**"], "domains": ["tests"], "minLevel": "R0"},
    {"paths": ["**/*.md"], "domains": ["documentation"], "minLevel": "R0"},
    {"paths": ["api/src/**"], "domains": ["business-logic"], "minLevel": "R1"},
    {"paths": ["api/src/Api.Identity/**"], "domains": ["authentication"], "minLevel": "R2"},
    {"paths": ["**/*secret*"], "domains": ["secrets"], "minLevel": "R3"},
]
CHECKS = [
    {"name": "lint", "source": "check-run", "kind": "static", "label": "Lint"},
    {"name": "CodeQL", "source": "check-run", "kind": "security", "label": "CodeQL"},
    {"name": "unit-all", "source": "qa-row", "kind": "full-suite", "label": "All unit tests"},
    {"name": "unit-*", "source": "qa-row", "kind": "targeted-test", "label": "Task unit tests"},
    {"name": "e2e", "source": "qa-row", "kind": "e2e", "label": "E2E"},
]
EXIT = "import sys; sys.exit(%d)"


def command_check(name, kind, label, code, *more):
    return {"name": name, "source": "command", "command": ["python3", "-c", EXIT % code, *more], "kind": kind,
            "label": label}


def run(name, conclusion, started="2026-11-25T10:00:00Z", status="completed"):
    return {"name": name, "status": status, "conclusion": conclusion, "started_at": started}


def qa_table(*rows):
    lines = ["## QA matrix", "", "| Row | Command | Head | Exit | Summary | Result |", "| --- | --- | --- | --- | --- | --- |"]
    lines += ["| %s | `x` | %s | 0 | 1 passed | %s |" % row for row in rows]
    return "\n".join(lines) + "\n"


CODEX = "codex:gpt-6.2-sol"


def security_review(head, verdict="pass", level="intermediate", assessor=CODEX):
    marker = json.dumps({"level": level, "assessor": assessor, "verdict": verdict})
    return {"body": "Security pass.\n<!-- security-review: %s -->" % marker, "state": "COMMENTED",
            "author": {"login": "agent", "__typename": "User"}, "commit": {"oid": head}}


class Values(Metadata):
    """Fixtures for the computed values: project.json's prMetadata and fresh PR branches from main."""

    def signed_review(self, head, assessor=CODEX, verdict="pass"):
        """Serve an independently signed broker receipt through the same REST reads as GitHub."""
        key = Path(self.root) / "journal-key"
        if not key.exists():
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
        signer = "process-journal " + key.with_suffix(".pub").read_text()
        anchor = Path(self.root) / "allowed-signers"
        anchor.write_text(signer)
        authority = runpy.run_path(str(Path(fx.KIT) / "runtime/authority.py"))["Authority"](anchor)
        timestamp = "2026-12-01T12:00:00Z"
        proof = dict(ruleset=4, updatedAt=timestamp, writer=dict(ruleset=5, updatedAt=timestamp))
        receipt = dict(action="security-1", review=71, head=head, base=self.head, verdict=verdict, assessor=assessor)
        action = dict(stage="security", status="settled", pr=12, head=head, reviewBase=self.head,
                      disposition="approved" if verdict == "pass" else "revision-required")
        state = dict(project=SLUG, tasks={"40": {"securityReview": receipt}}, actions={"security-1": action},
                     journalProtection=proof)
        event = dict(purpose="project-state", version=1, project=SLUG, parent=None, state=state)
        envelope = json.dumps(dict(event=event, signature=authority.sign(event, key)))
        journal = "a" * 40
        api = "repos/" + SLUG
        source = dict(source=SLUG, enforcement="active", updated_at=timestamp)
        self.journal = {
            api+"/git/ref/heads/main": {"object": {"sha": self.head, "type": "commit"}},
            api+"/git/ref/heads/process-state": {"object": {"sha": journal, "type": "commit"}},
            api+"/git/commits/"+journal: {"parents": []},
            api+"/contents/state.json?ref="+journal: envelope,
            api+"/contents/.process?ref="+self.head: [{"path": ".process/journal.allowed-signers"}],
            api+"/contents/.process/journal.allowed-signers?ref="+self.head: signer,
            api+"/rulesets/4": dict(source, id=4, bypass_actors=[]),
            api+"/rulesets/5": dict(source, id=5, bypass_actors=[
                dict(actor_type="DeployKey", actor_id=None, bypass_mode="always")]),
            api+"/rules/branches/process-state": [[dict(type="deletion", ruleset_id=4),
                dict(type="non_fast_forward", ruleset_id=4), dict(type="update", ruleset_id=5)]],
        }
        return dict(security_review(head, assessor=assessor, verdict=verdict), databaseId=71)

    def configure(self, train=None, **values):
        """project.json with prMetadata `values` and, when given, `train` as its train section."""
        data = dict(PROJECT, prMetadata=values)
        if train is not None:
            data["train"] = train
        with open(os.path.join(self.repo, ".process", "project.json"), "w", encoding="utf-8") as f:
            json.dump(data, f)

    def branch(self, *commits):
        """A new branch from main with the commits (name, text, note or None, author or None); returns its head."""
        self.branches = getattr(self, "branches", 0) + 1
        fx.git(self.repo, self.env, "checkout", "-q", "-b", "work-%d" % self.branches, "main")
        for name, text, value, author in commits:
            self.commit(name, text, value, author)
        return fx.git(self.repo, self.env, "rev-parse", "HEAD").stdout.strip()

    def evidence(self, prs, **more):
        result = self.run_tool(["12", "--evidence"], prs, **more)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([c for c in result.calls if "edit" in c], [])
        return json.loads(result.stdout)

    def attribution(self, head):
        return self.meta(self.run_tool(["12"], [self.pr(head=head)]))["attribution"]


def lines(prefix, n):
    return "".join("%s %d\n" % (prefix, i) for i in range(n))


class ComputedAttribution(Values):
    """Bands from notes, agentAuthors and blame of the added lines, with exclusions and the squash limitation."""

    def test_human_only_is_unknown_unless_enforced(self):
        head = self.branch(("h.txt", lines("h", 10), None, None))
        attribution = self.attribution(head)
        self.assertEqual((attribution["contributionBand"], attribution["retained"]["unattributedLines"]), ("unknown", 10))
        self.configure(enforceAttribution=True)
        attribution = self.attribution(head)
        self.assertEqual((attribution["contributionBand"], attribution["retained"]["humanLines"]), ("0%", 10))

    def test_all_agent_is_100(self):
        head = self.branch(("x.txt", lines("a", 7), note(), None))
        attribution = self.attribution(head)
        self.assertEqual(attribution["contributionBand"], "100%")
        self.assertEqual(attribution["basis"], "Agent notes and git blame at %s" % head[:12])
        self.assertEqual(attribution["contributionScope"], "All retained changes in this PR")
        self.assertEqual(attribution["limitations"], "Excludes deleted lines and discarded drafts")

    def test_band_boundaries(self):
        for agent, band in ((24, "1-24%"), (25, "25-49%"), (49, "25-49%"), (50, "50-74%"), (74, "50-74%"),
                            (75, "75-99%")):
            with self.subTest(agent):
                head = self.branch(("x.txt", lines("a", agent), note(), None), ("y.txt", lines("h", 100 - agent), None, None))
                self.assertEqual(self.attribution(head)["contributionBand"], band)

    def test_human_edit_of_agent_lines_is_human(self):
        edited = lines("a", 10).splitlines(True)
        edited[3:7] = ["human %d\n" % i for i in range(4)]
        head = self.branch(("x.txt", lines("a", 10), note(), None), ("x.txt", "".join(edited), None, None))
        self.assertEqual(self.attribution(head)["retained"],
                         {"agentLines": 6, "humanLines": 4, "unattributedLines": 0, "totalLines": 10})

    def test_excluded_paths(self):
        self.configure(excludePaths=["*.lock", "gen/**"])
        head = self.branch(("x.txt", lines("a", 10), note(), None), ("deps.lock", lines("h", 50), None, None),
                           ("gen/out.txt", lines("h", 5), None, None))
        attribution = self.attribution(head)
        self.assertEqual(attribution["retained"], {"agentLines": 10, "humanLines": 0, "unattributedLines": 0,
                                                   "totalLines": 10})
        self.assertEqual(attribution["contributionBand"], "100%")
        self.assertEqual(attribution["contributionScope"], "All retained changes in this PR except *.lock, gen/**")
        self.assertEqual(attribution["limitations"],
                         "Excludes deleted lines and discarded drafts; Excludes deps.lock; Excludes gen/out.txt")

    def test_bot_author_without_note_is_an_agent(self):
        self.configure(agentAuthors=["*[[]bot]*"])
        head = self.branch(("x.txt", lines("b", 5), None, BOT), ("y.txt", lines("h", 5), None, None))
        meta = self.meta(self.run_tool(["12"], [self.pr(head=head)]))
        self.assertEqual(meta["attribution"]["contributionBand"], "50-74%")
        self.assertEqual(meta["agents"], [{
            "id": "unknown-renovate-bot-unknown", "role": "unknown", "harness": "renovate[bot]", "model": "unknown",
            "sessions": [], "commits": 1, "wallSeconds": None, "activeSeconds": None, "tokens": None,
            "lines": {"added": 5, "removed": 0}}])

    def test_squash_limitation(self):
        self.configure(squash={"minShare": 0.8, "minLines": 200})
        for big, expected in ((200, True), (199, False)):
            with self.subTest(big):
                head = self.branch(("x.txt", lines("a", big), note(), None), ("y.txt", lines("h", 40), None, None))
                limitations = self.attribution(head)["limitations"]
                self.assertEqual("History appears squashed or rebased" in limitations, expected, limitations)
                self.assertEqual(self.evidence([self.pr(head=head)])["attribution"]["squashed"], expected)


class RiskFloor(Values):
    """Changed paths against riskRules give the floor level and domains."""

    def test_auth_path_forces_r2(self):
        self.configure(riskRules=RULES)
        head = self.branch(("api/src/Api.Identity/Login.cs", "x\n", note(), None))
        risk = self.evidence([self.pr(head=head)])["risk"]
        self.assertEqual((risk["floor"], risk["domains"]), ("R2", ["authentication", "business-logic"]))
        meta = self.meta(self.run_tool(["12"], [self.pr(head=head)]))
        self.assertEqual(meta["assessments"]["risk"]["domains"], ["authentication", "business-logic"])

    def test_no_match_is_r0(self):
        self.configure(riskRules=RULES)
        risk = self.evidence([self.pr()])["risk"]
        self.assertEqual((risk["floor"], risk["domains"]), ("R0", []))


class Domains(Values):
    """risk.domains is the union of the matched path rules' domains and the closing task's stream labels' domains."""

    def setUp(self):
        super().setUp()
        self.auth = self.branch(("api/src/Api.Identity/Login.cs", "x\n", note(), None))

    def domains(self, streams, **pr):
        self.configure(riskRules=RULES, streamDomains=streams)
        evidence = self.evidence([self.pr(head=self.auth, **pr)])
        meta = self.meta(self.run_tool(["12"], [self.pr(head=self.auth, **pr)]))
        self.assertEqual(meta["assessments"]["risk"]["domains"], evidence["risk"]["domains"])
        return evidence["risk"]

    def test_union_of_paths_and_stream_labels(self):
        risk = self.domains({"stream:account": ["authorization", "personal-data"]},
                            issue_labels=["stream:account", "priority:high"])
        self.assertEqual(risk["domains"], ["authentication", "authorization", "business-logic", "personal-data"])
        self.assertIn("stream:account", json.dumps(risk["domainSources"]))
        self.assertIn("api/src/Api.Identity/**", json.dumps(risk["domainSources"]))

    def test_unlabelled_or_no_task_uses_paths_only(self):
        for pr in ({}, {"issue": None}):
            with self.subTest(pr):
                risk = self.domains({"stream:account": ["authorization"]}, **pr)
                self.assertEqual(risk["domains"], ["authentication", "business-logic"])

    def test_stream_domains_come_from_project_json(self):
        risk = self.domains({"stream:account": ["secrets"]}, issue_labels=["stream:account"])
        self.assertEqual(risk["domains"], ["authentication", "business-logic", "secrets"])


class Confidence(Values):
    """requiredChecks from the Checks API, QA tables at the head and commands give the ceiling, basis and limitations."""

    def setUp(self):
        super().setUp()
        self.tested = self.branch(("api/src/x.txt", "x\n", note(), None), ("api/tests/x_test.txt", "t\n", note(), None))

    def ceiling(self, checks, head, body="Summary text.\n", comments=(), runs=(), token="t0ken", issue=40,
                reviews=(), trains=(), train=None):
        self.configure(requiredChecks=checks, riskRules=RULES, train=train)
        evidence = self.evidence([self.pr(head=head, body=body, comments=comments, issue=issue, reviews=reviews)],
                                 token=token, check_runs={head: list(runs)}, trains=trains)
        return evidence["confidence"]

    def test_failing_check_run_is_c0(self):
        confidence = self.ceiling(CHECKS, self.tested, runs=[run("lint", "failure")],
                                  body=qa_table(("unit-api", self.tested, "PASS")))
        self.assertEqual((confidence["ceiling"], confidence["failed"]), ("C0", ["Lint"]))
        meta = self.meta(self.run_tool(["12"], [self.pr(head=self.tested)], token="t0ken",
                                       check_runs={self.tested: [run("lint", "failure")]}))
        self.assertIn("Lint failed", meta["assessments"]["confidence"]["limitations"])

    def test_newest_run_wins(self):
        runs = [run("lint", "failure", "2026-11-25T09:00:00Z"), run("lint", "success", "2026-11-25T10:00:00Z")]
        self.assertEqual(self.ceiling(CHECKS, self.tested, runs=runs)["ceiling"], "C1")

    def test_static_and_targeted_is_c3(self):
        confidence = self.ceiling(CHECKS, self.tested, runs=[run("lint", "success")],
                                  body=qa_table(("unit-api", self.tested, "FAIL")),
                                  comments=[qa_table(("unit-api", self.tested, "PASS"))])
        self.assertEqual(confidence["ceiling"], "C3")
        meta = self.meta(self.run_tool(["12"], [self.pr(head=self.tested, body=qa_table(
            ("unit-api", self.tested, "PASS")))], token="t0ken", check_runs={self.tested: [run("lint", "success")]}))
        self.assertEqual(meta["assessments"]["confidence"]["basis"], ["Lint passed", "Task unit tests passed"])
        self.assertIn("E2E not run", meta["assessments"]["confidence"]["limitations"])

    def test_row_at_another_head_is_ignored(self):
        confidence = self.ceiling(CHECKS, self.tested, runs=[run("lint", "success")],
                                  body=qa_table(("unit-api", self.head, "PASS")))
        self.assertEqual(confidence["ceiling"], "C1")

    def test_unit_all_is_full_suite(self):
        confidence = self.ceiling(CHECKS, self.tested, runs=[run("lint", "success")],
                                  body=qa_table(("unit-all", self.tested, "PASS")))
        self.assertEqual(confidence["ceiling"], "C2")

    def test_c4_needs_a_passed_acceptance_entry(self):
        body = qa_table(("unit-api", self.tested, "PASS"), ("unit-all", self.tested, "PASS"), ("e2e", self.tested, "PASS"))
        for code, expected in ((0, "C4"), (2, "C3")):
            with self.subTest(code):
                checks = CHECKS + [command_check("criteria", "acceptance", "Acceptance criteria", code)]
                confidence = self.ceiling(checks, self.tested, runs=[run("lint", "success")], body=body)
                self.assertEqual(confidence["ceiling"], expected)

    def test_unticked_criteria_are_not_run(self):
        checks = CHECKS + [command_check("criteria", "acceptance", "Acceptance criteria", 2)]
        self.configure(requiredChecks=checks)
        meta = self.meta(self.run_tool(["12"], [self.pr(head=self.tested)], token="t0ken"))
        limitations = meta["assessments"]["confidence"]["limitations"]
        self.assertIn("Acceptance criteria not run", limitations)
        self.assertNotIn("Acceptance criteria failed", limitations)

    def test_issue_placeholder(self):
        check = {"name": "criteria", "source": "command", "kind": "acceptance", "label": "Acceptance criteria",
                 "command": ["python3", "-c", "import sys; sys.exit(0 if sys.argv[1:] == ['40'] else 5)", "<issue>"]}
        checks = CHECKS + [check]
        body = qa_table(("unit-api", self.tested, "PASS"), ("unit-all", self.tested, "PASS"), ("e2e", self.tested, "PASS"))
        self.assertEqual(self.ceiling(checks, self.tested, runs=[run("lint", "success")], body=body)["ceiling"], "C4")
        self.assertEqual(self.ceiling(checks, self.tested, runs=[run("lint", "success")], body=body,
                                      issue=None)["ceiling"], "C3")

    def test_failed_delivery_check_is_c0(self):
        checks = CHECKS + [command_check("delivery-check", "process", "delivery-check", 2, "<pr>")]
        confidence = self.ceiling(checks, self.tested, runs=[run("lint", "success")],
                                  body=qa_table(("unit-api", self.tested, "PASS")))
        self.assertEqual((confidence["ceiling"], confidence["failed"]), ("C0", ["delivery-check"]))

    def test_a_merged_prs_command_result_is_the_one_its_block_recorded_at_the_head(self):
        # The command would fail (exit 2, as delivery-check does on a merged PR); it isn't run for a merged PR.
        self.configure(requiredChecks=[command_check("delivery-check", "process", "delivery-check", 2, "<pr>")])
        for recorded_at, expected in ((self.tested, "passed"), (self.head, "not run")):
            with self.subTest(recorded_at):
                value = {"schemaVersion": 1, "attribution": {"basis": "Agent notes and git blame at %s" % recorded_at[:12]},
                         "assessments": {"confidence": {"basis": ["delivery-check passed"], "limitations": []}}}
                evidence = self.evidence([self.pr(head=self.tested, state="MERGED", body=block(value))])
                self.assertEqual([(c["name"], c["result"]) for c in evidence["confidence"]["checks"]],
                                 [("delivery-check", expected)])

    def test_targeted_row_without_a_test_path_is_full_suite(self):
        untested = self.branch(("api/src/y.txt", "y\n", note(), None))
        confidence = self.ceiling(CHECKS, untested, runs=[run("lint", "success")],
                                  body=qa_table(("unit-api", untested, "PASS")))
        self.assertEqual(confidence["ceiling"], "C2")

    def test_a_variant_table_in_a_review_counts(self):
        # Columns found by name, in any order and with extra ones; a review body is read as a comment is.
        table = "| Result | Notes | Head | Row |\n| --- | --- | --- | --- |\n| PASS | ok | `%s` | unit-api |\n" % (
            self.tested)
        review = {"body": "QA report.\n\n" + table, "state": "COMMENTED",
                  "author": {"login": "qa", "__typename": "User"}, "commit": {"oid": self.tested}}
        confidence = self.ceiling(CHECKS, self.tested, runs=[run("lint", "success")], reviews=[review])
        self.assertEqual(confidence["ceiling"], "C3")

    def test_the_newest_table_wins_across_comments_and_reviews(self):
        # A review older than a comment doesn't override the comment's row for the same id and head.
        review = {"body": qa_table(("unit-api", self.tested, "PASS")), "state": "COMMENTED",
                  "submittedAt": "2026-11-25T09:00:00Z", "author": {"login": "qa", "__typename": "User"},
                  "commit": {"oid": self.tested}}
        comment = {"body": qa_table(("unit-api", self.tested, "FAIL")), "createdAt": "2026-11-25T10:00:00Z"}
        confidence = self.ceiling(CHECKS, self.tested, runs=[run("lint", "success")], comments=[comment],
                                  reviews=[review])
        self.assertEqual((confidence["ceiling"], confidence["failed"]), ("C0", ["Task unit tests"]))

    def train_candidate(self, included_head, record_head, run_heads, name="train/2026-11-25-1330"):
        record = {"train": name, "base": self.head, "head": record_head,
                  "included": [{"pr": 12, "head": included_head, "issue": 40, "added_at": "t", "added_by_run": "r",
                                "exemption": None, "resolutions": []}],
                  "dropped": [], "runs": [{"run": "r%d" % i, "at": "2026-11-25T1%d:00:00Z" % i, "kind": "matrix",
                                           "head": sha, "result": "PASS", "commands": []}
                                          for i, sha in enumerate(run_heads)],
                  "matrix": [{"id": "unit-api", "start": "a", "end": "b", "seconds": 1, "result": "PASS",
                              "note": None}]}
        return {"number": 99, "state": "OPEN", "headRefName": name,
                "body": "Train.\n\n<!-- train-record v1\n%s\n-->\n" % json.dumps(record)}

    def test_the_train_records_matrix_rows_count_only_at_the_prs_head(self):
        fx.git(self.repo, self.env, "checkout", "-q", "-b", "train-head", "main")
        fx.git(self.repo, self.env, "merge", "-q", "--no-ff", "-m", "merge", self.tested)
        train_head = fx.git(self.repo, self.env, "rev-parse", "HEAD").stdout.strip()
        rows = {"included at the head, last matrix run at the record's head": (
                    self.train_candidate(self.tested, train_head, [train_head]), "C3"),
                "included at another head": (self.train_candidate(self.head, train_head, [train_head]), "C1"),
                "the last matrix run isn't at the record's head": (
                    self.train_candidate(self.tested, train_head, [train_head, self.head]), "C1"),
                "the PR's head isn't an ancestor of the run's head": (
                    self.train_candidate(self.tested, self.head, [self.head]), "C1"),
                "a branch outside the train prefix": (
                    self.train_candidate(self.tested, train_head, [train_head], name="other/x"), "C1")}
        for name, (candidate, expected) in rows.items():
            with self.subTest(name):
                confidence = self.ceiling(CHECKS, self.tested, runs=[run("lint", "success")], trains=[candidate],
                                          train={"branchPrefix": "train/"})
                self.assertEqual(confidence["ceiling"], expected)
                if expected == "C3":
                    self.assertIn({"name": "unit-api", "label": "Task unit tests", "kind": "targeted-test",
                                   "source": "train-record", "result": "passed"}, confidence["checks"])

    def test_no_token_is_unknown(self):
        confidence = self.ceiling(CHECKS, self.tested, runs=[run("lint", "success")], token=None)
        self.assertEqual(confidence["ceiling"], "unknown")
        meta = self.meta(self.run_tool(["12"], [self.pr(head=self.tested)]))
        self.assertIn("No GitHub token: the Checks API wasn't read", meta["assessments"]["confidence"]["limitations"])


class Validate(Values):
    """--validate prints each failure and exits 1; a valid block exits 0."""

    def setUp(self):
        super().setUp()
        self.configure(riskRules=RULES, security={"intermediateModel": "gpt-6.2-sol"})
        self.auth = self.branch(("api/src/Api.Identity/Login.cs", "x\n", note(), None))

    def body(self, meta, lane):
        """A description with `lane`'s Lane line (none for None) and, when `meta` is given, its block."""
        text = "Text.\n\n" + ("Lane: %s\n" % lane if lane else "")
        return text + ("\n" + block(meta) + "\n" if meta is not None else "")

    def valid(self, head=None, **risk):
        """The block pr-metadata fills for `head` (default the auth branch) on a High-lane PR with a passed Codex
        review on it, with the assessor's fields set: R2 unless `risk` says otherwise."""
        head = head or self.auth
        meta = self.meta(self.run_tool(["12"], [self.pr(head=head, body=self.body(None, "High"),
                                                         reviews=[self.signed_review(head)])]))
        meta["assessments"]["confidence"].update(level="C0", assessor=DEV)
        meta["assessments"]["risk"].update(level="R2", assessor="human:@octocat", rationale="Login changes; not R3.")
        meta["assessments"]["risk"].update(risk)
        return meta

    def validate(self, meta, lane="High", reviews=None, head=None):
        """--validate on the block in a body with `lane`'s Lane line (none for None) and `reviews` (default: a passed
        Codex review on the head)."""
        head = head or self.auth
        reviews = [self.signed_review(head)] if reviews is None else reviews
        return self.run_tool(["12", "--validate"], [self.pr(head=head, body=self.body(meta, lane), reviews=reviews)])

    def test_accepts_a_valid_block(self):
        result = self.validate(self.valid())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("pr-metadata: #12's pr-metadata block is valid at %s" % self.auth, result.stdout)
        self.assertNotIn("warning:", result.stdout)
        self.assertEqual([c for c in result.calls if "edit" in c], [])

    def test_rejects(self):
        meta = self.valid()
        below = ("Refused: PR #12's lane Standard is below High, which risk R2 requires. Raise the lane: change the "
                 "task issue's Context `Lane:` line and the PR body to High, give every new commit `Lane: High`, and "
                 "for each earlier own commit get a product-owner delivery exemption `commit <sha8> has no Lane: High "
                 "line`. See the project delivery-exemption procedure. Never lower the risk below what the diff supports.")
        cases = {"below the floor": (self.valid(level="R1"), {}),
                 "frontend": (self.valid(domains=["authentication", "business-logic", "frontend"]), {}),
                 "authentication": (self.valid(domains=["business-logic"]), {}),
                 "personal-data": (self.valid(domains=["authentication", "business-logic", "personal-data"]), {}),
                 below: (meta, {"lane": "Standard"}),
                 "the lane is unknown": (meta, {"lane": None}),
                 "the PR body has 2 Lane: lines (Lane: High; Lane: Standard); keep one": (
                     meta, {"lane": "High\nLane: Standard"}),
                 "assessments.risk.level R2 needs a completed security review": (meta, {"reviews": []}),
                 "assessor": (dict(meta, assessments=dict(meta["assessments"], confidence=dict(
                     meta["assessments"]["confidence"], assessor="someone"))), {})}
        for needle, (value, more) in cases.items():
            with self.subTest(needle):
                result = self.validate(value, **more)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertTrue([line for line in result.stdout.splitlines() if line.startswith("- ") and needle in line],
                                result.stdout)

    def test_a_high_lane_on_a_low_floor_needs_the_intermediate_review(self):
        docs = self.branch(("notes.md", "x\n", note(), None))
        meta = self.valid(head=docs, level="R0", rationale="Docs only; not R1.")
        missing = self.validate(meta, reviews=[], head=docs)
        self.assertEqual(missing.returncode, 1, missing.stdout)
        self.assertIn("- the High lane needs a completed security review", missing.stdout)
        passed = self.validate(meta, head=docs)
        self.assertEqual(passed.returncode, 0, passed.stdout + passed.stderr)

    def test_missing_or_repeated_block(self):
        for body in ("No block.\n", block({}) + "\n" + block({}), "<!-- pr-metadata:\n{bad\n-->"):
            with self.subTest(body):
                result = self.run_tool(["12", "--validate"], [self.pr(head=self.auth, body=body)])
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("- ", result.stdout)

    def test_confidence_above_ceiling(self):
        meta = self.valid()
        meta["assessments"]["confidence"]["level"] = "C2"
        result = self.validate(meta)
        self.assertEqual(result.returncode, 1)
        self.assertIn("ceiling", result.stdout)

    def test_the_record_level_from_project_json_needs_a_completed_review(self):
        self.configure(riskRules=RULES, security={"intermediateModel": "gpt-6.2-sol", "recordAtLevel": "R1"})
        logic = self.branch(("api/src/x.txt", "x\n", note(), None))
        meta = self.valid(head=logic, level="R1", rationale="Logic only; not R2.")
        result = self.validate(meta, lane="Standard", reviews=[], head=logic)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("- assessments.risk.level R1 needs a completed security review", result.stdout)


class WriteKeepsAssessments(Values):
    """--write replaces the script's fields and keeps the assessor's."""

    def test_write_merge(self):
        self.configure(riskRules=RULES, requiredChecks=CHECKS[:1])
        head = self.branch(("api/src/Api.Identity/Login.cs", "x\n", note(), None))
        existing = recorded()
        existing["assessments"] = {
            "confidence": {"level": "C1", "assessor": DEV, "basis": ["old"],
                           "limitations": ["Lint not run", "The refund path wasn't tested"]},
            "risk": {"level": "R3", "assessor": "human:@octocat", "domains": ["personal-data"],
                     "rationale": "Touches login; not higher.", "securityReview": "completed"}}
        result = self.run_tool(["12", "--write"], [self.pr(head=head, body=block(existing))], token="t0ken",
                               check_runs={head: [run("lint", "success")]})
        self.assertEqual(result.returncode, 0, result.stderr)
        written = [c for c in result.calls if "edit" in c][0]["body"]
        start = written.index("<!-- pr-metadata:\n") + len("<!-- pr-metadata:\n")
        meta = json.loads(written[start:written.index("\n-->", start)])
        confidence, risk = meta["assessments"]["confidence"], meta["assessments"]["risk"]
        self.assertEqual((confidence["level"], confidence["assessor"], confidence["basis"]), ("C1", DEV, ["Lint passed"]))
        self.assertEqual(confidence["limitations"],
                         ["Intermediate security review not run", "The refund path wasn't tested"])
        self.assertEqual((risk["level"], risk["assessor"], risk["rationale"]),
                         ("R3", "human:@octocat", "Touches login; not higher."))
        self.assertEqual(risk["domains"], ["authentication", "business-logic"], "computed, the block's own dropped")
        self.assertEqual(risk["securityReview"], "not-performed", "an earlier value never carries over")


class EvidenceFlags(Values):
    """--evidence prints the evidence JSON and writes nothing; bad combinations exit 2 before any gh call."""

    def test_evidence(self):
        evidence = self.evidence([self.pr()])
        self.assertEqual(evidence["head"], self.head)
        self.assertEqual(sorted(evidence), ["attribution", "confidence", "head", "lane", "risk"])
        self.assertEqual(evidence["attribution"]["files"]["a.txt"],
                         {"agentLines": 25, "humanLines": 0, "unattributedLines": 0})

    def test_bad_combinations(self):
        for args in (["12", "--evidence", "--write"], ["12", "--evidence", "--json"], ["12", "--evidence", "--validate"],
                     ["12", "--validate", "--write"], ["12", "--validate", "--json"], ["--train", "99", "--evidence"],
                     ["--train", "99", "--validate"], ["12", "--notes-only", "--check", "--evidence"],
                     ["12", "--security-findings", "f.json"], ["--train", "99", "--security-findings"]):
            with self.subTest(args):
                result = self.run_tool(args, [self.pr()])
                self.assertEqual((result.returncode, result.calls), (2, []))


class LaneEvidence(Values):
    """The evidence's lane: the PR body's Lane line, else the task issue's, else the lowest of the PR's commits'."""

    def test_the_lane_and_its_source(self):
        fx.git(self.repo, self.env, "commit", "-q", "--allow-empty", "-m", "Tidy\n\nLane: Standard")
        fx.git(self.repo, self.env, "commit", "-q", "--allow-empty", "-m", "More\n\n- Lane: Trivial (text)")
        laned = fx.git(self.repo, self.env, "rev-parse", "HEAD").stdout.strip()
        task = "Task.\n\n## Context\n\n- Lane: Standard (logic)\n"
        rows = {"the PR body": ({"body": "Summary.\n\nLane: High\n", "issue_body": task, "head": laned},
                                {"value": "High", "source": "pr-body"}),
                "the task issue": ({"issue_body": task, "head": laned}, {"value": "Standard", "source": "task-issue"}),
                "the commits": ({"head": laned}, {"value": "Trivial", "source": "commits"}),
                "none": ({}, {"value": None, "source": None})}
        for name, (pr, expected) in rows.items():
            with self.subTest(name):
                self.assertEqual(self.evidence([self.pr(**pr)]).get("lane"), expected)


class IntermediateSecurity(Values):
    """The intermediate security review on the head counts as security evidence when the floor requires it."""

    def setUp(self):
        super().setUp()
        self.configure(riskRules=RULES, security={"intermediateModel": "gpt-6.2-sol"})
        self.auth = self.branch(("api/src/Api.Identity/Login.cs", "x\n", note(), None))

    def test_floor_below_the_minimum_skips_the_pass(self):
        evidence = self.evidence([self.pr(reviews=[security_review(self.head)])])
        self.assertEqual((evidence["risk"]["securityReview"], evidence["risk"]["intermediate"]),
                         ("not-performed", {"verdict": "not required", "assessor": None}))

    def test_pass_on_the_head_completes(self):
        review = self.signed_review(self.auth)
        evidence = self.evidence([self.pr(head=self.auth, reviews=[review])])
        self.assertEqual(evidence["risk"]["securityReview"], "completed")
        self.assertEqual(evidence["risk"]["intermediate"], {"verdict": "passed", "assessor": CODEX})
        self.assertEqual(evidence["risk"]["ignoredReviews"], [])
        forged = dict(review, databaseId=72)
        refused = self.evidence([self.pr(head=self.auth, reviews=[forged])])
        self.assertEqual(refused["risk"]["securityReview"], "not-performed")
        key = next(path for path in self.journal if "/contents/state.json?" in path)
        envelope = json.loads(self.journal[key])
        envelope["event"]["state"]["tasks"]["40"]["securityReview"]["review"] = 72
        self.journal[key] = json.dumps(envelope)
        invalid = self.run_tool(["12", "--evidence"], [self.pr(head=self.auth, reviews=[forged])])
        self.assertNotEqual(invalid.returncode, 0)
        self.assertIn("authenticated principal evidence unavailable", invalid.stderr)

    def test_the_model_comes_from_project_json(self):
        self.configure(riskRules=RULES, security={"intermediateModel": "gpt-7-sol"})
        evidence = self.evidence([self.pr(head=self.auth, reviews=[self.signed_review(self.auth)])])
        self.assertEqual(evidence["risk"]["securityReview"], "not-performed")
        self.assertEqual(evidence["risk"]["intermediate"], {"verdict": "not run", "assessor": None})
        self.assertEqual([r["assessor"] for r in evidence["risk"]["ignoredReviews"]], [CODEX])
        evidence = self.evidence([self.pr(head=self.auth, reviews=[self.signed_review(self.auth, assessor="codex:gpt-7-sol")])])
        self.assertEqual(evidence["risk"]["securityReview"], "completed")
        shutil.copyfile(Path(fx.KIT)/"config.json", Path(self.scripts).parent/"config.json")
        paths = {"R2": {"authentication": ["api/**"]}}
        self.configure(riskPaths=paths)
        override = self.signed_review(self.auth, assessor="claude:registered-model")
        self.assertEqual(self.evidence([self.pr(head=self.auth,reviews=[override])])["risk"]["securityReview"], "completed")
        forged = dict(override, databaseId=72)
        self.assertEqual(self.evidence([self.pr(head=self.auth,reviews=[forged])])["risk"]["securityReview"], "not-performed")
        self.configure(riskPaths=paths, security={"intermediateModel":"pinned-model"})
        self.assertEqual(self.evidence([self.pr(head=self.auth,reviews=[override])])["risk"]["securityReview"], "not-performed")

    def test_another_assessor_is_ignored(self):
        other = self.signed_review(self.auth, assessor="reviewer-claude-code-claude-opus-5-5")
        evidence = self.evidence([self.pr(head=self.auth, reviews=[other])])
        self.assertEqual(evidence["risk"]["securityReview"], "not-performed")
        self.assertEqual([r["assessor"] for r in evidence["risk"]["ignoredReviews"]],
                         ["reviewer-claude-code-claude-opus-5-5"])

    def test_pass_on_an_older_head_does_not(self):
        meta = self.meta(self.run_tool(["12"], [self.pr(head=self.auth, reviews=[self.signed_review(self.head)])]))
        self.assertEqual(meta["assessments"]["risk"]["securityReview"], "not-performed")
        self.assertIn("Intermediate security review not run", meta["assessments"]["confidence"]["limitations"])

    def test_fail_on_the_head_is_c0(self):
        evidence = self.evidence([self.pr(head=self.auth, reviews=[self.signed_review(self.auth, verdict="fail")])])
        self.assertEqual(evidence["confidence"]["ceiling"], "C0")
        self.assertEqual(evidence["risk"]["intermediate"]["verdict"], "failed")

    def test_human_approval_with_the_label(self):
        self.configure(riskRules=RULES, securityApprovers=["octocat"], security={"intermediateModel": "gpt-6.2-sol"})
        approval = {"body": "LGTM", "state": "APPROVED", "author": {"login": "octocat", "__typename": "User"},
                    "commit": {"oid": self.auth}}
        for labels, expected in ((["security-reviewed"], "completed"), ([], "not-performed")):
            with self.subTest(labels):
                evidence = self.evidence([self.pr(head=self.auth, reviews=[approval], labels=labels)])
                self.assertEqual(evidence["risk"]["securityReview"], expected)
        machine_review = self.signed_review(self.auth)
        self.journal = {}
        reviews = [machine_review, approval]
        evidence = self.evidence([self.pr(head=self.auth, labels=["security-reviewed"], reviews=reviews)])
        self.assertEqual(evidence["risk"]["securityReview"], "completed")
        self.assertEqual(evidence["risk"]["intermediate"]["verdict"], "not run")
        self.assertEqual([item["assessor"] for item in evidence["risk"]["ignoredReviews"]], [CODEX])
        unsigned = self.run_tool(["12", "--evidence"], [self.pr(head=self.auth, reviews=reviews)])
        self.assertNotEqual(unsigned.returncode, 0)
        self.assertIn("authenticated principal evidence unavailable", unsigned.stderr)


class PrincipalSecurity(Values):
    """--train --security-findings records the principal review per PR and drops a PR at the block level."""

    def setUp(self):
        super().setUp()
        self.configure(riskRules=[{"paths": ["a.txt"], "domains": ["authentication"], "minLevel": "R2"}])
        fx.git(self.repo, self.env, "checkout", "-q", "-b", "second", "main")
        self.other = self.commit("c.txt", "c1\nc2\n", note(role="qa-analyst", session="s2", added=2))
        body = "Train.\n\n## Included PRs\n\n- #12 — `%s`\n- #13 — `%s`\n" % (self.head, self.other)
        self.train = dict(self.pr(number=99, body=body), headRefName="train/2026-11-25-1330")

    def findings(self, value):
        path = os.path.join(self.root, "findings.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write(value if isinstance(value, str) else json.dumps(value))
        return path

    def run_train(self, value):
        return self.run_tool(["--train", "99", "--security-findings", self.findings(value)],
                             [self.train, self.pr(), self.pr(number=13, head=self.other, issue=41)])

    def entry(self, *levels, verdict="fail"):
        return {"12": {"assessor": "principal-security-architect-claude-code-x", "verdict": verdict,
                       "findings": [{"level": level, "summary": "finding %s" % level} for level in levels]}}

    def train_meta(self, result):
        start = result.stdout.index("<!-- train-metadata:") + len("<!-- train-metadata:") + 1
        return json.loads(result.stdout[start:result.stdout.index("\n-->", start)])

    def test_r3_finding_drops(self):
        result = self.run_train(self.entry("R3"))
        self.assertEqual(result.returncode, 4, result.stderr)
        self.assertIn("pr-metadata: drop #12: finding R3", result.stderr)
        prs = self.train_meta(result)["prs"]
        self.assertEqual(prs[0]["security"]["dropped"], True)
        self.assertEqual(prs[1]["security"], {"verdict": "not required"})

    def test_r2_finding_is_recorded(self):
        result = self.run_train(self.entry("R2"))
        self.assertEqual(result.returncode, 0, result.stderr)
        security = self.train_meta(result)["prs"][0]["security"]
        self.assertEqual((security["dropped"], security["findings"], security["assessor"]),
                         (False, [{"level": "R2", "summary": "finding R2"}], "principal-security-architect-claude-code-x"))
        self.assertNotIn("drop #", result.stderr)

    def test_block_level_from_project_json(self):
        self.configure(riskRules=[{"paths": ["a.txt"], "domains": ["authentication"], "minLevel": "R2"}],
                       security={"intermediateMinLevel": "R2", "principalMinLevel": "R2", "blockAtLevel": "R2",
                                 "recordAtLevel": "R1"})
        result = self.run_train(self.entry("R2"))
        self.assertEqual(result.returncode, 4, result.stderr)
        self.assertIn("drop #12", result.stderr)

    def test_bad_file_exits_2(self):
        for value in ("not json", {"12": {"verdict": "maybe", "findings": []}}, {"12": {"assessor": "a", "verdict": "pass",
                                                                                     "findings": [{"level": "R9"}]}}):
            with self.subTest(value):
                self.assertEqual(self.run_train(value).returncode, 2)


if __name__ == "__main__":
    unittest.main()
