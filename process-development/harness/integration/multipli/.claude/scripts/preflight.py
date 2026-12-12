"""Report at session start whether this machine is ready for the checks agents run. Run through preflight.sh, with no
arguments, or with `--task <n>` (a positive number of at most nine digits) and `--pool <name>`, which selects the SQL
pool and beats MULTIPLI_SQL_POOL (#2301), each at most once and in either order.

It prints one line per check, in this order, each "PASS <check>: <detail>" or "FAIL <check>: <detail>", and runs every
check even after one fails:
- docker: `docker info` exits 0, so the Docker daemon answers. Docker itself is never started, stopped or changed.
- sql <container>, once per approved SQL server, in the order of SERVERS in shared/tools/sql_fixture.py (ADR-0007;
  read from the checkout holding this script), or of its CODEX_SERVERS, the Codex review pair (#1464), only when
  MULTIPLI_SQL_POOL is codex (#1468); then the default pair is never checked or started, and with the variable unset
  the Codex pair is never touched. Any other value goes to sql_fixture.py's selected_servers (#1577): a pool name
  (^[a-z0-9][a-z0-9-]{0,31}$, a pool sql-lease leases, #1847) selects only that pool's containers, multipli-<pool>-sql-worker then
  multipli-<pool>-sql-repository, and any other value, an empty one included, is one "FAIL sql: <its refusal>" line
  ("--pool <name> (or MULTIPLI_SQL_POOL) must be codex or a session pool name"; the value isn't echoed) before any docker call
  on the pool's containers; the line carries the text of whatever ValueError selected_servers raises. When
  selected_servers can't be read (it is missing, raises another error, exits or names no container), one "FAIL sql:
  can't read selected_servers from <path>" line replaces these. Below, SERVERS means the selected table. A session
  container is checked and started as below, and then passes only when sql_fixture.py's session_server accepts it:
  its one `docker inspect`, which reads only the name, labels, published ports and memory limit, never the
  environment, must show the label multipli.sql-pool=<pool>, exactly one published binding, 1433/tcp on 127.0.0.1,
  and a positive memory limit. Its refusal (with its ValueError's text), a docker inspect that can't run or times out
  (its own 30 seconds), or any other error session_server raises or its exiting ("sql_fixture.py's session_server
  failed (<error type>)") fails that line, and the later checks still run; docker's output is never printed.
  Each check: `docker ps -a --format '{{.Names}} {{.State}}'` lists exactly one container with that exact name,
  and its state is "running". When the state is "exited", it runs
  `docker start <container>` and passes only when a second `docker ps -a` lists it as running. A container that isn't
  listed (it is never created), is listed twice or is in any other state fails, and is never started. The only command
  that changes anything is that `docker start`; no other container is ever started, and no container is created,
  removed, renamed, reconfigured or stopped. sql_fixture.py is loaded only after the argument and project-folder
  checks, with its Python-level output (sys.stdout and sys.stderr) discarded; output written straight to file
  descriptors 1 and 2, or by a child process, isn't muted. When SERVERS can't be read (the file raises or exits
  while it loads or while SERVERS is read, or names no server), one "FAIL sql" line replaces these; a container named
  more than once in SERVERS is one "FAIL sql: <name> is listed more than once in SERVERS" line, at its first place,
  and is never looked up. KeyboardInterrupt while it loads, or while any of its code runs, still stops the script.
- jscpd: the jscpd first on PATH, symbolic links followed, is inside the folder `brew --prefix` prints (the Homebrew
  jscpd, #344), and no bundled jscpd (web/node_modules/.bin/jscpd or node_modules/.bin/jscpd, a broken link included)
  is in the project folder (CLAUDE_PROJECT_DIR, or else the checkout holding this script). jscpd itself is never run.
  A path that can't be looked up, a missing brew, or a brew --prefix that fails or prints no absolute folder is a
  failure. The line names every problem found.
- gh gate (#1138): ~/.local/bin/gh, by HOME and with symbolic links followed, has the same bytes as
  .claude/scripts/gh_gate.py in the checkout holding this script. Either file missing or not a regular file, or
  unreadable, fails the line, the installed file being read first; neither is run, and nothing is installed.
- main (#399; rulings R1 to R3): one `git fetch --quiet origin main` runs first, the script's only network command;
  its default refspec updates refs/remotes/origin/main (and git writes FETCH_HEAD), and local main is never changed.
  Then `git rev-parse` reads the commits of the branch main and of origin/main, each by its full name
  (refs/heads/main and refs/remotes/origin/main, so a tag or branch named main or origin/main is never read), and the
  line passes only when they are the same, naming the short commit. When they differ, it names both and warns not to
  run gh stack rebase or gh stack sync until they match. A fetch that can't run or exits non-zero fails the line with
  no comparison, and a main or origin/main that can't be read fails it naming which one. Ctrl-C during the fetch
  stops the script.
- stack top (#400; ruling Q9, S1 as revised, S2 to S6), after the main check's fetch: `git rev-parse` reads
  refs/remotes/origin/main, then one `gh pr list --repo DiscipledChurch/multipli --state merged --limit 100 --json
  number,baseRefName,headRefOid,mergedAt,mergeCommit` lists the merged PRs. A stack merges into main as one merge
  commit that each of its PRs shares, and only its bottom PR is into main, so the PR into main merged last gives that
  merge commit M, and of the PRs whose mergeCommit.oid is M, the one merged last is the stack top. "Last" compares
  mergedAt as instants, never list order, and a tie for last fails naming both PRs. `git rev-parse` checks the top's
  head is a local commit, and the line passes when `git diff --quiet <head> refs/remotes/origin/main` finds their
  trees the same, naming the top PR and its short head. Otherwise it fails naming origin/main, the top and M, with
  three labeled, indented lists: `git log --oneline --no-merges` of the commits on origin/main that aren't in the
  head, and of those in the head that aren't on origin/main, and `git diff --stat <head> refs/remotes/origin/main`;
  a list with nothing in it says "none". gh that can't run or exits non-zero, JSON that isn't a list, a row that
  isn't an object or lacks a valid field (a positive number, a non-empty baseRefName, a 40-hex headRefOid and
  mergeCommit.oid, a mergedAt such as 2026-11-04T03:37:55Z, Z or an offset required), no PR into main, a head git
  can't read (not fetched: run git fetch), or a git diff or git log that fails is one FAIL line naming the cause.
  Ctrl-C during gh stops the script.
  It changes nothing: no fetch, checkout or branch change, and no gh call but that one.
- plan (#2321), after the stack top: the worktree needs a Codex-approved plan record (plan-review, the workflow in
  .process/workflows/plan-approval.md). The tasks it checks are, in order of preference: `--task <n>`; else the <n> of
  an `issue-<n>-...` current branch (`git branch --show-current`); else the task of every plan record under
  .process-records/plans/ that differs between the merge base of HEAD and refs/remotes/origin/main and this worktree
  (`git merge-base`, `git diff --name-status --no-renames -z`, `git ls-files --others`): added, changed, deleted and
  untracked records all count. A record's number comes from its file name, which must be issue-<n>-<slug>.json, and
  its contents are never read; any other name there is "FAIL plan: <path> is not a plan record name", and a git call
  that fails is a FAIL naming it. Each task's `plan-review gate <n>` runs in the project folder, with its stderr read:
  exit 0 is "PASS plan: #<n> version <k> approved", exit 2 is "FAIL plan: <the gate's line>", and any other exit a FAIL
  naming it. With no task (no --task, no issue branch, no differing record: the Director's main checkout) it is
  "PASS plan: no task in this worktree". So a task's worktree on main, another branch or a detached head is refused.
- runner <name>, once per runner, on origin/main (#397; ruling Q3): `git rev-parse` reads the commit origin/main names
  (refs/remotes/origin/main) after the main check's fetch, and `git worktree add --detach` checks it out in a new
  folder in TMPDIR, which must be an absolute folder; every call names that folder by its resolved path, since
  through a linked path (macOS's /tmp) dotnet's restore loses the test project's project references. There it runs
  .claude/scripts/tests/run_githooks.py first, with the folder of the real git (`xcrun --find git`) first on PATH,
  then every other run.py and run_*.py directly in .claude/scripts/tests, in name order, each with this python3 -I
  -B and its output discarded; a runner passes when it exits 0. Each runner runs in the project folder, not the
  worktree, with this script's environment (CLAUDE_PROJECT_DIR included); runners find their code from their own
  path, so origin/main's code runs (moving it into the worktree needs state.run, #429).
  The line names the short commit. A runner that isn't a file fails and isn't run, and so does run_githooks.py when
  xcrun can't give an absolute path. `git worktree remove --force` then removes the worktree however the runs end,
  Ctrl-C included; when that fails, a "FAIL worktree" line names the folder left behind. When origin/main can't be
  read or the worktree can't be made, one "FAIL runners" line replaces these and the certificate test's. Git runs
  with core.fsmonitor off; beyond the main check's fetch it never fetches, and it never pushes, pulls, merges, resets
  or makes or changes a branch; the fetch and the worktree are the only changes it makes.
- certificate test, after the runners, in the same worktree (#398; ruling N4): LocalDevelopmentHttpTests, which
  creates a certificate, passes under one plain `dotnet test -m:1 <worktree>/api/test/Api.Common.Tests/
  Api.Common.Tests.csproj --filter FullyQualifiedName~Api.Common.Tests.Services.LocalDevelopmentHttpTests. --
  RunConfiguration.TreatNoTestsAsError=true`, its output discarded, so a filter that matches no test fails. Its
  build output is in the worktree, removed with it; its restore may add packages to the NuGet cache. A project that
  isn't a file fails and dotnet isn't run. dotnet started by this script runs inside whatever sandbox runs the
  script; the "dotnet test *" exclusion (855e64e) covers only a dotnet test the agent runs itself. So when the test
  fails and its stdout holds "The specified keychain could not be found", the line names that cause and the plain
  command to run instead, on the project folder's test project (ruling N-A (c)); dotnet's stderr is never read.

When the project folder isn't a folder (missing, a file or a broken link), it prints only "FAIL project: <path> is
not a folder", and when it is one the script can't enter, only "FAIL project: <path> can't be entered"; either way it
runs no check.

The script never reads stdin itself. Every command but one runs through state.run, in the project folder, which
discards its stderr, with stdin from /dev/null, a process group of its own and a timeout (#429; ruling 1): TIMEOUT
(30 seconds), or LONG_TIMEOUT (900 seconds) for the runners and the certificate test (ruling 1 of 11:08:41 EST). One
that runs longer has its group killed and reaped (ruling 4), and its check fails with one line naming the command,
"<command> timed out after <seconds> seconds" (ruling 2); the later checks still run (ruling 3). Ctrl-C while one
runs kills its group too, then stops the script.
The one exception is a session container's docker inspect, which sql_fixture.py's session_server runs itself with
subprocess.run, none of the above applying: it runs in the folder the script was started in, not the project folder;
it inherits the script's stdin (docker inspect doesn't read it) and stays in the script's process group; its stdout
and stderr are captured, never printed; and after its own 30-second timeout only that docker process is killed and
reaped, and its line fails naming TimeoutExpired, the later checks still running. Ctrl-C reaches it directly, as one
of the script's group; it is killed and reaped, then the script stops.

Exit codes: 0 every check passed; 1 bad arguments (only `--task <n>` and `--pool <name>` are accepted); 2 a check failed, or the project
folder isn't a folder.
"""
import collections
import contextlib
import datetime
import functools
import glob
import importlib.util
import io
import itertools
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import state  # noqa: E402  (run and project_dir; python3 -I leaves this folder off sys.path)

