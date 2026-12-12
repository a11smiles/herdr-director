"""Text checks on the prompt files of Codex's three scheduled jobs (#2456) and the files they point at.

Each rule is stated in one file: the entry points in .process/adapters/codex/ hold no rule, only the date line, the
agent they declare, the files they read in order and the procedure they follow; the reviewer role and the merge train
workflow hold the generic procedure and name no project value; .process/project/reviewer.md and
.process/project/train.md hold the project's values and no procedure. The Merged status, the retired summary issue, the
retired stacking rules, the train-merge exception and every reference to a retired file are checked too. Reads files
only; runs nothing.

Usage: python3 -I -B run_codex_scheduled_prompts.py

Sources: #2456, its criteria, the rulings comment, the three source prompts and the agreed file layout (the product
owner, received by 12:49, 12:22, 12:40, 12:50 and 12:54 EST on 2026-11-24). The checks kept from the retired
run_codex_full_matrix.py (the only run of the whole matrix, never revert, the culprit set Not Ready) come from #1761 and
#2303.
"""
import json
import os
import re
import sys
import unittest

here = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True
KIT = os.path.realpath(os.path.join(here, "..", ".."))  # the .process folder
REPO = os.path.dirname(KIT)
CODEX = os.path.join(KIT, "adapters", "codex")
ROLE = os.path.join(KIT, "roles", "reviewer.md")
WORKFLOW = os.path.join(KIT, "workflows", "merge-train.md")
PROJECT_REVIEWER = os.path.join(KIT, "project", "reviewer.md")
PROJECT_TRAIN = os.path.join(KIT, "project", "train.md")
BRANCHING = os.path.join(KIT, "workflows", "branching-and-queue.md")
DATE_LINE = "`date '+%H:%M:%S %Z'` alone"
LINK = re.compile(r"\[[^\]]+\]\(([^)#\s]+)(#[^)\s]*)?\)")
NUMBERED = re.compile(r"^[ \t]{0,3}\d+\.[ \t]+(.*)$", re.M)
# The entry points: the agent each declares, the files it reads in order (relative to its folder) and its follow line.
ENTRY_POINTS = {
    "codex-review.md": ("codex-reviewer", [
        "../../roles/reviewer.md", "../../project/reviewer.md", "../../project.json", "../../definitions/qa-matrix.md",
        "../../definitions/qa-gate.md", "../../project/qa.md", "../../project/complete-checks.md",
        "../../project/delivery-exemptions.md", "../../workflows/branching-and-queue.md",
        "../../definitions/definition-of-complete.md", "../../definitions/definition-of-done.md",
        "../../definitions/risk-lanes.md", "../../roles/qa-analyst.md", "../../project/heavy-runs.md",
        "provenance-check.md", "../../workflows/merge-train.md", "../../../.claude/skills/pr-metadata/SKILL.md"],
        "Then follow the [reviewer role](../../roles/reviewer.md)."),
    "hourly-train-build.md": ("codex-train-operator", [
        "../../workflows/merge-train.md", "../../project/train.md", "../../project.json",
        "../../project/delivery-exemptions.md", "../../workflows/train-provenance.md"],
        "Then follow the Build section of the [merge train workflow](../../workflows/merge-train.md)."),
    "twice-daily-merge-train.md": ("codex-train-operator", [
        "../../workflows/merge-train.md", "../../project/train.md", "../../project.json",
        "../../definitions/qa-matrix.md", "../../project/matrix-fixture.md", "../../project/reviewer.md",
        "../../project/heavy-runs.md", "../../project/delivery-exemptions.md", "../../workflows/train-provenance.md",
        "../../workflows/issue-lifecycle.md", "../../pr-metadata-rubric.md"],
        "Then follow the Promotion section of the [merge train workflow](../../workflows/merge-train.md)."),
}
# A time of day, or a word that gives a frequency or a schedule (kept from the retired run_codex_full_matrix.py).
SCHEDULE = re.compile(r"\b[0-2]?[0-9]:[0-5][0-9]\b|\b(?:daily|hourly|weekly|nightly|monthly|cron|crontab|schedules?|"
                      r"scheduled|scheduling|frequency|midnight|noon)\b|\bevery\s+(?:\w+\s+)?(?:minutes?|hours?|days?|"
                      r"weeks?|nights?|mornings?)\b|\b(?:once|twice)\s+an?\s+\w+|\bper\s+(?:day|hour|week)\b|"
                      r"\bat\s+[0-9]{1,2}\s*(?:am|pm)\b", re.IGNORECASE)
