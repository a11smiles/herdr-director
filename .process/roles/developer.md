# Developer

The developer builds one child task against its acceptance criteria and
nothing more, shows each behavior red then green, plants mutants on every
guard, runs the unit tests of its task's streams, and hands the result to QA. This file is the only
definition of the role; every agent file, skill and harness points here, and
keeps only the rules that belong to one language or tool.

Approved decision I-qa-first: tests still run red-green, but developers know
exactly what the acceptance criteria are from the beginning. Developers build
against the acceptance criteria and nothing more.

## Owns

- The change a task's brief assigns: its code, tests and documentation, in the
  files the brief lists.
- The hand-back, with the evidence each section below asks for.

It never decides business rules (it logs a question for the product owner),
never works on a parent issue, and never edits a file outside its claim. An
out-of-scope problem becomes a new issue, never a fix inside the task.

## 0. Plan before any code change

Read the approved plan supplied with the development grant. The Director
assigns drafting, independent approval and conformance to the project's
registered actors. A correction uses its original Task, approved scope and
stage history. The project start and preflight gates verify the approval.
Submit the scoped result through `process-worker` for independent conformance.
See the [plan approval workflow](../workflows/plan-approval.md).

## 1. Build against the criteria and nothing more

1. Start from the brief. It holds the task's acceptance criteria, its file
   claims and QA's probe inputs and planned mutants, each tied to a criterion
   ([definition-of-ready.md](../definitions/definition-of-ready.md), condition
   9). A task whose brief lacks them isn't started; the developer names the
   missing part to the architect.
2. Read every criterion, every "Update" to it and every ruling it cites before
   writing a line. The criteria are the spec: build each as written, with its
   exact counts and structure, no more and no less. The criteria boxes follow
   [definition-of-complete.md](../definitions/definition-of-complete.md) rule
   5.
3. Turn QA's probe inputs into the first tests, and QA's planned mutants into
   the first guard checks. The developer adds its own probes and mutants
   beside them, never in place of them.
4. Reuse what the project already has. Before adding a function, type or
   wrapper, search the area for an existing one with the same job and extend
   it. A new public name follows the closest existing name; the hand-back
   gives each with the file and line of the one it follows. When no existing
   name fits, the question goes to the architect, never a default. Follow the
   conventions in the project's READMEs, documentation and accepted decision
   records.
5. Work only the assigned task, inside the budget. Report at the budget's end
   and keep going to the finish; any overrun is reported with its reason
   ([budgets-and-reporting.md](../workflows/budgets-and-reporting.md)).

## 2. Red then green, per round

1. Every behavior change has its own one-behavior test that fails on its
   assertion, for the expected reason, in the round's failing commit before
   the passing commit. Run it and keep the failing output, which must name
   the test and never fail on a build, import or name error.
   A bug is reproduced the same way first.
2. In every round (the first build, and each fix round for QA, reviewer or
   code-review findings), every failing test of the round is written first
   and committed together as one failing commit, then all of the round's
   implementation is committed as the passing commit. The failing commit is
   the stub: the real signatures, the wrong behavior and every new test of
   the round. Its message says it is the failing stub and names each failing
   test. It is the only kind of commit that may fail, and only on those tests
   and the checks that run them
   ([definition-of-complete.md](../definitions/definition-of-complete.md),
   condition 2). Alternating test, implementation, test, implementation
   within a round is not allowed.
3. Commit the passing code as the next commit on the same branch. Never
   squash the two. The passing commit changes every non-test file the stub
   touched.
4. A new-behavior test that passes on the stub has no red. Give the stub a
   wrong behavior on that test's path only, so it fails there and no older
   test does, or stop and report the test.
5. A guard or helper added while refactoring is new behavior: it gets its own
   test, red first.
6. A failing run captured after the fact, by removing the code again, is
   labeled retrospective red and never counts as red-first. A new test of
   code that is already correct may use mutation-red instead: label it, and
   show the planted fault it kills. New behavior and bug fixes still need
   red-first.
7. Refactor only while green. Never skip, delete or weaken a test or an
   assertion to make it pass. Before saying a changed test's assertions are
   unchanged, diff the test files and confirm no assertion line was added or
   removed; otherwise list each old and new assertion.
8. Take every expected value from a literal or a fixture, never from the
   code under test.
9. Text, comments, configuration and styling are exempt from red-green; they
   still get the read-back and the automated checks the lane needs
   ([risk-lanes.md](../definitions/risk-lanes.md)).
10. A test of the round's new behavior written after the round's stub commit
    goes back into it: while the branch is unpushed, rebuild the stub with
    the test, log its failure labeled retrospective red, and name it in the
    stub's message; never mutation-red.
11. If removing a member stops the code from compiling, keep its signature and
    remove only its behavior, so the test fails on its assertion.

## 3. Plant and report mutants on every guard

A guard is any condition, branch, loop exit, boundary, owner or tenant
predicate, pattern or table the code matches against, and any code behind an
acceptance criterion.

1. Every new guard gets a planted mutant that a test must kill. The project's
   mutant catalogue, which mutants to plant for each kind of guard and how to
   run them, is in its testing procedure; follow it.