USAGE = "usage: preflight.sh [--task <n>] [--pool <name>]"
# The plan check (#2321): plan-review in the checkout holding this script, the plan records' folder, and the names of
# a plan record and of a task's branch, each with the task number in it.
PLAN_REVIEW = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".process",
                           "scripts", "plan-review")
PLANS = ".process-records/plans/"
PLAN_RECORD = re.compile(r"\.process-records/plans/issue-([1-9][0-9]*)-[a-z0-9][a-z0-9-]*\.json")
ISSUE_BRANCH = re.compile(r"issue-([1-9][0-9]*)-")
OPTIONS = ("--task", "--pool")
CANT_RUN = 127  # the exit code state.run gives a program that is missing or can't be started
# Seconds each command preflight runs may take (#429; ruling 1), and the runners and the certificate test, LONG_TIMEOUT
# (ruling 1 of 11:08:41 EST). Each call reads them when it runs.
TIMEOUT = 30
LONG_TIMEOUT = 900
# The SQL fixture tool whose SERVERS lists the approved SQL servers (ADR-0007), in the checkout holding this script.
SQL_FIXTURE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "shared",
                           "tools", "sql_fixture.py")
# The table in sql_fixture.py each MULTIPLI_SQL_POOL value selects, as its selected_servers does (#1464): SERVERS when
# the variable is unset, and the Codex pair only when it is codex (#1468; architect ruling, 19:24 EST). Any other
# value is selected_servers' own to select or refuse (session_checks, #1577).
POOLS = {None: "SERVERS", "codex": "CODEX_SERVERS"}
# Where a jscpd installed from web/package.json (bundled, as before #344) would be, from the project folder.
BUNDLED = (os.path.join("web", "node_modules", ".bin", "jscpd"), os.path.join("node_modules", ".bin", "jscpd"))
# The gh gate's one install path, and its source in the checkout holding this script (#1138).
GATE_INSTALL = os.path.join("~", ".local", "bin", "gh")
GATE_SOURCE = os.path.join(".claude", "scripts", "gh_gate.py")
# The runners, in origin/main's worktree (#397): the git hook tests first, then every other run.py and run_*.py in
# name order (runner_names).
RUNNERS = os.path.join(".claude", "scripts", "tests")
HOOK_RUNNER = "run_githooks.py"
# The kit folders: run-checks --gate runs every runner when a changed file is under one (#2018).
KIT = (".claude", ".process")
# Each runner's inputs outside KIT, by its path in the checkout (#2018; architect ruling 14:42:20 EST 2026-11-16):
# run-checks --gate runs it only when a changed file is under KIT, or is one of its inputs or under one. A runner
# missing here always runs.
MIRROR_INPUTS = (".github/skills", ".github/agents", ".github/instructions", "CLAUDE.md", "AGENTS.md")
RUNNER_INPUTS = {
    ".claude/hooks/tests/run_review_limit.py": (),
    ".claude/scripts/tests/run_iteration_cascade.py": (),
    ".claude/scripts/tests/run_pr_2126_replay.py": (),
    ".claude/scripts/tests/run_save_verdict_comment.py": (),
    ".claude/scripts/tests/run_capture_screens.py": MIRROR_INPUTS,
    ".claude/scripts/tests/run_controlled_bff_pair.py": (
        "api/test/Api.Payments.Tests/ControlledWorkers", "web/package.json"),
    ".claude/scripts/tests/run_export_tree.py": MIRROR_INPUTS,
    ".claude/scripts/tests/run_issue_iteration.py": (),
    ".claude/scripts/tests/run_mutant_workspace.py": MIRROR_INPUTS,
    ".claude/scripts/tests/run_save_report.py": (),
    ".claude/scripts/tests/run_stage_hook_build.py": (".github/skills/team-performance-review/SKILL.md",),
    ".process/scripts/tests/run_manual_ops_audit.py": (),
    ".process/scripts/tests/run_plan_tab.py": (".github/skills",),
    ".process/scripts/tests/run_row_runner.py": ("shared/tools/sql_fixture.py",),
    ".process/scripts/tests/run_row_timing.py": (),
    ".process/scripts/tests/run_suite_split.py": ("api/test/Api.Payments.Tests/ControlledWorkers", "web/playwright.config.ts"),
    ".process/scripts/tests/run_train_promote.py": (),
    ".process/scripts/tests/run_train_publish.py": (),
    ".process/scripts/tests/run_trunk_check.py": (),
    ".process/scripts/tests/run_launch_rules.py": (),
    ".process/adapters/codex/scripts/tests/run_set_verdict.py": (),
    ".process/adapters/codex/scripts/tests/run_loop_usage.py": (),  # reads only files under .process
    ".claude/scripts/tests/run_githooks.py": (".githooks",),
    ".process/scripts/tests/run_qa_matrix_timing.py": (),
    ".claude/scripts/tests/run_check_mirrors.py": (),
    ".claude/scripts/tests/run_check_mirrors_wrappers.py": (),
    ".claude/scripts/tests/run_cleanup_processes.py": (),
    ".claude/scripts/tests/run_delivery_check.py": (),
    ".claude/scripts/tests/run_delivery_exemptions.py": (),
    ".claude/scripts/tests/run_director_activity.py": (),
    ".claude/scripts/tests/run_edit_issue.py": (),
    ".claude/scripts/tests/run_exemption_wiki_check.py": ("wiki",),
    ".claude/scripts/tests/run_gh_gate.py": (),
    ".claude/scripts/tests/run_heavy_lane.py": (),
    ".claude/scripts/tests/run_heavy_lane_kit.py": (),
    ".claude/scripts/tests/run_new_issue.py": (),
    ".claude/scripts/tests/run_new_issue_train_merge.py": (),
    ".claude/scripts/tests/run_open_pr.py": (),
    ".claude/scripts/tests/run_plan_status.py": (),
    ".claude/scripts/tests/run_preflight.py": ("shared/tools/session_sql_pool_rows.json",
                                               "shared/tools/sql_fixture.py"),
    ".claude/scripts/tests/run_rate_limit_wakeup.py": (".github/skills/team-orchestration/SKILL.md",),
    ".claude/scripts/tests/run_record_exemption.py": ("wiki",),
    ".claude/scripts/tests/run_train_exemption_boundary.py": (".github/skills",),
    ".claude/scripts/tests/run_train_exemption_flow.py": ("wiki",),
    ".claude/scripts/tests/run_resume_check.py": (),
    ".claude/scripts/tests/run_run_checks.py": (),
    ".claude/scripts/tests/run_scheduled_jobs.py": (),
    ".claude/scripts/tests/run_timer_plan.py": (),
    ".claude/scripts/tests/run_select_next.py": (".github/agents",),
    ".claude/scripts/tests/run_select_requirement.py": (),
    ".claude/scripts/tests/run_set_status.py": (),
    ".claude/scripts/tests/run_set_status_users.py": (),
    ".claude/scripts/tests/run_start_task.py": (),
    ".claude/scripts/tests/run_state.py": (),
    ".claude/scripts/tests/run_status_report.py": (),
    ".claude/scripts/tests/run_write_protection.py": (),
    ".claude/hooks/tests/run.py": (),
    ".claude/hooks/tests/run_board.py": (),
    ".claude/hooks/tests/run_brief_checked.py": (),
    ".claude/hooks/tests/run_command_guard.py": (),
    ".claude/hooks/tests/run_dispatch_status.py": (),
    ".claude/hooks/tests/run_guardrail_integrity.py": (),
    ".claude/hooks/tests/run_hookio.py": (),
    ".claude/hooks/tests/run_kit_hooks.py": (),
    ".claude/hooks/tests/run_launch.py": (),
    ".claude/hooks/tests/run_message_times.py": (),
    ".claude/hooks/tests/run_project_keys.py": (),
    ".claude/hooks/tests/run_project_schema.py": (),
    ".claude/hooks/tests/run_readme_cases.py": (),
    ".claude/hooks/tests/run_registry_reminder.py": (),
    ".claude/hooks/tests/run_reply_times.py": (),
    ".claude/hooks/tests/run_rows.py": (),
    ".claude/hooks/tests/run_session_state.py": (),
    ".claude/hooks/tests/run_shell.py": (),
    ".claude/hooks/tests/run_stubs.py": (),
    ".claude/hooks/tests/run_times.py": (),
    ".process/scripts/tests/run_sql_pair.py": (),
    ".process/scripts/tests/run_sql_pair_admission.py": (),
    ".process/scripts/tests/run_sql_pair_composition.py": (),
    ".process/scripts/tests/run_sql_pair_lifecycle.py": (),
    ".process/scripts/tests/run_check_mirrors.py": (),
    # Its parser environment comes from .process/scripts/requirements-instructions.txt, inside the kit (#1770).
    ".process/scripts/tests/run_check_instructions.py": (),
    # testSwitches.projects in .process/project.json: the test projects its WiredIntoTheProject check reads.
    ".process/scripts/tests/run_check_test_switches.py": ("api/test", "shared/test", "ddl/tests"),
    ".process/scripts/tests/run_codex_agents.py": (".coaching",),  # also scans the coaching instructions (#2408)
    # Codex's scheduled prompt files (#2456): it also reads AGENTS.md, which lists their entry points.
    ".process/scripts/tests/run_codex_scheduled_prompts.py": ("AGENTS.md",),
    ".process/scripts/tests/run_commit_check.py": (".githooks",),  # HookTests run .githooks/pre-push
    ".process/scripts/tests/run_complete_check.py": (),
    ".process/scripts/tests/run_governor.py": (),
    ".process/scripts/tests/run_criteria.py": (),
    ".process/scripts/tests/run_suite_guard.py": (),
    ".process/scripts/tests/run_director_state.py": (),
    ".process/scripts/tests/run_done_guard.py": (),
    ".process/scripts/tests/run_heavy_lane.py": (),
    ".process/scripts/tests/run_heavy_lock.py": (),
    ".process/scripts/tests/run_heavy_lock_cleanup.py": (),
    ".process/scripts/tests/run_hot_files.py": (),
    ".process/scripts/tests/run_hosted_principal.py": (),
    ".process/scripts/tests/run_plan_review.py": (),
    ".process/scripts/tests/run_matrix_fixture_adapter.py": (),
    ".process/scripts/tests/run_qa_matrix_fixture.py": (),
    ".process/scripts/tests/run_qa_gate_check.py": (),
    ".process/scripts/tests/run_baseline_compare.py": (),  # reads only files under .claude and .process
    ".process/scripts/tests/run_baseline_bugs.py": (),  # runs copies of scripts and templates under .claude and .process
    ".process/scripts/tests/run_qa_matrix.py": (),
    ".process/scripts/tests/run_qa_slots.py": (),
    ".process/scripts/tests/run_queue_sim.py": (),
    ".process/scripts/tests/run_merge_replay.py": (),  # reads only files under .process
    ".process/scripts/tests/run_ready_check.py": (),
    # Reads project.json, provenance-claims.py, commit-check.py, delivery_check.py, set_status.py and start_task.py, and
    # the hooks lib (.claude/hooks/lib): all in KIT.
    ".process/scripts/tests/run_provenance_check.py": (),
    # Reads its fixture under .process/project/tests, project.json, commit-check.py and delivery_check.py: all in KIT.
    ".process/scripts/tests/run_provenance_claims.py": (),
    # Runs ../provenance-locate from a copy of the scripts it needs, with the fake gh and a fake model server on 127.0.0.1.
    ".process/scripts/tests/run_provenance_locate.py": (),
    ".process/scripts/tests/run_provenance_review_step.py": (".github/skills/provenance-check/SKILL.md",),
    # The five attribution runners copy scripts from .process (attribution_fixtures.install_scripts) and run them.
    ".process/scripts/tests/run_agent_ledger.py": (),
    ".process/scripts/tests/run_agent_note.py": (),
    ".process/scripts/tests/run_delegate.py": (),  # runs ../delegate, inside KIT
    ".process/scripts/tests/run_githooks_notes.py": (".githooks",),  # install_scripts(hooks=True) copies .githooks
    ".process/scripts/tests/run_pr_metadata.py": (),
    ".process/scripts/tests/run_run_checks.py": (),
    ".process/scripts/tests/run_run_cleanup.py": (),
    ".process/scripts/tests/run_set_status.py": (),
    ".process/scripts/tests/run_sql_cleanup.py": ("shared/tools/sql_fixture.py",),
    ".process/scripts/tests/run_sql_lease.py": (),
    ".process/scripts/tests/run_sql_pair_state.py": (),
    ".process/scripts/tests/run_sql_pair_wrapper.py": (),
    ".process/scripts/tests/run_sql_allocator_clock.py": (),
    ".process/scripts/tests/run_sql_pair_capacity.py": (),
    ".process/scripts/tests/run_sql_pool_leases.py": (),
    ".process/scripts/tests/run_review_scope.py": (),  # reads only files under .process
    ".process/scripts/tests/run_review_queue.py": (),  # reads only files under .claude and .process
    ".process/scripts/tests/run_test_environment.py": (),  # runs its moved copy under .process/project/tests
    ".process/scripts/tests/run_stream_commands.py": (),
    ".process/scripts/tests/run_test_slot.py": (),
    ".process/scripts/tests/run_train_promote.py": (),
    ".process/scripts/tests/run_train_record.py": (),  # reads only files under .process and .claude/hooks/lib
    ".process/scripts/tests/run_train_assemble.py": (),  # reads files under .process and .claude; its repositories are under $TMPDIR
}
# The certificate-creating API test (ruling N4, #398), in origin/main's worktree, and its filter: one class, by its
# full name and a closing dot. A filter that matches no test counts as an error, so a renamed test can't pass.
CERT_PROJECT = os.path.join("api", "test", "Api.Common.Tests", "Api.Common.Tests.csproj")
CERT_TEST = "LocalDevelopmentHttpTests"
CERT_FILTER = "FullyQualifiedName~Api.Common.Tests.Services.%s." % CERT_TEST
NO_TESTS_FAIL = "RunConfiguration.TreatNoTestsAsError=true"
# What the test prints when the sandbox keeps it from making its temporary keychain (#70; ruling N-A (c)).
NO_KEYCHAIN = "The specified keychain could not be found"
# git with no file-system monitor, so none starts for the temporary worktree.
GIT = ("git", "-c", "core.fsmonitor=false")
# The main check's one fetch (#399; ruling R1): its default refspec updates only refs/remotes/origin/main.
FETCH = ("fetch", "--quiet", "origin", "main")
COMMIT = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")  # a SHA-1 or SHA-256 object name
# The stack-top check's one gh call (#400; ruling Q9, S1 as revised): the last 100 merged PRs, into any base, since a
# stack merges into main as one merge commit that every PR of the stack shares, and only its bottom PR is into main.
MERGED_PRS = ("gh", "pr", "list", "--repo", "DiscipledChurch/multipli", "--state", "merged", "--limit", "100",
              "--json", "number,baseRefName,headRefOid,mergedAt,mergeCommit")