# A line of procedure: a numbered step, or a line (or bullet) that starts with an imperative verb.
PROCEDURE_VERBS = ("Run", "Merge", "Set", "Post", "Create", "Push", "Wait", "Confirm", "Remove", "Comment", "Rebuild",
                   "Bisect", "Retry", "Pass", "Give", "Use", "Read", "Record", "Open", "Delete", "Verify", "Fetch")
PROCEDURE = re.compile(r"^[ \t]{0,3}(?:\d+\.[ \t]|(?:[-*][ \t]+)?(?:%s)\b)" % "|".join(PROCEDURE_VERBS), re.M)
RULE_WORDS = re.compile(r"\b(?:never|must|always|don't|do not)\b", re.IGNORECASE)
RETIRED = ("full-matrix.md", ".github/codex-review.md", "adapters/codex/loops/", "summaryIssue")


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def flat(text):
    return " ".join(text.split())


def project():
    return json.loads(read(os.path.join(KIT, "project.json")))


def terms():
    return list(project()["portability"]["terms"])


def heavy_pool_variable():
    """The retired heavy-run pool variable's name, read from the portability terms so this file names no term."""
    found = [term for term in terms() if term.upper().endswith("LANE_POOL")]
    assert len(found) == 1, found
    return found[0]


def before_sources(text):
    return text.split("\n## Sources", 1)[0]


def section(text, heading):
    match = re.search(r"^## %s\n(.*?)(?=^## |\Z)" % re.escape(heading), text, re.S | re.M)
    return match.group(1) if match else None


def step(text, heading, title):
    """The whitespace-squeezed text of the numbered step `<n>. **<title>**` of section `## <heading>`, up to the next
    numbered step at the start of a line, or '' when there is none; so a check reads the step that holds its ruling."""
    found = re.search(r"^\d+\. \*\*%s\*\*(.*?)(?=^\d+\. \*\*|\Z)" % re.escape(title), section(text, heading) or "",
                      re.S | re.M)
    return flat(found.group(0)) if found else ""


def kit_files():
    """Every text file under .process except the plan records, the tests and their fixtures, and recorded evidence."""
    for folder, folders, names in os.walk(KIT):
        folders[:] = [name for name in folders if name not in ("tests", "__pycache__", "plans", "evidence")]
        for name in names:
            path = os.path.join(folder, name)
            try:
                yield path, read(path)
            except UnicodeDecodeError:
                continue


class EntryPointTests(unittest.TestCase):
    """Criteria 1 to 3: each schedule's prompt file exists, and holds only its date line, its declared agent, its
    ordered reading list and the procedure it follows."""

    def test_each_entry_point_exists(self):
        for name in ENTRY_POINTS:
            with self.subTest(name=name):
                self.assertTrue(os.path.isfile(os.path.join(CODEX, name)), name)

    def test_each_runs_date_then_acknowledges_its_assignment_before_reading_stage_inputs(self):
        for name in ENTRY_POINTS:
            with self.subTest(name=name):
                text = read(os.path.join(CODEX, name))
                ack = "Acknowledge the assigned receipt through [declare-agent.md](declare-agent.md)"
                installed = "/run/process-kit/adapters/codex/"+name
                first_item = NUMBERED.search(text)
                self.assertIsNotNone(first_item)
                self.assertTrue(0 < text.index(DATE_LINE) < text.index(ack) < text.index(installed) < first_item.start())
                self.assertNotIn("agent-note declare",text)

    def test_each_reads_its_files_in_order_and_each_file_exists(self):
        for name, (_, files, _) in ENTRY_POINTS.items():
            with self.subTest(name=name):
                items = NUMBERED.findall(read(os.path.join(CODEX, name)))
                targets = [LINK.match(item).group(1) if LINK.match(item) else None for item in items]
                self.assertEqual(files, targets)
                for target in targets:
                    self.assertTrue(os.path.exists(os.path.normpath(os.path.join(CODEX, target))), target)

    def test_each_names_its_procedure_before_checking_the_delivery_exemption(self):
        for name, (_, _, follow) in ENTRY_POINTS.items():
            with self.subTest(name=name):
                text = read(os.path.join(CODEX, name))
                self.assertEqual(text.count(follow),1)
                self.assertLess(text.index(follow),text.index("record-exemption.sh verify-train"))

    def test_each_holds_no_rule(self):
        for name in ENTRY_POINTS:
            with self.subTest(name=name):
                text = read(os.path.join(CODEX, name))
                self.assertEqual([], RULE_WORDS.findall(text))
                self.assertEqual([], [item for item in NUMBERED.findall(text) if not item.startswith("[")])

    def test_each_names_no_portability_term(self):
        for name in ENTRY_POINTS:
            with self.subTest(name=name):
                text = read(os.path.join(CODEX, name)).casefold()
                self.assertEqual([], [term for term in terms() + [project()["name"]] if term.casefold() in text])

    def test_the_retired_loop_files_and_the_full_matrix_file_and_its_runner_are_gone(self):
        for path in (os.path.join(CODEX, "loops"), os.path.join(CODEX, "full-matrix.md"),
                     os.path.join(here, "run_codex_full_matrix.py")):
            with self.subTest(path=path):
                self.assertFalse(os.path.exists(path), path)

    def test_agents_md_lists_the_three_entry_points(self):
        text = read(os.path.join(REPO, "AGENTS.md"))
        for name in ENTRY_POINTS:
            with self.subTest(name=name):
                self.assertIn("(.process/adapters/codex/%s)" % name, text)


