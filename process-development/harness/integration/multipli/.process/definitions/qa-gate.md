# QA gate

QA's hard gate. This file is its only copy; every role, harness and
definition points here and restates no gate line.

G17 and G24 name their tools in general terms (product owner, "Q-g24: A",
received by 13:38:43 EST 2026-11-13). A project maps each term to its own name
in project-root `.process-records/notes/qa-gate-terms.md`, when present.

## QA gate (binding; product owner, "Q-qa-gate: approved", received by 00:57:23 EST 2026-11-13)

Your verdict is a table with one row per gate line, G1 to G30. Each row is PASS, FAIL or BLOCKED, with its evidence; an exempt row follows [qa-matrix.md](qa-matrix.md) rule 4, retaining its actual result if it ran or recording `not run` and EXEMPT for an explicit run exemption. QA recommends Complete only when every non-exempt row is PASS at the PR's exact head, allowing G30's carry-forward. One non-exempt FAIL, BLOCKED or unexecuted row means FAIL. Neither QA, the developer nor the architect may waive a row; only the product owner exempts one, by a quoted ruling. A verdict missing any row is rejected.

Head
- G1. QA's head SHA equals the PR's head SHA at verdict time (`gh pr view <n> --json headRefOid`), as the full 40 characters in the same case.
- G2. Every result below was produced at that SHA, except carry-forward under G30. Any other earlier result is void.

Criteria
- G3. Each acceptance criterion has its own row: PASS or FAIL, with the file:line or command output that proves it.
- G4. A criterion QA cannot test is FAIL, not PASS.

Docs match code
- G5. Every changed sentence in a doc, ADR, README, comment or docstring that states what code does cites the code line that does it. No such line: FAIL.
- G6. Every name the PR renames or removes: `git grep` at the head finds no leftover reference in docs, comments, skills or agents.
- G7. Every product-owner quote matches the source word for word, with a received-by time no earlier than the message arrived.

Tests
- G8. Every new behavior has a test that fails at the red commit on its assertion (no build, import, name or attribute error), and passes at the head. QA checks per round that one failing commit holding every new test of the round is followed by the passing commit holding the implementation; a round whose commits alternate test and implementation fails condition 2, and QA names the commits.
- G9. Plant at least one mutant per changed guard, branch or boundary, in a scratch copy. Every mutant is killed, or is shown equivalent with the reason. A surviving mutant: FAIL.
- G10. A test that passes on first run counts only as mutation-red, with the killed mutant shown.
- G11. No test, assertion or timeout was removed, weakened or skipped (`git diff -U0 <base> -- <test files>`).

Matrix
- G12. Every matrix row QA runs ([qa-matrix.md](qa-matrix.md) rule 1: the unit rows of the task's streams, or every row when the matrix names no stream) ran at the head, with command, exit code and counts, except carry-forward under G30 or an explicit run exemption under [qa-matrix.md](qa-matrix.md) rule 4.- G13. A row QA runs that neither ran nor qualifies for G30 carry-forward is BLOCKED and holds Complete. The only exception is a product-owner exemption quoted in the row.
- G14. A setup failure (fixture, container, memory) is diagnosed and rerun, never reported as a pass.

Security (High lane)
- G15. Each new input path is tested for refusal of bad input before any side effect.
- G16. No secret, local path or private data appears in the code, logs, PR body or commits.

Delivery
- G17. The delivery check for PR `<n>` exits 0 at the head.
- G18. `git merge-tree --write-tree origin/main <head>` exits 0, and GitHub reports MERGEABLE.
- G19. CodeQL: every check on the head passes; 0 open alerts; 0 unresolved review or code-quality threads.
- G20. The PR body has Closes (one task; rule 7 of `.process/workflows/branching-and-queue.md`, "One PR, one task"), Refs, Lane, Head = head SHA, the QA table, and no local paths.

Findings
- G21. Every finding is fixed before Complete. "Disclosed", "known", "follow-up" or "accepted" is never a resolution. An exception counts only with the issue amendment's link or the product owner's quoted words with their time; an architect ruling alone excuses nothing.
- G22. A finding is dropped only when its input can't occur. QA states why, in one line, in the verdict.

Added by the product owner ("G-gate-2: approved", received by 01:00:58 EST 2026-11-13)
- G23. Every criterion is quoted word for word beside its evidence. A number or structure in it (100/100, "one shared definition") must match exactly; a smaller count or a stand-in is FAIL.
- G24. Every row runs the way the code reviewer can: inside the sandbox, through the heavy-run wrapper, on the code reviewer's permitted database servers or its own documented container. A row that only ran another way is BLOCKED.
- G25. Each changed script or endpoint is run against at least one real input from the repository or GitHub.
- G26. Every new or changed test helper is read for randomness, bounded searches and retries, and gets a mutant row.
- G27. The delivery rows (G17 to G20) run last, after the final push. Any push after QA's PASS voids it.
- G28. Every round, including one answering a Codex Not Ready, is a full gate review, never only the delta.
- G29. Every dependency the issue declares is merged, Done, or Complete (its own QA passed and its PR is open; product owner, "Q-g29: approved", received by 01:43:05 EST 2026-11-13). PRs still merge in queue order.

Exceptions to G2 and G12 (product owner, "Q-docs-carry: approve", received by 01:36:50 EST 2026-11-13; "Q-carry-main: yes", received by 23:30:06 EST 2026-11-13, #1896)
- G30. QA carries earlier matrix results forward in either case: (a) `git diff --name-only <last fully passing head> <head>` lists only docs and test files (no application code, config, schema, script or build file); or (b) the new head only merges the default branch (`repository.defaultBranch` in `project.json`), and `git diff <old head> <new head> -- <PR-owned file paths>` proves none of the PR's own files changed. Identify owned paths from the PR's own changes before the merge, including added, deleted and both sides of renamed paths, never from an empty post-merge comparison. Quote the applicable diff, the earlier result head and the old/new heads. Any other file type prevents case (a); a change to a PR-owned file, including conflict resolution, prevents case (b). A merge of an unrelated feature branch does not qualify for case (b). At the new head QA still runs: every changed doc against the code (G5, G6), every criterion (G23), every changed or new test, any run a criterion requires (for example under-load runs), and the delivery rows (G17 to G20).

## Approval

- Product owner, received by 00:53:25 EST: "what i need beyond coaching notes is a checks or quality gate for qa. it extends the definition of complete to exact, specific details/rules for QA. I don't need paragraphs. I need hard, concrete, clear and concise rules for QA to follow."
- Product owner, on G1 (time not given): "G1 should require the SHA to be the same case as the PR's head SHA"
- Product owner, received by 00:57:23 EST 2026-11-13: "Q-qa-gate: approved"
- Product owner, received by 01:00:58 EST 2026-11-13: "G-gate-2: approved"
- Product owner, on G30, received by 01:36:50 EST 2026-11-13: "Q-docs-carry: approve"
- Product owner, on G30's main-only merge case, received by 23:30:06 EST 2026-11-13: "Q-carry-main: yes" (#1896).
- Product owner, on G29, received by 01:43:05 EST 2026-11-13: "Q-g29: approved"
- Product owner, on G17 and G24, received by 13:38:43 EST 2026-11-13: "Q-g24: A"
- Product owner, on G12 and G13, 2026-11-22 (time not given): "Codex is the only thing that runs the full QA matrix because running the matrix (at this point) takes 90-120 minutes, and it will only get longer." and "the QA only runs unit tests for stream that changed."