OID = re.compile(r"[0-9a-f]{40}")  # an object name gh prints (S5)
# Kept apart from COMMIT, which also takes SHA-256 names: GitHub's pr list returns 40-hex oids (#400 architect ruling).
MERGED_AT = "%Y-%m-%dT%H:%M:%S%z"


def output(*args, hint="", name=None, causes=(), long=False):
    """The stdout of the command `args`, run with TIMEOUT, or LONG_TIMEOUT when `long` is true; a Failure when its
    program can't be run, it runs longer or it exits non-zero. The exit message is the cause of the first (text,
    cause) pair in `causes` whose text its stdout holds, or else it names `name`, or else the program and its first
    argument, then `hint`."""
    code, out = state.run(*args, timeout=LONG_TIMEOUT if long else TIMEOUT)
    if code == CANT_RUN:
        raise state.Failure("%s is not on PATH or can't be run" % args[0])
    if code != 0:
        for text, cause in causes:
            if text in out:
                raise state.Failure(cause)
        raise state.Failure("%s exited %d%s" % (name or " ".join(args[:2]), code, hint))
    return out


def absolute(args, kind):
    """The one absolute path the command `args` prints; a Failure when output() gives one, or it prints none."""
    path = output(*args).strip()
    if not os.path.isabs(path) or "\n" in path:
        raise state.Failure("%s printed no absolute %s" % (" ".join(args), kind))
    return path