class WorkflowTests(unittest.TestCase):
    """The merge train workflow: the build and the promotion, generic."""

    def build(self):
        return flat(section(read(WORKFLOW), "Build") or "")

    def promotion(self):
        return flat(section(read(WORKFLOW), "Promotion") or "")

    def test_the_workflow_has_its_two_sections(self):
        text = read(WORKFLOW)
        self.assertEqual((True, True), (section(text, "Build") is not None, section(text, "Promotion") is not None))

    def test_the_build_takes_ready_prs_at_their_ready_head_only(self):
        build = self.build()
        for part in ("one batched GraphQL query", "createdAt", "`Ready at <sha>`", "left out with no status change",
                     "the project's delivery-exemption check"):
            with self.subTest(part=part):
                self.assertIn(part, build)

    def test_a_conflict_asks_for_the_default_branch_after_the_other_prs_promotion_and_sets_not_ready(self):
        build = self.build()
        self.assertIn("Merge the default branch into your branch after PR #<n>'s promotion.", build)
        self.assertIn("sets its item Not Ready", build)
        self.assertNotIn("coordinate", build.casefold())

    def test_every_assembly_regenerates_the_generated_files_before_the_head_and_the_checks(self):
        """QA F8, mutants M27 and M27b; Copilot on PR #2625 (merge-train.md:137): Build step 4 regenerates and commits
        train.generatedFiles after every assembly or rebuild, conflict or not, before the head and any check."""
        add = step(read(WORKFLOW), "Build", "Add the pull requests from `include:`, in order.")
        for part in ("After every assembly or rebuild of the train, whether or not a merge conflicted, regenerate "
                     "each file in `train.generatedFiles`", "the command the project's train file gives",
                     "commit the result on the train when it changed",
                     "before the train head is recorded and before any check runs"):
            with self.subTest(part=part):
                self.assertIn(part, add)

    def test_the_build_checks_with_builds_only_and_bisects_a_broken_build(self):
        build = self.build()
        for part in ("build commands", "no tests", "bisects"):
            with self.subTest(part=part):
                self.assertIn(part, build)

    def test_the_build_pushes_records_and_shares_provenance(self):
        build = self.build()
        for part in ("force-with-lease only after a rebuild", "`train-record write`", "`agent-note record`",
                     "`agent-note push-notes origin`", "`pr-metadata --train <pr> --notes-only --write`",
                     "[train-provenance.md](train-provenance.md)", "draft"):
            with self.subTest(part=part):
                self.assertIn(part, build)

    def test_the_promotion_runs_the_whole_matrix_once_and_times_each_row(self):
        promotion = self.promotion()
        for part in ("the only run of the whole matrix and of the heavy loads",
                     "`\"$kit/scripts/row-timing\" run --record <record> --row <id> -- <command>`",
                     "`\"$kit/scripts/row-timing\" table --record <record>`"):
            with self.subTest(part=part):
                self.assertIn(part, promotion)

    def test_each_heavy_row_waits_out_the_load_limit(self):
        """QA F2 and mutant M21 (#2456 fix round 1): the wait is before each heavy row, in the step that runs them."""
        self.assertIn("Before each heavy row, wait while the machine's one-minute load is above the load limit",
                      step(read(WORKFLOW), "Promotion", "Every row, once."))

    def test_the_sql_rows_pool_is_stated_once(self):
        """QA F1: SQL rows lease a task pool (row-runner); the train file and the entry point give no other rule."""
        self.assertIn("A SQL row instead leases one of the project's task pools",
                      step(read(WORKFLOW), "Promotion", "Every row, once."))
        self.assertNotIn("on each SQL command only", read(PROJECT_TRAIN))
        self.assertNotIn("which the matrix rows take", flat(read(os.path.join(CODEX, "twice-daily-merge-train.md"))))

    def test_the_workflow_names_no_heavy_run_pool_setting(self):
        """QA F4: the workflow names neither the heavy-run pool variable nor the key that holds it."""
        text = read(WORKFLOW)
        self.assertEqual((False, False), ("codex.environment" in text, heavy_pool_variable() in text))

    def test_the_promotion_handles_baseline_failures_with_the_scripts(self):
        promotion = self.promotion()
        for part in ("`\"$kit/scripts/baseline-compare\" --evidence <folder>`", "the project's issue-creation script",
                     "two iterations after the current one", "read at run time", "never worse than the default branch"):
            with self.subTest(part=part):
                self.assertIn(part, promotion)

    def test_the_promotion_merges_with_train_promote_after_the_default_branch_check(self):
        promotion = self.promotion()
        for part in ("`\"$kit/scripts/train-promote\" <pr>`", "rerun only the rows the new commits affect",
                     "`train.mergedStatus`", "reads each back"):
            with self.subTest(part=part):
                self.assertIn(part, promotion)

    def test_a_moved_default_branch_pushes_and_records_the_rebuilt_train_before_train_promote(self):
        """Copilot on PR #2625 (merge-train.md:260): train-promote reads the remote record and refuses a base that isn't
        the default branch's head, so the moved-branch path repeats the Build's step 6 before it."""
        merge = step(read(WORKFLOW), "Promotion", "Pass: merge.")
        repeat = "then push and record it again as the Build's step 6 says, with the rebuilt base and head and the " \
                 "updated matrix results"
        self.assertIn(repeat, merge)
        self.assertLess(merge.index(repeat), merge.index("`\"$kit/scripts/train-promote\" <pr>`"))

    def test_an_empty_train_ends_without_a_pull_request_a_matrix_or_a_promotion(self):
        """Copilot on PR #2625 (merge-train.md:155): a train with no included pull request after assembly or rebuild
        opens no PR, runs nothing, reports, cleans up and leaves an existing draft train PR for the next rebuild."""
        text = read(WORKFLOW)
        rule = step(text, "Rules for both parts", "An empty train.")
        for part in ("after any assembly or rebuild", "opens no train pull request",
                     "runs no build, matrix, security review or promotion", "merges nothing", "reports",
                     "cleans up", "An existing draft train pull request is left open and unchanged",
                     "the next run's rebuild"):
            with self.subTest(part=part):
                self.assertIn(part, rule)
        self.assertIn("When the train includes no pull request, the run ends as rule 9 says",
                      step(text, "Build", "Add the pull requests from `include:`, in order."))
        fail = step(text, "Promotion", "Fail: find the pull request.")
        self.assertIn("an empty train ends as rule 9 says", fail)
        self.assertNotIn("or the train is empty, then goes to step 5", fail)

    def test_every_pr_metadata_command_reads_only_the_shared_notes(self):
        """Copilot on PR #2625 (codex-review.md:38, reviewer.md, merge-train.md:269): each pr-metadata command the
        scheduled jobs run reads origin's notes only, the evidence, validate and security-findings forms included."""
        promotion = step(read(WORKFLOW), "Promotion", "Pass: merge.")
        for part in ("`\"$kit/scripts/pr-metadata\" <pr> --notes-only --evidence`",
                     "`\"$kit/scripts/pr-metadata\" --train <train pr> --notes-only --write --security-findings "
                     "<file>`"):
            with self.subTest(part=part):
                self.assertIn(part, promotion)
        block = re.search(r"^\*\*The pr-metadata block\.\*\*.*?(?=\n\n)", read(ROLE), re.S | re.M)
        entry = flat(read(os.path.join(CODEX, "codex-review.md")))
        for text in (flat(block.group(0)) if block else "", entry):
            for part in ("`pr-metadata <pr> --notes-only --evidence`", "`pr-metadata <pr> --notes-only --validate`"):
                with self.subTest(part=part):
                    self.assertIn(part, text)
        commands = [found for path in (WORKFLOW, ROLE, os.path.join(CODEX, "codex-review.md"))
                    for found in re.findall(r"`[^`]*pr-metadata (?:--train )?<[^`]*`", flat(read(path)))]
        self.assertTrue(commands)
        self.assertEqual([], [command for command in commands if "--notes-only" not in command])

    def test_a_failure_finds_the_culprit_sets_it_not_ready_and_never_reverts(self):
        promotion = self.promotion()
        for part in ("finds the pull request", "removes it from the train", "sets its item Not Ready", "one comment",
                     "rebuilds the train without it", "Nothing is reverted"):
            with self.subTest(part=part):
                self.assertIn(part, promotion)

    def test_the_record_is_the_train_pr_description_and_there_is_no_summary_issue(self):
        text = flat(read(WORKFLOW))
        self.assertIn("The train pull request's description is the record", text)
        self.assertEqual((False, False), ("summary issue" in text, "#2107" in text))

    def test_the_workflow_states_the_train_exceptions(self):
        text = flat(read(WORKFLOW))
        for part in ("Never revert", "never changes a pull request's branch",
                     "force-pushes only the train branch, and only when it rebuilds it",
                     "never sets Ready or Done", "never closes an issue"):
            with self.subTest(part=part):
                self.assertIn(part, text)