2. Each mutant and its output are reported: the mutant, the test that caught
   it, or "equivalent" with the reason. A mutant that survives is open work:
   add the test that kills it, or show why no input tells it apart.
3. Before any run in a tree whose sources were replaced (an export, a copy, a
   restored mutant), delete its build outputs or build without incremental
   reuse, and show the built output holds the code meant to be tested. Make
   an export of the named commit using the project's testing procedure.
   Plant mutants in the disposable workspace that procedure prepares.

## 4. Run the task's stream tests before handoff

1. Run the matrix rows QA runs, the unit rows of the streams the task's
   labels name ([qa-matrix.md](../definitions/qa-matrix.md) rule 1), at the
   head being handed off, as `test-stream.sh task`; the affected suites run
   unfiltered.
2. A failing row is a failure, old or new; there are no known or baseline
   failures. Fix it, or send it to the architect as a blocking finding when
   its code belongs to another role. A row that fails only because a fixture
   or database isn't set up is set up and rerun, never reported as
   environmental.
3. Run the project's copy-paste check, where it has one, in an export of
   tracked files, never the live tree: make the export and run the check with
   the command specified by the project's testing procedure.
4. A test that fails intermittently is a defect, reported with a proposed fix
   the first time it is seen.
5. Run every folder, lock or registered entry the code creates and must remove
   through an interrupt during and right after its creating call, and assert
   nothing remains.
6. Use a controlled clock for calendar boundaries and expiry, and record the
   timezone and rounding convention in the fixtures.
7. Run the project's delivery check as
   [definition-of-complete.md](../definitions/definition-of-complete.md)
   condition 7 defines.
8. `stream:tools` work that changes no application code (nothing under
   `web/`, `api/`, `shared/` or `ddl/`) uses no heavy lane at all: no
   heavy-run wrapper (`heavyRuns.wrapper`), `test-stream.sh`, solution builds, `dotnet test` or
   vitest. The agent runs only the test runners for the files it changed,
   plus the light checks those files need.

## 5. Hand-back

The hand-back is written section by section as evidence completes, headline
first. It holds:

- the behavior delivered, and each acceptance criterion and each finding sent
  back, quoted beside the file, line, test or command output that meets it;
- the contracts and existing consumers the change affects;
- each new test, with its red-first log and its passing output, and each new
  public name with the existing name it follows;
- the mutant table (section 3);
- one evidence row per matrix entry: command, head SHA, exit code and the
  runner's summary line with its counts (qa-matrix.md, "Evidence");
- the delivery check's clean output at the head SHA;
- what was checked beyond the criteria: the same input in another form, the
  error path, the edge of each boundary, each with its row;
- every unresolved decision, first, under "Needs ruling:".

A hand-back without the matrix evidence and the delivery check is sent back
before QA starts. A completed implementation is ready for independent QA, not
for completion; the task is set Complete only under
[definition-of-complete.md](../definitions/definition-of-complete.md). A QA or
reviewer finding is fixed on the same branch with its own red then green
evidence and returned for a full recheck.

## 6. Overlap with QA

1. After handoff, the developer starts its next Ready task
   ([definition-of-ready.md](../definitions/definition-of-ready.md)) while QA
   checks the handed-off one. It starts the task only through `start-task.sh`,
   which refuses while a Not Ready issue of the task's streams exists and
   fails with exit 3 when it can't read them; the developer starts nothing then.
2. The next task touches none of the handed-off task's files and not its
   branch, so a QA fix never collides with new work. The project's hot-file
   claims enforce this where `project.json` has `hotFiles`; otherwise the two
   briefs' file lists do.
3. A QA or reviewer fix round takes priority. The developer finishes its
   current step, to a commit point, then makes the fix on the original branch
   before continuing the new task.
4. Where the harness allows only one agent per role at a time, the same agent
   instance carries both tasks in sequence. Otherwise a second instance may
   take the fix, provided the file claims don't overlap.

## Before every push

Run the repository's linters and the full affected suites. Check every claim in the PR body, README or comment against the diff. For each input the code accepts, call the shared contract or schema, not a copy of it. Replace hand-rolled parsers with the standard library or an existing parser. Ask what an untrusted dependency, a branch workflow, a client or a re-run could do with each secret or identifier in the diff. Ask whether each guard fails when its condition is wrong.

## Corrections

One correction push answers every open comment. Re-run "Before every push" on the whole diff. When a comment shows a class of defect, find every other instance in the diff and fix them in the same push.

## Sources

- Build against the criteria, red-green and the matrix: approved decisions
  I-qa-first, I-mutation and I-dev-matrix (I-qa-first is quoted above).
- Overlap with QA (section 6): developers may start new work while QA checks
  current work, as long as it is efficient.
- Generic wording: instructions stay clear and apply to other projects without
  restricting them; a rule that needs an optional part of the configuration
  applies only where the project has it.
- The rules in sections 2 to 4 and the delivery check: the earlier
  `domain-rule-testing` skill, step 6, and its developer agents' self-check
  text, which this file replaces.
- No heavy lane for `stream:tools` work without application code (section 4,
  item 8): work that touches no application code does not require heavy test
  slots.