def git(*args, name=None, hint=""):
    """The stdout of `git <args>` with GIT's options; a Failure naming `name`, or else git and the words before the
    first option, then `hint` when git exits non-zero."""
    words = itertools.takewhile(lambda arg: not arg.startswith("-"), args)
    return output(*GIT, *args, name=name or " ".join(("git",) + tuple(words)), hint=hint)


def docker_out(*args):
    """The stdout of `docker <args>`; a Failure when docker can't be run or exits non-zero."""
    return output("docker", *args, hint="; is Docker running?")


def docker():
    docker_out("info")
    return True, "the Docker daemon answered docker info"


def fixture_module():
    """shared/tools/sql_fixture.py (ADR-0007) from the checkout holding this script, loaded with its output discarded,
    or None when it can't be loaded. Any error loading the file counts, since none of its code is this script's."""
    spec = importlib.util.spec_from_file_location("sql_fixture", SQL_FIXTURE)
    module = importlib.util.module_from_spec(spec)
    try:
        # Its output is discarded, and its exiting is one more way it can't be read; KeyboardInterrupt still stops.
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            spec.loader.exec_module(module)
    except (Exception, SystemExit):
        return None
    return module


def approved_servers(table):
    """The container names in `table` (a POOLS value) of shared/tools/sql_fixture.py (ADR-0007), from the checkout
    holding this script, or None when that can't be read or names no server."""
    module = fixture_module()
    try:
        names = [server["container"] for server in getattr(module, table).values()]
    except (Exception, SystemExit):  # the table's own code may exit; KeyboardInterrupt still stops
        return None
    if names and all(isinstance(name, str) for name in names):
        return names
    return None