class RowRunnerTests(unittest.TestCase):
    """Moved from the retired run_codex_full_matrix.py (#2104): every row runs through row-runner, rows that share no
    resource at the same time; SQL rows lease a task pool; the run wall line follows the timing table;
    codex.heavyRows holds the product owner's 2."""

    def promotion(self):
        return flat(section(read(WORKFLOW), "Promotion") or "")

    def test_every_row_runs_through_row_runner(self):
        promotion = self.promotion()
        for part in ("`\"$kit/scripts/row-runner\" run --record <record>`",
                     "rows that share no resource at the same time", "in the matrix's order", "`codex.heavyRows`",
                     "holds one heavy slot for the row's whole life", "`results.json`"):
            with self.subTest(part=part):
                self.assertIn(part, promotion)

    def test_sql_rows_lease_a_task_pool_and_every_other_row_takes_the_reviewers(self):
        promotion = self.promotion()
        for part in ("Every row that isn't a SQL row (one of `matrixFixture.rows`)",
                     "the project's reviewer file gives the pool",
                     "task pools (`sqlPools`)", "never takes a pool a session holds"):
            with self.subTest(part=part):
                self.assertIn(part, promotion)

    def test_the_run_wall_line_follows_the_timing_table(self):
        promotion = self.promotion()
        for part in ("`run wall: <seconds> s (<start> to <end>)`", "fixture setup and cleanup included"):
            with self.subTest(part=part):
                self.assertIn(part, promotion)

    def test_project_json_runs_two_heavy_rows_at_once_and_the_schema_documents_the_key(self):
        schema = json.loads(read(os.path.join(KIT, "project.schema.json")))
        key = schema["properties"]["codex"]["properties"].get("heavyRows", {})
        self.assertEqual((2, "integer", 1), (project()["codex"].get("heavyRows"), key.get("type"), key.get("minimum")))


