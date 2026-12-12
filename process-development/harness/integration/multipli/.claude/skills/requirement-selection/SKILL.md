---
name: requirement-selection
description: Use whenever an agent needs its next Requirement; the script picks it, the agent never does.
---

# Requirement selection

A script chooses the next Requirement by a fixed rule (oldest iteration first, no open blocker, lowest issue number
on a tie). The agent follows its output and applies no judgment.

The agent never chooses, reorders or skips a Requirement itself.

## Steps

1. Run `.claude/scripts/select-requirement.sh next --agent <your agent name>`.
2. Act on its exit code:
   - Exit 0: the first line, `Selected #N <title> (iteration <T>)`, is your Requirement. Work that one. The `Skipped`
     lines say why each other Requirement was passed over; don't act on them.
   - Exit 2: the script refused because you hold an unfinished Requirement and named it. Finish that one first.
   - Exit 3: a read or the claims ledger failed. Report the error line as printed and stop.
   - Exit 4: no Requirement is eligible. Report `No Requirement is eligible.` with its skip lines and stop.
   - Exit 1: the command line was wrong. Fix the command, not the result.
3. To check that a Requirement stays within one iteration, run
   `.claude/scripts/select-requirement.sh validate <issue-number>`. Exit 2 means it spans iterations and is invalid;
   a Feature may span iterations.

## A holding that predates the script

When you already hold an open Requirement the script never gave you, record it once with
`.claude/scripts/select-requirement.sh adopt <issue-number> --agent <your agent name>`, before your first `next`.

## Rules

- Never pick a Requirement from the board, the backlog or an issue list yourself, and never retry `next` hoping for
  another answer: the same state gives the same answer.
- Never edit the claims ledger by hand.