def container_state(name):
    """The state `docker ps -a` lists for the container named `name`; a Failure unless it lists exactly one."""
    states = [line.partition(" ")[2] for line in docker_out("ps", "-a", "--format", "{{.Names}} {{.State}}")
              .splitlines() if line.partition(" ")[0] == name]
    if not states:
        raise state.Failure("no container is named %s; preflight never creates one" % name)
    if len(states) > 1:
        raise state.Failure("docker ps listed %s %d times" % (name, len(states)))
    return states[0]


def sql_server(name):
    """Pass when the container `name` is running; start it, and only it, when it is exited, and read its state back."""
    before = container_state(name)
    if before == "running":
        return True, "the container is running"
    if before != "exited":
        return False, "the container is %s; preflight starts only an exited container" % before
    code, _ = state.run("docker", "start", name, timeout=TIMEOUT)
    if code != 0:
        return False, "the container was exited and docker start exited %d" % code
    after = container_state(name)
    if after != "running":
        return False, "docker start exited 0, but the container is %s" % after
    return True, "the container was exited; docker start started it and it is running"


def session_server(fixture, name, entry):
    """Check and start the session container `name` as sql_server does, then pass only when sql_fixture.py's own
    session_server (`fixture`'s, #1564) accepts what its one docker inspect shows for `entry`, the selected_servers
    entry of that container (#1577). Docker's output and the container's environment are never read here. Any other
    error it raises, or its exiting, fails the line naming that error's type; KeyboardInterrupt still stops."""
    passed, detail = sql_server(name)
    if not passed:
        return passed, detail
    try:
        fixture.session_server({"container": name}, entry)
    except ValueError as error:
        return False, "%s, but sql_fixture.py refused it: %s" % (detail, error)
    except (OSError, subprocess.SubprocessError) as error:
        return False, "%s, but docker inspect couldn't run (%s)" % (detail, type(error).__name__)
    except (Exception, SystemExit) as error:
        return False, "%s, but sql_fixture.py's session_server failed (%s)" % (detail, type(error).__name__)
    return True, "%s; docker inspect shows it is session pool %s's own container" % (detail, entry["pool"])


def listed_once(table, named):
    """The check ("sql <name>", check) of each (name, check) pair in `named`, in order; a container named more than once
    in `table` is one failing check instead, at its first place, and is never looked up."""
    names = [name for name, _ in named]
    checks = []
    for index, (name, check) in enumerate(named):
        if names.count(name) == 1:
            checks.append(("sql " + name, check))
        elif names.index(name) == index:
            detail = "%s is listed more than once in %s" % (name, table)
            checks.append(("sql", lambda detail=detail: (False, detail)))
    return tuple(checks)


def session_checks(fixture):
    """One check per container of the session pool sql_fixture.py's selected_servers selects (#1577), in its order,
    a container it names more than once being one failing check (listed_once); one failing check with its refusal
    when it refuses the pool name, or naming it when the module is None, or it exits, names no container or can't
    give the containers. KeyboardInterrupt still stops."""
    try:
        named = [(entry["container"], functools.partial(session_server, fixture, entry["container"], entry))
                 for entry in fixture.selected_servers().values()]
        if named:
            return listed_once("selected_servers", named)
    except ValueError as error:
        return (("sql", lambda detail=str(error): (False, detail)),)
    except (Exception, SystemExit):
        # No module, or selected_servers raised another error, exited or gave no usable containers: the one can't-read
        # line below; KeyboardInterrupt still stops.
        pass
    return (("sql", lambda: (False, "can't read selected_servers from %s" % SQL_FIXTURE)),)