class SplitRowTests(unittest.TestCase):
    """Moved from the retired run_codex_full_matrix.py (#2105): the slowest suites run as workers inside their one row;
    the split's evidence is one pinned commit: the whole run, the split run and each suite's check."""

    def promotion(self):
        return flat(section(read(WORKFLOW), "Promotion") or "")

    def test_a_split_row_runs_its_workers_inside_its_one_row(self):
        for part in ("A row `codex.splitRows` names is split", "`\"$kit/scripts/suite-split\" run`",
                     "runs its build first", "as processes inside that one row", "as many as `codex.heavyRows` allows",
                     "its own heavy slot", "its own task pool",
                     "The row keeps its one `id`, its one record line and its one result."):
            with self.subTest(part=part):
                self.assertIn(part, self.promotion())

    def test_the_evidence_is_one_pinned_commit_whole_then_split_then_check(self):
        for part in ("The split's evidence is one pinned commit", "record its full SHA",
                     "`\"$kit/scripts/row-runner\" run --whole --record <record A>`",
                     "`\"$kit/scripts/row-runner\" run --record <record B>`", "same checkout and head",
                     "`\"$kit/scripts/suite-split\" check --row <id> --before <manifest> --worker "
                     "<manifest>...`", "every test ran exactly once across the workers", "both timing tables",
                     "both `run wall` lines", "each `check` output"):
            with self.subTest(part=part):
                self.assertIn(part, self.promotion())

    def test_the_schema_documents_split_rows_in_the_codex_block(self):
        schema = json.loads(read(os.path.join(KIT, "project.schema.json")))
        key = schema["properties"]["codex"]["properties"].get("splitRows", {})
        self.assertEqual(("object", ["dotnet-test-identity-sql", "dotnet-test-payments-controlled-worker",
                                     "pnpm-test-e2e"]),
                         (key.get("type"), list(project()["codex"].get("splitRows", {}))))


