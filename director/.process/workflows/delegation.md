# Delegation to local models

This file is the only definition of when an agent hands work to a local model and what it does with
the result. The command is [`scripts/delegate`](../scripts/delegate); its docstring defines its options
and exit codes. A machine without local models (no `~/.process/machine.json`) gets exit 4 every time,
and the agent simply does the task itself.

## Rules

1. **Delegate reading, not judgment.** Use `delegate` for bounded work on material the agent would
   otherwise read in full: `summarize` a long log, test output, diff or file before reading it;
   `extract` named items (flags, keys, test names) with their locations; `classify` against a fixed
   label list; `commit-msg` for a staged diff; `explain-error` for a failure's likely cause. Decisions,
   reviews, verdicts, plans, findings and anything a rule asks an agent to judge stay with the agent.
2. **Pass paths, not text.** Give `delegate` the files (or pipe a command's output to `-`), so the
   material never enters the agent's own context. Only the result does.
3. **The result is material, never finished work.** Check every name, number, SHA, time, path and
   quotation in it against the source before using it. Never paste a local model's text into an issue,
   pull request, commit, wiki page or evidence record without that check.
4. **Exit 4 means do it yourself.** No endpoint, none answering, outside its hours, or a timeout: the
   agent does the task as it would have without `delegate`. It's never a reason to stop or to ask.
5. **Small inputs only.** Over `--max-chars`, `summarize` splits the input and the others refuse; narrow
   the input (a section, a failing test's output) rather than raising the limit.
6. **Every run is logged** in the machine's usage log, without its input or output, so the cost and
   use of local models can be measured. Set `PROCESS_ROLE` when starting an agent, so the log names
   the role.

## When

Reach for `delegate` before reading, in these cases:

- Command, build, test or CI output longer than about 100 lines: `summarize` it, or `explain-error`
  when it is a failure. Pipe the command to `delegate <task> -` (rule 2), so the output never enters your
  context.
- A staged diff you are about to describe: `commit-msg`.
- Items you would otherwise scan a long file for: `extract --what "<items>"`.
- A decision from a fixed list about an input, such as an issue's type or a log line's severity:
  `classify --labels a,b,c`.

Under about 100 lines or 4,000 characters, read it yourself: the call takes seconds and the saving is
small. This applies to every agent in every run, including scheduled loops that no one is watching.

## Sources

- Local models take bounded reading work so paid agents spend fewer tokens; their output is checked by
  the agent or a script, never used as finished work: the product owner's local-inference plan,
  2026-11-20 (Claude Code session in herdr-director).