def sql_checks():
    """One check per approved SQL server of the MULTIPLI_SQL_POOL pool, in its table's order, or one failing check
    when its table can't be read; any value but unset and codex is sql_fixture.py's to select or refuse
    (session_checks). A container named more than once is one failing check, at its first place, and is never looked
    up."""
    pool = os.environ.get("MULTIPLI_SQL_POOL")
    if pool not in POOLS:
        return session_checks(fixture_module())
    table = POOLS[pool]
    names = approved_servers(table)
    if names is None:
        return (("sql", lambda: (False, "can't read %s from %s" % (table, SQL_FIXTURE))),)
    return listed_once(table, [(name, functools.partial(sql_server, name)) for name in names])


def homebrew_prefix():
    """The folder `brew --prefix` prints, symbolic links followed; a Failure when brew can't give one."""
    return os.path.realpath(absolute(("brew", "--prefix"), "folder"))


def homebrew_problem(path):
    """Why `path`, the jscpd first on PATH (None when there is none), isn't the Homebrew jscpd, or None when it is."""
    if path is None:
        return "jscpd is not on PATH"
    try:
        prefix = homebrew_prefix()
    except state.Failure as error:
        return "%s, so %s can't be checked" % (error, path)
    resolved = os.path.realpath(path)
    if os.path.commonpath([resolved, prefix]) != prefix:
        return "%s resolves to %s, outside the Homebrew prefix %s" % (path, resolved, prefix)
    return None


def bundled(root):
    """(present, unchecked): the bundled jscpd paths in the project folder `root` that are present (a broken
    symbolic link counts) and, for each one that can't be looked up, "<path>: <reason>"."""
    present, unchecked = [], []
    for relative in BUNDLED:
        path = os.path.join(root, relative)
        try:
            os.lstat(path)
        except (FileNotFoundError, NotADirectoryError):  # a file in place of a folder on the way holds no jscpd
            continue
        except OSError as error:
            unchecked.append("%s: %s" % (path, error.strerror))
            continue
        present.append(path)
    return present, unchecked


def jscpd():
    path = shutil.which("jscpd")
    problem = homebrew_problem(path)
    problems = [problem] if problem else []
    found, unchecked = bundled(state.project_dir())
    if found:
        problems.append("bundled jscpd present: " + ", ".join(found))
    problems.extend("can't check " + entry for entry in unchecked)
    if problems:
        return False, "; ".join(problems)
    return True, "%s is the Homebrew jscpd and no bundled jscpd is present" % path


def file_bytes(path, name):
    """The bytes of the file `path`; a Failure naming `name` when it isn't a file, which a pipe that would hold the
    script isn't, or can't be read."""
    if not os.path.isfile(path):
        raise state.Failure("%s is not a file" % name)
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError as error:
        raise state.Failure("can't read %s: %s" % (name, error.strerror))


def gh_gate():
    """Pass only when the installed gate has the bytes of gh_gate.py in the checkout holding this script (#1138)."""
    installed = file_bytes(os.path.expanduser(GATE_INSTALL), GATE_INSTALL)
    source = file_bytes(os.path.join(os.path.dirname(os.path.abspath(__file__)), os.path.basename(GATE_SOURCE)),
                        GATE_SOURCE)
    if installed != source:
        return False, "%s differs from %s" % (GATE_INSTALL, GATE_SOURCE)
    return True, "%s matches %s" % (GATE_INSTALL, GATE_SOURCE)


def commit_of(ref, name=None, hint=""):
    """The commit the local `ref` names; a Failure "can't read <name>: <why>" (`name` defaults to `ref`) when git
    can't give one, `why` ending in `hint` when git rev-parse exits non-zero."""
    name = name or ref
    try:
        sha = git("rev-parse", "--verify", "--quiet", ref + "^{commit}", hint=hint).strip()
    except state.Failure as error:
        raise state.Failure("can't read %s: %s" % (name, error))
    if not COMMIT.fullmatch(sha):
        raise state.Failure("can't read %s: git rev-parse printed no commit for %s" % (name, name))
    return sha


def main_branch():
    """Fetch origin's main (ruling R1), then pass only when the local main and origin/main name the same commit."""
    git(*FETCH, name="git fetch origin main")
    # Each by its full name, so a tag or branch named main or origin/main can't stand in for it (rulings Q1 and the
    # #399 QA round; as state.py's branch heads).
    local, origin = commit_of("refs/heads/main", "main"), commit_of("refs/remotes/origin/main", "origin/main")
    if local != origin:
        return False, ("main %s differs from origin/main %s; don't run gh stack rebase or gh stack sync until they "
                       "match" % (local[:state.SHORT_SHA], origin[:state.SHORT_SHA]))
    return True, "main and origin/main are both %s" % local[:state.SHORT_SHA]


MergedPr = collections.namedtuple("MergedPr", "number base head merged at merge")


def merged_pr(row):
    """The MergedPr of one row gh pr list printed (`at` is its mergedAt as printed); a Failure naming the first field
    that isn't valid."""
    if not isinstance(row, dict):
        raise state.Failure("gh pr list printed a row that isn't an object")
    merge = row.get("mergeCommit")
    values = (row.get("number"), row.get("baseRefName"), row.get("headRefOid"), row.get("mergedAt"),
              merge.get("oid") if isinstance(merge, dict) else None)
    number, base, head, at, oid = values
    merged = None
    if isinstance(at, str):
        with contextlib.suppress(ValueError):
            # As gh prints it ("2026-11-04T03:37:55Z"); %z takes Z or an offset, so the time is never naive.
            merged = datetime.datetime.strptime(at, MERGED_AT)
    checks = (("number", type(number) is int and number > 0), ("baseRefName", isinstance(base, str) and base != ""),
              ("headRefOid", isinstance(head, str) and OID.fullmatch(head)), ("mergedAt", merged is not None),
              ("mergeCommit", isinstance(oid, str) and OID.fullmatch(oid)))
    for field, valid in checks:
        if not valid:
            raise state.Failure("gh pr list printed a PR with no valid %s" % field)
    return MergedPr(number, base, head, merged, at, oid)


def merged_prs():
    """The merged PRs gh lists (MERGED_PRS); a Failure when gh can't list them or prints a row that isn't one."""
    out = output(*MERGED_PRS, name="gh pr list")
    try:
        rows = json.loads(out)
    except ValueError:
        raise state.Failure("gh pr list printed output that isn't JSON")
    if not isinstance(rows, list):
        raise state.Failure("gh pr list printed JSON that isn't a list")
    return [merged_pr(row) for row in rows]


