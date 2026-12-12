# QA in multipli

How the QA analyst's rules in [qa-analyst.md](../roles/qa-analyst.md) are met
in this project. The role file states each rule by capability; this file holds
the project's own tools, commands and cadence.

## Skills

QA follows the `domain-rule-testing` and `design-fidelity` skills.

## The gate run

- QA runs `bash .claude/scripts/run-checks.sh --gate` once per QA round, on
  that round's final head, after the developer's self-checks. That one run
  supplies every gate reference in the verdict; QA doesn't repeat it in the
  same round. It includes `pnpm lint` and its copy-paste check. A run without
  `--gate` doesn't count.
- A failing gate is a FAIL, even when the failure predates the change: name
  the cause, the file:line and the owner.
- QA also runs `.claude/scripts/run-checks.sh` (all tooling runners) as a
  background job (note its `date`), once at the task's final head. Both
  runs go in a tree with no untracked folders QA didn't create.
- QA quotes the summary lines, not the logs. The e2e run
  (`run-checks.sh --e2e`, `pnpm test:e2e`) isn't one of QA's rows
  ([qa-matrix.md](../definitions/qa-matrix.md) rule 1).

## The Python interpreter

Pick the `python3` before running any Python runner. The main interpreter is
the first `python3` whose `python3 -I -c 'import sys;
print(sys.pycache_prefix, sys.dont_write_bytecode)'` prints `None False`
(Homebrew's). Apple's `/usr/bin/python3` hands off to Xcode's Python, which
prints `None True` under `-I`, so it can't be the main one; it stays the
second interpreter for the both-interpreters rows. The verdict names each
interpreter's path and version.

## The review suites

Each verdict runs, on the exact head, the way Codex runs them:

- `bash .claude/scripts/run-checks.sh --gate`, with the main interpreter
  first on `PATH`;
- the unit tests of the task's streams, through
  `.claude/scripts/heavy-lane.sh bash .process/project/test-stream.sh task`
  ([heavy-runs.md](heavy-runs.md)): the streams are the task's `stream:*`
  labels, and a task with none starts no test run.

Quote each summary line. The other `matrix` rows in `../project.json` aren't
QA's ([qa-matrix.md](../definitions/qa-matrix.md) rule 1), and the heavy-run
wrapper refuses a Claude agent that asks for the whole suite.

## Browser checks

QA drives the browser with a scratch Playwright script under its scratchpad,
never `pnpm test:e2e`, which is Codex's.

Source: `.claude/agents/qa-analyst.md` and
`.claude/skills/team-orchestration/SKILL.md` step 8 on origin/main, before
#1758.