class GenericTests(unittest.TestCase):
    """The role and the workflow hold the procedure and name no project value and no schedule."""

    def values(self):
        data = project()
        servers = [data["name"] + "-149-sql-1a", data["name"] + "-72-sql-295922e6"]
        return terms() + [data["name"], data["tracker"]["owner"]] + servers + [
            "150", " 48", "10500", "11050", "22:18", "01:30", "13:30", ":17", "41094fff", "PVT_", "PVTSSF_",
            "train/", "10 minutes", "Decisions.md"]

    def test_the_role_and_the_workflow_name_no_project_value(self):
        for path in (ROLE, WORKFLOW):
            with self.subTest(path=path):
                text = read(path).casefold()
                self.assertEqual([], [value for value in self.values() if value.casefold() in text])

    def test_the_role_and_the_workflow_name_no_time_frequency_or_schedule(self):
        for path in (ROLE, WORKFLOW):
            with self.subTest(path=path):
                self.assertEqual([], [m.group(0) for m in SCHEDULE.finditer(before_sources(read(path)))])

    def test_the_schedule_pattern_catches_each_form_it_is_there_for(self):
        for text in ("at 03:30", "runs daily", "an hourly run", "the twice-daily run", "every 10 minutes",
                     "once a day", "per day", "the schedule"):
            with self.subTest(text=text):
                self.assertTrue(SCHEDULE.search(text), text)


class RoleTests(unittest.TestCase):
    """The reviewer role: prompt 1's procedure plus the rulings."""

    def text(self):
        return flat(read(ROLE))

    def test_per_pr_the_reviewer_reviews_the_diff_and_checks_qa_rows_and_gate_rows_and_runs_no_full_matrix(self):
        text = self.text()
        found = ("runs every `matrix` row on every PR" in text, "reviews the diff against the acceptance criteria" in text,
                 "QA's stream rows" in text, "G1 to G30" in text, "at the PR's exact head" in text)
        self.assertEqual((False, True, True, True, True), found)

    def test_the_role_points_at_the_merge_train_and_the_declare_rule(self):
        text = self.text()
        self.assertEqual((True, True, False), ("(../workflows/merge-train.md)" in text, "declare-agent.md" in text,
                                               "full-matrix" in text))

    def test_the_run_has_its_steps_in_order(self):
        text = read(ROLE)
        titles = re.findall(r"^\d+\. \*\*([^*]+)\*\*", section(text, "The run") or "", re.M)
        self.assertEqual(["Priority and speed.", "List and cache.", "The review delta first.",
                          "Verify fixes directly; run only the checks that apply.", "Reuse evidence.",
                          "Own resources; a capped number of reviews.", "Delivery and the verdict.", "Rate limit.",
                          "Report and clean up."], titles)

    def test_ready_records_its_head_and_a_moved_head_is_reviewed_again(self):
        text = self.text()
        for part in ("re-reviews each Ready item whose head moved off its recorded head",
                     "stays Ready at the new head"):
            with self.subTest(part=part):
                self.assertIn(part, text)

    def test_ready_posts_its_head_with_the_review_verdict_marker(self):
        """QA F6 and mutant M18; Copilot on PR #2625 (reviewer.md:303): Verdict 2 itself posts `Ready at <full sha>`,
        and every verdict comment carries the marker review-queue reads."""
        ready = step(read(ROLE), "Verdict", "Ready only when the work is acceptable.")
        not_ready = step(read(ROLE), "Verdict", "Otherwise Not Ready, with one comment.")
        self.assertIn("posts one comment on the issue, `Ready at <full sha>`", ready)
        self.assertIn("`<!-- review-verdict head=<full sha> verdict=<status> at=<ISO UTC time> -->`", ready)
        self.assertIn("review-verdict marker", not_ready)

    def test_the_verdict_sets_the_assessments_and_fills_a_missing_or_stale_block(self):
        text = self.text()
        for part in ("`assessments`", "confidence", "risk", "never overwriting another agent's",
                     "`\"$kit/scripts/pr-metadata\" <pr> --notes-only --check`",
                     "`\"$kit/scripts/pr-metadata\" <pr> --notes-only --write`"):
            with self.subTest(part=part):
                self.assertIn(part, text)

    def test_the_merge_check_is_against_the_default_branch_only(self):
        text = self.text()
        self.assertIn("`git merge --no-edit <head>` onto the default branch's head", text)
        self.assertIn("never replays other open pull requests", text)
        self.assertNotIn("creation-order replay", text)

    def test_pull_requests_never_stack(self):
        text = self.text()
        self.assertIn("Pull requests never stack", text)
        self.assertNotIn("Every PR in a stack", text)

    def test_qa_evidence_is_at_the_exact_head_and_own_checks_may_reuse_the_same_prs_earlier_head(self):
        text = self.text()
        self.assertIn("QA's evidence is at the PR's exact head", text)
        self.assertIn("the same PR's earlier reviewed head", text)

    def test_a_rate_limit_keeps_the_run_going_and_posts_later(self):
        """QA F6 and mutant M19: read in the run's Rate limit step, never in Sources."""
        rate = step(read(ROLE), "The run", "Rate limit.")
        self.assertIn("the reviewer keeps working", rate)
        self.assertIn("the project's retry interval", rate)
        self.assertNotIn("A rate limit ends the run", self.text())

    def test_provenance_is_read_from_the_notes_and_the_metadata_never_a_local_ledger(self):
        text = self.text()
        self.assertIn("`refs/notes/agent`", text)
        self.assertIn("never from a ledger on the machine", text)

    def test_the_role_names_the_scripts_it_uses(self):
        text = self.text()
        for script in ("review-scope", "qa-gate-check", "provenance-claims", "provenance-check", "sql-lease",
                       "pr-metadata", "the project's delivery check"):
            with self.subTest(script=script):
                self.assertIn(script, text)

    def test_the_role_names_no_heavy_run_pool_setting(self):
        text = self.text()
        self.assertEqual((False, False), ("reviewerEnv" in text, "(`environment`)" in text))