def last_merged(prs, what):
    """The PR of `prs` merged last, by instant, never by list order; a Failure naming `what` when two share that
    time."""
    last = max(pr.merged for pr in prs)
    tied = sorted((pr for pr in prs if pr.merged == last), key=lambda pr: pr.number)
    if len(tied) > 1:
        raise state.Failure("#%d and #%d were both merged last, at %s, so %s is unknown"
                            % (tied[0].number, tied[1].number, tied[0].at, what))
    return tied[0]


def listed(label, text):
    """`label` and each line of `text` under it, indented, or "none" when it has none."""
    return "\n  %s:%s" % (label, "".join("\n    " + line for line in text.splitlines() or ["none"]))


def stack_top():
    """Pass only when origin/main's tree is the last merged stack top's (#400; ruling Q9, S1 as revised): the PR into
    main merged last gives the merge commit, and the PR merged last in that merge commit is the top. Otherwise list
    the commits on each side and the diff stat."""
    origin = commit_of("refs/remotes/origin/main", "origin/main")  # the ref the main check's fetch updated
    prs = merged_prs()
    into_main = [pr for pr in prs if pr.base == "main"]
    if not into_main:
        raise state.Failure("gh pr list listed no PR merged into main")
    bottom = last_merged(into_main, "the last merge into main")
    merge = "#%d's merge %s" % (bottom.number, bottom.merge[:state.SHORT_SHA])
    top = last_merged([pr for pr in prs if pr.merge == bottom.merge], "the top of " + merge)
    head = "#%d's head" % top.number
    name = "%s %s, the top of %s" % (head, top.head[:state.SHORT_SHA], merge)
    commit_of(top.head, name, hint="; run git fetch to get it")  # preflight fetches nothing more itself
    code, _ = state.run(*GIT, "diff", "--quiet", top.head, "refs/remotes/origin/main", timeout=TIMEOUT)
    if code == CANT_RUN:
        raise state.Failure("git is not on PATH or can't be run")
    if code == 0:
        return True, "origin/main matches %s %s" % (head, top.head[:state.SHORT_SHA])
    if code != 1:
        raise state.Failure("git diff exited %d" % code)
    on_main = git("log", "--oneline", "--no-merges", top.head + "..refs/remotes/origin/main")
    in_top = git("log", "--oneline", "--no-merges", "refs/remotes/origin/main.." + top.head)
    stat = git("diff", "--stat", top.head, "refs/remotes/origin/main")
    return False, ("origin/main %s differs from %s" % (origin[:state.SHORT_SHA], name)
                   + listed("commits on origin/main that aren't in " + head, on_main)
                   + listed("commits in %s that aren't on origin/main" % head, in_top)
                   + listed("git diff --stat %s origin/main" % top.head[:state.SHORT_SHA], stat))


# The checks that need nothing loaded; main runs sql_checks() between them, after its guards. The stack top runs
# after main's fetch and before the runners (S4).
CHECKS = (("docker", docker), ("jscpd", jscpd), ("gh gate", gh_gate), ("main", main_branch), ("stack top", stack_top))


def changed_plan_records():
    """The paths under .process-records/plans/ that differ between the merge base of HEAD and origin/main and this worktree,
    added, changed or deleted, and the untracked ones there (#2321, criterion 6). Contents are never read."""
    base = git("merge-base", "HEAD", "refs/remotes/origin/main").strip()
    fields = git("diff", "--name-status", "--no-renames", "-z", base, "--", PLANS).split("\0")
    untracked = git("ls-files", "--others", "--exclude-standard", "-z", "--", PLANS).split("\0")
    return sorted({path for path in fields[1::2] + untracked if path})


def plan_tasks(task):
    """The task numbers whose plan record the worktree needs, in order: `task` when given, else the number of an
    `issue-<n>-...` current branch, else that of every plan record that differs from origin/main, each taken from its
    file name, which must be a plan record's. A Failure names a git call that fails or a file name that isn't one."""
    if task is not None:
        return [task]
    found = ISSUE_BRANCH.match(git("branch", "--show-current").strip())
    if found:
        return [int(found.group(1))]
    numbers = set()
    for path in changed_plan_records():
        match = PLAN_RECORD.fullmatch(path)
        if not match:
            raise state.Failure("%s is not a plan record name" % path)
        numbers.add(int(match.group(1)))
    return sorted(numbers)


