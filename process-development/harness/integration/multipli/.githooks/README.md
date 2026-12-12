# Git hooks

The user enables these hooks, once per clone, with `git config core.hooksPath .githooks`; agents don't run it.

- `commit-msg` refuses a closing keyword before an issue reference (`#N`, `owner/repo#N` or a GitHub issue URL) and
  any co-author line or `co-authored-by` trailer. It checks every line above the scissors line, comment lines
  included, and doesn't use `core.commentChar`.
  - The one allowed closing form is a deliberate closing line, the approved stacked-PR convention. It's a line of
    its own that matches, case-sensitively, `^Closes #[0-9]+(, #[0-9]+)*( and #[0-9]+)?\.?$`, for example
    `Closes #148.` or `Closes #1, #2 and #3.`. Each reference may also be `owner/repo#N`.
  - Anything else is refused: another keyword (`Fixes #1`), another casing (`closes #1`), more text on the line
    (`Closes #1 and fixes the build`), a URL, or a keyword and reference in prose or split across lines.
  - The joined check leaves deliberate closing lines out, so they can't combine with neighboring lines. The lines
    on either side are still joined to each other, so a keyword before and a reference after one is refused.
- `pre-commit` runs `.claude/scripts/check-mirrors.sh` if it exists. It checks the working tree, not only the
  staged files. Generated `wiki/decisions/Decisions.md` belongs to the train (#2107); task commits neither check
  its freshness nor regenerate it. Mirror failures still refuse a commit; a missing check prints a note.

- `post-commit` runs `.process/scripts/agent-note record` if it exists. In an agent session (Claude Code, Codex or
  Copilot CLI; the script's docstring says how each is found) it writes the commit's attribution note on
  `refs/notes/agent`: role, harness, version, model, effort, session, line counts and time, as one line of JSON.
  A commit made outside any agent session gets no note. It never fails the commit, adds at most about
  1 second, and prints nothing on success; a problem prints one `agent-note:` line.
- `pre-push` runs `.process/scripts/agent-note push-notes <remote>` if it exists. It fetches the remote's
  `refs/notes/agent` into `refs/notes/agent-remote`, merges it with `git notes --ref=agent merge -s cat_sort_uniq`,
  and pushes `refs/notes/agent` with `--no-verify`. A failure, including a remote that refuses or can't be reached,
  prints one `agent-note:` warning line and never blocks the push. With no notes on either side it pushes nothing.
  - A note merged from two clones holds one JSON object per line; `pr-metadata` uses the line with the newest
    `recordedAt`.

## Limits

These hooks are a local guard, not the authoritative one. These skip them: `git commit --no-verify`,
`-c core.hooksPath=...`, `git cherry-pick`, `git commit-tree`, `git rebase`, pull request bodies and the squash
message GitHub writes on merge. The authoritative guards are QA, pull request review, and the H-6 lock, which
protects `.githooks/` and the settings files. `git config --unset core.hooksPath` would also disable the hooks;
the guardrail integrity hook stops work if `core.hooksPath` isn't `.githooks`.

The attribution notes have their own limits: a commit made with the hooks off, or skipped by the commands above,
gets no note and counts as human or unattributed. A human edit committed inside an agent's session counts as the
agent's. A Claude Code subagent's commit carries its parent session. Without a session variable, a Codex or Copilot
CLI session is matched by its folder and a write in the last 15 minutes, so a person committing beside one is
attributed to it; setting `PROCESS_ROLE` doesn't change that.

Trade-offs, on the safe side:

- A comment line that git would strip in the editor is still refused if it closes an issue, for example
  `# Closes #10`.
- The closing check runs on the message joined across line breaks, so prose such as "We fixed" followed by a line
  starting "#12-style refs" is refused. Reword it.
- The co-author trailer check uses the repository's own `trailer.*` config, as git does.
- A deliberate closing line with a CRLF ending (from `-F` with a Windows-style file) doesn't match the allowed form
  and is refused. Use LF line endings.

## Decisions index ownership

Train-time index generation and ADR-entry aggregation remain part of #2107. This hook transition only removes
the obsolete unconditional per-commit index check; it does not implement the train runner or scheduling.