class ProjectFileTests(unittest.TestCase):
    """The project's values, and no procedure, in project/reviewer.md and project/train.md."""

    def test_the_reviewer_values_are_there(self):
        data = project()
        text = flat(read(PROJECT_REVIEWER))
        pool = data["sqlPools"]["reviewerPool"]
        servers = [data["sqlPools"]["containerPattern"].replace("<pool>", pool).replace("<kind>", kind)
                   for kind in data["sqlPools"]["kinds"]]
        off_limits = [data["name"] + "-149-sql-1a", data["name"] + "-72-sql-295922e6"]
        for part in ['organization(login:"%s")' % data["tracker"]["owner"], 'items(first:100, query:"status:Complete")',
                     "150", "first:50", "--pool %s" % pool, "10500 to 11050", "At most 3", "above 48",
                     "run-checks.sh", "wiki/decisions/Decisions.md", "22:18 EST on 2026-11-16", "10 minutes"] \
                + servers + off_limits:
            with self.subTest(part=part):
                self.assertIn(part, text)

    def test_the_train_values_are_there(self):
        data = project()
        text = flat(read(PROJECT_TRAIN))
        pool = "%s=%s" % (data["sqlPools"]["variable"], data["sqlPools"]["reviewerPool"])
        for part in ("01:30", "13:30", ":17", "`train/<YYYY-MM-DD>-0130`", "`train/<YYYY-MM-DD>-1330`",
                     "`[train] <date>`", "PVT_kwDOAXzuRM4BpZRH", "PVTSSF_lADOAXzuRM4BpZRHzhn1HHo", "05d00ecf",
                     "7d10bb6d", "41094fff", "`dotnet build -m:1 shared/Shared.sln`", "`dotnet build -m:1 api/Api.sln`",
                     "`pnpm typecheck`", "wiki/decisions/Decisions.md",
                     "`python3 -I -B wiki/tools/build_decisions_index.py --write`", pool, "temporary SQL containers",
                     "10 minutes", "above 48"):
            with self.subTest(part=part):
                self.assertIn(part, text)
        self.assertEqual((False, False), ("-0107" in text, "-1307" in text))

    def test_the_project_files_hold_no_procedure(self):
        for path in (PROJECT_REVIEWER, PROJECT_TRAIN):
            with self.subTest(path=path):
                self.assertEqual([], [m.group(0) for m in PROCEDURE.finditer(read(path))])

    def test_the_reviewer_values_cite_the_role_steps_that_use_them(self):
        """QA F3: each heading of project/reviewer.md cites the role's own step numbers, and each cited step exists."""
        text = read(PROJECT_REVIEWER)
        for heading in ("## The queue (role, The run, step 2)", "## Own pool and servers (role, The run, step 6)",
                        "## Limits (role, The run, steps 1, 4 and 6)"):
            with self.subTest(heading=heading):
                self.assertIn(heading + "\n", text)
        steps = len(re.findall(r"^\d+\. \*\*", section(read(ROLE), "The run"), re.M))
        cited = [int(n) for found in re.findall(r"\(role, The run, steps? ([0-9, and]+)\)", text)
                 for n in re.findall(r"\d+", found)]
        self.assertEqual([], [n for n in cited if not 1 <= n <= steps])

    def test_the_project_files_name_no_heavy_run_pool_variable(self):
        for path in (PROJECT_REVIEWER, PROJECT_TRAIN):
            with self.subTest(path=path):
                self.assertNotIn(heavy_pool_variable(), read(path))


