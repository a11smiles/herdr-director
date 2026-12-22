from pathlib import Path
import json
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
    META = runpy.run_path(str(Path(settings.__file__).resolve().parents[1] / "scripts/pr-metadata.py"))

HEAD = "a" * 40
BASE_SETTINGS = dict(enforceAttribution=False, agentAuthors=["agent-bot*"], excludePaths=["docs/**"],
                     squash={"minShare": 0.8, "minLines": 200}, securityApprovers=["owner"], riskRules=[],
                     requiredChecks=[], security=dict(META["SECURITY_DEFAULTS"]), streamDomains={}, repository={},
                     trainPrefix=None)


def patched(function, **names):
    return patch.dict(META[function].__globals__, names)


class PrMetadataArgumentTests(unittest.TestCase):
    def test_arguments_accept_the_documented_forms_and_refuse_every_bad_combination(self):
        arguments, usage = META["arguments"], META["USAGE"]
        self.assertEqual(arguments(["12"]), dict(number=12, train=False, flags=set(), findings=None, expected=None,
                                                 assess=None))
        parsed = arguments(["--train", "12", "--write", "--json", "--expected-head", HEAD, "--security-findings", "f.json"])
        self.assertEqual((parsed["train"], parsed["flags"], parsed["findings"], parsed["expected"]),
                         (True, {"--write", "--json"}, "f.json", HEAD))
        self.assertEqual(arguments(["3", "--notes-only", "--check"])["flags"], {"--notes-only", "--check"})
        self.assertEqual(arguments(["3", "--validate"])["flags"], {"--validate"})
        refused = ([], ["x"], ["0"], ["12345678901"], ["--train"], ["1", "--bogus"], ["1", "--write", "--write"],
                   ["1", "--expected-head"], ["1", "--expected-head", "abc"], ["1", "--expected-head", HEAD, "--expected-head", HEAD],
                   ["1", "--check"], ["1", "--check", "--notes-only", "--write"], ["--train", "1", "--notes-only", "--check"],
                   ["1", "--evidence", "--validate"], ["1", "--evidence", "--write"], ["--train", "1", "--validate"],
                   ["1", "--security-findings", "f"])
        for argv in refused:
            with self.subTest(argv=argv):
                with self.assertRaises(META["BadInput"]):
                    arguments(argv)
        with self.assertRaisesRegex(META["BadInput"], "full PR head"):
            arguments(["1", "--expected-head", "abc"])
        self.assertTrue(usage.startswith("usage: pr-metadata"))

    def test_project_settings_get_their_defaults_and_every_malformed_value_is_refused(self):
        settings_of = META["settings_of"]
        found = settings_of({"productOwnerLogin": "owner", "repository": {"slug": "o/n"}, "train": {"branchPrefix": "train/"},
                             "prMetadata": {"agentAuthors": ["bot*"], "squash": {"minLines": 5},
                                            "security": {"intermediateModel": "m", "blockAtLevel": "R2"},
                                            "streamDomains": {"stream:a": ["tests"]},
                                            "riskRules": [{"paths": ["a/**"], "domains": ["tests"], "minLevel": "R1"}],
                                            "requiredChecks": [{"name": "n", "label": "l", "kind": "static", "source": "qa-row"}]}})
        self.assertEqual((found["securityApprovers"], found["agentAuthors"], found["squash"], found["trainPrefix"]),
                         (["owner"], ["bot*"], {"minShare": 0.8, "minLines": 5}, "train/"))
        self.assertEqual(found["security"], dict(META["SECURITY_DEFAULTS"], intermediateModel="m", blockAtLevel="R2"))
        self.assertEqual(found["streamDomains"], {"stream:a": ["tests"]})
        self.assertEqual(settings_of({})["securityApprovers"], [])
        bad = [{"prMetadata": []}, {"prMetadata": {"enforceAttribution": "yes"}}, {"prMetadata": {"squash": {"minShare": "x"}}},
               {"prMetadata": {"security": {"recordAtLevel": "R9"}}}, {"prMetadata": {"security": {"other": "R1"}}},
               {"prMetadata": {"security": {"intermediateModel": ""}}}, {"prMetadata": {"agentAuthors": [1]}},
               {"prMetadata": {"requiredChecks": [{"name": "n"}]}}, {"prMetadata": {"requiredChecks": "x"}},
               {"prMetadata": {"requiredChecks": [{"name": "n", "label": "l", "kind": "static", "source": "command"}]}},
               {"prMetadata": {"requiredChecks": [{"name": "n", "label": "l", "kind": "static", "source": "qa-row",
                                                   "workflow": "x.yml"}]}},
               {"prMetadata": {"riskRules": [{"paths": ["a"], "domains": ["nope"], "minLevel": "R1"}]}},
               {"prMetadata": {"riskRules": "x"}}, {"prMetadata": {"streamDomains": {"bad": []}}},
               {"prMetadata": {"streamDomains": []}}, {"train": {"branchPrefix": " "}},
               {"stageTargets": {"security": {"harness": "other"}}}]
        for data in bad:
            with self.subTest(data=data):
                with self.assertRaises(ValueError):
                    settings_of(data)
        workflow = {"name": "CI", "label": "CI", "kind": "static", "source": "check-run", "workflow": ".github/workflows/ci.yml"}
        self.assertEqual(settings_of({"prMetadata": {"requiredChecks": [workflow]}})["requiredChecks"], [workflow])
        pinned = settings_of({"stageTargets": {"security": {"harness": "codex", "model": "gpt"}}})
        self.assertEqual((pinned["securityHarness"], pinned["security"]["intermediateModel"]), ("codex", "gpt"))

    def test_the_project_file_gives_the_repository_branch_and_settings_or_a_bad_input(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "project.json"

            def read(data):
                path.write_text(data if isinstance(data, str) else json.dumps(data))
                with patched("project", project_config_path=lambda: str(path), effective_project=lambda value: value):
                    return META["project"]()
            slug, branch, found = read({"repository": {"slug": "o/n", "defaultBranch": "trunk"}})
            self.assertEqual((slug, branch, found["excludePaths"]), ("o/n", "trunk", []))
            self.assertEqual(read({"repository": {"slug": "o/n"}})[1], "main")
            for data in ("{", {"repository": {}}, {"repository": {"slug": "bad slug"}},
                         {"repository": {"slug": "o/n", "defaultBranch": ""}},
                         {"repository": {"slug": "o/n"}, "prMetadata": []}):
                with self.subTest(data=data), self.assertRaisesRegex(META["BadInput"], "can't read project.json"):
                    read(data)
            with patched("project", project_config_path=lambda: str(path) + ".missing"):
                with self.assertRaises(META["BadInput"]):
                    META["project"]()


class PrMetadataPathTests(unittest.TestCase):
    def test_globs_match_paths_with_double_star_folders_that_may_be_empty(self):
        matches, any_match, agent_author = META["matches"], META["any_match"], META["agent_author"]
        for path, pattern, expected in (("a/b.py", "a/*.py", True), ("a/x/b.py", "a/**/b.py", True),
                                        ("a/b.py", "a/**/b.py", True), ("b.py", "**/b.py", True),
                                        ("a/b.py", "c/**", False), ("a/b.py", "**/x/**/b.py", False)):
            with self.subTest(path=path, pattern=pattern):
                self.assertIs(matches(path, pattern), expected)
        self.assertTrue(any_match("docs/a.md", ["src/**", "docs/**"]))
        self.assertFalse(any_match("docs/a.md", []))
        self.assertTrue(agent_author("Agent-Bot <x@y>", ["agent-bot*"]))
        self.assertFalse(agent_author("Human <x@y>", ["agent-bot*"]))

    def test_git_diff_paths_are_unquoted_the_way_git_prints_them(self):
        unquote = META["unquote"]
        for text, expected in (("plain.py", "plain.py"), ('"a\\tb\\n\\"q\\"\\\\"', 'a\tb\n"q"\\'),
                               ('"\\303\\251.txt"', "é.txt"), ('"café"', "café"), ('"', '"'),
                               ('"tail\\"', "tail\\"), ('"\\z"', "z"), ('"\\a\\b\\f\\r\\v"', "\a\b\f\r\v")):
            with self.subTest(text=text):
                self.assertEqual(unquote(text), expected)

    def test_risk_floor_domains_and_their_sources_follow_the_rules_and_stream_labels(self):
        rules = [{"paths": ["src/**"], "domains": ["business-logic"], "minLevel": "R1"},
                 {"paths": ["auth/**"], "domains": ["authentication", "business-logic"], "minLevel": "R3"},
                 {"paths": ["tests/**"], "domains": ["tests"], "minLevel": "R0"}]
        config = dict(BASE_SETTINGS, riskRules=rules, streamDomains={"stream:ops": ["observability"], "stream:x": ["tests"]})
        floor, domains, matched = META["risk_floor"](["src/a.py", "tests/t.py", "other"], config)
        self.assertEqual((floor, domains), ("R1", ["business-logic", "tests"]))
        self.assertEqual([m["files"] for m in matched], [["src/a.py"], ["tests/t.py"]])
        self.assertEqual(META["risk_floor"](["auth/x"], config)[:2], ("R3", ["authentication", "business-logic"]))
        self.assertEqual(META["risk_floor"](["z"], config), ("R0", [], []))
        pr = {"closingIssuesReferences": {"nodes": [{"labels": {"nodes": [{"name": "stream:ops"}, {"name": "area:x"}]}},
                                                   {"labels": None}, "bad"]}}
        streams = META["stream_domains"](pr, config)
        self.assertEqual(streams, {"stream:ops": ["observability"]})
        self.assertEqual(META["domain_sources"](matched, streams),
                         {"business-logic": ["src/**"], "observability": ["stream:ops"], "tests": ["tests/**"]})
        self.assertEqual(META["nodes"]({"a": {"nodes": [{"x": 1}, 2, None]}}, "a"), [{"x": 1}])
        self.assertEqual((META["nodes"]({"a": []}, "a"), META["nodes"]({}, "a")), ([], []))


class PrMetadataAttributionMathTests(unittest.TestCase):
    def test_the_band_is_the_agent_share_floored_into_its_named_range(self):
        band = META["band"]
        table = [((0, 0, True), "unknown"), ((5, 5, False), "unknown"), ((0, 4, True), "0%"), ((4, 0, True), "100%"),
                 ((1, 9, True), "1-24%"), ((1, 3, True), "25-49%"), ((1, 1, True), "50-74%"), ((3, 1, True), "75-99%"),
                 ((24, 76, True), "1-24%"), ((25, 75, True), "25-49%"), ((50, 50, True), "50-74%"), ((75, 25, True), "75-99%")]
        for args, expected in table:
            with self.subTest(args=args):
                self.assertEqual(band(*args), expected)
        self.assertEqual(META["slug_id"]("Dev Role/Claude Code"), "dev-role-claude-code")
        self.assertEqual(META["agent_id"]({"agent": {"role": "Developer", "harness": "claude-code", "model": "Opus 4.1"}}),
                         "developer-claude-code-opus-4.1")
        self.assertEqual(META["agent_id"]({"agent": {}}), "unknown-unknown-unknown")

    def test_blamed_lines_are_retained_by_commit_with_the_band_computed_only_with_a_signal(self):
        retained_from = META["retained_from"]
        counts = {"a.py": {"c1": 3, "c2": 2, "other": 9}, "b.py": {"c2": 4}, "empty.py": {"other": 1}}
        retained, files, by_commit, counted = retained_from(counts, {"c1", "c2"}, {"c2"}, False)
        self.assertEqual(retained, dict(agentLines=6, humanLines=3, unattributedLines=0, totalLines=9))
        self.assertEqual(files, {"a.py": dict(agentLines=2, humanLines=3, unattributedLines=0),
                                 "b.py": dict(agentLines=4, humanLines=0, unattributedLines=0)})
        self.assertEqual((by_commit, counted), ({"c1": 3, "c2": 6}, True))
        silent = retained_from(counts, {"c1", "c2"}, set(), False)
        self.assertEqual((silent[0]["unattributedLines"], silent[0]["humanLines"], silent[3]), (9, 0, False))
        enforced = retained_from(counts, {"c1", "c2"}, set(), True)
        self.assertEqual((enforced[0]["humanLines"], enforced[0]["unattributedLines"], enforced[3]), (9, 0, True))

    def test_ledger_tokens_and_times_add_with_missing_values_kept_missing(self):
        add, add_tokens = META["add"], META["add_tokens"]
        self.assertEqual((add(None, None), add(None, 2), add(1, None), add(1, 2)), (None, 2, 1, 3))
        self.assertEqual(add_tokens({"input": 1}, None), {"input": 1})
        self.assertEqual(add_tokens(None, {"input": 2, "output": 3}),
                         {"input": 2, "cachedInput": 0, "cacheWrite": 0, "output": 3, "reasoning": 0})
        self.assertEqual(add_tokens({"input": 1, "output": None}, {"input": 2})["input"], 3)

    def test_the_ledger_rows_of_a_sessions_days_are_read_from_the_state_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            ledger = Path(folder) / "ledger"
            ledger.mkdir()
            rows = [{"harness": "codex", "session": "s1", "wallSeconds": 5}, {"harness": "codex", "session": "other"}]
            (ledger / "2026-12-01.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n")
            (ledger / "2026-12-09.jsonl").write_text(json.dumps(rows[0]) + "\n")
            (ledger / "notes.txt").write_text("x")
            (ledger / "bad.jsonl").write_text(json.dumps(rows[0]))
            with patch.dict("os.environ", {"PROCESS_STATE_DIR": folder}):
                self.assertEqual(META["ledger_rows"]({("codex", "s1")}, "2026-12-01", "2026-12-05"), [rows[0]])
                self.assertEqual(len(META["ledger_rows"]({("codex", "s1")}, "2026-12-01", "2026-12-31")), 2)
            with patch.dict("os.environ", {"PROCESS_STATE_DIR": folder + "/none"}):
                self.assertEqual(META["ledger_rows"]({("codex", "s1")}, "2026-12-01", "2026-12-31"), [])

    def test_agents_are_grouped_by_role_harness_and_model_with_ledger_or_note_times(self):
        def entry(session, commit_time, active=None, added=3):
            return {"agent": {"role": "developer", "harness": "codex", "model": "m"},
                    "session": {"id": session, "started": "2026-12-01T09:00:00Z", "activeSecondsAtCommit": active},
                    "recordedAt": commit_time, "lines": {"added": added, "removed": 1}}
        found = {"c1": entry("s1", "2026-12-01T10:00:00Z", 60), "c2": entry("s1", "2026-12-01T11:00:00Z", 90),
                 "c3": entry("s2", "2026-12-01T12:00:00Z", 30), "c4": {"agent": {"role": "reviewer"}}}
        agents = META["agents_of"](["c1", "c2", "c3", "c4", "none"], found, ledger=False)
        developer = agents["developer-codex-m"]
        self.assertEqual((developer["sessions"], developer["commits"], developer["lines"], developer["activeSeconds"],
                          developer["wallSeconds"], developer["tokens"], developer["harness"]),
                         (["s1", "s2"], 3, {"added": 9, "removed": 3}, 120, None, None, "Codex"))
        self.assertEqual(agents["reviewer-unknown-unknown"]["activeSeconds"], None)
        with tempfile.TemporaryDirectory() as folder:
            ledger = Path(folder) / "ledger"
            ledger.mkdir()
            row = {"harness": "codex", "session": "s1", "wallSeconds": 100, "activeSeconds": 40,
                   "tokens": {"input": 7}}
            (ledger / "2026-12-01.jsonl").write_text(json.dumps(row) + "\n")
            with patch.dict("os.environ", {"PROCESS_STATE_DIR": folder}):
                measured = META["agents_of"](["c1"], found)["developer-codex-m"]
            self.assertEqual((measured["wallSeconds"], measured["activeSeconds"], measured["tokens"]["input"]), (100, 40, 7))
        self.assertEqual(META["agents_of"](["c1"], {}), {})


class PrMetadataBlockTests(unittest.TestCase):
    def test_a_description_block_is_found_replaced_or_appended_and_a_bad_one_is_refused(self):
        blocks, render, replace = META["blocks"], META["render"], META["replace_block"]
        pattern = META["PR_BLOCK"]
        text = render("pr-metadata:", {"a": 1})
        self.assertEqual(text, '<!-- pr-metadata:\n{\n  "a": 1\n}\n-->')
        match, value = blocks("intro\n" + text + "\nrest", pattern, "pr-metadata")
        self.assertEqual(value, {"a": 1})
        self.assertEqual(replace("intro\n" + text + "\nrest", match, "NEW"), "intro\nNEW\nrest")
        self.assertEqual(blocks("none", pattern, "pr-metadata"), (None, None))
        self.assertEqual(replace("body\n\n", None, "NEW"), "body\n\nNEW\n")
        self.assertEqual(replace("", None, "NEW"), "NEW\n")
        for body, message in ((text + text, "has 2 pr-metadata blocks"), ("<!-- pr-metadata:\nnope\n-->", "isn't JSON"),
                              ("<!-- pr-metadata:\n[1]\n-->", "isn't a JSON object")):
            with self.subTest(message=message), self.assertRaisesRegex(META["BadInput"], message):
                blocks(body, pattern, "pr-metadata")

    def test_recorded_agents_merge_with_computed_ones_and_notes_only_keeps_recorded_times(self):
        merge = META["merge_agents"]
        computed = {"a": {"id": "a", "commits": 2, "wallSeconds": None, "activeSeconds": 5, "tokens": None, "sessions": ["s"],
                          "lines": {"added": 1, "removed": 0}},
                    "z": {"id": "z", "commits": 1}}
        existing = [{"id": "a", "wallSeconds": 10, "activeSeconds": 20, "tokens": {"input": 1}, "note": "keep"},
                    {"id": "gone", "commits": 3, "sessions": ["x"], "lines": {"added": 4, "removed": 0}},
                    {"id": "human", "role": "owner"}, "junk"]
        plain = merge(existing, computed)
        self.assertEqual(plain[0], dict(computed["a"], note="keep", tokens=None))
        # An entry the notes credit nothing to loses its counts, sessions, time and tokens in either mode (it was kept as it stood).
        self.assertEqual(plain[1], dict(existing[1], sessions=[], commits=0, lines={"added": 0, "removed": 0}))
        self.assertEqual(plain[2:4], existing[2:])
        self.assertEqual(plain[4], computed["z"])
        kept = merge(existing, computed, keep_recorded=True)
        self.assertEqual((kept[0]["wallSeconds"], kept[0]["activeSeconds"], kept[0]["tokens"]), (10, 20, {"input": 1}))
        self.assertEqual(kept[1], dict(existing[1], sessions=[], commits=0, lines={"added": 0, "removed": 0}))
        self.assertEqual(kept[2], existing[2])
        self.assertEqual(merge(None, computed), [computed["a"], computed["z"]])
        self.assertTrue(META["attributed"]({"lines": {"removed": 1}}))
        self.assertFalse(META["attributed"]({"commits": True, "lines": 3}))

    def test_assessments_and_staleness_follow_what_the_notes_say(self):
        confidence = {"basis": ["Lint passed"], "limitations": ["Unit failed"], "phrases": {"Old not run"},
                      "securityReview": "completed"}
        meta = {"assessments": {"confidence": {"limitations": ["Old not run", "keep me", "Unit failed"], "assessor": "x"},
                                "risk": "bad"}}
        META["merge_assessments"](meta, {"confidence": confidence, "domains": ["tests"]})
        self.assertEqual(meta["assessments"]["confidence"], {"limitations": ["Unit failed", "keep me"], "assessor": "x",
                                                            "basis": ["Lint passed"]})
        self.assertEqual(meta["assessments"]["risk"], {"domains": ["tests"], "securityReview": "completed"})
        attribution = {key: key for key in META["ATTRIBUTION_KEYS"]}
        agents = {"a": {key: key for key in META["DERIVED"]}, "b": {key: key for key in META["DERIVED"]}}
        meta = {"attribution": dict(attribution, basis="old"),
                "agents": [dict(agents["a"], model="other", id="a", commits=1), {"id": "c", "commits": 2}, {"id": "d"}, "x"]}
        self.assertEqual(META["differences"](meta, agents, attribution),
                         ["attribution basis", "missing agent b", "obsolete agent c", "agent a model", "agent a commits"])
        self.assertEqual(META["differences"]({}, {}, attribution), ["attribution " + key for key in attribution])

    def test_train_listings_and_security_findings_files_are_read_or_refused(self):
        record = '<!-- train-record v1\n{"included": [{"pr": 4, "head": "%s", "issue": 9}, {"pr": "x"}, 5]}\n-->' % HEAD
        self.assertEqual(META["train_prs"](record), [(4, HEAD, 9)])
        self.assertEqual(META["train_prs"]("- #7 — `abcdef1`\n- #8 — " + HEAD + "\ntext\n- #9 — zz"),
                         [(7, "abcdef1", None), (8, HEAD, None)])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "findings.json"
            good = {"4": {"assessor": "codex:m", "verdict": "pass", "findings": [{"level": "R2", "summary": "s"}]}}
            path.write_text(json.dumps(good))
            self.assertEqual(META["read_findings"](str(path)), good)
            for bad in ("{", "[]", json.dumps({"x": good["4"]}), json.dumps({"4": dict(good["4"], verdict="maybe")}),
                        json.dumps({"4": dict(good["4"], findings=[{"level": "R9", "summary": "s"}])}),
                        json.dumps({"4": dict(good["4"], assessor="")})):
                path.write_text(bad)
                with self.subTest(bad=bad), self.assertRaises(META["BadInput"]):
                    META["read_findings"](str(path))
            with self.assertRaisesRegex(META["BadInput"], "can't read the security findings"):
                META["read_findings"](str(path) + ".none")


class PrMetadataValidationTests(unittest.TestCase):
    def computed(self, **changes):
        base = {"domains": ["tests"], "floor": "R1", "lane": "Standard", "bodyLanes": ["Lane: Standard"], "number": 9,
                "attribution": {"contributionBand": "50-74%"},
                "confidence": {"ceiling": "C2", "securityReview": "not-performed"}}
        base.update(changes)
        return base

    def value(self, **changes):
        base = {"schemaVersion": 1, "agents": [{"id": "dev-1"}],
                "attribution": {"contributionBand": "50-74%", "contributionScope": "s", "basis": "b", "limitations": "l"},
                "assessments": {"confidence": {"level": "C2", "assessor": "dev-1", "basis": [], "limitations": []},
                                "risk": {"level": "R1", "assessor": "human:@owner", "domains": ["tests"],
                                         "rationale": "r", "securityReview": "not-performed"}}}
        base.update(changes)
        return base

    def test_a_valid_block_has_no_failures_and_each_rubric_breach_is_named(self):
        failures = META["block_failures"]
        self.assertEqual(failures(self.value(), self.computed(), BASE_SETTINGS), ([], []))
        value = self.value(schemaVersion=2)
        value["assessments"]["risk"].update(level="R9", domains=["tests", "nope", "ci-cd"], securityReview="maybe")
        value["assessments"]["confidence"].update(level="C9", assessor="nobody")
        del value["attribution"]["basis"]
        found, warnings = failures(value, self.computed(domains=["tests", "api-contract"]), BASE_SETTINGS)
        self.assertEqual(warnings, [])
        for text in ("schemaVersion is 2, not 1", "the key attribution.basis is missing",
                     'assessments.confidence.level is "C9", not one of', 'assessments.risk.level is "R9", not one of',
                     'securityReview is "maybe", not one of',
                     'assessments.risk.domains has "nope", which isn\'t in the domain vocabulary',
                     "lacks the computed domain api-contract", 'has the extra domain "ci-cd"',
                     'assessments.confidence.assessor "nobody" is neither an agents[].id nor human:@<handle>'):
            self.assertTrue(any(text in item for item in found), text)
        twice = self.value(agents=[{"id": "dev-1"}, {"id": "dev-1", "role": "other"}])
        self.assertEqual(failures(twice, self.computed(), BASE_SETTINGS)[0],
                         ['agents has 2 entries with the id "dev-1"; an id names one agent'])

    def test_risk_confidence_attribution_and_review_are_checked_against_the_computed_evidence(self):
        failures = META["block_failures"]
        high = dict(BASE_SETTINGS, enforceAttribution=True)
        value = self.value()
        value["assessments"]["risk"]["level"] = "R0"
        value["assessments"]["confidence"]["level"] = "C3"
        value["attribution"]["contributionBand"] = "100%"
        found, _ = failures(value, self.computed(floor="R3"), high)
        for text in ("assessments.risk.level R0 is below the floor R3", "confidence.level C3 is above the ceiling C2",
                     'attribution.contributionBand "100%" differs from the computed 50-74%',
                     "assessments.risk.level R3 needs a completed security review; securityReview is not-performed"):
            self.assertTrue(any(text in item for item in found), text)
        unknown = self.computed(confidence={"ceiling": "unknown", "securityReview": "completed"})
        found, warnings = failures(self.value(), unknown, BASE_SETTINGS)
        self.assertEqual((found, len(warnings)), ([], 1))
        completed = self.value()
        completed["assessments"]["risk"]["securityReview"] = "completed"
        self.assertEqual(failures(completed, self.computed(floor="R3"), BASE_SETTINGS)[0][-1:],
                         ["assessments.risk.level R3 needs a completed security review; securityReview is not-performed"])
        found, _ = failures(self.value(), self.computed(lane="High", bodyLanes=["Lane: High"]), BASE_SETTINGS)
        self.assertEqual(found, ["the High lane needs a completed security review; securityReview is not-performed"])
        found, _ = failures(self.value(), self.computed(lane="Trivial", bodyLanes=["Lane: Trivial"]), BASE_SETTINGS)
        self.assertEqual(len(found), 1)
        self.assertIn("lane Trivial is below Standard", found[0])


if __name__ == "__main__":
    unittest.main()
