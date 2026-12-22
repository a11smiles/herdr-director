from contextlib import chdir, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import json
import os
import stat
import tempfile
import unittest
from unittest.mock import patch

from test_pr_metadata_pipeline import META, PROJECT, Fixture, FakeGitHub, pull

HIGH = json.loads(json.dumps(PROJECT))
HIGH["prMetadata"]["riskRules"][0]["minLevel"] = "R3"
ENFORCED = json.loads(json.dumps(PROJECT))
ENFORCED["prMetadata"]["enforceAttribution"] = True


class PrMetadataTrainTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        root = Path(cls.folder.name)
        cls.fixture = Fixture(root)
        for name, data in (("project.json", PROJECT), ("high.json", HIGH), ("enforced.json", ENFORCED)):
            (root / name).write_text(json.dumps(data))
        (root / "state").mkdir()
        cls.root = root
        findings = {"9": {"assessor": "codex:m", "verdict": "pass", "findings": [
            {"level": "R3", "summary": "bad thing"}, {"level": "R1", "summary": "minor"}]}}
        (root / "findings.json").write_text(json.dumps(findings))

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def train_pr(self):
        record = {"train": "train/t", "head": self.fixture.head, "base": self.fixture.base,
                  "included": [{"pr": 9, "head": self.fixture.head, "issue": 7}]}
        return pull(self.fixture, number=20, headRefName="train/t",
                    body="Train\n\n<!-- train-record v1\n%s\n-->" % json.dumps(record))

    def invoke(self, records, *argv, project="project.json", recorded=None):
        out, err = StringIO(), StringIO()
        github = FakeGitHub(records)
        replacements = {"gh": github, "project_config_path": lambda: str(self.root / project),
                        "effective_project": lambda value: value}
        if recorded:
            replacements["recorded_contribution"] = recorded
        with (chdir(self.fixture.work), redirect_stdout(out), redirect_stderr(err),
              patch.dict(os.environ, {"PROCESS_STATE_DIR": str(self.root / "state")}),
              patch.dict(META["main"].__globals__, replacements)):
            code = META["main"](list(argv))
        return code, out.getvalue(), err.getvalue(), github

    def test_a_train_sums_its_members_and_drops_one_with_a_blocking_principal_finding(self):
        records = {9: pull(self.fixture), 20: self.train_pr()}
        code, out, err, _ = self.invoke(records, "--train", "20", "--json")
        meta = json.loads(out)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual((meta["train"], meta["prs"]), ("train/t", [{"pr": 9, "issue": 7, "head": self.fixture.head}]))
        self.assertEqual(meta["retained"], {"agentLines": 6, "humanLines": 6, "unattributedLines": 0, "totalLines": 12})
        self.assertEqual([agent["id"] for agent in meta["agents"]], ["developer-claude-code-opus", "reviewer-claude-code-sonnet",
                                                                      "unknown-agent-bot-unknown"])
        self.assertEqual(meta["totals"]["lines"], {"added": 11, "removed": 0})
        code, out, err, github = self.invoke(records, "--train", "20", "--write")
        self.assertEqual((code, out.strip(), err), (0, "pr-metadata: wrote #20's train-metadata block", ""))
        self.assertIn("<!-- train-metadata:\n", github.edits[0])
        code, out, err, _ = self.invoke(records, "--train", "20", "--json", "--security-findings", str(self.root / "findings.json"),
                                        project="high.json")
        member = json.loads(out)["prs"][0]
        self.assertEqual((code, err), (4, "pr-metadata: drop #9: bad thing\n"))
        self.assertEqual(member["security"], {"assessor": "codex:m", "verdict": "pass", "dropped": True,
                                               "findings": [{"level": "R3", "summary": "bad thing"}]})
        code, out, err, _ = self.invoke(records, "--train", "20", "--json", "--security-findings", str(self.root / "findings.json"))
        self.assertEqual((code, json.loads(out)["prs"][0]["security"]), (0, {"verdict": "not required"}))
        empty = self.train_pr()
        empty["body"] = "no listing"
        self.assertEqual(self.invoke({9: pull(self.fixture), 20: empty}, "--train", "20")[::2],
                         (2, "pr-metadata: #20's description lists no train PRs\n"))

    def test_a_notes_only_train_reuses_member_blocks_that_match_the_notes_at_the_train_head(self):
        code, out, _, _ = self.invoke({9: pull(self.fixture)}, "9", "--notes-only", "--json")
        meta = json.loads(out)
        meta["assessments"]["confidence"]["level"] = "C2"
        block = lambda value: "Lane: Standard\n<!-- pr-metadata:\n%s\n-->" % json.dumps(value)  # noqa: E731
        records = {9: pull(self.fixture, body=block(meta)), 20: self.train_pr()}
        code, out, err, _ = self.invoke(records, "--train", "20", "--notes-only", "--json")
        train = json.loads(out)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(train["retained"], meta["attribution"]["retained"])
        self.assertEqual([agent["id"] for agent in train["agents"]], [agent["id"] for agent in meta["agents"]])
        changed = json.loads(json.dumps(meta))
        changed["attribution"]["retained"]["agentLines"] = 99
        code, _, err, _ = self.invoke({9: pull(self.fixture, body=block(changed)), 20: self.train_pr()},
                                      "--train", "20", "--notes-only")
        self.assertEqual(code, 1)
        self.assertIn("#9's retained lines at the train head %s are" % self.fixture.head, err)
        code, _, err, _ = self.invoke({9: pull(self.fixture, body="none"), 20: self.train_pr()}, "--train", "20", "--notes-only")
        self.assertEqual((code, err), (1, "pr-metadata: #9 has no pr-metadata block\n"))
        code, _, err, _ = self.invoke({9: pull(self.fixture, body="<!-- pr-metadata:\nx\n-->"), 20: self.train_pr()},
                                      "--train", "20", "--notes-only")
        self.assertEqual((code, err), (1, "pr-metadata: #9: the pr-metadata block isn't JSON\n"))
        # A member is held to the compliance checks of its own --validate: unassessed confidence or an unattributed band.
        for section, key, said in (("assessments", "confidence", "assessments.confidence.level is unknown"),
                                   ("attribution", "contributionBand", "attribution.contributionBand is unknown")):
            weak = json.loads(json.dumps(meta))
            if section == "assessments":
                weak[section][key]["level"] = "unknown"
            else:
                weak[section][key] = "unknown"
            code, _, err, _ = self.invoke({9: pull(self.fixture, body=block(weak)), 20: self.train_pr()},
                                          "--train", "20", "--notes-only")
            self.assertEqual(code, 1)
            self.assertIn("#9's block is out of compliance", err)
            self.assertIn(said, err)
        for dropped in ("missing", None, "C9", ["C2"]):
            weak = json.loads(json.dumps(meta))
            if dropped == "missing":
                del weak["assessments"]["confidence"]["level"]
            else:
                weak["assessments"]["confidence"]["level"] = dropped
            code, _, err, _ = self.invoke({9: pull(self.fixture, body=block(weak)), 20: self.train_pr()},
                                          "--train", "20", "--notes-only")
            self.assertEqual(code, 1)
            self.assertIn("#9's block is out of compliance: assessments.confidence.level is", err)
        with self.subTest("a member's own edit of its agents is not carried into the train"):
            for edit, said in (("inflated", "agent developer-claude-code-opus commits"),
                               ("dropped", "missing agent developer-claude-code-opus"),
                               ("repeated", "duplicate agent developer-claude-code-opus")):
                forged = json.loads(json.dumps(meta))
                if edit == "inflated":
                    forged["agents"][0]["commits"] += 40
                elif edit == "dropped":
                    forged["agents"] = [a for a in forged["agents"] if a["id"] != "developer-claude-code-opus"]
                else:
                    forged["agents"].append(dict(forged["agents"][0]))
                code, _, err, _ = self.invoke({9: pull(self.fixture, body=block(forged)), 20: self.train_pr()},
                                              "--train", "20", "--notes-only")
                self.assertEqual(code, 1, edit)
                self.assertIn("#9's agents differ from the notes at the train head", err)
                self.assertIn(said, err)
        # Credit the notes do not show (an id they never name) is the member's own refusal; the train counts none of it.
        forged = json.loads(json.dumps(meta))
        forged["agents"].append(dict(forged["agents"][0], id="qa-forged", role="qa", commits=40))
        code, out, err, _ = self.invoke({9: pull(self.fixture, body=block(forged)), 20: self.train_pr()}, "--train", "20", "--notes-only", "--json")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(next(row["commits"] for row in json.loads(out)["agents"] if row["id"] == "qa-forged"), 0)
        meta["attribution"]["retained"] = dict.fromkeys(meta["attribution"]["retained"], 0)
        for entry in meta["agents"]:  # nothing attributed, so no note is owed for it
            entry.update(commits=0, lines={"added": 0, "removed": 0})
        merged = dict(pull(self.fixture, body=block(meta)))
        merged["body"] = merged["body"].replace('"agents": [', '"agents": ["skip", {"noid": 1}, ', 1)
        agents, retained = META["recorded_contribution"](merged, {self.fixture.head: "x"}, {}, META["settings_of"](PROJECT),
                                                         self.fixture.head, {})
        self.assertEqual((retained["totalLines"], len(agents)), (0, 3))
        self.assertEqual(sorted(next(iter(agents.values()))), sorted(["id", "role", "harness", "model", "sessions", "commits",
                                                                      "wallSeconds", "activeSeconds", "tokens", "lines"]))

    def ghost_member(self, **counts):
        code, out, _, _ = self.invoke({9: pull(self.fixture)}, "9", "--notes-only", "--json")
        meta = json.loads(out)
        meta["assessments"]["confidence"]["level"] = "C2"
        ghost = {"id": "ghost", "role": "developer", "harness": "codex", "model": "m1", "sessions": [], "commits": 0,
                 "wallSeconds": None, "activeSeconds": None, "tokens": None, "lines": {"added": 0, "removed": 0}}
        lines = counts.pop("lines", {})
        ghost.update(counts)
        ghost["lines"] = dict(ghost["lines"], **lines)
        meta["agents"].append(ghost)
        return pull(self.fixture, body="Lane: Standard\n<!-- pr-metadata:\n%s\n-->" % json.dumps(meta))

    def test_a_member_with_an_unmeasured_agent_of_negative_counts_is_refused_by_its_own_validation_not_by_the_train(self):
        member = self.ghost_member(commits=-5, lines={"added": -3})
        code, out, _, _ = self.invoke({9: member}, "9", "--notes-only", "--validate")
        self.assertEqual(code, 1)
        self.assertIn("- agent \"ghost\" has a count that is negative or not a whole number", out)
        # The wording has an owner: the member is returned to the author of its description, and a train goes on without it.
        from kit.runtime import metadata_owners
        line = next(row[2:] for row in out.splitlines() if row.startswith("- ") and "has a count" in row)
        self.assertEqual(metadata_owners.kind(line), ("agent-count-invalid", "drop"))
        # Should such a member reach a train build, its counts are no credit and nothing is added to the train.
        code, out, err, _ = self.invoke({9: member, 20: self.train_pr()}, "--train", "20", "--notes-only", "--json")
        self.assertEqual((code, err), (0, ""))
        ghost = next(row for row in json.loads(out)["agents"] if row["id"] == "ghost")
        self.assertEqual((ghost["commits"], ghost["lines"]), (0, {"added": 0, "removed": 0}))

    def test_a_null_count_of_an_unmeasured_agent_is_a_zero_everywhere(self):
        member = self.ghost_member(commits=None, lines={"added": None, "removed": None})
        code, out, _, _ = self.invoke({9: member}, "9", "--notes-only", "--validate")
        self.assertNotIn("has a count", out)
        code, out, err, _ = self.invoke({9: member, 20: self.train_pr()}, "--train", "20", "--notes-only", "--json")
        self.assertEqual((code, err), (0, ""))
        ghost = next(row for row in json.loads(out)["agents"] if row["id"] == "ghost")
        self.assertEqual((ghost["commits"], ghost["lines"]), (0, {"added": 0, "removed": 0}))

    def test_two_train_members_naming_one_agent_id_under_different_identities_never_stop_the_train(self):
        record = {"train": "train/t", "head": self.fixture.head, "base": self.fixture.base,
                  "included": [{"pr": 9, "head": self.fixture.head, "issue": 7},
                               {"pr": 10, "head": self.fixture.head, "issue": 8}]}
        train = pull(self.fixture, number=20, headRefName="train/t",
                     body="Train\n\n<!-- train-record v1\n%s\n-->" % json.dumps(record))
        agent = lambda model, commits: {"id": "ghost", "role": "developer", "harness": "codex", "model": model,  # noqa: E731
                                        "sessions": [], "commits": commits, "wallSeconds": None, "activeSeconds": None,
                                        "tokens": None, "lines": {"added": commits, "removed": 0}}
        zero = {"agentLines": 0, "humanLines": 0, "unattributedLines": 0, "totalLines": 0}
        for first, second in ((agent("m1", 0), agent("m2", 4)), (agent("m2", 4), agent("m1", 0)), (agent("m1", 0), agent("m2", 0))):
            given = iter([({"ghost": first}, zero), ({"ghost": second}, zero)])
            code, out, err, _ = self.invoke({9: pull(self.fixture), 10: pull(self.fixture, number=10), 20: train},
                                            "--train", "20", "--notes-only", "--json", recorded=lambda *a: next(given))
            self.assertEqual((code, err), (0, ""))
            merged = next(row for row in json.loads(out)["agents"] if row["id"] == "ghost")
            self.assertEqual(merged["commits"], 4 if 4 in (first["commits"], second["commits"]) else 0)
            # The identity is the one that is credited with the commits; with none, the first member's.
            self.assertEqual(merged["model"], "m2" if merged["commits"] else "m1")

    def test_an_enforced_train_member_must_record_a_band_of_the_rubric(self):
        code, out, _, _ = self.invoke({9: pull(self.fixture)}, "9", "--notes-only", "--json")
        member = json.loads(out)
        member["assessments"]["confidence"]["level"] = "C2"
        block = lambda value: "Lane: Standard\n<!-- pr-metadata:\n%s\n-->" % json.dumps(value)  # noqa: E731
        other = "50-74%" if member["attribution"]["contributionBand"] != "50-74%" else "25-49%"
        for project, dropped, refused in (("enforced.json", other, True), ("project.json", other, False), ("enforced.json", "missing", True), ("enforced.json", None, True),
                                          ("enforced.json", "99%", True), ("enforced.json", ["0%"], True),
                                          ("enforced.json", "unknown", True), ("project.json", "missing", False),
                                          ("project.json", None, False)):
            weak = json.loads(json.dumps(member))
            if dropped == "missing":
                del weak["attribution"]["contributionBand"]
            else:
                weak["attribution"]["contributionBand"] = dropped
            code, _, err, _ = self.invoke({9: pull(self.fixture, body=block(weak)), 20: self.train_pr()},
                                          "--train", "20", "--notes-only", project=project)
            with self.subTest(project=project, band=dropped):
                self.assertEqual(code, 1 if refused else 0, err)
                if refused:
                    self.assertIn("#9's block is out of compliance: attribution.contributionBand", err)


class PrMetadataLaneAndReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.fixture = Fixture(cls.folder.name)
        cls.settings = META["settings_of"](dict(PROJECT, prMetadata=dict(PROJECT["prMetadata"], agentAuthors=["agent-bot*"])))

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def call(self, name, *args, github=None):
        with chdir(self.fixture.work), patch.dict(META[name].__globals__, {"gh": github or FakeGitHub({})}):
            return META[name](*args)

    def test_the_lane_comes_from_the_body_then_the_task_then_the_lowest_commit_lane(self):
        pr = pull(self.fixture)
        self.assertEqual(self.call("lane_of", pr, self.fixture.head, "main"), ("Standard", "pr-body"))
        no_body = pull(self.fixture, body="nothing")
        self.assertEqual(self.call("lane_of", no_body, self.fixture.head, "main"), ("Standard", "task-issue"))
        bare = pull(self.fixture, body="nothing", closingIssuesReferences={"nodes": [{"number": 7, "body": "no lane"}]})
        self.assertEqual(self.call("lane_of", bare, self.fixture.head, "main"), ("Standard", "commits"))
        rank = META["lane_rank"]
        self.assertEqual((rank("Trivial"), rank("High"), rank("nope")), (0, 2, -1))
        merged = pull(self.fixture, body="nothing", state="MERGED", mergeCommit={"oid": self.fixture.head},
                      closingIssuesReferences={"nodes": []})
        self.assertEqual(self.call("lane_of", merged, self.fixture.head, "main")[0], None)

    def test_an_intermediate_review_needs_a_head_marker_and_a_human_approval_needs_the_label(self):
        head = self.fixture.head
        marker = '<!-- security-review: {"level": "intermediate", "assessor": "codex:m", "verdict": "pass"} -->'
        bad = ["<!-- security-review: nope -->", '<!-- security-review: {"level": "final", "verdict": "pass"} -->',
               '<!-- security-review: {"level": "intermediate", "verdict": "maybe"} -->']
        reviews = [{"state": "COMMENTED", "commit": {"oid": head}, "body": "\n".join(bad + [marker]), "databaseId": None},
                   {"state": "COMMENTED", "commit": {"oid": "f" * 40}, "body": marker}, {"state": "APPROVED", "commit": {"oid": head}}]
        pr = pull(self.fixture, reviews={"nodes": reviews})
        found, ignored = self.call("intermediate_review", pr, head, self.settings)
        self.assertEqual((found, ignored), ({"verdict": "not run", "assessor": None},
                                             [{"assessor": "codex:m", "verdict": "pass", "head": head}]))
        self.assertEqual(self.call("intermediate_review", pull(self.fixture), head, self.settings)[1], [])
        approved = lambda **changes: pull(self.fixture, labels={"nodes": [{"name": "security-reviewed"}]},  # noqa: E731
                                          reviews={"nodes": [dict({"state": "APPROVED", "commit": {"oid": head},
                                                                   "author": {"login": "Owner", "__typename": "User"},
                                                                   "submittedAt": "2026-12-01T10:00:00Z", "databaseId": 1},
                                                                  **changes)]})
        self.assertTrue(self.call("human_approval", approved(), self.settings))
        for change in (dict(state="CHANGES_REQUESTED"), dict(commit={"oid": "f" * 40}), dict(author={"login": "other", "__typename": "User"}),
                       dict(author={"login": "Owner", "__typename": "Bot"}), dict(author={"login": "agent-bot", "__typename": "User"})):
            with self.subTest(change=change):
                self.assertFalse(self.call("human_approval", approved(**change), self.settings))
        self.assertFalse(self.call("human_approval", pull(self.fixture), self.settings))
        later = approved()
        later["reviews"]["nodes"].append(dict(later["reviews"]["nodes"][0], state="DISMISSED", submittedAt="2026-12-02T10:00:00Z"))
        self.assertFalse(self.call("human_approval", later, self.settings))
        high = pull(self.fixture, body="Lane: High", labels={"nodes": [{"name": "security-reviewed"}]},
                    reviews=approved()["reviews"])
        evaluated = self.call("evaluate", "example/project", high, "main", {}, self.settings)
        self.assertEqual((evaluated["lane"], evaluated["confidence"]["securityReview"],
                          evaluated["confidence"]["intermediate"]["verdict"]), ("High", "completed", "not run"))