class ConfigTests(unittest.TestCase):
    """The Merged status and the retired summary issue in project.json and its schema."""

    def test_merged_is_a_status_set_only_by_the_train_operator_before_done(self):
        data = project()
        names = [status["name"] for status in data["tracker"]["statuses"]]
        merged = [status for status in data["tracker"]["statuses"] if status["name"] == "Merged"]
        self.assertEqual(1, len(merged))
        self.assertEqual(["codex-train-operator"], merged[0]["setBy"])
        self.assertIn("codex-train-operator", data["owners"])
        self.assertIn("codex-train-operator", data["codex"]["agents"])
        self.assertEqual(names.index("Merged") + 1, names.index("Done"))
        self.assertEqual("Merged", data["train"]["mergedStatus"])

    def test_the_summary_issue_is_gone_from_the_project_and_the_schema(self):
        schema = json.loads(read(os.path.join(KIT, "project.schema.json")))
        self.assertEqual((False, False), ("summaryIssue" in project()["codex"],
                                          "summaryIssue" in schema["properties"]["codex"]["properties"]))

    def test_the_train_operator_runs_the_merge_train_workflow(self):
        self.assertIn("workflows/merge-train.md", project()["codex"]["agents"]["codex-train-operator"])

    def test_the_lifecycle_and_the_definition_of_done_name_merged(self):
        for path in (os.path.join(KIT, "workflows", "issue-lifecycle.md"),
                     os.path.join(KIT, "definitions", "definition-of-done.md")):
            with self.subTest(path=path):
                self.assertIn("Merged", read(path))


class ReferenceTests(unittest.TestCase):
    """No file under .process names a retired file, folder or key."""

    def test_no_kit_file_names_a_retired_file_or_key(self):
        found = []
        for path, text in kit_files():
            names = RETIRED if path == os.path.join(KIT, "project.json") else RETIRED + (heavy_pool_variable(),)
            found += ["%s: %s" % (os.path.relpath(path, KIT), name) for name in names if name in text]
        self.assertEqual([], found)

    def test_agents_md_names_no_retired_file(self):
        text = read(os.path.join(REPO, "AGENTS.md"))
        self.assertEqual([], [name for name in RETIRED if name in text])

    def test_the_qa_matrix_points_at_the_merge_train(self):
        self.assertIn("(../workflows/merge-train.md)", read(os.path.join(KIT, "definitions", "qa-matrix.md")))


class BranchingTests(unittest.TestCase):
    """The stacking rules are gone, the rest renumbered, and the train's exceptions stated."""

    def test_the_stacking_rules_are_gone_and_the_rules_are_numbered_in_turn(self):
        rules = section(read(BRANCHING), "Rules")
        for title in ("Branch from an open PR's head", "No siblings in a stack", "Keep a lower branch's children"):
            with self.subTest(title=title):
                self.assertNotIn(title, rules)
        numbers = [int(n) for n in re.findall(r"^(\d+)\. \*\*", rules, re.M)]
        self.assertEqual(list(range(1, 8)), numbers)

    def test_codex_merges_the_train_pr_and_train_prs_are_exempt(self):
        text = flat(read(BRANCHING))
        for part in ("the merge train workflow's Codex run merges the train pull request",
                     "A train pull request is exempt from the task-PR title, the one closing keyword and the "
                     "project's change-opening tool",
                     "The train branch is force-pushed only when it is rebuilt"):
            with self.subTest(part=part):
                self.assertIn(part, text)

    def test_every_reference_to_a_branching_rule_names_a_rule_that_exists(self):
        pattern = re.compile(r"rules? (\d+)(?: and (\d+))? of [`\[]?[^\s]*branching-and-queue|"
                             r"branching-and-queue\.md\)?,? rules? (\d+)(?: (?:and|to) (\d+))?")
        found = []
        for path, text in kit_files():
            for match in pattern.finditer(flat(text)):
                found += [(os.path.relpath(path, KIT), int(n)) for n in match.groups() if n and int(n) > 7]
        self.assertEqual([], found)

    def test_one_pr_one_task_is_rule_7(self):
        rules = section(read(BRANCHING), "Rules")
        self.assertIn("7. **One PR, one task.**", rules)
        for path in (os.path.join(KIT, "definitions", "qa-gate.md"),
                     os.path.join(KIT, "definitions", "definition-of-complete.md"),
                     os.path.join(KIT, "templates", "pr-body.md")):
            with self.subTest(path=path):
                self.assertNotIn("rule 10 of", flat(read(path)))


if __name__ == "__main__":
    unittest.main()