def plan_gate(number):
    """(passed, detail) of `plan-review gate <number>`, run in the project folder: the approved version when it exits 0,
    else its own line, unchanged, for every nonzero exit. Its stderr is read, so it doesn't go through state.run."""
    try:
        done = subprocess.run([PLAN_REVIEW, "gate", str(number)], cwd=state.project_dir(), stdin=subprocess.DEVNULL,
                              capture_output=True, encoding="utf-8", errors="replace", timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        raise state.Failure("plan-review gate %d timed out after %s seconds" % (number, TIMEOUT))
    except OSError as error:
        raise state.Failure("plan-review can't run: %s" % error)
    line = done.stderr.strip() or "plan-review gate exited %d" % done.returncode
    if done.returncode != 0:
        return False, line
    try:
        return True, "#%d version %d approved" % (number, json.loads(done.stdout)["version"])
    except (ValueError, KeyError, TypeError):
        return False, "plan-review gate for #%d exited 0 and printed no approved version" % number


def plan_check(task):
    """One (passed, detail) per task the worktree needs a plan for (plan_tasks), each from plan_gate; one passing line
    when there is none (the project folder is no task's worktree)."""
    numbers = plan_tasks(task)
    if not numbers:
        return [(True, "no task in this worktree")]
    return [plan_gate(number) for number in numbers]


def timed_out(error):
    """Whether the Failure `error` is state.run's timeout, which names the command."""
    return isinstance(error.__cause__, subprocess.TimeoutExpired)


def remove_stopped(tree):
    """Remove what can be of the worktree `tree` after its add was stopped: Ctrl-C (or another stop) or a timeout
    while git adds it may leave the worktree made and still locked ("initializing"), which only a double --force
    removes."""
    with contextlib.suppress(state.Failure):
        git("worktree", "remove", "--force", "--force", tree)
    with contextlib.suppress(OSError):
        os.rmdir(tree)


@contextlib.contextmanager
def worktree(sha, report):
    """A detached worktree of `sha` in a new folder in TMPDIR, named by its resolved path (dotnet's restore loses
    project references through a linked path, such as macOS's /tmp), removed with `git worktree remove --force`
    however the block ends, a failure to remove it being a failing "worktree" `report`; a Failure when it can't be
    made. Git reads a relative path from the project folder, so TMPDIR must be absolute. When the add itself is
    stopped (Ctrl-C) or times out (Codex F1, #429), remove_stopped's best-effort `git worktree remove --force --force`
    removes it even while git's "initializing" lock holds."""
    parent = os.environ.get("TMPDIR")
    if not os.path.isabs(parent or ""):
        raise state.Failure("TMPDIR is not an absolute folder (%r)" % parent)
    try:
        tree = os.path.realpath(tempfile.mkdtemp(prefix="multipli-preflight-", dir=parent))
    except OSError as error:
        raise state.Failure("can't make a folder in %s: %s" % (parent, error.strerror))
    try:
        git("worktree", "add", "--detach", tree, sha)
    except state.Failure as error:
        if timed_out(error):  # stopped as Ctrl-C stops it, so it may have made the worktree (Codex F1, #429)
            remove_stopped(tree)
            raise
        try:
            os.rmdir(tree)  # a failed add leaves the folder as it was
        except OSError as rmdir_error:
            raise state.Failure("%s, and %s can't be removed: %s" % (error, tree, rmdir_error.strerror))
        raise
    except BaseException:
        remove_stopped(tree)
        raise
    try:
        yield tree
    finally:
        try:
            git("worktree", "remove", "--force", tree)
        except state.Failure as error:
            report("worktree", False, "%s, so %s remains" % (error, tree))


def runner_names(tree, folder=RUNNERS):
    """Every run.py and run_*.py directly in `folder` of `tree`, in sorted() order; for RUNNERS, HOOK_RUNNER first,
    even when it is missing."""
    found = sorted(os.path.basename(path) for pattern in ("run.py", "run_*.py")
                   for path in glob.glob(os.path.join(glob.escape(tree), folder, pattern)))
    if folder != RUNNERS:
        return found
    return [HOOK_RUNNER] + [name for name in found if name != HOOK_RUNNER]


def real_git_first():
    """PATH with the folder of the real git (`xcrun --find git`) first; a Failure when xcrun can't give one."""
    return os.path.dirname(absolute(("xcrun", "--find", "git"), "path")) + os.pathsep + os.environ.get("PATH", "")


def run_runner(tree, name):
    """(passed, detail) for the runner `name` in `tree`, run with python3 -I -B, its output discarded; HOOK_RUNNER runs
    with the real git first on PATH."""
    path = os.path.join(tree, RUNNERS, name)
    if not os.path.isfile(path):
        return False, "%s is not a file" % os.path.join(RUNNERS, name)
    command = (sys.executable, "-I", "-B", path)
    if name == HOOK_RUNNER:
        try:
            command = ("env", "PATH=" + real_git_first()) + command
        except state.Failure as error:
            return False, "%s, so the real git can't be put first on PATH" % error
    try:
        code, _ = state.run(*command, timeout=LONG_TIMEOUT)
    except state.Failure as error:
        if timed_out(error):
            return False, str(error)
        return False, "printed output that can't be decoded"
    return code == 0, "exited %d" % code


def cert_command(project):
    """The one plain `dotnet test` call that runs CERT_TEST in the test project `project`."""
    return "dotnet", "test", "-m:1", project, "--filter", CERT_FILTER, "--", NO_TESTS_FAIL


def certificate_test(tree):
    """(passed, detail) for CERT_TEST in `tree`, run by one plain `dotnet test -m:1` (no wrapper, so a sandbox
    exclusion for "dotnet test *" can match it; 855e64e), its output discarded. A project that isn't a file isn't
    run. When it fails on the sandbox's keychain error, the detail gives the plain command to run instead, for the
    project folder's test project, since the worktree is removed (ruling N-A (c))."""
    path = os.path.join(tree, CERT_PROJECT)
    if not os.path.isfile(path):
        return False, "%s is not a file" % CERT_PROJECT
    plain = " ".join(shlex.quote(arg) for arg in cert_command(os.path.join(state.project_dir(), CERT_PROJECT)))
    sandboxed = "dotnet test can't reach the keychain inside the sandbox; run it as a plain command: " + plain
    try:
        output(*cert_command(path), causes=((NO_KEYCHAIN, sandboxed),), long=True)
    except state.Failure as error:
        return False, str(error)
    return True, "%s passed" % CERT_TEST


def runners(report):
    """Run each runner, then the certificate test, on origin/main, in a temporary worktree, and `report` one line for
    each; or one failing "runners" line when there is no worktree to run them in."""
    try:
        sha = commit_of("refs/remotes/origin/main", "origin/main")  # the ref the main check's fetch updated
    except state.Failure as error:
        report("runners", False, str(error))
        return
    try:
        with worktree(sha, report) as tree:
            checks = [("runner " + name, functools.partial(run_runner, tree, name)) for name in runner_names(tree)]
            for name, check in checks + [("certificate test", functools.partial(certificate_test, tree))]:
                passed, detail = check()
                report(name, passed, "%s on origin/main %s" % (detail, sha[:state.SHORT_SHA]))
    except state.Failure as error:
        report("runners", False, str(error))


def parse_args(args):
    """(task, pool): the number after --task and the name after --pool, each None when absent; a ValueError for
    anything else (another argument, an option given twice or with no value, or a task that isn't a positive number of
    at most nine digits)."""
    if len(args) % 2:
        raise ValueError(args)
    options = {}
    for option, value in zip(args[::2], args[1::2]):
        if option not in OPTIONS or option in options:
            raise ValueError(args)
        options[option] = value
    task = options.get("--task")
    if task is not None and not re.fullmatch(r"[1-9][0-9]{0,8}", task):
        raise ValueError(args)
    return (None if task is None else int(task)), options.get("--pool")


def main(args):
    try:
        task, pool = parse_args(args)
    except ValueError:
        print(USAGE, file=sys.stderr)
        return 1
    if pool is not None:
        # The argument selects the pool for this run and beats MULTIPLI_SQL_POOL, which stays the fallback (#2301); the
        # value reaches sql_checks and sql_fixture.py's selected_servers through this process's own environment.
        os.environ["MULTIPLI_SQL_POOL"] = pool
    # state.run runs every command in the project folder, so without one each check would fail for the wrong reason.
    if not os.path.isdir(state.project_dir()):
        print("FAIL project: %s is not a folder" % state.project_dir())
        return 2
    if not os.access(state.project_dir(), os.X_OK):
        print("FAIL project: %s can't be entered" % state.project_dir())
        return 2
    failed = []

    def report(name, passed, detail):
        # Flushed, so each line shows as its check ends; the runners take minutes.
        print("%s %s: %s" % ("PASS" if passed else "FAIL", name, detail), flush=True)
        failed.append(not passed)

    for name, check in CHECKS[:1] + sql_checks() + CHECKS[1:] + (("plan", functools.partial(plan_check, task)),):
        try:
            results = check()
        except state.Failure as error:
            results = (False, str(error))
        # A check that gives a list reports one line per result (the plan check, one per task).
        for passed, detail in results if isinstance(results, list) else [results]:
            report(name, passed, detail)
    runners(report)
    return 2 if any(failed) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
