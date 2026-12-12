---
name: domain-rule-testing
description: "Verify multipli entitlements, licensing, commerce, invitations, privacy and roles with boundary, authorization, concurrency and retry tests."
---

# Domain-rule testing

Test approved backlog rules. Don't write a test that expects behavior that is
still an open question: an unresolved entry in
`wiki/context/Open-Questions.md`, an open Question issue (`questions` skill)
under the task or its Feature, Requirement or Bug, or an unchecked item in the issue that holds the
questions moved out of that page.

1. Map the assigned acceptance criteria to unit, API integration, database and
   end-to-end tests using the existing tools. Keep fixtures synthetic and deterministic.
2. Pick the cases below that apply. Don't add unrelated scope.

| Authoritative requirements | Test techniques |
| --- | --- |
| [Access #8](https://github.com/DiscipledChurch/multipli/issues/8) | Isolate each approved source, compose sources, and test transitions and denied principals |
| [Pools #25](https://github.com/DiscipledChurch/multipli/issues/25) | Boundary values, concurrent changes, identity deduplication and committed-state assertions |
| [Invitations #30](https://github.com/DiscipledChurch/multipli/issues/30) | Identity, token lifecycle, replay and direct endpoint authorization |
| [Checkout #20](https://github.com/DiscipledChurch/multipli/issues/20), [codes #21](https://github.com/DiscipledChurch/multipli/issues/21), [confirmation #22](https://github.com/DiscipledChurch/multipli/issues/22), [purchases #23](https://github.com/DiscipledChurch/multipli/issues/23), [refunds #24](https://github.com/DiscipledChurch/multipli/issues/24) | Monetary boundaries, provider failure, duplicate callbacks and controlled time |
| [Groups #27](https://github.com/DiscipledChurch/multipli/issues/27), [members #28](https://github.com/DiscipledChurch/multipli/issues/28), [roles #29](https://github.com/DiscipledChurch/multipli/issues/29) | Actor/resource permission matrices and state transitions via direct API requests |
| [Notes #16](https://github.com/DiscipledChurch/multipli/issues/16), [discussion #17](https://github.com/DiscipledChurch/multipli/issues/17), [chat #18](https://github.com/DiscipledChurch/multipli/issues/18) | Cross-principal isolation, direct resource requests and unsafe input rendering |

3. Test the race conditions: two requests for the last seat, double redemption,
   duplicate payment or refund callbacks, and state changing during an
   authorization check. Check the committed data and the returned result, not just
   the state of the button. For each folder, worktree or lock the code creates
   and must remove, send an interrupt (SIGINT) during the call that creates it
   and right after that call, and assert that nothing remains, locked or
   registered entries included. Also run each such row once as a probe
   against the real tool in a throwaway repository, slowing the step with a
   bounded delay (a `sleep` in a filter or wrapper); the committed test may
   use a fake.
4. Use a controlled clock for calendar boundaries and expiry. Record the approved
   timezone and rounding convention in the fixtures.
5. Report pass, fail or blocked with the actual commands and evidence.
   - A required test that fails intermittently is a defect, even if it
     predates the change. Report it as a finding with a proposed fix the
     first time you see it, not as an advisory.
   - There are no known or baseline failures. A failing test is never an
     accepted baseline. "Same failing set as the baseline", "no new
     failures" or "only the known failures" is not a pass. Report every
     failure, old or new, as a failure, and fix it before the verdict. If
     the code belongs to another role, send it to the architect as a
     blocking finding.
   - When a test fails because a fixture or test database isn't set up, set
     it up and run the test again; don't report it as environmental.
   - A check that can't be run is reported as blocked, never as passed.
     Before calling it blocked, rerun it once without the sandbox-denied
     write its error names; never hand it to the user.
   - Before any run in a tree whose sources were replaced (`git archive`,
     `rsync`, `cp`, or restoring a mutant), delete its `bin` and `obj`
     folders or build with `--no-incremental`. Replaced sources can be dated
     older than the build outputs (`git archive` stamps the commit time;
     `rsync -a` keeps old times), so an incremental build can skip the new
     code. Then show that the binary is the code you meant to test before
     you report a result: a marker string found in the built DLL, or a
     build line in the log. For a mutant or replaced-source run in a
     workspace, `.claude/scripts/mutant-workspace.sh build <solution>
     --marker <text>` deletes the copy's `bin` and `obj` folders, builds
     with `-m:1 --no-incremental` and prints the marker or build line.
     When something fails, check "is this the code I think it is?" first,
     and only then call it a defect. This applies to QA, developers and
     mutant runs.
6. Before handoff, developers:
   - Run the affected suites unfiltered (for example
     `node --test data/tests/*.test.mjs`, not a `--test-name-pattern` or
     `--filter` subset). For C#, run the unit tests of your task's streams with
     `.claude/scripts/heavy-lane.sh bash .process/project/test-stream.sh task`,
     which runs every solution's tests for those streams. Never run `dotnet test`
     on every solution or the whole suite: a Claude agent doesn't (#2303).
     The heavy-run wrapper refuses the whole suite and e2e; it still allows
     `dotnet test <solution>`, so that part of the rule is yours to keep.
   - Give a refactor that adds a guard or any other new behavior its own
     test that fails first.
   - Run each new test and save its failing output to a log before the
     production edit that makes it pass, including helpers and guards added
     while refactoring. List each new test with its red log in the
     hand-back. A red counts only when the new test ran and failed, and the
     log names that test.
   - Commit the red-first stub as its own commit: the real signatures, the
     wrong behavior and the new tests. Its message says it's the failing
     stub and names each failing test. Commit the passing code as the next
     commit, in the same PR, and never squash the two together. A stub
     commit is the only commit on a branch that may fail, and only on its
     own new tests and on checks that run them (its message names those
     too); every other commit passes. When a do-nothing stub would pass a
     new test of new behavior, as it does a test that something doesn't
     happen, the stub does the wrong thing that test rejects, only on that
     test's path, so the test fails on it and no older test does. If it
     can't, stop and report the test. A new-behavior test that still
     passes has no red. Code already correct keeps the mutation-red
     bullet below.
   - Label a failing run captured afterward, by removing the code again, as
     retrospective red, never as red-first. Through iteration MVP6, a
     labeled retrospective red meets red-first for a test written after
     its code, and pushed history is never rewritten to reorder it
     (product owner, received by 17:30:42 EST on 2026-11-11: "yes, only
     through MVP6"). After MVP6, red-first is required again.
   - Mutation-red: a new test for code that is already correct may use
     mutation-red instead. Label it, and QA reproduces the planted fault.
     New behavior and bug fixes still need red-first.
   - A test of new behavior written after the stub commit goes back into
     it: before hand-back, while the branch is unpushed, rebuild the stub
     with the test, log its failure there, labeled retrospective red,
     and name it in the stub's message. Never label it mutation-red.
   - If removing a member stops production code from compiling, keep its
     signature and remove only its behavior (throw or return a wrong value),
     so the test compiles and fails on its assertion.
   - Before you say a changed test's assertions are unchanged, run
     `git diff -U0 <base> -- <changed test files>` and confirm that no added
     or removed line holds an assertion (`Assert`, `Verify`, `Should`);
     otherwise list each old and new assertion.
   - Run the `web` package's `dup:check` in an export of tracked files,
     never in the live tree, where untracked folders you didn't create add
     clones. Run
     `.claude/scripts/export-tree.sh HEAD --overlay --run dup-check` (add
     `--add <folder>` for a new folder you created). It exports `HEAD`, adds
     your changed and new files, removes the files you deleted, and from the
     export's `web/` folder runs the `dup:check` script's own command,
     `jscpd --config ../.jscpd.json`, not `pnpm dup:check`, which installs
     packages first. Its config (`threshold: 0`) fails on
     any clone in the paths it lists. Report its exit code (0 means no
     clones), the clone count and the export's path. Don't write your own
     comparison script.
7. When you fold duplicated tests into a shared helper, every value the old
   tests asserted must still be asserted. List the asserted parameters before
   and after the fold, and include both lists in the handoff.

   The same applies when you rewrite an assertion for any other reason, such
   as removing an environment dependency. Run at least one mutant that the
   old assertion caught against the new one, and show that it still fails.
   If keeping the assertion's strength would rename a test case, ask the
   architect; never narrow the assertion to keep a name.

   Splitting a test follows the same rule.
   - List every assertion and data row of the old test, each with the new
     test that carries it.
   - An assertion that links two methods or features can't be dropped. That
     covers state one method leaves and another reads, and two
     registrations together. Keep it in an integration test, which the
     one-method rule allows.
   - Before handoff, run the old test's own mutant (one that kills the old
     test) against the new tests, as well as each new test's own mutant.
8. Before handoff, run mutants on your own new or changed guards. For each
   new condition, branch or loop exit, try at least these, one at a time:
   - negate the condition;
   - delete the guard;
   - move the boundary (for example `>=` to `>`, or 500 to 400).

   For each constant set, table or pattern the new code matches against,
   also remove one entry at a time, and drop each regex anchor, optional
   group or quantifier. For each text the code looks for inside another
   text (a substring or `in` check on output or an error), also shorten it
   to one of its words, and show that a test fails whose input holds a
   different message with that word. For each membership test against a
   set (`arg not in FLAGS`), also replace it with a test against the set
   joined into one string (`arg not in "--gate --e2e"`); for each pattern,
   also let it accept one extra trailing character (`/?`). Show that a
   test fails for each.

   For each value the code must pass on unchanged (a body, a title, file
   bytes), use a fixture that every normalization would change: a leading
   newline, trailing spaces, a non-ASCII character and no final newline.
   Give at least one path argument in relative form.

   For each argument a new method passes on to another call, such as an
   isolation level, a cancellation token, a logger or a clock, also replace
   it with the default (`IsolationLevel.ReadCommitted`,
   `CancellationToken.None`, `NullLogger.Instance`, `TimeProvider.System`)
   and show that a test fails.

   For each pair of guards in a row whose refusals differ (exit code or
   message), swap their order. For each "never", "only" or "no other" in a
   criterion or ruling, add the forbidden action (an extra call of any
   kind, a write, a close) on each exit path in turn, the success path and
   every refusal or failure branch, and show that a test fails for each
   one. Do this in each function on the path, the outer callers included:
   a `sleep` or second call added in `main`, as well as in the reader. For
   each call that
   must run in a given folder or context, run it from another one and show
   that a test fails.

   Run mutants in a scratch copy outside the repository, never in the live
   working tree that QA inspects and the architect stages from.
   `.claude/scripts/mutant-workspace.sh prepare <commit>` makes that copy,
   keeps an untouched original of each file and prints the copy's path.
   Make each mutant with Edit in the copy, never a script; one message can
   hold many Edits. After each mutant edit, run
   `mutant-workspace.sh check <path>`, which prints the diff against the
   original and fails when there is none, before you run the tests. Run
   each row with
   `mutant-workspace.sh run <timeout> --clean <seconds> --in <folder> -- <command>`:
   give every row its own timeout, at most three times the runner's clean
   run (`--clean`), and never `wait` on a batch of rows that have none.
   Start each row with the test class that covers the mutated function; a
   row that survives its class gets the full runner. After the row,
   `mutant-workspace.sh restore <path>` writes the original back and proves
   it identical with `cmp`. Run `build` and `run` outside the agent
   harness's own Bash sandbox: they isolate their child from the live tree
   with `sandbox-exec` or `bwrap`, which can't apply inside it, so they
   refuse there. Report a table of mutant, test that caught it, or
   "equivalent" with a reason, and name the copy's path. Mark a row its
   timeout ended as "timeout", never under a test's name (the script
   prints only `result: timeout` for it). A timeout is not a kill: rerun
   that row alone until a named test fails, or show it equivalent.
   Hand back only when every row is killed or shown equivalent; a
   surviving mutant you disclose is still open work. Also list every exit
   path of a retry or recovery loop and the test for each.

   These count as guards too, and need the same mutants before handoff:
   - Every owner or tenant predicate in SQL (`WHERE … UserId = @UserId`):
     drop it, and show that a test with two owners on the same lesson or
     item fails.
   - The code or CSS behind each acceptance criterion: remove it, and show
     that the criterion's test fails.
   - A guard that has to agree with a parser (HTML sanitizer, URL parser,
     SQL): compute it from that parser's own output, or check it against
     the parser in a differential test before handoff. Feed the same
     inputs to both, including implicit closes, end tags inside
     attributes and comments, and non-ASCII case folding, and assert that
     they agree. A hand-written tokenizer checked only by its own rows
     will drift from the parser. After you replace or rewrite a
     tokenizer, rerun every case file QA has sent for that guard. For a
     shell-command guard, also add a case for each operator (`;`, `&&`,
     `||`, `|`, newline) followed directly, with no space, by each form
     the guard already blocks.

   A test seam in production code may only narrow what the code reads or
   allows; it never adds a write, rename or delete path. When a brief asks
   for one that would, hand back and propose an in-process test that
   patches the module's call instead.

   Take every expected value from a literal or a fixture, never from the
   production code under test.

   A Claude agent never runs e2e (#2303). Where e2e runs (Codex, CI), each
   new or changed e2e test runs with `--repeat-each=30`, at `--workers=3`
   and at `--workers=1`, and the pass counts are reported.

## Harness setup

Docker, ports and harness variables run only through scripts, never typed by hand:
`.claude/scripts/preflight.sh` starts and checks the SQL container, and
`.claude/scripts/heavy-lane.sh` runs the tests (for a Claude agent,
`.claude/scripts/heavy-lane.sh bash .process/project/test-stream.sh task`; the whole suite
and e2e are Codex's and CI's, #2303). The `test-environment` skill runs a command
in the train or daily-merge environment with `.process/project/test-environment`.
Don't type a docker command, `--port` or `--urls`, or set `PORT`, `*_PORT`,
`MULTIPLI_*`, `ASPNETCORE_*`, `FUNCTIONS_*`, `AzureWebJobs*` or `ConnectionStrings__*` yourself;
a command carries no variable of any name (#2301): `heavy-lane.sh` takes `--pool codex` for
the reviewer, a development session's pool goes through `sql-lease run --task <n> ...`, or
`--pool <name>` on `sql_fixture.py`, `preflight.sh` or `qa-matrix.sh`. The command guard refuses the typed forms, through `sh -c`, `eval`, `env`
and a variable too; when it refuses one, report the refusal and use the script, never route
around it.
